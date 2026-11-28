#!/usr/bin/env python
# -*- coding: utf-8 -*-
from fastflix.encoders.svt_av1.settings_panel import SVT_AV1, film_grain_options
from fastflix.models.encode import SVTAV1EssentialSettings


class SVT_AV1_Essential(SVT_AV1):
    """The SVT-AV1 panel with SVT-AV1-Essential's presets, defaults and options."""

    profile_name = "svt_av1_essential"
    settings_class = SVTAV1EssentialSettings
    film_grain_choices = ["-1 - Automatic analysis", *film_grain_options]
    min_film_grain = -1
    guide_url = "https://github.com/nekotrix/SVT-AV1-Essential#readme"
    guide_name = "SVT-AV1-Essential README"
    offers_two_pass = True

    def init_preset(self):
        return self._add_combo_box(
            label="Preset",
            widget_name="speed",
            options=[str(x) for x in range(-1, 14)],
            tooltip=(
                "Quality/Speed ratio modifier\n"
                "2 = Essential's 'slower' speed (the default here), 4 = 'slow', 5 = 'medium'\n"
                "-1 = slowest, maximum compression, many times slower than 2"
            ),
            opt="speed",
        )

    def init_pix_fmt(self):
        # The Essential library encodes 10-bit only and refuses 8-bit input
        return self._add_combo_box(
            label="Bit Depth",
            tooltip="SVT-AV1-Essential always encodes 10-bit",
            widget_name="pix_fmt",
            options=["10-bit: yuv420p10le"],
            opt="pix_fmt",
        )

    def init_tile_rows(self):
        return self._add_combo_box(
            label="Tile Rows",
            tooltip="auto = Essential's automatic tiling for the resolution; a number turns it off",
            options=["auto", *(str(x) for x in range(0, 7))],
            widget_name="tile_rows",
            opt="tile_rows",
        )

    def init_tile_columns(self):
        return self._add_combo_box(
            label="Tile Columns",
            tooltip="auto = Essential's automatic tiling for the resolution; a number turns it off",
            options=["auto", *(str(x) for x in range(0, 5))],
            widget_name="tile_columns",
            opt="tile_columns",
        )
