#!/usr/bin/env python
# -*- coding: utf-8 -*-
import importlib.resources

# SVT-AV1-Essential (github.com/nekotrix/SVT-AV1-Essential) through the FFmpeg set as svt_av1_essential_ffmpeg
name = "AV1 (SVT-AV1 Essential)"
requires = "libsvtav1"

video_extensions = [".mkv", ".mp4", ".ts", ".mov", ".webm", ".avi", ".mts", ".m2ts", ".m4v"]
video_dimension_divisor = 8

ref = importlib.resources.files("fastflix") / "data/encoders/icon_svt_av1.png"
with importlib.resources.as_file(ref) as icon_file:
    icon = str(icon_file.resolve())

enable_subtitles = True
enable_audio = True
enable_attachments = True
enable_concat = True
enable_data = True

from fastflix.encoders.svt_av1_essential.command_builder import build  # noqa: F401,E402
from fastflix.encoders.svt_av1_essential.settings_panel import SVT_AV1_Essential as settings_panel  # noqa: F401,E402
