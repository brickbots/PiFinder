#!/usr/bin/python
# -*- coding:utf-8 -*-
"""
This module contains the UI Status class

"""

import time

from PiFinder.i18n import N_
from PiFinder.ui.base import UIModule
from PiFinder import calc_utils
from PiFinder import card_health
from PiFinder.types.hardware import CHECK_FAULT, CHECK_OK
from PiFinder import utils
from PiFinder.ui.ui_utils import TextLayouter, TextLayouterScroll, SpaceCalculatorFixed
from PiFinder.ui.layout import rows_below_titlebar

sys_utils = utils.get_sys_utils()


def _format_comms_age(seconds: float) -> str:
    """Age of the last GPS event, bucketed to stay within 5 characters.

    Seconds carry a decimal because that is the range where the number is
    doing the work (is it live, or a second stale?); past that only the order
    of magnitude matters.
    """
    seconds = max(0.0, seconds)
    if seconds < 99.95:
        return f"{seconds:.1f}s"
    if seconds < 6000:
        return f"{seconds / 60:.0f}m"
    return f"{seconds / 3600:.0f}h"


def _format_gps_comms(comms) -> str:
    """Render the comms row value from shared_state.gps_comms().

    A churning name with a near-zero age means events are flowing; a frozen
    name with a climbing age means the link died doing that; a ``?`` name
    means bytes arrived that we could not decode. See docs/ax/gps/CONTEXT.md.
    """
    if not comms:
        return "--"
    name, stamp = comms
    # Monotonic, because the GPS is what sets the wall clock and a wall-clock
    # age inverts the instant a fix lands. The GPS handler of the main loop
    # (PiFinder.app.handlers.gps) takes the stamp with this same process's
    # clock, which is the only way the subtraction is valid.
    age = _format_comms_age(time.monotonic() - stamp)
    # NAV-TIMEGPS would not fit the 14-character value column; TIMEGPS does.
    if name.startswith("NAV-"):
        name = name[4:]
    return f"{name} {age}"


def _card_rows(health: card_health.CardHealth) -> dict:
    """The CARD rows from the health of the card (ADR 0058).

    CARD has the verdict, with RO for a card that is read-only. CARD ERR has
    0, or each error counter that is not 0 with its first letter (w, r, f,
    c, g). CARD FREE has the free space.
    """
    verdict = health.verdict
    if health.read_only:
        verdict += " RO"
    if health.errors is None:
        errors = "--"
    else:
        counted = [
            f"{name[0]}{count}" for name, count in health.errors.items() if count
        ]
        errors = " ".join(counted) or "0"
    if health.free is None:
        free = "--"
    else:
        free = card_health.format_size(health.free, short=True)
    return {"CARD": verdict, "CARD ERR": errors, "CARD FREE": free}


def _charger_row(hardware) -> str:
    """The BATT row: the startup check of the battery charger. An absent
    charger (rev3, or rev4 without a battery) shows "--"."""
    check = hardware.charger_check if hardware else None
    return check if check in (CHECK_OK, CHECK_FAULT) else "--"


