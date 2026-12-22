#!/usr/bin/env python
# -*- coding: utf-8 -*-
from box import Box
from PySide6 import QtWidgets

from fastflix.encoders.common.setting_panel import SettingPanel
from fastflix.language import t
from fastflix.models.encode import SVTAV2Settings
from fastflix.models.fastflix_app import FastFlixApp
from fastflix.shared import link

recommended_bitrates = [
    "300k   (640x480p @ 30fps)",
    "600k   (1280x720p @ 30fps)",
    "1200k  (1920x1080p @ 30fps)",
    "2000k  (1920x1080p @ 60fps)",
    "4000k  (2560x1440p @ 60fps)",
    "8000k  (3840x2160p @ 30fps)",
    "12000k (3840x2160p @ 60fps)",
    "Custom",
]


class SVT_AV2(SettingPanel):
    profile_name = "svt_av2"

    def __init__(self, parent, main, app: FastFlixApp):
        super().__init__(parent, main, app)
        self.main = main
        self.app = app
        self.widgets = Box(fps=None, mode=None, segment_size=None)
        self.mode = "CRF"

        grid = QtWidgets.QGridLayout()
        grid.addLayout(self.init_preset(), 0, 0, 1, 2)
        grid.addLayout(self.init_tune(), 1, 0, 1, 2)
        grid.addLayout(self.init_pix_fmt(["8-bit: yuv420p", "10-bit: yuv420p10le"]), 2, 0, 1, 2)
        grid.addLayout(self.init_tile_rows(), 3, 0, 1, 2)
        grid.addLayout(self.init_tile_columns(), 4, 0, 1, 2)
        grid.addLayout(self.init_max_mux(), 5, 0, 1, 2)
        grid.addLayout(self.init_qp_mode(), 6, 0, 1, 2)
        grid.addLayout(self.init_single_pass(), 7, 0, 1, 2)
        grid.addLayout(self.init_chunks(), 8, 0, 1, 2)

        grid.addLayout(self.init_modes(), 0, 2, 3, 4)
        grid.addLayout(self.init_sharpness(), 3, 2, 1, 4)
        grid.addLayout(self.init_fast_decode(), 4, 2, 1, 4)
        grid.addLayout(self.init_enable_tf(), 5, 2, 1, 4)
        grid.addLayout(self.init_startup_mg_size(), 6, 2, 1, 4)
        grid.addLayout(self.init_variance_boost(), 7, 2, 1, 4)
        grid.addLayout(self.init_variance_strength(), 8, 2, 1, 2)
        grid.addLayout(self.init_variance_octile(), 8, 4, 1, 2)
        grid.addLayout(self.init_svtav2_params(), 9, 2, 1, 4)

        grid.setRowStretch(10, 1)
        custom_layout = self._add_custom()
        guide_label = QtWidgets.QLabel(
            link(
                "https://github.com/AOMediaCodec/SVT-AV2/blob/main/Docs/svt-av2_encoder_user_guide.md",
                t("SVT-AV2 Encoder User Guide"),
                app.fastflix.config.theme,
            )
        )
        guide_label.setOpenExternalLinks(True)
        custom_layout.addWidget(guide_label)
        grid.addLayout(custom_layout, 11, 0, 1, 6)
        self.setLayout(grid)
        self.hide()

    def init_preset(self):
        return self._add_combo_box(
            label="Preset",
            widget_name="speed",
            options=[str(x) for x in range(-2, 6)],
            tooltip="Quality/Speed ratio modifier: -2 = slowest and most compressing, 5 = fastest.\n"
            "Every preset is slow for now: 2 needs 5 to 7 times the CPU time of 5",
            opt="speed",
        )

    def init_tune(self):
        return self._add_combo_box(
            label="Tune",
            widget_name="tune",
            options=["0 - VQ (Psychovisual)", "1 - PSNR", "2 - SSIM", "4 - MS-SSIM", "5 - VMAF"],
            tooltip="Optimize encoding for different quality metrics.\n"
            "Tunes 2, 4 and 5 are for CRF/QP only: bitrate mode uses PSNR instead",
            opt="tune",
        )

    def init_tile_rows(self):
        return self._add_combo_box(
            label="Tile Rows",
            tooltip="Break the video into rows to encode faster (lesser quality)",
            options=[str(x) for x in range(0, 7)],
            widget_name="tile_rows",
            opt="tile_rows",
        )

    def init_tile_columns(self):
        return self._add_combo_box(
            label="Tile Columns",
            tooltip="Break the video into columns to encode faster (lesser quality)",
            options=[str(x) for x in range(0, 5)],
            widget_name="tile_columns",
            opt="tile_columns",
        )

    def init_qp_mode(self):
        return self._add_combo_box(
            label="Quantization Mode",
            widget_name="qp_mode",
            options=["crf", "qp"],
            tooltip="Use CRF or QP",
            opt="qp_mode",
        )

    def init_single_pass(self):
        return self._add_check_box(
            label="Single Pass",
            widget_name="single_pass",
            tooltip="Off: two passes in bitrate mode (CRF is always one pass)",
            opt="single_pass",
        )

    def init_chunks(self):
        return self._add_combo_box(
            label="Chunks",
            widget_name="chunks",
            options=["0 - Off", "2", "3", "4", "6", "8"],
            tooltip="Chunked encoding: the video is split at the scene cuts nearest to even split points, the chunks are\n"
            "encoded at the same time by this many encoders, then joined into one file with the audio and subtitles.\n"
            "One encoder uses only about 3 CPU cores, so 6 chunks suit a 24-thread CPU.\n"
            "Each encoder needs its own RAM: about 2.5 GB at 1080p, 7 to 9 GB at 4K.\n"
            "CRF/QP and MKV output only, and MKVToolNix (mkvmerge) must be installed; not with burned-in\n"
            "subtitles, reverse, a frame rate change, a concatenated or AV2 source or in the packaged FastFlix\n"
            "(then one encoder is used and the log says why).",
            opt="chunks",
        )

    def init_sharpness(self):
        return self._add_combo_box(
            label="Sharpness",
            widget_name="sharpness",
            options=[str(x) for x in range(-7, 8)],
            tooltip="Bias towards decreased/increased sharpness (-7 to 7, 0=default)",
            opt="sharpness",
        )

    def init_fast_decode(self):
        return self._add_combo_box(
            label="Fast Decode",
            widget_name="fast_decode",
            options=["0 - Disabled", "1 - Level 1", "2 - Level 2"],
            tooltip="Tune settings for faster decoding at the cost of quality",
            opt="fast_decode",
        )

    def init_enable_tf(self):
        return self._add_combo_box(
            label="Temporal Filtering",
            widget_name="enable_tf",
            options=["0 - Off", "1 - On", "2 - Adaptive"],
            tooltip="Enable ALT-REF (temporally filtered) frames",
            opt="enable_tf",
        )

    def init_startup_mg_size(self):
        return self._add_combo_box(
            label="Startup Mini-GOP",
            widget_name="startup_mg_size",
            options=["0 - Off", "2 - 3 temporal layers", "3 - 4 temporal layers", "4 - 5 temporal layers"],
            tooltip="Alternate mini-gop configuration for the first mini-gop after a key frame (CRF/QP only)",
            opt="startup_mg_size",
        )

    def init_variance_boost(self):
        return self._add_check_box(
            label="Variance Boost",
            widget_name="enable_variance_boost",
            tooltip="Enable Variance Boost, improves quality in low-contrast areas",
            opt="enable_variance_boost",
        )

    def init_variance_strength(self):
        return self._add_combo_box(
            label="Boost Strength",
            widget_name="variance_boost_strength",
            options=["1 - Mild", "2 - Gentle", "3 - Medium", "4 - Aggressive"],
            tooltip="Variance curve strength for Variance Boost",
            opt="variance_boost_strength",
        )

    def init_variance_octile(self):
        return self._add_combo_box(
            label="Boost Octile",
            widget_name="variance_octile",
            options=[str(x) for x in range(1, 9)],
            tooltip="Variance algorithm 8x8 block selectivity (1=first octile, 4=median, 5=default, 8=maximum)",
            opt="variance_octile",
        )

    def init_svtav2_params(self):
        layout = QtWidgets.QHBoxLayout()
        self.labels.svtav2_params = QtWidgets.QLabel(t("Additional svt av2 params"))
        self.labels.svtav2_params.setFixedWidth(200)
        tool_tip = f"{t('Extra svt av2 params in opt=1:opt2=0 format')},\n{t('cannot modify generated settings')}"
        self.labels.svtav2_params.setToolTip(tool_tip)
        layout.addWidget(self.labels.svtav2_params)
        self.widgets.svtav2_params = QtWidgets.QLineEdit()
        self.widgets.svtav2_params.setToolTip(tool_tip)
        self.widgets.svtav2_params.setText(
            ":".join(self.app.fastflix.config.encoder_opt(self.profile_name, "svtav2_params"))
        )
        self.opts["svtav2_params"] = "svtav2_params"
        self.widgets.svtav2_params.textChanged.connect(lambda: self.main.page_update())
        layout.addWidget(self.widgets.svtav2_params)
        return layout

    def init_modes(self):
        # The scale (1-255) has too many steps for a list of suggestions
        layout = self._add_modes(
            recommended_bitrates, ["Custom"], qp_name="qp", qp_display_name="CRF/QP", qp_text_box_only=True
        )
        self.widgets.custom_qp.setToolTip(t("1 (best quality) to 255; 140 is the encoder's default"))
        return layout

    def mode_update(self):
        self.widgets.custom_bitrate.setDisabled(self.widgets.bitrate.currentText() != "Custom")
        self.main.build_commands()

    def update_video_encoder_settings(self):
        def value(widget_name: str) -> str:
            """The option chosen in a combo box, without its description."""
            return self.widgets[widget_name].currentText().split(" ")[0]

        params = self.widgets.svtav2_params.text().strip()
        settings = SVTAV2Settings(
            speed=value("speed"),
            tune=value("tune"),
            pix_fmt=self.widgets.pix_fmt.currentText().split(":")[1].strip(),
            tile_rows=value("tile_rows"),
            tile_columns=value("tile_columns"),
            max_muxing_queue_size=self.widgets.max_mux.currentText(),
            qp_mode=value("qp_mode"),
            single_pass=self.widgets.single_pass.isChecked(),
            chunks=value("chunks"),
            sharpness=value("sharpness"),
            fast_decode=value("fast_decode"),
            enable_tf=value("enable_tf"),
            startup_mg_size=value("startup_mg_size"),
            enable_variance_boost=self.widgets.enable_variance_boost.isChecked(),
            variance_boost_strength=value("variance_boost_strength"),
            variance_octile=value("variance_octile"),
            svtav2_params=params.split(":") if params else [],
            extra=self.ffmpeg_extras,
            extra_both_passes=self.widgets.extra_both_passes.isChecked(),
        )
        encode_type, q_value = self.get_mode_settings()
        settings.qp = q_value if encode_type == "qp" else None
        settings.bitrate = q_value if encode_type == "bitrate" else None
        self.app.fastflix.current_video.video_settings.video_encoder_settings = settings

    def set_mode(self, x):
        self.mode = x.text()
        self.main.build_commands()
