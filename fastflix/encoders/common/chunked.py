# -*- coding: utf-8 -*-
"""Chunked encoding (VVC, AV2): the video is split at scene cuts into chunks that are encoded at the same time (VVenC
and SVT-AV2 use only a few threads well), then joined and muxed with the source's audio and subtitles.

Run by FastFlix's queue worker as one command: ``python chunked.py <plan>`` (plan from chunking.py, JSON in
base64, see encode_plan). Cancel and pause act on the whole process tree, so they reach every chunk encoder. Progress
is printed as FFmpeg-style "frame=" lines, which FastFlix's status panel reads.

Frame exactness: every chunk is cut in the filter graph by source PTS (trim, start inclusive, end exclusive) with the
input timestamps kept absolute (-copyts), at split times halfway between two frames, so each source frame goes to
exactly one chunk. Each chunk starts at PTS 0; mkvmerge appends the chunks (FFmpeg 9 loses VVC timestamps when it
stream-copies Matroska), and a check of the joined video's frame times catches any lost or doubled frame.

Frames and packets: every VVC packet is one frame. An SVT-AV2 packet can hold two: a coded frame and, right after it,
one coded earlier that is only now shown. plan["frames_per_packet"] is the most a packet can hold (missing: 1). Above
1, frames are counted from the packet times, and those of a part's last packet from the frames its encoder was given.

Resume: the work folder is named after the source, range, encoder options and FFmpeg build, so a job run again after
a crash or cancel finds it. Each chunk is encoded in parts that are never overwritten; a finished part gets a marker.
A part without one is what a killed encoder left: the frames before its last keyframe are kept (cut by mkvmerge,
then checked), and the next part starts at the source frame after them, so a crash loses at most about one intra
period per chunk.
"""

import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from bisect import bisect_left
from pathlib import Path

import psutil

SCENE_THRESHOLD = 10  # scdet's score (0-100) above which a frame starts a new scene; FFmpeg's default
MAX_WINDOW_SECONDS = 30  # how far from the even split point a scene cut may be taken
SEEK_MARGIN_SECONDS = 10  # the coarse input seek lands this much before the chunk; trim cuts exactly
PROGRESS_INTERVAL_SECONDS = 2
# The last chunk still encoding is stopped and its rest split again when it has more than this left (once per job)
RESPLIT_MIN_SECONDS = 15 * 60
# The side file's size is projected to the end only once FFmpeg is this far into the range (see SideFile.estimate)
SIDE_PROJECTION_MIN_SHARE = 0.02
MKVMERGE_WARNING = 1  # mkvmerge's exit code when it finished with warnings
CLUSTER_TIME_LIMIT_MS = 1000  # small Matroska clusters: a killed encoder's file loses at most the last second written
TIME_TOLERANCE = 0.002  # Matroska stores times in whole milliseconds
# A part whose frames end more than this before its range end stopped early (its range is split between frames)
EARLY_END_SECONDS = 1.0
# The side file is made again when its audio ends this much before the range (at least SIDE_EARLY_END_SECONDS), at
# most SIDE_RERUNS times; then it is kept with a warning, as some files' audio really ends early
SIDE_EARLY_END_SHARE = 0.01
SIDE_EARLY_END_SECONDS = 10.0
SIDE_RERUNS = 2
# FastFlix runs this driver with pythonw, which has no console: without this flag Windows opens a visible console
# window for every FFmpeg, ffprobe and mkvmerge it starts (and closing one kills that chunk)
NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0


def log(message):
    print(message, file=sys.stderr, flush=True)


def run_quiet(command):
    return subprocess.run(
        command, capture_output=True, text=True, errors="replace", stdin=subprocess.DEVNULL, creationflags=NO_WINDOW
    )


# ---- Choosing the split points (pure, unit-tested) ----


def even_split_times(start, end, chunks):
    return [start + (end - start) * k / chunks for k in range(1, chunks)]


def nearest_cut(target, cuts, window):
    """The scene cut nearest the target within the window, or the target itself when there is none."""
    near = [cut for cut in cuts if abs(cut - target) <= window]
    return min(near, key=lambda cut: abs(cut - target)) if near else target


def snap_split(frame_times, target):
    """The split time halfway between the first frame at or after the target and the frame before it, so that no frame
    lies near the split and trim puts every frame on exactly one side. frame_times: sorted PTS of the window's frames.
    None when the window has no frame on both sides of the target."""
    index = bisect_left(frame_times, target)
    if index == 0 or index >= len(frame_times):
        return None
    return (frame_times[index - 1] + frame_times[index]) / 2


# ---- Reading the source ----


def stream_start_time(ffprobe, source):
    result = run_quiet(
        [ffprobe, "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=start_time", "-of", "csv=p=0", source]
    )  # fmt: skip
    try:
        return float(result.stdout.strip().splitlines()[0])
    except (ValueError, IndexError):
        return 0.0


def frame_times(ffprobe, source, start, length):
    """Sorted PTS (seconds) of the video frames from the absolute time start for length seconds, read from the
    packets (no decode). ffprobe starts at the keyframe before start, so the list can begin a little earlier. It also
    counts the length from that keyframe, so a short interval could end before start + length: it reads
    SEEK_MARGIN_SECONDS more and drops what lies past the end."""
    read = f"{max(start, 0):.6f}%+{length + SEEK_MARGIN_SECONDS:.6f}"
    result = run_quiet(
        [
            ffprobe, "-v", "error", "-select_streams", "v:0", "-read_intervals", read,
            "-show_entries", "packet=pts_time", "-of", "csv=p=0", source,
        ]
    )  # fmt: skip
    times = []
    for line in result.stdout.splitlines():
        try:
            time_s = float(line.strip().rstrip(","))
        except ValueError:
            continue
        if time_s <= start + length:
            times.append(time_s)
    return sorted(set(times))


