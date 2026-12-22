#!/usr/bin/env python
# -*- coding: utf-8 -*-
import secrets
import shlex

import reusables

from fastflix.encoders.common.chunking import chunked_command, chunking_active
from fastflix.encoders.common.helpers import Command, generate_all, generate_color_details, null
from fastflix.models.encode import SVTAV2Settings
from fastflix.models.fastflix import FastFlix

# The library's own defaults (Source/Lib/Globals/enc_settings.c, v0.1-rc2), which are FastFlix's too
LIBRARY_DEFAULTS = SVTAV2Settings()

# The tunes bitrate mode takes (visual quality and PSNR): the library refuses the others outside CRF
BITRATE_TUNES = ("0", "1")

# The library writes a frame that only shows an earlier coded one into the packet of the frame before it
FRAMES_PER_PACKET = 2


def svtav2_params(settings: SVTAV2Settings) -> list[str]:
    """The -svtav2-params: the user's own, then every option changed from the library's default.

    What the library would refuse in bitrate mode is left out there: a CRF-only tune and the startup mini-GOP. The
    variance boost's strength and octile are sent only while it is on.
    """
    names = ["sharpness", "fast_decode", "enable_tf", "tile_columns", "tile_rows"]
    if not settings.bitrate or settings.tune in BITRATE_TUNES:
        names.append("tune")
    if not settings.bitrate:
        names.append("startup_mg_size")
    params = list(settings.svtav2_params)
    if settings.enable_variance_boost:
        params.append("enable-variance-boost=1")
        names += ["variance_boost_strength", "variance_octile"]
    for name in names:
        value = getattr(settings, name)
        if value != getattr(LIBRARY_DEFAULTS, name):
            params.append(f"{name.replace('_', '-')}={value}")
    return params


@reusables.log_exception("fastflix", show_traceback=True)
def build(fastflix: FastFlix):
    settings: SVTAV2Settings = fastflix.current_video.video_settings.video_encoder_settings
    beginning, ending, output_fps = generate_all(fastflix, "libsvtav2")
    if fastflix.config.svt_av2_ffmpeg:
        beginning[0] = str(fastflix.config.svt_av2_ffmpeg)

    beginning.extend(["-preset", settings.speed])
    # The library cannot write colours or HDR metadata into the stream yet: a player gets them from the MKV's tags
    beginning.extend(generate_color_details(fastflix))
    if params := svtav2_params(settings):
        beginning.extend(["-svtav2-params", ":".join(params)])

    extra = shlex.split(settings.extra) if settings.extra else []
    chunked = chunking_active(fastflix, int(settings.chunks), constant_quality=not settings.bitrate)

    if not settings.bitrate:
        # Whole numbers only, and FFmpeg's wrapper takes 0 as "not set"
        q_index = max(1, min(255, round(settings.qp)))
        encode_args = [f"-{settings.qp_mode}", str(q_index)] + extra
        if chunked:
            return [
                chunked_command(
                    fastflix, beginning, encode_args, ending, int(settings.chunks), frames_per_packet=FRAMES_PER_PACKET
                )
            ]
        return [Command(command=beginning + encode_args + ending, name=settings.qp_mode.upper(), exe="ffmpeg")]

    beginning.extend(["-b:v", settings.bitrate])
    if settings.single_pass:
        return [Command(command=beginning + extra + ending, name="Single pass bitrate", exe="ffmpeg")]

    beginning.extend(["-passlogfile", f"pass_log_file_{secrets.token_hex(10)}"])
    extra_first_pass = extra if settings.extra_both_passes else []
    first_pass = beginning + ["-pass", "1"] + extra_first_pass + ["-an"] + output_fps + ["-f", "matroska", null]
    second_pass = beginning + ["-pass", "2"] + extra + ending
    return [
        Command(command=first_pass, name="First pass bitrate", exe="ffmpeg"),
        Command(command=second_pass, name="Second pass bitrate", exe="ffmpeg"),
    ]
