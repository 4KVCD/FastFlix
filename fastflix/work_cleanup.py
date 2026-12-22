# -*- coding: utf-8 -*-
"""Deletes the temporary folders FastFlix leaves in its work path, when it closes and when it starts (after a kill).

Kept: the folders of queued jobs that are not complete (so a stopped job, chunked ones included, resumes when run
again), and folders owned by a FastFlix that is still running (another window, or an encode left running by
"Close GUI Only").
"""

import json
import logging
import os
import shutil
from pathlib import Path

import psutil

logger = logging.getLogger("fastflix")

OWNER_FILE = "owner.json"  # in each temp_* folder: the FastFlix process that runs its encodes
CHUNKED_JOB_FILE = "job.json"  # in each chunked job's work folder: the job's output file
CHUNKED_LOCK_FILE = "lock.json"  # in each chunked job's work folder while its driver runs


def owner_process():
    """The FastFlix process that runs the encodes: the GUI runs in its child process."""
    process = psutil.Process()
    return process.parent() or process


def process_entry(process):
    return {"pid": process.pid, "created": process.create_time()}


def write_owner(folder: Path):
    try:
        (folder / OWNER_FILE).write_text(json.dumps(process_entry(owner_process())))
    except (OSError, psutil.Error):
        logger.exception(f"Could not record the owner of {folder}")


def read_json(path: Path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def is_live(entry) -> bool:
    """The process an entry names still runs: the same PID and start time, so a reused PID is not it."""
    try:
        return psutil.Process(entry["pid"]).create_time() == entry["created"]
    except (psutil.Error, KeyError, TypeError):
        return False


def same_path(path) -> str:
    return os.path.normcase(os.path.abspath(path))


def clean_work_path(work_path: Path, keep_dirs, queued_outputs, me=None):
    """Delete work_path's temp_* and chunked/* folders that no queued, unfinished job needs and no other running
    FastFlix owns. keep_dirs: this window's temp folder and the queued jobs' work paths; queued_outputs: their
    output files; me: this FastFlix's owner entry (its own folders are judged by the queue alone)."""
    keep = {same_path(folder) for folder in keep_dirs if folder}
    outputs = {same_path(output) for output in queued_outputs if output}
    me = me or process_entry(owner_process())

    def owned_by_other(folder):
        owner = read_json(folder / OWNER_FILE)
        return bool(owner) and owner != me and is_live(owner)

    def needed(folder):
        name = same_path(folder)
        return any(kept == name or kept.startswith(name + os.sep) for kept in keep)

    def running_chunked(folder):
        lock = read_json(folder / CHUNKED_LOCK_FILE) or {}
        return is_live(lock) or any(is_live(entry) for entry in lock.get("encoders", []))

    def queued_chunked(folder):
        output = (read_json(folder / CHUNKED_JOB_FILE) or {}).get("output")
        return bool(output) and same_path(output) in outputs

    for folder in work_path.glob("temp_*"):
        if folder.is_dir() and not needed(folder) and not owned_by_other(folder):
            remove(folder)
    for folder in (work_path / "chunked").glob("*"):
        if folder.is_dir() and not running_chunked(folder) and not queued_chunked(folder):
            remove(folder)


def remove(folder: Path):
    logger.debug(f"Deleting temporary folder {folder}")
    shutil.rmtree(folder, ignore_errors=True)
