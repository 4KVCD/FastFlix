# -*- coding: utf-8 -*-
import json

import psutil

from fastflix.work_cleanup import clean_work_path, process_entry


def folder(path, **files):
    path.mkdir(parents=True)
    for name, data in files.items():
        (path / f"{name}.json").write_text(json.dumps(data))
    return path


def test_only_folders_no_unfinished_job_or_other_running_fastflix_needs_are_deleted(tmp_path):
    me = {"pid": 1, "created": 1.0}  # this FastFlix: its own folders are judged by the queue alone
    alive = process_entry(psutil.Process())  # stands in for another FastFlix, or a running chunk driver
    dead = {"pid": alive["pid"], "created": alive["created"] - 100}  # the same PID reused: not that process

    window = folder(tmp_path / "temp_a", owner=me)
    queued = folder(tmp_path / "temp_b", owner=me)
    (queued / "sub").mkdir()
    left = folder(tmp_path / "temp_c", owner=me)
    other = folder(tmp_path / "temp_d", owner=alive)
    old = folder(tmp_path / "temp_e", owner=dead)
    legacy = folder(tmp_path / "temp_f")

    output = tmp_path / "Out" / "Movie.mkv"
    resumable = folder(tmp_path / "chunked" / "1", job={"output": str(output)})
    running = folder(tmp_path / "chunked" / "2", lock={**dead, "encoders": [alive]})
    stopped = folder(tmp_path / "chunked" / "3", job={"output": str(tmp_path / "gone.mkv")}, lock=dead)
    unnamed = folder(tmp_path / "chunked" / "4")

    clean_work_path(
        tmp_path,
        keep_dirs=[window, queued / "sub"],
        queued_outputs=[str(tmp_path / "out" / ".." / "Out" / "movie.MKV")],  # same file, written differently
        me=me,
    )
    kept = {window, queued, other, resumable, running}
    for path in kept | {left, old, legacy, stopped, unnamed}:
        assert path.exists() == (path in kept), path