class UIStatus(UIModule):
    """
    Displays various status information
    """

    __title__ = N_("STATUS")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._draw_pos = (0, self.display_class.titlebar_height)
        self.spacecalc = SpaceCalculatorFixed(self.fonts.base.line_length)
        # Horizontal scrollers for values too long for their column (e.g. a long
        # IP address), keyed by status_dict key. Created lazily on overflow so
        # the value scrolls instead of being truncated off the right edge.
        self.value_scrollers = {}
        self.status_dict = {
            "LAST SLV": "--",
            "RA/DEC": "--",
            "AZ/ALT": "--",
            "WIFI": "--",
            "IP": "--",
            "SSID": "--",
            "IMU": "--",
            "IMU qw,qx": "--",
            "IMU qy,qz": "--",
            "GPS": "--",
            "GPS ALT": "--",
            "GPS LCK": "--",
            "GPS MSG": "--",
            "LCL TM": "--",
            "UTC TM": "--",
            "CPU TMP": "--",
            "BATT": "--",
            "CARD": "--",
            "CARD ERR": "--",
            "CARD FREE": "--",
        }

        self.last_temp_time = None
        self.last_card_time = None
        self.last_IP_time = None
        self.net = sys_utils.Network()
        self.text_layout = TextLayouter(
            "",
            draw=self.draw,
            color=self.colors.get(255),
            colors=self.colors,
            font=self.fonts.base,
            # As many base-font rows as fit below the title bar (9 on the 128
            # panel, more on taller displays).
            available_lines=rows_below_titlebar(self.display_class, gap=1).max_visible,
        )

    def update_status_dict(self):
        """
        Updates all the status dict values
        """
        if self.snapshot.solve_state():
            solution = self.snapshot.solution()

            # Time since last solve
            if solution.last_solve_success:
                time_since_solve = (
                    f"{time.monotonic() - solution.last_solve_success:.1f}"
                )
            else:
                time_since_solve = "--"
            # Number of matched stars
            if solution.is_camera_solve():
                stars_matched = solution.diagnostics.Matches
            else:
                stars_matched = "--"
            # Solve source
            source = solution.solve_source
            if source is None:
                solve_source = "-"
            elif source == "CAM":
                solve_source = "C"
            elif source == "CAM_FAILED":
                solve_source = "F"
            else:
                solve_source = str(source.value[0])
            # Collect togethers
            self.status_dict["LAST SLV"] = (
                time_since_solve + "s " + solve_source + f" {stars_matched: >2}"
            )

            # RA/DEC
            aligned = solution.pointing.aligned.estimate
            if aligned is None:
                self.status_dict["RA/DEC"] = "--/--"
            else:
                hh, mm, _ = calc_utils.ra_to_hms(aligned.RA)
                self.status_dict["RA/DEC"] = f"{hh:02.0f}h{mm:02.0f}m/{aligned.Dec:.2f}"

            # AZ/ALT
            if solution.Az is None or solution.Alt is None:
                self.status_dict["AZ/ALT"] = "--/--"
            else:
                self.status_dict["AZ/ALT"] = (
                    f"{solution.Az: >6.2f}/{solution.Alt: >6.2f}"
                )

        hardware = self.snapshot.hardware()
        self.status_dict["BATT"] = _charger_row(hardware)
        imu = self.snapshot.imu()
        # IMU Status & reading
        if hardware and not hardware.imu_usable:
            # The startup check found no IMU or a bad one: no readings.
            self.status_dict["IMU"] = hardware.imu_check
            self.status_dict["IMU qw,qx"] = "--"
            self.status_dict["IMU qy,qz"] = "--"
        elif imu:
            if imu.quat is not None:
                if imu.moving:
                    mtext = "Moving"
                else:
                    mtext = "Static"
                self.status_dict["IMU"] = f"{mtext: >11}" + " " + str(imu.status)

                self.status_dict["IMU qw,qx"] = f"{imu.quat.w:>.2f},{imu.quat.x: >.2f}"
                self.status_dict["IMU qy,qz"] = f"{imu.quat.y:>.2f},{imu.quat.z: >.2f}"
        else:
            self.status_dict["IMU"] = "--"
            self.status_dict["IMU qw,qx"] = "--"
            self.status_dict["IMU qy,qz"] = "--"

        location = self.snapshot.location()
        sats = self.snapshot.sats()
        self.status_dict["GPS"] = [
            f"GPS {sats[0]}/{sats[1]}" if sats else "GPS 0/0",
            f"{location.lat:.2f}/{location.lon:.2f}",
        ]

        self.status_dict["GPS ALT"] = f"{location.altitude:.1f}m"
        last_lock = location.last_gps_lock
        self.status_dict["GPS LCK"] = last_lock if last_lock else "--"
        self.status_dict["GPS MSG"] = _format_gps_comms(self.snapshot.gps_comms())

        # use datetimes explictly converted to the timezone we want to print
        # datetime() can be in any timezone and time() will just ignore TZ
        utc_dt = self.snapshot.utc_datetime()
        local_dt = self.snapshot.local_datetime()
        if utc_dt:
            self.status_dict["UTC TM"] = utc_dt.time().isoformat()[:8]
        if local_dt:
            self.status_dict["LCL TM"] = local_dt.time().isoformat()[:8]

        # only update some things periodically....
        now_mono = time.monotonic()
        if self.last_temp_time is None or now_mono - self.last_temp_time > 5:
            # temp
            self.last_temp_time = now_mono
            try:
                with open("/sys/class/thermal/thermal_zone0/temp", "r") as f:
                    raw_temp = int(f.read().strip())
                self.status_dict["CPU TMP"] = f"{raw_temp / 1000: >13.1f}"
            except FileNotFoundError:
                self.status_dict["CPU TMP"] = "Error"

        if self.last_card_time is None or now_mono - self.last_card_time > 10:
            self.last_card_time = now_mono
            self.status_dict.update(_card_rows(card_health.read()))

        if self.last_IP_time is None or now_mono - self.last_IP_time > 20:
            self.last_IP_time = now_mono
            # Live network state: WIFI radio mode, the reachable IP, and the
            # active-uplink label (Ethernet when wired, else SSID / AP name).
            self.status_dict["WIFI"] = self.net.wifi_mode()
            self.status_dict["IP"] = self.net.local_ip()
            self.status_dict["SSID"] = self.net.get_active_label()

    def update(self, force=False):
        self.update_status_dict()
        self.clear_screen()
        lines = [self._render_row(k, v) for k, v in self.status_dict.items()]
        self.text_layout.set_text("\n".join(lines), reset_pointer=False)
        self.text_layout.draw(pos=self._draw_pos)
        return self.screen_update()

    def _render_row(self, k, v) -> str:
        """
        Render one status row as ``key`` followed by its value.

        The value is justified into its column with SpaceCalculatorFixed when it
        fits, or rendered through a per-row horizontal scroller (see
        _scrolled_value) when it overflows, so long values (a long IP address or
        SSID) stay readable instead of being truncated. The scroller is dropped
        again as soon as the value fits, so a row flips between static and
        scrolling as its value changes.
        """
        key = f"{k:<7}"
        if isinstance(v, list):
            # Rows with a runtime-computed label (e.g. GPS, whose label embeds
            # the live satellite count) carry [label, value] and supply their
            # own label instead of the padded dict key.
            key = v[0]
            v = v[1]
        value = str(v)
        field = self.spacecalc.width - len(key)
        if 0 < field < len(value):
            return key + self._scrolled_value(k, value, field)
        self.value_scrollers.pop(k, None)
        _, result = self.spacecalc.calculate_spaces(key, v, empty_if_exceeds=False)
        return result

    def _scrolled_value(self, row_key: str, value: str, field: int) -> str:
        """
        Return a `field`-wide window of `value` that advances each frame so a
        long value scrolls horizontally within its column. Reuses one
        TextLayouterScroll per row, recreated when the value or column width
        changes.
        """
        scroller = self.value_scrollers.get(row_key)
        if scroller is None or scroller.text != value or scroller.width != field:
            scroller = TextLayouterScroll(
                value,
                draw=self.draw,
                color=self.colors.get(255),
                font=self.fonts.base,
                width=field,
                scrollspeed=TextLayouterScroll.MEDIUM,
            )
            self.value_scrollers[row_key] = scroller
        scroller.layout()
        return scroller.object_text[0] if scroller.object_text else value[:field]

    def key_up(self):
        self.text_layout.previous()

    def key_down(self):
        self.text_layout.next()
