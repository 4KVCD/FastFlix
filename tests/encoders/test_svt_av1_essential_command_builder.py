# -*- coding: utf-8 -*-
import functools
from pathlib import Path
from unittest import mock

from fastflix.encoders.svt_av1_essential.command_builder import build, essential_params
from fastflix.models.encode import SVTAV1EssentialSettings
from fastflix.models.video import VideoSettings

from tests.conftest import create_fastflix_instance

ESSENTIAL_FFMPEG = Path("C:/ffav1/ffmpeg.exe")


@functools.cache
def _fastflix():
    # Made once: creating the instance (its Config looks for FFmpeg and other tools) costs ~150 ms
    fastflix = create_fastflix_instance(
        encoder_settings=SVTAV1EssentialSettings(),
        video_settings=VideoSettings(remove_hdr=True),  # no colour parameters: only the tuning ones are checked
    )
    fastflix.config.svt_av1_essential_ffmpeg = ESSENTIAL_FFMPEG
    return fastflix


def _command(**settings):
    fastflix = _fastflix()
    fastflix.current_video.video_settings.video_encoder_settings = SVTAV1EssentialSettings(**settings)
    with mock.patch("fastflix.encoders.svt_av1.command_builder.generate_all") as mock_gen:
        mock_gen.return_value = (["ffmpeg", "-y", "-i", "input.mkv"], ["output.mkv"], ["-r", "24"])
        with mock.patch("fastflix.encoders.svt_av1.command_builder.generate_color_details") as mock_color:
            mock_color.return_value = []
            commands = build(fastflix)
    assert len(commands) == 1
    return commands[0].command


def _params(command):
    return command[command.index("-svtav1-params") + 1].split(":")


def test_defaults_send_only_what_differs_from_essential():
    command = _command()
    assert command[0] == str(ESSENTIAL_FFMPEG)
    assert command[command.index("-preset") + 1] == "2"
    assert command[command.index("-crf") + 1] == "30"
    # The psychovisual options are off; adaptive quantization stays Essential's (SDR here, so the luma bias too)
    assert _params(command) == ["qp-scale-compress-strength=0", "tf-strength=3", "sharpness=0"]


def test_changed_options_are_sent():
    command = _command(enable_variance_boost=False, variance_octile="6", tile_columns="2", film_grain=-1)
    # The octile only refines the boost, which is off; a hand-set tile count turns auto tiling off
    assert _params(command)[2:] == [
        "film-grain=-1",
        "sharpness=0",
        "enable-variance-boost=0",
        "auto-tiling=0",
        "tile-columns=2",
        "tile-rows=0",
    ]


def test_custom_params_override_essential_options():
    params = _params(_command(svtav1_params=["tf-strength=1"]))
    assert params.index("tf-strength=1") > params.index("tf-strength=3")  # FFmpeg keeps a key's last value


def test_luminance_bias_off_for_hdr_only():
    settings = SVTAV1EssentialSettings()
    assert "luminance-qp-bias=0" in essential_params(settings, hdr=True)
    assert not any(param.startswith("luminance-qp-bias") for param in essential_params(settings, hdr=False))


def test_two_pass_bitrate():
    fastflix = _fastflix()
    fastflix.current_video.video_settings.video_encoder_settings = SVTAV1EssentialSettings(
        single_pass=False, qp=None, bitrate="900k"
    )
    with mock.patch("fastflix.encoders.svt_av1.command_builder.generate_all") as mock_gen:
        mock_gen.return_value = (["ffmpeg", "-y", "-i", "input.mkv"], ["output.mkv"], [])
        with mock.patch("fastflix.encoders.svt_av1.command_builder.generate_color_details", return_value=[]):
            first, second = (command.command for command in build(fastflix))
    assert first[0] == second[0] == str(ESSENTIAL_FFMPEG)
    assert first[first.index("-pass") + 1] == "1" and "-an" in first
    assert second[second.index("-pass") + 1] == "2" and second[-1] == "output.mkv"
    # Scene detection (Essential's default) would make the second pass run out of bits partway through
    assert _params(first)[-1] == _params(second)[-1] == "scd=0"


def test_saved_job_loads_back_as_essential():
    data = VideoSettings(video_encoder_settings=SVTAV1EssentialSettings(speed="2")).model_dump()
    restored = VideoSettings.model_validate(data).video_encoder_settings
    assert type(restored) is SVTAV1EssentialSettings and restored.speed == "2"
