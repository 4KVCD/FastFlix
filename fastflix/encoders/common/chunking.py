# -*- coding: utf-8 -*-
"""The FastFlix side of chunked encoding, for every encoder that offers it: whether a job can run in chunks, and the
command that runs the driver (chunked.py) on it."""

import logging
import os
import shutil
import sys
from functools import cache
from pathlib import Path

from fastflix.encoders.common.chunked import encode_plan, preview_steps
from fastflix.encoders.common.helpers import Command
from fastflix.models.fastflix import FastFlix

logger = logging.getLogger("fastflix")


@cache
def find_mkvmerge() -> str | None:
    """MKVToolNix's mkvmerge, which joins the chunks (FFmpeg 9 loses VVC timestamps when it stream-copies Matroska)."""
    found = shutil.which("mkvmerge")
    if found:
        return found
    default = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "MKVToolNix" / "mkvmerge.exe"
    return str(default) if default.exists() else None


def chunking_blockers(fastflix: FastFlix, constant_quality: bool) -> list[str]:
    """Why chunked encoding cannot run. It needs constant quality (a bitrate would have to be shared out between the
    chunks), an MKV output joined by mkvmerge, a Python to run the chunk driver (not a frozen build) and a plain
    timeline: no reverse, no concatenated source, no burned-in subtitles, no frame rate change, input-side seeking. The
    driver reads the source's frame times from its packets, and an AV2 packet can hold two frames."""
    video = fastflix.current_video
    vs = video.video_settings
    checks = {
        "constant QP or CRF only": constant_quality,
        "MKV output only": bool(vs.output_path) and vs.output_path.suffix.lower() == ".mkv",
        "MKVToolNix's mkvmerge not found": find_mkvmerge() is not None,
        "not in the packaged FastFlix": not getattr(sys, "frozen", False),
        "needs fast seek": vs.fast_seek,
        "not with reverse": not vs.reverse_video,
        "not with a frame rate change": not vs.source_fps and not vs.output_fps,
        "not with concatenation": not video.concat,
        "not with an AV2 source": video.current_video_stream.get("codec_name") != "av2",
        "not with burned-in subtitles": not any(track.burn_in and track.enabled for track in video.subtitle_tracks),
    }
    return [reason for reason, ok in checks.items() if not ok]


def chunking_active(fastflix: FastFlix, chunks: int, constant_quality: bool) -> bool:
    if chunks <= 1:
        return False
    blockers = chunking_blockers(fastflix, constant_quality)
    if blockers:
        logger.warning(f"Chunked encoding is off, one encoder is used: {', '.join(blockers)}")
    return not blockers


# Output options of the whole file: the chunks leave them out, the audio and subtitle side file of the join keeps them
GLOBAL_OPTIONS = ("-metadata", "-max_muxing_queue_size")


def option_pairs(args: list[str], names) -> list[str]:
    """The options among names with their values, in order."""
    pairs = []
    for index, arg in enumerate(args[:-1]):
        if arg in names:
            pairs += [arg, args[index + 1]]
    return pairs


def without_pairs(args: list[str], names) -> list[str]:
    """args without the options among names and their values."""
    kept, index = [], 0
    while index < len(args):
        if args[index] in names:
            index += 2
        else:
            kept.append(args[index])
            index += 1
    return kept


def chunked_command(
    fastflix: FastFlix,
    beginning: list[str],
    encode_args: list[str],
    ending: list[str],
    chunks: int,
    threads: int | None = None,
    frames_per_packet: int = 1,
) -> Command:
    """One command running chunked.py, which splits, encodes the chunks at once, joins and muxes. The single-encode
    command is taken apart: the inputs (with the user's trim, used for audio and subtitles in the join), the video
    mapping and filters, and the encoder options. threads: of each chunk encoder (None: its own choice);
    frames_per_packet: the most frames one of the encoder's packets can hold."""
    vs = fastflix.current_video.video_settings
    source_end = beginning.index("-i") + 2
    inputs_end = source_end
    while inputs_end < len(beginning) and beginning[inputs_end] in ("-ss", "-to", "-i"):
        inputs_end += 2  # external subtitle files and their trim
    video_end = beginning.index("-c:v")
    video_args = beginning[inputs_end:video_end]
    plan = {
        "ffmpeg": beginning[0],
        "ffprobe": str(fastflix.config.ffprobe),
        "source": str(fastflix.current_video.source),
        "start": vs.start_time or None,
        "end": vs.end_time or None,
        "duration": fastflix.current_video.duration,
        "chunks": chunks,
        "threads": threads,
        "frames_per_packet": frames_per_packet,
        "video_args": without_pairs(video_args, GLOBAL_OPTIONS),
        "encode_args": beginning[video_end:] + encode_args,
        "final_inputs": [arg for arg in beginning[1:inputs_end] if arg != "-y"],
        "final_args": option_pairs(video_args, GLOBAL_OPTIONS) + ending,
        "mkvmerge": find_mkvmerge(),
        "output": str(vs.output_path),
        # chunked.py names the work folder after the job, so running the same job again resumes it
        "resume_root": str(fastflix.config.work_path / "chunked"),
    }
    driver = Path(__file__).with_name("chunked.py")
    return Command(
        command=[sys.executable, str(driver), encode_plan(plan)],
        name="Chunked encode: runs the steps above",
        exe="python",
        steps=preview_steps(plan),
    )
