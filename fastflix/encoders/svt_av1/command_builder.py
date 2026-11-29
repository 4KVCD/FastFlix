#!/usr/bin/env python
# -*- coding: utf-8 -*-

import logging
import secrets
import shlex

import reusables

from fastflix.encoders.common.hdr_metadata import is_hdr_bit_depth
from fastflix.encoders.common.helpers import Command, generate_all, generate_color_details, null
from fastflix.models.encode import SVTAV1Settings
from fastflix.models.fastflix import FastFlix

logger = logging.getLogger("fastflix")


def tuning_params(settings: SVTAV1Settings, defaults: SVTAV1Settings) -> list[str]:
    """The -svtav1-params for every tuning option that differs from the encoder library's own default.

    `defaults` holds the library's defaults, so an untouched option is left to the library: mainline SVT-AV1 and
    SVT-AV1-Essential differ in many of them. An option that only refines another (the variance boost strength, the
    quantization matrix range) is sent only while that option is on.
    """
    params = []

    def flag(on: bool) -> str:
        return "1" if on else "0"

    if settings.tune != defaults.tune:
        params.append(f"tune={settings.tune}")
    # Film grain synthesis is not compatible with lossless mode
    if settings.film_grain and not settings.lossless:
        params.append(f"film-grain={settings.film_grain}")
        if settings.film_grain_denoise:
            params.append("film-grain-denoise=1")
    if settings.sharpness != defaults.sharpness:
        params.append(f"sharpness={settings.sharpness}")
    if settings.fast_decode != defaults.fast_decode:
        params.append(f"fast-decode={settings.fast_decode}")
    if settings.enable_variance_boost != defaults.enable_variance_boost:
        params.append(f"enable-variance-boost={flag(settings.enable_variance_boost)}")
    if settings.enable_variance_boost:
        if settings.variance_boost_strength != defaults.variance_boost_strength:
            params.append(f"variance-boost-strength={settings.variance_boost_strength}")
        if settings.variance_octile != defaults.variance_octile:
            params.append(f"variance-octile={settings.variance_octile}")
    if settings.enable_tf != defaults.enable_tf:
        params.append(f"enable-tf={settings.enable_tf}")
    if settings.startup_mg_size != defaults.startup_mg_size:
        params.append(f"startup-mg-size={settings.startup_mg_size}")
    if settings.enable_qm != defaults.enable_qm:
        params.append(f"enable-qm={flag(settings.enable_qm)}")
    if settings.enable_qm:
        if settings.qm_min != defaults.qm_min:
            params.append(f"qm-min={settings.qm_min}")
        if settings.qm_max != defaults.qm_max:
            params.append(f"qm-max={settings.qm_max}")
    return params


def scene_detection_on(settings: SVTAV1Settings) -> bool:
    """Whether to send scene detection on: never in two-pass bitrate mode.

    SVT-AV1's second pass gives each key frame the first-pass bits of the next keyint + 1 frames as its group's
    share, even when the next key frame comes sooner (pass2_strategy.c, set_kf_interval_variables). Key frames at
    scene cuts make those windows overlap, so the budget of the whole video runs out early (at 57 of 105 minutes
    in a 4K film with a key frame every 84 frames) and every later frame is encoded at about the highest QP: the
    encode undershoots its bitrate (566 kbps of 920).
    """
    two_pass_bitrate = bool(settings.bitrate) and not settings.single_pass and not settings.lossless
    return settings.scene_detection and not two_pass_bitrate


@reusables.log_exception("fastflix", show_traceback=True)
def build(fastflix: FastFlix):
    settings: SVTAV1Settings = fastflix.current_video.video_settings.video_encoder_settings
    layout_params = [
        f"tile-columns={settings.tile_columns}",
        f"tile-rows={settings.tile_rows}",
        f"scd={1 if scene_detection_on(settings) else 0}",
    ]
    return build_svtav1(fastflix, settings, SVTAV1Settings(), layout_params)