def scene_cuts(ffmpeg, source, start, length):
    """Absolute times of the scene cuts FFmpeg's scdet finds from start for length seconds (decoded small)."""
    result = run_quiet(
        [
            ffmpeg, "-hide_banner", "-nostdin", "-copyts", "-ss", f"{max(start, 0):.6f}", "-t", f"{length:.6f}",
            "-i", source, "-map", "0:v:0", "-an", "-sn", "-dn",
            "-vf", f"scale=480:-2,scdet=threshold={SCENE_THRESHOLD}", "-f", "null", "-",
        ]
    )  # fmt: skip
    cuts = []
    for line in result.stderr.splitlines():
        if "lavfi.scd.time:" in line:
            try:
                cuts.append(float(line.rsplit("lavfi.scd.time:", 1)[1].split()[0]))
            except (ValueError, IndexError):
                pass
    return cuts


def find_splits(plan, start, end, start_offset):
    """Split times (absolute PTS) at the scene cuts nearest the even split points; the windows are read at once."""
    chunks = plan["chunks"]
    window = min(MAX_WINDOW_SECONDS, (end - start) / (4 * chunks))
    targets = even_split_times(start, end, chunks)
    results = [None] * len(targets)

    def analyse(index, target):
        # FFmpeg's -ss counts from the file's start time; ffprobe's intervals are absolute like the targets
        cuts = scene_cuts(plan["ffmpeg"], plan["source"], target - window - start_offset, 2 * window)
        times = frame_times(plan["ffprobe"], plan["source"], target - window, 2 * window)
        cut = nearest_cut(target, cuts, window)
        results[index] = (snap_split(times, cut), cut != target)

    workers = [threading.Thread(target=analyse, args=(i, target)) for i, target in enumerate(targets)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join()

    splits = []
    for target, (split, at_cut) in zip(targets, results):
        if split is None or (splits and split <= splits[-1]):
            log(f"Chunked encode: no usable split near {target:.3f} s, one chunk fewer")
            continue
        splits.append(split)
        log(f"Chunked encode: split at {split:.3f} s ({'scene cut' if at_cut else 'no scene cut near, even split'})")
    return splits


# ---- Encoding ----


def time_arg(seconds):
    """A time for an FFmpeg argument; a str is preview_steps' placeholder, shown as it is."""
    return seconds if isinstance(seconds, str) else f"{seconds:.6f}"


def seek_arg(trim_start, start_offset):
    """-ss of a chunk: SEEK_MARGIN_SECONDS before its first frame, which trim then cuts exactly."""
    if isinstance(trim_start, str):
        return f"{trim_start} - {SEEK_MARGIN_SECONDS} s"
    return time_arg(max(trim_start - start_offset - SEEK_MARGIN_SECONDS, 0))


def trimmed_video_args(plan, trim_start, trim_end):
    """The chunk's video arguments with trim + setpts as the first filters of the video chain."""
    parts = []
    if trim_start is not None:
        parts.append(f"start={time_arg(trim_start)}")
    if trim_end is not None:
        parts.append(f"end={time_arg(trim_end)}")
    trim = f"trim={':'.join(parts)},setpts=PTS-STARTPTS" if parts else "setpts=PTS-STARTPTS"
    args = list(plan["video_args"])
    if "-filter_complex" in args:
        index = args.index("-filter_complex") + 1
        label, rest = args[index].split("]", 1)
        args[index] = f"{label}]{trim},{rest}"
    else:
        args += ["-vf", trim]
    return args


def frames_per_packet(plan):
    return plan.get("frames_per_packet", 1)


def given_frames_path(part):
    """The file with a line for each frame a part's encoder was given (see chunk_command)."""
    return Path(part).with_suffix(".frames")


def chunk_command(plan, trim_start, trim_end, start_offset, output):
    command = [plan["ffmpeg"], "-hide_banner", "-nostdin", "-y", "-copyts"]
    if trim_start is not None:
        command += ["-ss", seek_arg(trim_start, start_offset)]
    command += ["-i", plan["source"]]
    command += trimmed_video_args(plan, trim_start, trim_end)
    command += plan["encode_args"]
    if plan["threads"]:
        command += ["-threads", str(plan["threads"])]
    if frames_per_packet(plan) > 1:
        command += ["-stats_enc_pre:v", str(given_frames_path(output)), "-stats_enc_pre_fmt:v", "{n}"]
    command += ["-an", "-sn", "-dn", "-map_metadata", "-1", "-map_chapters", "-1"]
    command += ["-cluster_time_limit", str(CLUSTER_TIME_LIMIT_MS)]
    command += ["-nostats", "-progress", "pipe:1", str(output)]
    return command


class ChunkEncoder:
    """One chunk's FFmpeg, its -progress values read on a thread, its stderr kept in a file for errors.

    frame_duration: given when a packet can hold several frames. FFmpeg's "frame" counts packets, so the frames so far
    are then taken from the encoded time (a frame or two off, for the progress and the time left only)."""

    def __init__(self, command, error_file, frame_duration=None):
        self.error_file = error_file
        self.frame_duration = frame_duration
        self.values = {}
        with open(error_file, "w") as errors:
            self.process = psutil.Popen(
                command,
                stdout=subprocess.PIPE,
                stderr=errors,
                stdin=subprocess.DEVNULL,
                text=True,
                errors="replace",
                creationflags=NO_WINDOW,
            )
        self.reader = threading.Thread(target=self.read_progress, daemon=True)
        self.reader.start()

    def read_progress(self):
        for line in self.process.stdout:
            key, _, value = line.strip().partition("=")
            self.values[key] = value

    def number(self, key):
        if key == "frame" and self.frame_duration:
            return max(round(self.number("out_time_us") / 1e6 / self.frame_duration), 0)
        try:
            return float(self.values.get(key, 0) or 0)
        except ValueError:
            return 0.0

    def last_errors(self, lines=15):
        try:
            return Path(self.error_file).read_text(errors="replace").splitlines()[-lines:]
        except OSError:
            return []


def progress_line(encoders, started, frame_duration, done_frames=0, done_size=0, side=(0, 0)):
    """One FFmpeg-style line for all chunks: the frames and encoded time add up, so FastFlix's ETA and size work.
    The time is counted from the frames: each chunk's own out_time trails its frames by the encoder's reorder delay,
    which summed over the chunks left the bar short of the end. Frames kept from an earlier run count towards the
    time but not the speed, which is this run's, so the time left stays right on a resume.

    side = (size of the audio/subtitles file, length of the whole range): that file is already complete, so its rate
    is spread over the whole range, and FastFlix's estimate (length x bitrate) is the video so far projected to the
    end plus the whole side file."""
    new_frames = sum(e.number("frame") for e in encoders)
    frames = done_frames + new_frames
    seconds = frames * frame_duration
    video_size = done_size + sum(e.number("total_size") for e in encoders)
    side_size, total_seconds = side
    size = video_size + side_size
    side_rate = side_size * 8 / total_seconds if total_seconds > 0 else 0
    elapsed = max(time.monotonic() - started, 1e-3)
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    bitrate = f"{(video_size * 8 / seconds + side_rate) / 1000:.1f}kbits/s" if seconds > 0 else "N/A"
    speed = f"{new_frames * frame_duration / elapsed:.3g}x" if new_frames > 0 else "N/A"
    return (
        f"frame={int(frames)} fps={new_frames / elapsed:.2f} q=-0.0 size={int(size / 1024)}KiB "
        f"time={int(hours):02d}:{int(minutes):02d}:{secs:05.2f} bitrate={bitrate} speed={speed}"
    )


def estimate(side):
    """progress_line's side value for a SideFile or None."""
    return side.estimate() if side else (0, 0)


def part_seconds(job, range_times):
    """Length of a job's part (chunk, part path, trim start, trim end); a None trim is the range's own first or last
    time, range_times = (first, last)."""
    _, _, trim_start, trim_end = job
    first, last = range_times
    return (last if trim_end is None else trim_end) - (first if trim_start is None else trim_start)


def seconds_left(frames, expected_frames, elapsed):
    """The encoder's time left at its average speed so far; None while it has no frames yet (look-ahead filling)."""
    if frames <= 0 or elapsed <= 0:
        return None
    return max(expected_frames - frames, 0) / (frames / elapsed)


def part_shortfall(plan, job, part_range, frame_duration):
    """Seconds of its range a finished part lacks: FFmpeg exits 0 when the source cannot be read further (e.g. a
    network share dropping out: "Error during demuxing"), leaving a part that ends early. Judged from the frames in
    the file, as the encoder's own out_time trails them by its reorder delay. part_range = (the range's first time,
    the end of the source's last video frame); 0 when that end is unknown and the part runs to it."""
    _, output, _, trim_end = job
    if trim_end is None and part_range[1] is None:
        return 0.0
    times = [pts for pts, _ in packet_list(plan["ffprobe"], output)]
    covered = max(times) - min(times) + frame_duration if times else 0.0
    return max(part_seconds(job, part_range) - covered, 0.0)


def write_marker(plan, encoder, job, part_range, frame_duration):
    """The finished part's marker with its frame count: the encoder's last progress block, or, when a packet can hold
    several frames, the frames the encoder was given (chunk_command writes them down). A part that ended early, or whose
    packets do not add up to its frames, gets none (False): resume salvages it and the chunk goes on from its last
    usable keyframe, as after a kill."""
    chunk, output, trim_start, _ = job
    encoder.reader.join(timeout=5)
    missing = part_shortfall(plan, job, part_range, frame_duration)
    if missing > EARLY_END_SECONDS:
        log(
            f"Chunked encode: chunk {chunk + 1} stopped {missing:.1f} s before its end (could the source not be "
            f"read?); it is continued from there"
        )
        return False
    if frames_per_packet(plan) > 1:
        with open(given_frames_path(output)) as given:
            frames = sum(1 for _ in given)
        try:
            last_packet_frames(plan, output, frames, frame_duration)
        except PartError as error:  # without a marker only its end is encoded again, not hours later the whole job
            log(f"Chunked encode: chunk {chunk + 1}: {error}; it is continued from its last usable keyframe")
            return False
    else:
        frames = int(encoder.number("frame"))
    write_json(marker_path(output), {"frames": frames, "complete": True, "trim_start": trim_start})
    return True


def encode_parts(
    plan,
    jobs,
    chunk_count,
    start_offset,
    frame_duration,
    done_frames,
    done_size,
    work_dir,
    part_range,
    tail_range,
    side=None,
):
    """Encodes the next part of each given chunk at once; jobs: (chunk, part path, trim start, trim end). Each
    finished part gets its marker unless its end is missing or wrong (write_marker; part_range: see part_shortfall).
    Returns ("done", None), ("failed", None) or ("resplit", chunk). side: the SideFile being written alongside (None: none),
    watched with the encoders and counted in the progress line.

    tail_range (the range's first and last time, None: no re-split) lets the last encoder still running be judged
    once, when another of these encoders has finished: with more than RESPLIT_MIN_SECONDS left at its average speed,
    it is stopped and its rest is to be split over plan["chunks"] chunks, so the end of the job does not wait for
    one encoder on a few threads while the rest of the CPU idles."""
    encoders = []
    duration_for_frames = frame_duration if frames_per_packet(plan) > 1 else None
    for chunk, output, trim_start, trim_end in jobs:
        command = chunk_command(plan, trim_start, trim_end, start_offset, output)
        log(f"Chunk {chunk + 1}/{chunk_count}: {subprocess.list2cmdline(command)}")
        encoders.append(ChunkEncoder(command, output.with_suffix(".log"), duration_for_frames))
    side_processes = side.running() if side else []
    record_processes(work_dir, [e.process for e in encoders] + side_processes)

    started = time.monotonic()
    tail_judged = tail_range is None or len(encoders) < 2
    while any(e.process.poll() is None for e in encoders):
        failed = [e for e in encoders if e.process.poll() not in (None, 0)]
        side_failed = side is not None and side.poll() is False
        if failed or side_failed:
            for encoder in encoders:
                if encoder.process.poll() is None:
                    encoder.process.kill()
            if failed:
                log("Chunked encode: a chunk encoder failed:")
                for line in failed[0].last_errors():
                    log(line)
            return "failed", None
        running = [i for i, e in enumerate(encoders) if e.process.poll() is None]
        if not tail_judged and len(running) == 1:
            last, job = encoders[running[0]], jobs[running[0]]
            expected = part_seconds(job, tail_range) / frame_duration
            left = seconds_left(last.number("frame"), expected, time.monotonic() - started)
            if left is not None:
                tail_judged = True
                log(f"Chunked encode: chunk {job[0] + 1} is the last one running, about {left / 60:.0f} min left")
                if left > RESPLIT_MIN_SECONDS:
                    log(
                        f"Chunked encode: chunk {job[0] + 1} is stopped, its rest is split over {plan['chunks']} chunks"
                    )
                    last.process.kill()
                    last.process.wait()
                    for encoder, finished in zip(encoders, jobs):
                        if encoder is not last:
                            write_marker(plan, encoder, finished, part_range, frame_duration)
                    return "resplit", job[0]
        log(progress_line(encoders, started, frame_duration, done_frames, done_size, estimate(side)))
        time.sleep(PROGRESS_INTERVAL_SECONDS)
    if any(e.process.returncode != 0 for e in encoders):
        bad = next(e for e in encoders if e.process.returncode != 0)
        log("Chunked encode: a chunk encoder failed:")
        for line in bad.last_errors():
            log(line)
        return "failed", None
    for encoder, job in zip(encoders, jobs):
        write_marker(plan, encoder, job, part_range, frame_duration)
    log(progress_line(encoders, started, frame_duration, done_frames, done_size, estimate(side)))
    return "done", None


# ---- Resuming ----


def write_json(path, data):
    """Written under a temporary name and renamed, so a kill never leaves half a file."""
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(data))
    os.replace(temporary, path)


