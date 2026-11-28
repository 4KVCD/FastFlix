#!/usr/bin/env python
# -*- coding: utf-8 -*-
import reusables

from fastflix.encoders.svt_av1.command_builder import build_svtav1
from fastflix.models.encode import SVTAV1EssentialSettings
from fastflix.models.fastflix import FastFlix


def layout_params(settings: SVTAV1EssentialSettings, defaults: SVTAV1EssentialSettings) -> list[str]:
    """Tiles and scene detection, sent only when changed from Essential's defaults.

    Essential ignores tile counts while its auto tiling is on, so a tile count chosen by hand turns it off.
    """
    params = []
    if (settings.tile_columns, settings.tile_rows) != ("auto", "auto"):
        columns = "0" if settings.tile_columns == "auto" else settings.tile_columns
        rows = "0" if settings.tile_rows == "auto" else settings.tile_rows
        params.extend(["auto-tiling=0", f"tile-columns={columns}", f"tile-rows={rows}"])
    if settings.scene_detection != defaults.scene_detection:
        params.append(f"scd={1 if settings.scene_detection else 0}")
    return params


@reusables.log_exception("fastflix", show_traceback=True)
def build(fastflix: FastFlix):
    settings: SVTAV1EssentialSettings = fastflix.current_video.video_settings.video_encoder_settings
    defaults = SVTAV1EssentialSettings()
    ffmpeg = fastflix.config.svt_av1_essential_ffmpeg
    return build_svtav1(
        fastflix, settings, defaults, layout_params(settings, defaults), ffmpeg=str(ffmpeg) if ffmpeg else None
    )