def build_svtav1(
    fastflix: FastFlix,
    settings: SVTAV1Settings,
    defaults: SVTAV1Settings,
    layout_params: list[str],
    ffmpeg: str | None = None,
    base_params: list[str] | None = None,
):
    """The commands of an SVT-AV1 encode through FFmpeg's libsvtav1.

    `defaults` are the library's defaults (see tuning_params), `layout_params` the tile and scene-detection
    parameters, and `ffmpeg` an FFmpeg to use instead of the normal one (one built with another SVT-AV1).
    `base_params` go ahead of the user's own svtav1_params, so the user's entries override them (the last value
    of a key wins).
    """
    beginning, ending, output_fps = generate_all(fastflix, "libsvtav1")
    if ffmpeg:
        beginning[0] = ffmpeg

    beginning.extend(["-preset", str(settings.speed)])
    beginning.extend(generate_color_details(fastflix))

    svtav1_params = list(base_params or [])
    svtav1_params.extend(settings.svtav1_params)
    svtav1_params.extend(tuning_params(settings, defaults))
    svtav1_params.extend(layout_params)

    if not fastflix.current_video.video_settings.remove_hdr:
        if (
            fastflix.current_video.video_settings.color_primaries == "bt2020"
            or fastflix.current_video.color_primaries == "bt2020"
        ):
            svtav1_params.append("color-primaries=9")

        if (
            fastflix.current_video.video_settings.color_transfer == "smpte2084"
            or fastflix.current_video.color_transfer == "smpte2084"
        ):
            svtav1_params.append("transfer-characteristics=16")

        if (
            fastflix.current_video.video_settings.color_space
            and "bt2020" in fastflix.current_video.video_settings.color_space
        ) or (fastflix.current_video.color_space and "bt2020" in fastflix.current_video.color_space):
            svtav1_params.append("matrix-coefficients=9")

        enable_hdr = False
        if is_hdr_bit_depth(settings.pix_fmt):

            def convert_me(two_numbers, conversion_rate=50_000) -> str:
                try:
                    num_one, num_two = map(float, two_numbers.strip("()").split(","))
                    return f"{num_one / conversion_rate:0.4f},{num_two / conversion_rate:0.4f}"
                except ValueError:
                    # If the values are already in the correct format, just return them
                    return two_numbers.strip("()")

            if fastflix.current_video.master_display:
                svtav1_params.append(
                    "mastering-display="
                    f"G({convert_me(fastflix.current_video.master_display.green)})"
                    f"B({convert_me(fastflix.current_video.master_display.blue)})"
                    f"R({convert_me(fastflix.current_video.master_display.red)})"
                    f"WP({convert_me(fastflix.current_video.master_display.white)})"
                    f"L({convert_me(fastflix.current_video.master_display.luminance, 10_000)})"
                )
                enable_hdr = True

            if fastflix.current_video.cll:
                svtav1_params.append(f"content-light={fastflix.current_video.cll}")
                enable_hdr = True

            if enable_hdr:
                svtav1_params.append("enable-hdr=1")

    if settings.lossless:
        svtav1_params.append("lossless=1")

    if svtav1_params:
        beginning.extend(["-svtav1-params", ":".join(svtav1_params)])

    if not settings.single_pass:
        pass_log_file = f"pass_log_file_{secrets.token_hex(10)}"
        beginning.extend(["-passlogfile", pass_log_file])

    pass_type = "bitrate" if settings.bitrate else "QP"

    extra = shlex.split(settings.extra) if settings.extra else []
    extra_both = shlex.split(settings.extra) if settings.extra and settings.extra_both_passes else []

    if settings.lossless:
        # Lossless mode — no rate control needed
        command = beginning + extra + ending
        return [Command(command=command, name="Single pass lossless", exe="ffmpeg")]

    # SVT-AV1 does not support CRF with multi-pass
    if settings.single_pass or (not settings.bitrate and settings.qp_mode == "crf"):
        if settings.bitrate:
            command_1 = beginning + ["-b:v", settings.bitrate] + extra + ending

        elif settings.qp is not None:
            command_1 = beginning + [f"-{settings.qp_mode}", str(settings.qp)] + extra + ending
        else:
            return []
        return [Command(command=command_1, name=f"{pass_type}", exe="ffmpeg")]
    else:
        if settings.bitrate:
            command_1 = (
                beginning
                + ["-b:v", settings.bitrate, "-pass", "1"]
                + extra_both
                + ["-an"]
                + output_fps
                + ["-f", "matroska", null]
            )
            command_2 = beginning + ["-b:v", settings.bitrate, "-pass", "2"] + extra + ending

        elif settings.qp is not None:
            command_1 = (
                beginning
                + [f"-{settings.qp_mode}", str(settings.qp), "-pass", "1"]
                + extra_both
                + ["-an"]
                + output_fps
                + ["-f", "matroska", null]
            )
            command_2 = beginning + [f"-{settings.qp_mode}", str(settings.qp), "-pass", "2"] + extra + ending
        else:
            return []
        return [
            Command(command=command_1, name=f"First pass {pass_type}", exe="ffmpeg"),
            Command(command=command_2, name=f"Second pass {pass_type} ", exe="ffmpeg"),
        ]
