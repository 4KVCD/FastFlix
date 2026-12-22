# -*- coding: utf-8 -*-
import functools
from pathlib import Path
from unittest import mock

from fastflix.encoders.common import chunked
from fastflix.encoders.svt_av2.command_builder import build
from fastflix.models.encode import SVTAV2Settings
from fastflix.models.video import VideoSettings

from tests.conftest import create_fastflix_instance

AV2_FFMPEG = Path("C:/ffav2/ffmpeg.exe")


@functools.cache
def _fastflix():
    # Made once: creating the instance (its Config looks for FFmpeg and other tools) costs ~150 ms
    fastflix = create_fastflix_instance(encoder_settings=SVTAV2Settings())
    fastflix.config.svt_av2_ffmpeg = AV2_FFMPEG
    return fastflix


def _commands(beginning=("ffmpeg", "-y", "-i", "input.mkv"), **settings):
    fastflix = _fastflix()
    fastflix.current_video.video_settings.video_encoder_settings = SVTAV2Settings(**settings)
    with mock.patch("fastflix.encoders.svt_av2.command_builder.generate_all") as mock_gen:
        mock_gen.return_value = (list(beginning), ["output.mkv"], ["-r", "24"])
        return [command.command for command in build(fastflix)]


def _value(command, option):
    return command[command.index(option) + 1]


def test_defaults_are_the_library_ones():
    (command,) = _commands()
    assert command[0] == str(AV2_FFMPEG)
    assert _value(command, "-preset") == "5" and _value(command, "-crf") == "140"
    assert "-svtav2-params" not in command and "-pass" not in command


def test_crf_is_a_whole_number_the_wrapper_takes():
    # 0 means "not set" to the wrapper, which would then use its default
    assert [_value(_commands(qp=qp)[0], "-crf") for qp in (0, 99.6, 300)] == ["1", "100", "255"]


def test_crf_only_options_left_out_in_bitrate_mode():
    options = {"tune": "5", "startup_mg_size": "3", "tile_columns": "1", "variance_octile": "6"}
    # The octile only refines the variance boost, which is off
    assert _value(_commands(**options)[0], "-svtav2-params") == "tile-columns=1:tune=5:startup-mg-size=3"
    assert _value(_commands(bitrate="900k", **options)[0], "-svtav2-params") == "tile-columns=1"


def test_two_pass_bitrate():
    first, second = _commands(qp=None, bitrate="900k")
    assert _value(first, "-pass") == "1" and "-an" in first
    assert _value(second, "-pass") == "2" and second[-1] == "output.mkv"
    assert _value(first, "-passlogfile") == _value(second, "-passlogfile")
    assert _value(first, "-b:v") == _value(second, "-b:v") == "900k"


def test_single_pass_bitrate():
    (command,) = _commands(qp=None, bitrate="900k", single_pass=True)
    assert _value(command, "-b:v") == "900k" and "-pass" not in command and "-crf" not in command


def test_saved_job_loads_back_as_svt_av2():
    data = VideoSettings(video_encoder_settings=SVTAV2Settings(speed="3")).model_dump()
    restored = VideoSettings.model_validate(data).video_encoder_settings
    assert type(restored) is SVTAV2Settings and restored.speed == "3"


def test_chunks_run_the_shared_driver_in_crf_mode_only():
    fastflix = _fastflix()
    begin = ["ffmpeg", "-y", "-i", "input.mkv", "-map", "0:0", "-c:v", "libsvtav2"]
    output = mock.patch.object(fastflix.current_video.video_settings, "output_path", Path("output.mkv"))
    with mock.patch("fastflix.encoders.common.chunking.find_mkvmerge", return_value="mkvmerge"), output:
        (command,) = _commands(beginning=begin, chunks="6", qp=130)
        plan = chunked.decode_plan(command[2])
        assert command[1].endswith("chunked.py") and plan["frames_per_packet"] == 2
        assert plan["chunks"] == 6 and plan["ffmpeg"] == str(AV2_FFMPEG)
        assert _value(plan["encode_args"], "-crf") == "130" and _value(plan["encode_args"], "-c:v") == "libsvtav2"
        encoder = chunked.chunk_command(plan, None, None, 0, "part.mkv")
        assert "-threads" not in encoder and _value(encoder, "-stats_enc_pre:v") == "part.frames"
        assert len(_commands(beginning=begin, chunks="6", qp=None, bitrate="900k")) == 2