def read_json(path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def work_folder(plan):
    """The same folder for the same source, range, chunk count, video and encoder options and FFmpeg build, so a job
    run again finds what an earlier run left. Plans queued before resume existed name their folder themselves."""
    if "resume_root" not in plan:
        return Path(plan["work_dir"])
    try:
        stat = Path(plan["ffmpeg"]).stat()
        build = [stat.st_size, int(stat.st_mtime)]
    except OSError:
        build = None
    key = [plan["source"], plan["start"], plan["end"], plan["chunks"], plan["video_args"], plan["encode_args"]]
    key += [plan["ffmpeg"], build]
    return Path(plan["resume_root"]) / hashlib.sha256(json.dumps(key).encode("utf-8")).hexdigest()[:16]


def live_process(entry):
    """The process a lock entry names, if it still runs: the same PID and start time, so a reused PID is not it."""
    try:
        process = psutil.Process(entry["pid"])
        return process if process.create_time() == entry["created"] else None
    except (psutil.Error, KeyError, TypeError):
        return None


def process_entry(process):
    return {"pid": process.pid, "created": process.create_time()}


def take_lock(work_dir):
    """False while another live run owns the folder. Encoders an earlier run left running (when only its driver was
    killed) are stopped first: they would still be writing the parts this run salvages."""
    lock = work_dir / "lock.json"
    owner = read_json(lock) or {}
    if owner and live_process(owner):
        return False
    for entry in owner.get("encoders", []):
        if leftover := live_process(entry):
            log(f"Chunked encode: stopping encoder {leftover.pid} left running by the earlier run")
            try:
                leftover.kill()
                leftover.wait(timeout=30)
            except psutil.Error:
                pass
    write_json(lock, process_entry(psutil.Process()))
    return True


def record_processes(work_dir, processes, recorded=()):
    """The lock names this run's child processes (psutil.Popen; recorded: entries already named, kept); take_lock of
    a later run stops those still running."""
    lock = work_dir / "lock.json"
    entries = [*recorded, *(process_entry(p) for p in processes)]
    write_json(lock, {**process_entry(psutil.Process()), "encoders": entries})


def part_path(work_dir, chunk, part):
    return work_dir / f"chunk_{chunk:03d}_part_{part:02d}.mkv"


def marker_path(part):
    return part.with_suffix(".json")


def packet_list(ffprobe, path):
    """(PTS seconds, keyframe) of a file's video packets in file (decode) order; reads a killed encoder's file up to
    its last complete cluster."""
    result = run_quiet(
        [ffprobe, "-v", "error", "-select_streams", "v:0", "-show_entries", "packet=pts_time,flags", "-of", "csv=p=0", str(path)]
    )  # fmt: skip
    packets = []
    for line in result.stdout.splitlines():
        pts, _, flags = line.strip().partition(",")
        try:
            packets.append((float(pts), "K" in flags))
        except ValueError:
            pass
    return packets


def frames_before_last(times, frame_duration):
    """How many frames are shown from the first of these sorted packet times up to, not including, the last. Every
    step is rounded on its own: the times are whole milliseconds and frame_duration is an average, so the last time
    divided by it would be many frames off after an hour."""
    return sum(round((after - before) / frame_duration) for before, after in zip(times, times[1:]))


def last_packet_frames(plan, part, frames, frame_duration):
    """How many of a part's frames its last packet holds."""
    times = sorted(pts for pts, _ in packet_list(plan["ffprobe"], part))
    held = frames - frames_before_last(times, frame_duration)
    if not times or not 1 <= held <= frames_per_packet(plan):
        raise PartError(f"the {len(times)} packets of {Path(part).name} do not add up to its {frames} frames")
    return held


def salvage_cut(packets, frame_duration, packet_frames=1):
    """How many packets, in decode order, to keep of a part a killed encoder left: all before the last keyframe whose
    earlier packets are a whole run of frames from the first, without a gap, and shown before every later packet.
    That keyframe's leading pictures (shown before it, coded after it) then go to the part encoded next. 0: none.
    packet_frames: the most frames a packet can hold."""
    if not packets:
        return 0
    first = min(pts for pts, _ in packets)
    for index in range(len(packets) - 1, 0, -1):
        if not packets[index][1]:
            continue
        kept = sorted(pts for pts, _ in packets[:index])
        later = min(pts for pts, _ in packets[index:])
        if kept[0] == first and later > kept[-1] and not join_problems(kept, frame_duration, packet_frames):
            return index
    return 0


def salvage(plan, part, frame_duration):
    """Keeps the frames before the last usable keyframe of a killed encoder's part, checked; returns (frames, PTS of
    the last kept frame) or None, and then the part is deleted."""
    packets = packet_list(plan["ffprobe"], part)
    packet_frames = frames_per_packet(plan)
    count = salvage_cut(packets, frame_duration, packet_frames)
    kept = part.with_name(part.stem + "_kept.mkv")
    if count:
        expected = sorted(pts for pts, _ in packets[:count])
        cut = [plan["mkvmerge"], "-q", "-o", str(kept), "--split", f"parts-frames:-{count}", str(part)]
        if run_step(f"keeping the first {count} packets of {part.name}", cut, MKVMERGE_WARNING):
            result = sorted(pts for pts, _ in packet_list(plan["ffprobe"], kept))
            if (
                len(result) == count
                and abs(result[0] - expected[0]) < TIME_TOLERANCE
                and abs(result[-1] - expected[-1]) < TIME_TOLERANCE
                and not join_problems(result, frame_duration, packet_frames)
            ):
                os.replace(kept, part)
                if packet_frames == 1:
                    return count, result[-1] - result[0]
                # The last kept frame may have no packet of its own: it is the one before the keyframe cut at
                keyframe = packets[count][0]
                frames = frames_before_last([*expected, keyframe], frame_duration)
                return frames, keyframe - frame_duration - expected[0]
            log(f"Chunked encode: the kept frames of {part.name} did not check out, the part is encoded again")
    kept.unlink(missing_ok=True)
    part.unlink(missing_ok=True)
    return None


def first_frame_at(plan, time_from, start_offset):
    """PTS of the source's first frame at or after time_from (None: the file's first frame)."""
    if time_from is None:
        times = frame_times(plan["ffprobe"], plan["source"], start_offset, 2)
        return times[0] if times else start_offset
    times = frame_times(plan["ffprobe"], plan["source"], time_from - 2, 4)
    return next((t for t in times if t >= time_from), time_from)


def resume_chunk(plan, work_dir, chunk, chunk_start, chunk_end, start_offset, frame_duration):
    """The chunk's parts so far, each (path, frames), salvaging one a killed encoder left, and where its next part
    starts: None when the chunk is finished, else (part path, trim start). A chunk whose rest was split off ends
    where its kept frames end, so its next part would start at its end: it is finished."""
    parts = []
    number = 0
    trim_start = chunk_start
    while (part := part_path(work_dir, chunk, number)).exists():
        marker = read_json(marker_path(part))
        if marker is None:
            kept = salvage(plan, part, frame_duration)
            if kept is None:
                break
            marker = {"frames": kept[0], "complete": False, "trim_start": trim_start, "last_pts": kept[1]}
            write_json(marker_path(part), marker)
        parts.append((part, marker["frames"]))
        number += 1
        if marker["complete"]:
            return parts, None
        # The next part starts halfway between the last kept frame and the source frame after it
        last_kept = first_frame_at(plan, marker["trim_start"], start_offset) + marker["last_pts"]
        target = last_kept + frame_duration / 2
        trim_start = snap_split(frame_times(plan["ffprobe"], plan["source"], target - 2, 4), target)
        if trim_start is None:
            raise ResumeError(f"no source frames found after {last_kept:.3f} s to continue chunk {chunk + 1}")
    if None not in (trim_start, chunk_end) and trim_start >= chunk_end - frame_duration / 2:
        return parts, None
    return parts, (part_path(work_dir, chunk, number), trim_start)


class ResumeError(Exception):
    pass


class PartError(Exception):
    """A part's packets and frames do not add up."""


# ---- Joining ----


def run_step(name, command, warning_exit_code=None):
    """Run one join step, logging its command and, on failure, its last error lines. mkvmerge exits with 1 for
    warnings only (warning_exit_code)."""
    log(f"Chunked encode: {name}: {subprocess.list2cmdline(command)}")
    result = subprocess.run(
        command, stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace", creationflags=NO_WINDOW
    )
    if result.returncode in (0, warning_exit_code):
        return True
    for line in (result.stderr or result.stdout).splitlines()[-15:]:
        log(line)
    return False


def file_stamp(path):
    """A file's path, size and modification time, to tell whether it changed since an earlier run."""
    try:
        stat = Path(path).stat()
        return [str(path), stat.st_size, int(stat.st_mtime)]
    except OSError:
        return [str(path), None, None]


SIDE_FILE_NAME = "audio_subtitles.mkv"


def side_command(plan, path):
    """FFmpeg writing the audio, subtitles and chapters (with the user's trim) into path; None when the output has no
    streams but the video."""
    final_args = plan["final_args"][:-1]  # without the output file
    if "-map" not in final_args:
        return None
    command = [plan["ffmpeg"], "-hide_banner", "-nostdin", "-y", *plan["final_inputs"]]
    return command + without_video_stream(final_args) + ["-nostats", "-progress", "pipe:1", str(path)]


class SideFile:
    """The audio, subtitles and chapters (with the user's trim), written by FFmpeg into a side file alongside the chunk
    encoders. Its size counts in the progress line from the start (see estimate). Kept for a resume while its command,
    inputs and FFmpeg build are unchanged (the work folder's name does not cover them): the marker holds those and is
    written as soon as FFmpeg has finished."""

    def __init__(self, plan, work_dir, range_seconds):
        self.range_seconds = range_seconds
        self.encoder = None
        self.path = None  # None: the output has no streams but the video
        command = side_command(plan, work_dir / SIDE_FILE_NAME)
        if command is None:
            return
        self.path = work_dir / SIDE_FILE_NAME
        self.marker = self.path.with_suffix(".json")
        inputs = [arg for flag, arg in zip(command, command[1:]) if flag == "-i"]
        self.record = {"command": command, "files": [file_stamp(path) for path in [plan["ffmpeg"], *inputs]]}
        if self.path.exists() and read_json(self.marker) == self.record:
            log("Chunked encode: the audio, subtitles and chapters file of the earlier run is kept")
            return
        self.marker.unlink(missing_ok=True)
        self.command, self.work_dir, self.ffprobe, self.reruns = command, work_dir, plan["ffprobe"], 0
        log(f"Chunked encode: audio, subtitles and chapters: {subprocess.list2cmdline(command)}")
        self.start()

    def start(self):
        self.encoder = ChunkEncoder(self.command, self.path.with_suffix(".log"))
        # A later run stops it if this driver is killed now. Made again (reruns), it joins the chunk encoders there.
        recorded = (read_json(self.work_dir / "lock.json") or {}).get("encoders", []) if self.reruns else []
        record_processes(self.work_dir, self.running(), recorded)

    def running(self):
        """Its FFmpeg while it runs, for the lock and the priority."""
        return [self.encoder.process] if self.encoder and self.encoder.process.poll() is None else []

    def poll(self):
        """None while FFmpeg runs, True once the file is finished (marker written), False when FFmpeg failed."""
        if self.encoder is None:
            return True
        code = self.encoder.process.poll()
        if code is None:
            return None
        if code != 0:
            log("Chunked encode: the audio, subtitles and chapters failed:")
            for line in self.encoder.last_errors():
                log(line)
            return False
        missing = self.shortfall()
        if missing:
            if self.reruns < SIDE_RERUNS:
                self.reruns += 1
                log(
                    f"Chunked encode: the audio ended {missing:.0f} s early (could the source not be read?): made again"
                )
                self.start()
                return None
            log(f"Chunked encode: the audio ends {missing:.0f} s before the video, also when made again: kept")
        write_json(self.marker, self.record)
        self.encoder = None
        return True

    def shortfall(self):
        """Seconds the finished file's audio ends before the range's end when that is more than the allowance (FFmpeg
        exits 0 when the source cannot be read further), else 0. Also 0 when no time was reported or the file has no
        audio: subtitles and chapters end where they end."""
        self.encoder.reader.join(timeout=5)
        seconds = self.encoder.number("out_time_us") / 1e6
        missing = self.range_seconds - seconds
        if seconds <= 0 or missing <= max(SIDE_EARLY_END_SECONDS, SIDE_EARLY_END_SHARE * self.range_seconds):
            return 0.0
        audio = run_quiet(
            [self.ffprobe, "-v", "error", "-select_streams", "a:0", "-show_entries", "stream=index", "-of", "csv=p=0",
             str(self.path)]
        )  # fmt: skip
        return missing if audio.stdout.strip() else 0.0

    def estimate(self):
        """(bytes, range seconds) for progress_line: the finished file's size, or while FFmpeg runs its size so far
        projected to the range's end; 0 until it is SIDE_PROJECTION_MIN_SHARE in, as the chapters and headers written
        first would inflate the projection."""
        if self.path is None:
            return 0, self.range_seconds
        if self.encoder is None:
            return self.path.stat().st_size, self.range_seconds
        seconds = self.encoder.number("out_time_us") / 1e6
        if seconds <= 0 or seconds < SIDE_PROJECTION_MIN_SHARE * self.range_seconds:
            return 0, self.range_seconds
        return self.encoder.number("total_size") * self.range_seconds / seconds, self.range_seconds

    def stop(self):
        for process in self.running():
            process.kill()
            process.wait()


def wait_for_side_file(side, frame_duration, done_frames, done_size):
    """After the chunks: progress lines go on until the side file is finished. True when it is."""
    started = time.monotonic()
    while (finished := side.poll()) is None:
        log(progress_line([], started, frame_duration, done_frames, done_size, side.estimate()))
        time.sleep(PROGRESS_INTERVAL_SECONDS)
    return finished


STREAM_SPECIFIER = re.compile(r"^(-[A-Za-z_]+(?::s)?):(\d+)$")


def without_video_stream(args):
    """The single-encode output options with the output stream numbers moved down by one: the side file that carries
    the audio, subtitles and chapters has no video stream 0 (e.g. -c:1 -> -c:0, -metadata:s:2 -> -metadata:s:1)."""
    shifted = []
    for arg in args:
        match = STREAM_SPECIFIER.match(arg)
        shifted.append(f"{match.group(1)}:{int(match.group(2)) - 1}" if match else arg)
    return shifted


def join_and_mux(plan, outputs, delays, work_dir, side):
    """FFmpeg cannot stream-copy VVC between Matroska files without losing timestamps (FFmpeg 9), so mkvmerge appends
    the chunks and puts the video and the finished side file (SideFile) together."""
    video = work_dir / "video.mkv"
    if not run_step("joining the chunks", join_command(plan, outputs, video, delays), MKVMERGE_WARNING):
        return False
    return run_step("muxing", mux_command(plan, video, side.path), MKVMERGE_WARNING)


def join_delays(held, frame_duration):
    """Whole milliseconds to delay each part by. mkvmerge starts a part one frame after the last packet of the part
    before it, which is too early when that packet holds more frames. held: last_packet_frames of each part, in video
    order."""
    return [0] + [round((frames - 1) * frame_duration * 1000) for frames in held[:-1]]


def join_command(plan, parts, video, delays=None):
    """mkvmerge appending the chunks' parts in video order into one video file; delays: see join_delays."""
    appended = []
    for part, delay in zip(parts, delays or [0] * len(parts)):
        appended += ["+", *(["--sync", f"0:{delay}"] if delay else []), str(part)]
    return [plan["mkvmerge"], "-q", "-o", str(video), *appended[1:]]


def mux_command(plan, video, side_path):
    """mkvmerge putting the joined video and the side file (None: none) into the output."""
    sources = [str(video)] if side_path is None else [str(video), str(side_path)]
    return [plan["mkvmerge"], "-q", "-o", plan["output"], *sources]


def preview_steps(plan):
    """[name, command] of what the driver runs for this plan, for the Raw Commands tab: built by the functions the
    driver uses, with placeholders where the values are found at run time (split points, part numbers)."""
    work_dir = work_folder(plan)
    chunks = plan["chunks"]
    parts = [work_dir / f"chunk_<{n}>_part_<k>.mkv" for n in (1, chunks)]
    encoder = chunk_command(plan, "<chunk start>", "<chunk end>", 0, work_dir / "chunk_<n>_part_<k>.mkv")
    threads = f" ({plan['threads']} threads)" if plan["threads"] else ""
    steps = [[f"Each of the {chunks} chunk encoders{threads}, on its part of the video", encoder]]
    side = side_command(plan, work_dir / SIDE_FILE_NAME)
    if side is not None:
        steps.append(["Audio, subtitles and chapters, alongside the chunk encoders", side])
    video = work_dir / "video.mkv"
    steps.append(["Join the chunks", join_command(plan, [parts[0], "...", parts[1]], video)])
    steps.append(["Mux", mux_command(plan, video, None if side is None else work_dir / SIDE_FILE_NAME)])
    return steps


def join_problems(frame_times_out, frame_duration, packet_frames=1):
    """Gaps (a lost frame) or overlaps (a doubled frame) in the joined video's frame times. packet_frames: the most
    frames a packet can hold, so the most between two packet times."""
    problems = []
    for before, after in zip(frame_times_out, frame_times_out[1:]):
        step = after - before
        if step < frame_duration * 0.5 or step > frame_duration * (packet_frames + 0.5):
            problems.append(f"{before:.3f} s -> {after:.3f} s")
    return problems


def check_output(plan, output, frame_duration, expected_frames, last_held):
    """Every frame once, at the source's pace: as many distinct frame times as frames, no gap or overlap. last_held:
    the frames the last packet holds."""
    times = frame_times(plan["ffprobe"], output, 0, 10**9)
    packet_frames = frames_per_packet(plan)
    problems = join_problems(times, frame_duration, packet_frames)
    frames = len(times) if packet_frames == 1 else frames_before_last(times, frame_duration) + last_held
    if frames != expected_frames:
        problems.insert(0, f"{frames} distinct frame times for {expected_frames} encoded frames")
    if problems:
        log(f"Chunked encode: the joined video has gaps or doubled frames: {', '.join(problems[:10])}")
        return False
    log(f"Chunked encode: joined video checked, {frames} frames, no gaps or doubled frames")
    return True


# ---- Driver ----


def run(plan):
    work_dir = work_folder(plan)
    work_dir.mkdir(parents=True, exist_ok=True)
    if not take_lock(work_dir):
        log(f"Chunked encode: another run is encoding this job in {work_dir}")
        return 1
    # FastFlix keeps this folder while the job that writes this output is in its queue, and deletes it after
    write_json(work_dir / "job.json", {"output": plan["output"]})
    log(f"Chunked encode: work folder {work_dir} (kept after a cancel or crash: running the job again resumes it)")
    try:
        return run_locked(plan, work_dir)
    except PartError as error:
        log(f"Chunked encode: {error}; delete {work_dir} to start over")
        return 1
    except ResumeError as error:
        log(f"Chunked encode: cannot resume: {error}; delete {work_dir} to start over")
        return 1
    finally:
        (work_dir / "lock.json").unlink(missing_ok=True)


def chunk_state(plan, work_dir, range_times, start_offset):
    """The chunks' ranges, [start, end] in absolute PTS (None = the file's own first or last frame), and whether the
    last chunk's rest was split again: found once and kept in state.json for resuming. A state from before the
    re-split holds the edges only."""
    state_file = work_dir / "state.json"
    state = read_json(state_file) or {}
    if state.get("ranges"):
        log("Chunked encode: resuming, the chunks' split points are those of the earlier run")
        return state
    if state.get("edges"):
        log("Chunked encode: resuming, the chunks' split points are those of the earlier run")
        edges = state["edges"]
    else:
        first, last = range_times
        splits = find_splits(plan, first, last, start_offset)
        edges = [first if plan["start"] else None] + splits + [last if plan["end"] else None]
    state = {"ranges": [list(pair) for pair in zip(edges, edges[1:])], "resplit": False}
    write_json(state_file, state)
    return state


def join_order(ranges):
    """The chunks in the order of the video: a re-split chunk's new pieces come after the others in the list."""
    return sorted(range(len(ranges)), key=lambda chunk: float("-inf") if ranges[chunk][0] is None else ranges[chunk][0])


def resplit(plan, work_dir, state, chunk, range_times, start_offset, frame_duration):
    """Splits the rest of a stopped chunk over plan["chunks"] new chunks at the scene cuts, as at the start: the
    chunk keeps the frames salvaged before its encoder's last keyframe and ends there. Written to state.json at once,
    with "resplit" set, so a resume runs the new chunks and never splits again."""
    ranges = state["ranges"]
    chunk_start, chunk_end = ranges[chunk]
    parts, next_part = resume_chunk(plan, work_dir, chunk, chunk_start, chunk_end, start_offset, frame_duration)
    state = {"ranges": [list(pair) for pair in ranges], "resplit": True}
    if next_part:
        rest_start = next_part[1]
        first = range_times[0] if rest_start is None else rest_start
        last = range_times[1] if chunk_end is None else chunk_end
        edges = [rest_start] + find_splits(plan, first, last, start_offset) + [chunk_end]
        pieces = [list(pair) for pair in zip(edges, edges[1:])]
        log(f"Chunked encode: the rest of chunk {chunk + 1} is split into {len(pieces)} chunks")
        if parts:
            state["ranges"][chunk][1] = rest_start
        else:  # nothing was kept: the chunk itself becomes the first piece
            state["ranges"][chunk] = pieces.pop(0)
        state["ranges"] += pieces
    write_json(work_dir / "state.json", state)
    return state


def resume_chunks(plan, work_dir, ranges, start_offset, frame_duration):
    """Each chunk's parts so far, and the jobs (chunk, part path, trim start, trim end) that encode the rest."""
    done, jobs = [], []
    for chunk, (chunk_start, chunk_end) in enumerate(ranges):
        parts, next_part = resume_chunk(plan, work_dir, chunk, chunk_start, chunk_end, start_offset, frame_duration)
        done.append(parts)
        if next_part:
            output, trim_start = next_part
            marker_path(output).unlink(missing_ok=True)  # a stale marker must not mark the new part finished
            jobs.append((chunk, output, trim_start, chunk_end))
    return done, jobs


def encode_chunks(plan, work_dir, state, range_times, part_range, start_offset, frame_duration, first_pass, side):
    """Resumes every chunk and encodes what is left. Returns (each chunk's parts, None) when all are encoded,
    (parts, chunk) when the last chunk still running was stopped for a re-split, (None, None) on a failure.
    A part that ended early (write_marker) is continued in another round, as long as each round keeps more frames
    than the one before. part_range: see part_shortfall; side: see progress_line."""
    ranges = state["ranges"]
    kept_before = None
    while True:
        done, jobs = resume_chunks(plan, work_dir, ranges, start_offset, frame_duration)
        kept = sum(frames for parts in done for _, frames in parts)
        if kept_before is None and kept and first_pass:
            log(f"Chunked encode: resuming with {kept} frames kept from the earlier run")
        if kept_before is not None and kept <= kept_before:
            log("Chunked encode: no frames gained since a chunk stopped early: the source cannot be read further")
            return None, None
        kept_before = kept
        # A PC without the RAM for every chunk's encoder at once runs them in batches (each 4K encoder holds about
        # 10 GB). The chunks' commands stay the same, so the output does too.
        batch_size = plan.get("max_parallel") or max(len(jobs), 1)
        ended_early = False
        for first in range(0, len(jobs), batch_size):
            batch = jobs[first : first + batch_size]
            last_batch = first + batch_size >= len(jobs)
            tail_range = range_times if last_batch and not state.get("resplit") else None
            done_frames = sum(frames for parts in done for _, frames in parts)
            done_size = sum(part.stat().st_size for parts in done for part, _ in parts)
            status, stopped = encode_parts(
                plan, batch, len(ranges), start_offset, frame_duration, done_frames, done_size, work_dir, part_range,
                tail_range, side,
            )  # fmt: skip
            if status == "failed":
                return None, None
            for chunk, output, _, _ in batch:
                marker = read_json(marker_path(output))
                if marker:
                    done[chunk].append((output, marker["frames"]))
                elif chunk != stopped:
                    ended_early = True
            if status == "resplit":
                return done, stopped  # the next call resumes a part that ended early, with the re-split ranges
        if not ended_early:
            return done, None


def run_locked(plan, work_dir):
    start_offset = stream_start_time(plan["ffprobe"], plan["source"])
    start = plan["start"] or 0.0
    end = plan["end"] or plan["duration"]

    head = frame_times(plan["ffprobe"], plan["source"], start + start_offset, 5)
    if len(head) < 2:
        log("Chunked encode: could not read the source's frame times")
        return 1
    # The source's pace, for the progress time and the join check; averaged, as Matroska stores times in whole ms
    frame_duration = (head[-1] - head[0]) / (len(head) - 1)

    range_times = (start + start_offset, end + start_offset)
    part_range = (range_times[0], range_times[1] if plan["end"] else video_end(plan, range_times[1], frame_duration))
    side = SideFile(plan, work_dir, end - start)  # its FFmpeg runs alongside the scene scan and the chunk encoders
    try:
        return encode_and_join(plan, work_dir, side, start_offset, range_times, part_range, frame_duration)
    finally:
        side.stop()  # only still running when the job failed


def video_end(plan, file_end, frame_duration):
    """End of the source's last video frame (absolute), None when it cannot be read: the file's duration also covers
    audio that runs longer."""
    times = frame_times(plan["ffprobe"], plan["source"], file_end - 60, 120)
    return times[-1] + frame_duration if times else None


def encode_and_join(plan, work_dir, side, start_offset, range_times, part_range, frame_duration):
    state = chunk_state(plan, work_dir, range_times, start_offset)
    first_pass = True
    while True:
        done, stopped = encode_chunks(
            plan, work_dir, state, range_times, part_range, start_offset, frame_duration, first_pass, side
        )
        first_pass = False
        if done is None:
            return 1
        if stopped is None:
            break
        state = resplit(plan, work_dir, state, stopped, range_times, start_offset, frame_duration)

    frames = sum(frames for parts in done for _, frames in parts)
    size = sum(part.stat().st_size for parts in done for part, _ in parts)
    if not wait_for_side_file(side, frame_duration, frames, size):
        return 1
    parts = [part for chunk in join_order(state["ranges"]) for part in done[chunk]]
    held = [1] * len(parts)
    if frames_per_packet(plan) > 1:
        held = [last_packet_frames(plan, path, part_frames, frame_duration) for path, part_frames in parts]
    if not join_and_mux(plan, [path for path, _ in parts], join_delays(held, frame_duration), work_dir, side):
        return 1
    if not check_output(plan, plan["output"], frame_duration, frames, held[-1]):
        return 1
    shutil.rmtree(work_dir, ignore_errors=True)
    return 0


def encode_plan(plan) -> str:
    """The plan as one command-line argument without quotes or backslashes, which shells and argument parsers keep."""
    return base64.urlsafe_b64encode(json.dumps(plan).encode("utf-8")).decode("ascii")


def decode_plan(argument: str):
    return json.loads(base64.urlsafe_b64decode(argument.encode("ascii")).decode("utf-8"))


if __name__ == "__main__":
    sys.exit(run(decode_plan(sys.argv[1])))
