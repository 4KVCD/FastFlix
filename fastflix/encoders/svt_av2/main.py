#!/usr/bin/env python
# -*- coding: utf-8 -*-
import importlib.resources

# SVT-AV2 (github.com/AOMediaCodec/SVT-AV2) through the FFmpeg set as svt_av2_ffmpeg. There is no `requires` here: that
# looks for the encoder in the main FFmpeg, and no FFmpeg release has it yet.
name = "AV2 (SVT-AV2)"

# AV2 has no standard mapping for other containers yet
video_extensions = [".mkv"]
video_dimension_divisor = 2

ref = importlib.resources.files("fastflix") / "data/encoders/icon_svt_av1.png"
with importlib.resources.as_file(ref) as icon_file:
    icon = str(icon_file.resolve())

enable_subtitles = True
enable_audio = True
enable_attachments = True
enable_concat = True
enable_data = True

from fastflix.encoders.svt_av2.command_builder import build  # noqa: F401,E402
from fastflix.encoders.svt_av2.settings_panel import SVT_AV2 as settings_panel  # noqa: F401,E402
