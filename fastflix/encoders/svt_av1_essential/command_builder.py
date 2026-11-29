#!/usr/bin/env python
# -*- coding: utf-8 -*-
import reusables

from fastflix.encoders.svt_av1.command_builder import build_svtav1, scene_detection_on
from fastflix.models.encode import SVTAV1EssentialSettings
from fastflix.models.fastflix import FastFlix

# The Essential library's own defaults (Source/Lib/Globals/enc_settings.c, v4.3.1) where FastFlix's differ.
# The preset is not among them: FastFlix always sends it.
LIBRARY_DEFAULTS = SVTAV1EssentialSettings(sharpness="1", qp_scale_compress_strength="1", tf_strength="1")

HDR_TRANSFERS = ("smpte2084", "arib-std-b67")  # PQ and HLG


def is_hdr_output(fastflix: FastFlix) -> bool:
    video = fastflix.current_video
    if video.video_settings.remove_hdr:
        return False
    return video.video_settings.color_transfer in HDR_TRANSFERS or video.color_transfer in HDR_TRANSFERS


def essential_params(settings: SVTAV1EssentialSettings, hdr: bool) -> list[str]:
    """Essential-only options, sent only when they differ from the library's defaults.

    The luminance QP bias is turned off for HDR output, as Essential's own app does for HDR input: the library itself
    applies it to any input.
    """
    luminance_qp_bias = "0" if hdr else settings.luminance_qp_bias
    params = []
    for key, value, default in (
        ("qp-scale-compress-strength", settings.qp_scale_compress_strength, LIBRARY_DEFAULTS.qp_scale_compress_strength),
        ("tf-strength", settings.tf_strength, LIBRARY_DEFAULTS.tf_strength),
        ("luminance-qp-bias", luminance_qp_bias, LIBRARY_DEFAULTS.luminance_qp_bias),
    ):
        if value != default:
            params.append(f"{key}={value}")
    return params


def layout_params(settings: SVTAV1EssentialSettings) -> list[str]:
    """Tiles and scene detection, sent only when changed from Essential's defaults.

    Essential ignores tile counts while its auto tiling is on, so a tile count chosen by hand turns it off.
    """
    params = []
    if (settings.tile_columns, settings.tile_rows) != ("auto", "auto"):
        columns = "0" if settings.tile_columns == "auto" else settings.tile_columns
        rows = "0" if settings.tile_rows == "auto" else settings.tile_rows
        params.extend(["auto-tiling=0", f"tile-columns={columns}", f"tile-rows={rows}"])
    scene_detection = scene_detection_on(settings)
    if scene_detection != LIBRARY_DEFAULTS.scene_detection:
        params.append(f"scd={1 if scene_detection else 0}")
    return params


@reusables.log_exception("fastflix", show_traceback=True)
def build(fastflix: FastFlix):
    settings: SVTAV1EssentialSettings = fastflix.current_video.video_settings.video_encoder_settings
    ffmpeg = fastflix.config.svt_av1_essential_ffmpeg
    return build_svtav1(
        fastflix,
        settings,
        LIBRARY_DEFAULTS,
        layout_params(settings),
        ffmpeg=str(ffmpeg) if ffmpeg else None,
        # Ahead of the user's own svtav1_params, which override them
        base_params=essential_params(settings, is_hdr_output(fastflix)),
    )
