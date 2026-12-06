from typing import Any
from PiFinder.obj_types import OBJ_TYPES
from PiFinder.ui.timeentry import UITimeEntry
from PiFinder.ui.text_menu import UITextMenu
from PiFinder.ui.object_list import UIObjectList
from PiFinder.ui.status import UIStatus
from PiFinder.ui.console import UIConsole
from PiFinder.ui.software import UISoftware
from PiFinder.ui.data_packs import UIDataPacks
from PiFinder.ui.gpsstatus import UIGPSStatus
from PiFinder.ui.chart import UIChart
from PiFinder.ui.align import UIAlign
from PiFinder.ui.align_daytime import UIAlignDaytime
from PiFinder.ui.polar_align import UIPolarAlign
from PiFinder.ui.textentry import UITextEntry
from PiFinder.ui.preview import UIPreview
from PiFinder.ui.sqm import UISQM
from PiFinder.ui.equipment import UIEquipment
from PiFinder.ui.location_list import UILocationList
from PiFinder.ui.obs_list import UIObsList
from PiFinder.ui.locationentry import UILocationEntry
from PiFinder.ui.radec_entry import UIRADecEntry
from PiFinder.ui.telemetry_list import UITelemetryList
from PiFinder.ui.lm_entry import UILMEntry
import PiFinder.ui.callbacks as callbacks
from PiFinder import indi_drivers, mount_settings, track_rates
import PiFinder.ui.sat_groups as sat_groups


# override locally the gettext marker function, i.e. the strings are not translated on load, but extracted. CHECK END OF FILE
def _(key: str) -> Any:
    return key


s = _("Language: de")  # this way ruff lint and mypy type_hints warnings are silenced
s = _("Language: en")
s = _("Language: es")
s = _("Language: fr")
s = _("Language: zh")
s = s
del s


# Glyph-shape options for the obj-chart mark (sets obj_chart_crosshair_style).
# Copy per use site (dict(d)) so each submenu gets its own item objects.
_OBJ_CHART_SHAPE_ITEMS = [
    {"name": _("Simple"), "value": "simple"},
    {"name": _("Circle"), "value": "circle"},
    {"name": _("Bullseye"), "value": "bullseye"},
    {"name": _("Brackets"), "value": "brackets"},
    {"name": _("Dots"), "value": "dots"},
    {"name": _("Cross"), "value": "cross"},
]

# Experimental > Mount Control. The mount list comes from the installed INDI
# driver files, grouped by manufacturer.
_mount_manufacturers: dict[str, list[dict]] = {}
for _mount_model in indi_drivers.mount_models():
    _mount_manufacturers.setdefault(_mount_model.manufacturer, []).append(
        {"name": _mount_model.label, "value": _mount_model.label}
    )
_mount_items = [
    {
        "name": manufacturer,
        "class": UITextMenu,
        "select": "single",
        "config_option": "mount_control_model",
        "post_callback": callbacks.mount_settings_changed,
        "items": models,
    }
    for manufacturer, models in _mount_manufacturers.items()
] or [{"name": _("No INDI drivers")}]
_mount_control_menu = {
    "name": _("Mount Control"),
    "class": UITextMenu,
    "select": "single",
    # The connection screen of Object Details jumps here.
    "label": "mount_settings",
    "items": [
        {
            "name": _("Mount Control"),
            "class": UITextMenu,
            "select": "single",
            "config_option": "mount_control",
            "post_callback": callbacks.mount_settings_changed,
            "items": [
                {"name": _("Off"), "value": False},
                {"name": _("On"), "value": True},
            ],
        },
        {
            "name": _("Mount"),
            "class": UITextMenu,
            "select": "single",
            "items": _mount_items,
        },
        {
            # What the direction keys and the arrows move to: the direction
            # in the eyepiece view, or a fixed compass (N up, E left).
            "name": _("Arrows"),
            "class": UITextMenu,
            "select": "single",
            "config_option": "mount_control_arrows",
            "items": [
                {"name": _("Eyepiece view"), "value": "eyepiece"},
                {"name": _("Compass"), "value": "compass"},
            ],
        },
        {
            # Auto: the lunar rate for the Moon, sidereal for the rest.
            "name": _("Track Rate"),
            "class": UITextMenu,
            "select": "single",
            "config_option": track_rates.OPTION,
            "post_callback": callbacks.mount_track_rate_changed,
            "items": [
                {"name": _("Auto"), "value": "auto"},
                {"name": _("Sidereal"), "value": "sidereal"},
                {"name": _("Lunar"), "value": "lunar"},
                {"name": _("Solar"), "value": "solar"},
            ],
        },
        {
            # The longest wait of a satellite follow at its meet point.
            "name": _("Max wait"),
            "class": UITextMenu,
            "select": "single",
            "config_option": mount_settings.MAX_WAIT_OPTION,
            "post_callback": callbacks.mount_settings_changed,
            "items": [
                {
                    "name": f"{minutes // 60} h" if minutes >= 60 else f"{minutes} min",
                    "value": minutes,
                }
                for minutes in mount_settings.MAX_WAIT_CHOICES_MIN
            ],
        },
        {
            "name": _("Connection"),
            "class": UITextMenu,
            "select": "single",
            "config_option": "mount_control_connection",
            "post_callback": callbacks.mount_settings_changed,
            "items": [
                {"name": _("USB"), "value": "usb"},
                {"name": _("WiFi"), "value": "wifi"},
            ],
        },
        {
            # Common mount access points. Other addresses: the Mount page of
            # the web interface.
            "name": _("WiFi Address"),
            "class": UITextMenu,
            "select": "single",
            "config_option": "mount_control_address",
            "post_callback": callbacks.mount_settings_changed,
            "items": [
                {"name": _("Driver default"), "value": ""},
                {"name": "OnStep 192.168.0.1", "value": "192.168.0.1:9999"},
                {"name": "SkyWatcher 192.168.4.1", "value": "192.168.4.1:11880"},
            ],
        },
        {
            "name": _("Port"),
            "class": UITextMenu,
            "select": "single",
            "config_option": "mount_control_port",
            "post_callback": callbacks.mount_settings_changed,
            "items": [
                {"name": port, "value": port}
                for port in (
                    "/dev/ttyUSB0",
                    "/dev/ttyUSB1",
                    "/dev/ttyACM0",
                    "/dev/ttyACM1",
                )
            ],
        },
        {
            "name": _("Baud Rate"),
            "class": UITextMenu,
            "select": "single",
            "config_option": "mount_control_baud",
            "post_callback": callbacks.mount_settings_changed,
            "items": [
                {"name": str(baud), "value": baud}
                for baud in (9600, 19200, 38400, 57600, 115200)
            ],
        },
    ],
}


pifinder_menu = {
    "name": "PiFinder",
    "class": UITextMenu,
    "select": "single",
    "start_index": 2,
    "items": [
        {
            "name": _("Start"),
            "class": UITextMenu,
            "select": "single",
            "items": [
                {
                    "name": _("Focus"),
                    "class": UIPreview,
                },
                {
                    "name": _("Align"),
                    "class": UIAlign,
                    "stateful": True,
                    "preload": True,
                },
                {
                    "name": _("Align (Day)"),
                    "class": UIAlignDaytime,
                    "stateful": True,
                    "preload": True,
                },
                {
                    "name": _("GPS Status"),
                    "class": UIGPSStatus,
                },
            ],
        },
        {
            "name": _("Chart"),
            "class": UIChart,
            "stateful": True,
            "preload": True,
        },
        {
            "name": _("Objects"),
            "class": UITextMenu,
            "select": "single",
            "items": [
                {
                    "name": _("All Filtered"),
                    "class": UIObjectList,
                    "objects": "catalogs.filtered",
                },
                {
                    "name": _("By Catalog"),
                    "class": UITextMenu,
                    "select": "single",
                    "items": [
                        {
                            "name": _("Messier"),
                            "class": UIObjectList,
                            "objects": "catalog",
                            "value": "M",
                        },
                        {
                            "name": _("NGC"),
                            "class": UIObjectList,
                            "objects": "catalog",
                            "value": "NGC",
                        },
                        {
                            "name": _("Planets"),
                            "class": UIObjectList,
                            "objects": "catalog",
                            "value": "PL",
                        },
                        {
                            "name": _("DSO..."),
                            "class": UITextMenu,
                            "select": "single",
                            "items": [
                                {
                                    "name": _("Abell Pn"),
                                    "class": UIObjectList,
                                    "objects": "catalog",
                                    "value": "Abl",
                                },
                                {
                                    "name": _("Arp Galaxies"),
                                    "class": UIObjectList,
                                    "objects": "catalog",
                                    "value": "Arp",
                                },
                                {
                                    "name": _("Barnard"),
                                    "class": UIObjectList,
                                    "objects": "catalog",
                                    "value": "B",
                                },
                                {
                                    "name": _("Caldwell"),
                                    "class": UIObjectList,
                                    "objects": "catalog",
                                    "value": "C",
                                },
                                {
                                    "name": _("Collinder"),
                                    "class": UIObjectList,
                                    "objects": "catalog",
                                    "value": "Col",
                                },
                                {
                                    "name": _("E.G. Globs"),
                                    "class": UIObjectList,
                                    "objects": "catalog",
                                    "value": "EGC",
                                },
                                {
                                    "name": _("Harris Globs"),
                                    "class": UIObjectList,
                                    "objects": "catalog",
                                    "value": "Har",
                                },
                                {
                                    "name": _("Herschel 400"),
                                    "class": UIObjectList,
                                    "objects": "catalog",
                                    "value": "H",
                                },
                                {
                                    "name": _("IC"),
                                    "class": UIObjectList,
                                    "objects": "catalog",
                                    "value": "IC",
                                },
                                {
                                    "name": _("Lynga Opn Cl"),
                                    "class": UIObjectList,
                                    "objects": "catalog",
                                    "value": "Lyn",
                                },
                                {
                                    "name": _("Messier"),
                                    "class": UIObjectList,
                                    "objects": "catalog",
                                    "value": "M",
                                },
                                {
                                    "name": _("NGC"),
                                    "class": UIObjectList,
                                    "objects": "catalog",
                                    "value": "NGC",
                                },
                                {
                                    "name": _("PK Planetary"),
                                    "class": UIObjectList,
                                    "objects": "catalog",
                                    "value": "PK",
                                },
                                {
                                    "name": _("Sharpless"),
                                    "class": UIObjectList,
                                    "objects": "catalog",
                                    "value": "Sh2",
                                },
                                {
                                    "name": _("TAAS 200"),
                                    "class": UIObjectList,
                                    "objects": "catalog",
                                    "value": "Ta2",
                                },
                            ],
                        },
                        {
                            "name": _("Stars..."),
                            "class": UITextMenu,
                            "select": "single",
                            "items": [
                                {
                                    "name": _("Bright Named"),
                                    "class": UIObjectList,
                                    "objects": "catalog",
                                    "value": "Str",
                                },
                                {
                                    "name": _("Named Stars"),
                                    "class": UIObjectList,
                                    "objects": "catalog",
                                    "value": "Nam",
                                },
                                {
                                    "name": _("SAC Doubles"),
                                    "class": UIObjectList,
                                    "objects": "catalog",
                                    "value": "SaM",
                                },
                                {
                                    "name": _("SAC Asterisms"),
                                    "class": UIObjectList,
                                    "objects": "catalog",
                                    "value": "SaA",
                                },
                                {
                                    "name": _("SAC Red Stars"),
                                    "class": UIObjectList,
                                    "objects": "catalog",
                                    "value": "SaR",
                                },
                                {
                                    "name": _("RASC Doubles"),
                                    "class": UIObjectList,
                                    "objects": "catalog",
                                    "value": "RDS",
                                },
                                {
                                    "name": _("WDS Doubles"),
                                    "class": UIObjectList,
                                    "objects": "catalog",
                                    "value": "WDS",
                                },
                                {
                                    "name": _("TLK 90 Variables"),
                                    "class": UIObjectList,
                                    "objects": "catalog",
                                    "value": "TLK",
                                },
                            ],
                        },
                        {
                            "name": _("Small bodies..."),
                            "class": UITextMenu,
                            "select": "single",
                            "items": [
                                {
                                    "name": _("Comets"),
                                    "class": UIObjectList,
                                    "objects": "catalog",
                                    "value": "CM",
                                },
                                {
                                    "name": _("Asteroids"),
                                    "class": UIObjectList,
                                    "objects": "catalog",
                                    "value": "MP",
                                },
                            ],
                        },
                        {
                            "name": _("Satellites..."),
                            "class": UITextMenu,
                            "select": "single",
                            "items": [
                                {
                                    "name": _("Satellites"),
                                    "class": UIObjectList,
                                    "objects": "catalog",
                                    "value": "SA",
                                },
                                {
                                    "name": _("Sat groups"),
                                    "class": UITextMenu,
                                    "select": "multi",
                                    "label": "sat_groups",
                                    "values_callback": sat_groups.selected_groups,
                                    "toggle_callback": sat_groups.toggle_group,
                                    "update_callback": sat_groups.show_next_message,
                                    "items": [
                                        {
                                            "name": _("Update now"),
                                            "callback": sat_groups.update_now,
                                        }
                                    ]
                                    + sat_groups.menu_items(),
                                },
                            ],
                        },
                    ],
                },
                {
                    "name": _("Recent"),
                    "class": UIObjectList,
                    "objects": "recent",
                    "label": "recent",
                },
                {
                    "name": _("Obs Lists"),
                    "class": UIObsList,
                },
                {
                    "name": _("Custom"),
                    "class": UIRADecEntry,
                    "custom_callback": callbacks.handle_radec_entry,
                },
                {
                    "name": _("Name Search"),
                    "class": UITextEntry,
                },
                {
                    "name": _("Set Filters"),
                    "class": UITextMenu,
                    "select": "single",
                    "label": "filter_options",
                    "items": [
                        {
                            "name": _("Reset All"),
                            "class": UITextMenu,
                            "select": "Single",
                            "items": [
                                {
                                    "name": _("Confirm"),
                                    "callback": callbacks.reset_filters,
                                },
                                {"name": _("Cancel"), "callback": callbacks.go_back},
                            ],
                        },
                        {
                            "name": _("Catalogs"),
                            "class": UITextMenu,
                            "select": "multi",
                            "config_option": "filter.selected_catalogs",
                            "items": [
                                {
                                    "name": _("Planets"),
                                    "value": "PL",
                                },
                                {
                                    "name": _("Comets"),
                                    "value": "CM",
                                },
                                {
                                    "name": _("Asteroids"),
                                    "value": "MP",
                                },
                                {
                                    "name": _("Satellites"),
                                    "value": "SA",
                                },
                                {
                                    "name": _("NGC"),
                                    "value": "NGC",
                                },
                                {
                                    "name": _("Messier"),
                                    "value": "M",
                                },
                                {
                                    "name": _("DSO..."),
                                    "class": UITextMenu,
                                    "select": "multi",
                                    "config_option": "filter.selected_catalogs",
                                    "items": [
                                        {
                                            "name": _("Abell Pn"),
                                            "value": "Abl",
                                        },
                                        {
                                            "name": _("Arp Galaxies"),
                                            "value": "Arp",
                                        },
                                        {
                                            "name": _("Barnard"),
                                            "value": "B",
                                        },
                                        {
                                            "name": _("Caldwell"),
                                            "value": "C",
                                        },
                                        {
                                            "name": _("Collinder"),
                                            "value": "Col",
                                        },
                                        {
                                            "name": _("E.G. Globs"),
                                            "value": "EGC",
                                        },
                                        {
                                            "name": _("Harris Globs"),
                                            "value": "Har",
                                        },
                                        {
                                            "name": _("Herschel 400"),
                                            "value": "H",
                                        },
                                        {
                                            "name": _("IC"),
                                            "value": "IC",
                                        },
                                        {
                                            "name": _("Lynga Opn Cl"),
                                            "value": "Lyn",
                                        },
                                        {
                                            "name": _("Messier"),
                                            "value": "M",
                                        },
                                        {
                                            "name": _("NGC"),
                                            "value": "NGC",
                                        },
                                        {
                                            "name": _("PK Planetary"),
                                            "value": "PK",
                                        },
                                        {
                                            "name": _("Sharpless"),
                                            "value": "Sh2",
                                        },
                                        {
                                            "name": _("TAAS 200"),
                                            "value": "Ta2",
                                        },
                                    ],
                                },
                                {
                                    "name": _("Stars..."),
                                    "class": UITextMenu,
                                    "select": "multi",
                                    "config_option": "filter.selected_catalogs",
                                    "items": [
                                        {
                                            "name": _("Bright Named"),
                                            "value": "Str",
                                        },
                                        {
                                            "name": _("Named Stars"),
                                            "value": "Nam",
                                        },
                                        {
                                            "name": _("SAC Doubles"),
                                            "value": "SaM",
                                        },
                                        {
                                            "name": _("SAC Asterisms"),
                                            "value": "SaA",
                                        },
                                        {
                                            "name": _("SAC Red Stars"),
                                            "value": "SaR",
                                        },
                                        {
                                            "name": _("RASC Doubles"),
                                            "value": "RDS",
                                        },
                                        {
                                            "name": _("TLK 90 Variables"),
                                            "value": "TLK",
                                        },
                                    ],
                                },
                            ],
                        },
                        {
                            "name": _("Type"),
                            "class": UITextMenu,
                            "select": "multi",
                            "config_option": "filter.object_types",
                            # Items are generated from the single OBJ_TYPES source
                            # so the code set and labels can't drift. Labels are
                            # the English msgids (extracted via obj_types.py) and
                            # translated at render time by UITextMenu.
                            "items": [
                                {"name": label, "value": code}
                                for code, label in OBJ_TYPES.items()
                            ],
                        },
                        {
                            "name": _("Altitude"),
                            "class": UITextMenu,
                            "select": "single",
                            "config_option": "filter.altitude",
                            "items": [
                                {
                                    "name": _("None"),
                                    "value": -1,
                                },
                                {
                                    "name": "0",
                                    "value": 0,
                                },
                                {
                                    "name": "10",
                                    "value": 10,
                                },
                                {
                                    "name": "20",
                                    "value": 20,
                                },
                                {
                                    "name": "30",
                                    "value": 30,
                                },
                                {
                                    "name": "40",
                                    "value": 40,
                                },
                            ],
                        },
                        {
                            "name": _("Magnitude"),
                            "class": UITextMenu,
                            "select": "single",
                            "config_option": "filter.magnitude",
                            "items": [
                                {
                                    "name": _("None"),
                                    "value": -1,
                                },
                                {
                                    "name": "6",
                                    "value": 6,
                                },
                                {
                                    "name": "7",
                                    "value": 7,
                                },
                                {
                                    "name": "8",
                                    "value": 8,
                                },
                                {
                                    "name": "9",
                                    "value": 9,
                                },
                                {
                                    "name": "10",
                                    "value": 10,
                                },
                                {
                                    "name": "11",
                                    "value": 11,
                                },
                                {
                                    "name": "12",
                                    "value": 12,
                                },
                                {
                                    "name": "13",
                                    "value": 13,
                                },
                                {
                                    "name": "14",
                                    "value": 14,
                                },
                                {
                                    "name": "15",
                                    "value": 15,
                                },
                            ],
                        },
                        {
                            "name": _("Observed"),
                            "class": UITextMenu,
                            "select": "single",
                            "config_option": "filter.observed",
                            "items": [
                                {
                                    "name": _("Any"),
                                    "value": "Any",
                                },
                                {
                                    "name": _("Observed"),
                                    "value": "Yes",
                                },
                                {
                                    "name": _("Not Observed"),
                                    "value": "No",
                                },
                            ],
                        },
                    ],
                },
            ],
        },
        {
            "name": "SQM",
            "class": UISQM,
        },
        {
            "name": _("Settings"),
            "class": UITextMenu,
            "select": "single",
            "items": [
                {
                    "name": _("User Pref..."),
                    "class": UITextMenu,
                    "select": "single",
                    "items": [
                        {
                            "name": _("Key Bright"),
                            "class": UITextMenu,
                            "select": "single",
                            "config_option": "keypad_brightness",
                            "post_callback": callbacks.apply_brightness,
                            "items": [
                                {
                                    "name": "-4",
                                    "value": "-4",
                                },
                                {
                                    "name": "-3",
                                    "value": "-3",
                                },
                                {
                                    "name": "-2",
                                    "value": "-2",
                                },
                                {
                                    "name": "-1",
                                    "value": "-1",
                                },
                                {
                                    "name": "0",
                                    "value": "0",
                                },
                                {
                                    "name": "1",
                                    "value": "+1",
                                },
                                {
                                    "name": "2",
                                    "value": "+2",
                                },
                                {
                                    "name": "3",
                                    "value": "+3",
                                },
                            ],
                        },
                        {
                            "name": _("Volume"),
                            "class": UITextMenu,
                            "select": "single",
                            "config_option": "sound_volume",
                            "post_callback": callbacks.apply_sound_volume,
                            "items": [
                                {"name": _("Off"), "value": "Off"},
                                {"name": "1", "value": "1"},
                                {"name": "2", "value": "2"},
                                {"name": "3", "value": "3"},
                                {"name": "4", "value": "4"},
                                {"name": "5", "value": "5"},
                            ],
                        },
                        {
                            "name": _("Sleep Time"),
                            "class": UITextMenu,
                            "select": "single",
                            "config_option": "sleep_timeout",
                            "items": [
                                {
                                    "name": _("Off"),
                                    "value": "Off",
                                },
                                {
                                    "name": "10s",
                                    "value": "10s",
                                },
                                {
                                    "name": "20s",
                                    "value": "20s",
                                },
                                {
                                    "name": "30s",
                                    "value": "30s",
                                },
                                {
                                    "name": "1m",
                                    "value": "1m",
                                },
                                {
                                    "name": "2m",
                                    "value": "2m",
                                },
                            ],
                        },
                        {
                            "name": _("Menu Anim"),
                            "class": UITextMenu,
                            "select": "single",
                            "config_option": "menu_anim_speed",
                            "items": [
                                {
                                    "name": _("Off"),
                                    "value": 0,
                                },
                                {
                                    "name": _("Fast"),
                                    "value": 0.05,
                                },
                                {
                                    "name": _("Medium"),
                                    "value": 0.1,
                                },
                                {
                                    "name": _("Slow"),
                                    "value": 0.2,
                                },
                            ],
                        },
                        {
                            "name": _("Scroll Speed"),
                            "class": UITextMenu,
                            "select": "single",
                            "config_option": "text_scroll_speed",
                            "items": [
                                {
                                    "name": _("Off"),
                                    "value": "Off",
                                },
                                {
                                    "name": _("Fast"),
                                    "value": "Fast",
                                },
                                {
                                    "name": _("Medium"),
                                    "value": "Med",
                                },
                                {
                                    "name": _("Slow"),
                                    "value": "Slow",
                                },
                            ],
                        },
                        {
                            "name": _("Search Input"),
                            "class": UITextMenu,
                            "select": "single",
                            "config_option": "search_input_method",
                            "label": "search_input_method",
                            "items": [
                                {
                                    "name": _("Multi-Tap"),
                                    "value": "multi_tap",
                                },
                                {
                                    "name": _("T9"),
                                    "value": "t9",
                                },
                            ],
                        },
                        {
                            "name": _("Az Arrows"),
                            "class": UITextMenu,
                            "select": "single",
                            "config_option": "pushto_az_arrows",
                            "label": "pushto_az_arrows",
                            "items": [
                                {
                                    "name": _("Default"),
                                    "value": "Default",
                                },
                                {
                                    "name": _("Reverse"),
                                    "value": "Reverse",
                                },
                            ],
                        },
                        {
                            "name": _("Language"),
                            "class": UITextMenu,
                            "select": "single",
                            "config_option": "language",
                            "post_callback": callbacks.switch_language,
                            "items": [
                                {
                                    "name": _("English"),
                                    "value": "en",
                                },
                                {
                                    "name": _("German"),
                                    "value": "de",
                                },
                                {
                                    "name": _("French"),
                                    "value": "fr",
                                },
                                {
                                    "name": _("Spanish"),
                                    "value": "es",
                                },
                                {
                                    "name": _("Chinese"),
                                    "value": "zh",
                                },
                            ],
                        },
                    ],
                },
                {
                    "name": _("Chart..."),
                    "class": UITextMenu,
                    "select": "single",
                    "label": "chart_settings",
                    "items": [
                        {
                            "name": _("Coordinate Sys."),
                            "class": UITextMenu,
                            "select": "single",
                            "config_option": "chart_coord_sys",
                            "items": [
                                {
                                    "name": _("Horizontal"),
                                    "value": "horiz",
                                },
                                {
                                    "name": _("EQ (Auto)"),
                                    "value": "eq_auto",
                                },
                                {
                                    "name": _("EQ (North-up)"),
                                    "value": "eq_north_up",
                                },
                                {
                                    "name": _("EQ (South-up)"),
                                    "value": "eq_south_up",
                                },
                            ],
                        },
                        {
                            "name": _("Reticle"),
                            "class": UITextMenu,
                            "select": "single",
                            "config_option": "chart_reticle",
                            "items": [
                                {
                                    "name": _("Off"),
                                    "value": 0,
                                },
                                {
                                    "name": _("Low"),
                                    "value": 64,
                                },
                                {
                                    "name": _("Medium"),
                                    "value": 128,
                                },
                                {
                                    "name": _("High"),
                                    "value": 192,
                                },
                            ],
                        },
                        {
                            "name": _("Constellation"),
                            "class": UITextMenu,
                            "select": "single",
                            "config_option": "chart_constellations",
                            "items": [
                                {
                                    "name": _("Off"),
                                    "value": 0,
                                },
                                {
                                    "name": _("Low"),
                                    "value": 64,
                                },
                                {
                                    "name": _("Medium"),
                                    "value": 128,
                                },
                                {
                                    "name": _("High"),
                                    "value": 192,
                                },
                            ],
                        },
                        {
                            "name": _("DSO Display"),
                            "class": UITextMenu,
                            "select": "single",
                            "config_option": "chart_dso",
                            "items": [
                                {
                                    "name": _("Off"),
                                    "value": 0,
                                },
                                {
                                    "name": _("Low"),
                                    "value": 64,
                                },
                                {
                                    "name": _("Medium"),
                                    "value": 128,
                                },
                                {
                                    "name": _("High"),
                                    "value": 192,
                                },
                            ],
                        },
                        {
                            "name": _("RA/DEC Disp."),
                            "class": UITextMenu,
                            "select": "single",
                            "config_option": "chart_radec",
                            "items": [
                                {
                                    "name": _("Off"),
                                    "value": "Off",
                                },
                                {
                                    "name": _("HH:MM"),
                                    "value": "HH:MM",
                                },
                                {
                                    "name": _("Degrees"),
                                    "value": "Degr",
                                },
                            ],
                        },
                        {
                            # TRANSLATORS: chart setting — names the object
                            # nearest the middle of the chart
                            "name": _("Center Object"),
                            "class": UITextMenu,
                            "select": "single",
                            "config_option": "chart_center_object",
                            "items": [
                                {
                                    "name": _("Off"),
                                    "value": "Off",
                                },
                                {
                                    "name": _("On"),
                                    "value": "On",
                                },
                            ],
                        },
                    ],
                },
                {
                    "name": _("Image..."),
                    "class": UITextMenu,
                    "select": "single",
                    "items": [
                        {
                            "name": _("NSEW Labels"),
                            "class": UITextMenu,
                            "select": "single",
                            "config_option": "image_nsew",
                            "items": [
                                {
                                    "name": _("On"),
                                    "value": True,
                                },
                                {
                                    "name": _("Off"),
                                    "value": False,
                                },
                            ],
                        },
                        {
                            "name": _("Object Size"),
                            "class": UITextMenu,
                            "select": "single",
                            "config_option": "image_bbox",
                            "items": [
                                {
                                    "name": _("On"),
                                    "value": True,
                                },
                                {
                                    "name": _("Off"),
                                    "value": False,
                                },
                            ],
                        },
                    ],
                },
                {
                    "name": _("Obj Chart..."),
                    "class": UITextMenu,
                    "select": "single",
                    "label": "obj_chart_settings",
                    "items": [
                        {
                            "name": _("Mark"),
                            "class": UITextMenu,
                            "select": "single",
                            "label": "obj_chart_mark",
                            "config_option": "obj_chart_mark_source",
                            "items": [
                                {
                                    "name": _("Standard"),
                                    "value": "standard",
                                },
                                {
                                    "name": _("Fallback"),
                                    "value": "fallback",
                                    "class": UITextMenu,
                                    "select": "single",
                                    "label": "obj_chart_mark_fallback",
                                    "config_option": "obj_chart_crosshair_style",
                                    "pre_callback": callbacks.set_obj_chart_mark_fallback,
                                    "items": [dict(d) for d in _OBJ_CHART_SHAPE_ITEMS],
                                },
                                {
                                    "name": _("Custom"),
                                    "value": "custom",
                                    "class": UITextMenu,
                                    "select": "single",
                                    "label": "obj_chart_mark_custom",
                                    "config_option": "obj_chart_crosshair_style",
                                    "pre_callback": callbacks.set_obj_chart_mark_custom,
                                    "items": [dict(d) for d in _OBJ_CHART_SHAPE_ITEMS],
                                },
                            ],
                        },
                        {
                            "name": _("Anim"),
                            "class": UITextMenu,
                            "select": "single",
                            "label": "obj_chart_crosshair",
                            "config_option": "obj_chart_crosshair",
                            "items": [
                                {
                                    "name": _("Off"),
                                    "value": "off",
                                },
                                {
                                    "name": _("On"),
                                    "value": "on",
                                },
                                {
                                    "name": _("Pulse"),
                                    "value": "pulse",
                                },
                                {
                                    "name": _("Fade"),
                                    "value": "fade",
                                },
                            ],
                        },
                        {
                            "name": _("Style"),
                            "class": UITextMenu,
                            "select": "single",
                            "label": "obj_chart_style",
                            "config_option": "obj_chart_crosshair_style",
                            "items": [
                                {
                                    "name": _("Simple"),
                                    "value": "simple",
                                },
                                {
                                    "name": _("Circle"),
                                    "value": "circle",
                                },
                                {
                                    "name": _("Bullseye"),
                                    "value": "bullseye",
                                },
                                {
                                    "name": _("Brackets"),
                                    "value": "brackets",
                                },
                                {
                                    "name": _("Dots"),
                                    "value": "dots",
                                },
                                {
                                    "name": _("Cross"),
                                    "value": "cross",
                                },
                            ],
                        },
                        {
                            "name": _("Speed"),
                            "class": UITextMenu,
                            "select": "single",
                            "label": "obj_chart_speed",
                            "config_option": "obj_chart_crosshair_speed",
                            "items": [
                                {
                                    "name": _("Fast (1s)"),
                                    "value": "1.0",
                                },
                                {
                                    "name": _("Medium (2s)"),
                                    "value": "2.0",
                                },
                                {
                                    "name": _("Slow (3s)"),
                                    "value": "3.0",
                                },
                                {
                                    "name": _("Very Slow (4s)"),
                                    "value": "4.0",
                                },
                            ],
                        },
                        {
                            "name": _("Set LM"),
                            "class": UITextMenu,
                            "select": "single",
                            "label": "obj_chart_lm",
                            "config_option": "obj_chart_lm_mode",
                            "items": [
                                {
                                    "name": _("Auto"),
                                    "value": "auto",
                                },
                                {
                                    "name": _("Fixed"),
                                    "value": "fixed",
                                    "class": UILMEntry,
                                    "mode": "lm_entry",
                                    "config_option": "obj_chart_lm_fixed",
                                },
                            ],
                        },
                    ],
                },
                {
                    "name": _("Camera Exp"),
                    "class": UITextMenu,
                    "select": "single",
                    "config_option": "camera_exp",
                    "label": "camera_exposure",
                    "post_callback": callbacks.set_exposure,
                    "items": [
                        {
                            "name": _("Auto"),
                            "value": "auto",
                            "name_suffix_callback": callbacks.get_camera_exposure_display,
                        },
                        {
                            "name": _("0.025s"),
                            "value": 25000,
                        },
                        {
                            "name": _("0.05s"),
                            "value": 50000,
                        },
                        {
                            "name": _("0.1s"),
                            "value": 100000,
                        },
                        {
                            "name": _("0.2s"),
                            "value": 200000,
                        },
                        {
                            "name": _("0.4s"),
                            "value": 400000,
                        },
                        {
                            "name": _("0.8s"),
                            "value": 800000,
                        },
                        {
                            "name": _("1s"),
                            "value": 1000000,
                        },
                    ],
                },
                {
                    "name": _("WiFi Mode"),
                    "class": UITextMenu,
                    "select": "single",
                    "value_callback": callbacks.get_wifi_mode,
                    "items": [
                        {
                            "name": _("Client Mode"),
                            "value": "Client",
                            "callback": callbacks.go_wifi_cli,
                        },
                        {
                            "name": _("AP Mode"),
                            "value": "AP",
                            "callback": callbacks.go_wifi_ap,
                        },
                    ],
                },
                {
                    "name": _("Mount Type"),
                    "class": UITextMenu,
                    "select": "single",
                    "config_option": "mount_type",
                    "post_callback": callbacks.restart_pifinder,
                    "items": [
                        {
                            "name": _("Alt/Az"),
                            "value": "Alt/Az",
                        },
                        {
                            "name": _("Equatorial"),
                            "value": "EQ",
                        },
                    ],
                },
                {
                    "name": _("Advanced"),
                    "class": UITextMenu,
                    "select": "single",
                    "pre_callback": callbacks.show_advanced_message,
                    "items": [
                        {
                            "name": _("PiFinder Type"),
                            "class": UITextMenu,
                            "select": "single",
                            "config_option": "screen_direction",
                            "post_callback": callbacks.restart_pifinder,
                            "items": [
                                {
                                    "name": _("Left"),
                                    "value": "left",
                                },
                                {
                                    "name": _("Right"),
                                    "value": "right",
                                },
                                {
                                    "name": _("Straight"),
                                    "value": "straight",
                                },
                                {
                                    "name": _("Flat v3"),
                                    "value": "flat3",
                                },
                                {
                                    "name": _("Flat v2"),
                                    "value": "flat",
                                },
                                {
                                    "name": _("AS Bloom"),
                                    "value": "as_bloom",
                                },
                                {
                                    "name": _("AS Heart"),
                                    "value": "as_heart",
                                },
                                {
                                    "name": _("Rev4 Left"),
                                    "value": "rev4_left",
                                },
                                {
                                    "name": _("Rev4 Right"),
                                    "value": "rev4_right",
                                },
                                {
                                    "name": _("Rev4 Straight"),
                                    "value": "rev4_straight",
                                },
                            ],
                        },
                        {
                            "name": _("Camera Type"),
                            "class": UITextMenu,
                            "select": "single",
                            "value_callback": callbacks.get_camera_type,
                            "items": [
                                {
                                    "name": _("v2 - imx477"),
                                    "callback": callbacks.switch_cam_imx477,
                                    "value": "imx477",
                                },
                                {
                                    "name": _("v3 - imx296"),
                                    "callback": callbacks.switch_cam_imx296,
                                    "value": "imx296",
                                },
                                {
                                    "name": _("v3 - imx462"),
                                    "callback": callbacks.switch_cam_imx462,
                                    "value": "imx462",
                                },
                            ],
                        },
                        {
                            # The lens cannot be detected, so this is the
                            # user telling the device what is fitted. It is
                            # marked on the barrel. Getting it wrong stops
                            # solving entirely (docs/adr/0027).
                            "name": _("Lens"),
                            "class": UITextMenu,
                            "select": "single",
                            "config_option": "camera_lens",
                            "label": "camera_lens",
                            "value_callback": callbacks.get_camera_lens,
                            "post_callback": callbacks.set_camera_lens,
                            "items": [
                                {
                                    "name": _("12mm"),
                                    "value": "12mm",
                                },
                                {
                                    "name": _("16mm"),
                                    "value": "16mm",
                                },
                                {
                                    "name": _("25mm"),
                                    "value": "25mm",
                                },
                            ],
                        },
                        {
                            "name": _("GPS Settings"),
                            "class": UITextMenu,
                            "select": "single",
                            "items": [
                                {
                                    "name": _("GPS Type"),
                                    "class": UITextMenu,
                                    "select": "single",
                                    "config_option": "gps_type",
                                    "label": "gps_type",
                                    "post_callback": callbacks.restart_pifinder,
                                    "items": [
                                        {
                                            "name": _("UBlox"),
                                            "value": "ublox",
                                        },
                                        {
                                            "name": _("GPSD (generic)"),
                                            "value": "gpsd",
                                        },
                                    ],
                                },
                                {
                                    "name": _("GPS Baud Rate"),
                                    "class": UITextMenu,
                                    "select": "single",
                                    "config_option": "gps_baud_rate",
                                    "label": "gps_baud_rate",
                                    "post_callback": callbacks.update_gpsd_baud_rate,
                                    "items": [
                                        {
                                            "name": _("9600 (standard)"),
                                            "value": 9600,
                                        },
                                        {
                                            "name": _("115200 (UBlox-10)"),
                                            "value": 115200,
                                        },
                                    ],
                                },
                            ],
                        },
                        {
                            # A GoTo from SkySafari or Stellarium shows the catalog
                            # object at its position (goto_target.py).
                            "name": _("GoTo Names"),
                            "class": UITextMenu,
                            "select": "single",
                            "config_option": "goto_name_lookup",
                            "items": [
                                {"name": _("Off"), "value": False},
                                {"name": _("On"), "value": True},
                            ],
                        },
                        {
                            # The mount INDI server (port 7625) on the network, for
                            # KStars/Ekos (mount_network.py).
                            "name": _("Mount Network"),
                            "class": UITextMenu,
                            "select": "single",
                            "config_option": "mount_network",
                            "post_callback": callbacks.mount_network_changed,
                            "items": [
                                {"name": _("Off"), "value": False},
                                {"name": _("On"), "value": True},
                            ],
                        },
                    ],
                },
                {
                    "name": _("IMU Sensit."),
                    "class": UITextMenu,
                    "select": "single",
                    "config_option": "imu_threshold_scale",
                    "post_callback": callbacks.restart_pifinder,
                    "items": [
                        {
                            "name": _("Off"),  # TRANSLATORS: IMU sensitivity setting
                            "value": 100,
                        },
                        {
                            "name": _(
                                "Very Low"
                            ),  # TRANSLATORS: IMU sensitivity setting
                            "value": 3,
                        },
                        {
                            "name": _("Low"),  # TRANSLATORS: IMU sensitivity setting
                            "value": 2,
                        },
                        {
                            "name": _("Medium"),  # TRANSLATORS: IMU sensitivity setting
                            "value": 1,
                        },
                        {
                            "name": _("High"),  # TRANSLATORS: IMU sensitivity setting
                            "value": 0.5,
                        },
                    ],
                },
            ],
        },
        {
            "name": _("Tools"),
            "class": UITextMenu,
            "select": "single",
            "items": [
                {"name": _("Status"), "class": UIStatus},
                {"name": _("Equipment"), "class": UIEquipment, "label": "equipment"},
                {
                    "name": _("Place & Time"),
                    "class": UITextMenu,
                    "select": "single",
                    "items": [
                        {
                            "name": _("GPS Status"),
                            "class": UIGPSStatus,
                        },
                        {
                            "name": _("Set Location"),
                            "class": UITextMenu,
                            "select": "single",
                            "items": [
                                {
                                    "name": _("Enter Coords"),
                                    "class": UILocationEntry,
                                },
                                {
                                    "name": _("Load Location"),
                                    "class": UILocationList,
                                },
                                {
                                    "name": _("Save Location"),
                                    "callback": callbacks.save_location,
                                },
                            ],
                        },
                        {
                            "name": _("Set Time/Date"),
                            # UITimeEntry self-gates on a location fix (it needs
                            # the observer's zone); it shows a "set location
                            # first" notice and the user backs out. See ADR 0019.
                            "class": UITimeEntry,
                            "custom_callback": callbacks.set_time,
                        },
                        {"name": _("Reset Location"), "callback": callbacks.gps_reset},
                        {
                            "name": _("Reset Time/Date"),
                            "callback": callbacks.datetime_reset,
                        },
                    ],
                },
                {"name": _("Console"), "class": UIConsole},
                {"name": _("Software Upd"), "class": UISoftware},
                {"name": _("Data packs"), "class": UIDataPacks, "label": "data_packs"},
                {
                    "name": _("Test Mode"),
                    "callback": callbacks.activate_debug,
                    "name_suffix_callback": callbacks.test_mode_suffix,
                },
                {
                    "name": _("Experimental"),
                    "class": UITextMenu,
                    "select": "Single",
                    "items": [
                        _mount_control_menu,
                        {
                            "name": _("Polar Align"),
                            "class": UIPolarAlign,
                            "stateful": True,
                        },
                        {
                            "name": _("Dev Tools"),
                            "class": UITextMenu,
                            "select": "single",
                            "items": [
                                {
                                    "name": _("Dev Mode"),
                                    "class": UITextMenu,
                                    "select": "single",
                                    "config_option": "dev_mode",
                                    "items": [
                                        {"name": _("Off"), "value": False},
                                        {"name": _("On"), "value": True},
                                    ],
                                },
                                {
                                    "name": _("Show FPS"),
                                    "class": UITextMenu,
                                    "select": "single",
                                    "config_option": "show_fps",
                                    "post_callback": callbacks.apply_show_fps,
                                    "items": [
                                        {"name": _("Off"), "value": False},
                                        {"name": _("On"), "value": True},
                                    ],
                                },
                                {
                                    "name": _("Screen Off"),
                                    "class": UITextMenu,
                                    "select": "single",
                                    "config_option": "screen_off_timeout",
                                    "items": [
                                        {"name": _("Off"), "value": "Off"},
                                        {"name": "30s", "value": "30s"},
                                        {"name": "1m", "value": "1m"},
                                        {"name": "10m", "value": "10m"},
                                        {"name": "30m", "value": "30m"},
                                    ],
                                },
                                {
                                    "name": _("Telemetry"),
                                    "class": UITextMenu,
                                    "select": "single",
                                    "items": [
                                        {
                                            "name": _("Record"),
                                            "callback": callbacks.telemetry_record_toggle,
                                            "name_suffix_callback": callbacks.telemetry_record_suffix,
                                        },
                                        {
                                            "name": _("Sections"),
                                            "class": UITextMenu,
                                            "select": "multi",
                                            "config_option": "telemetry_sections",
                                            "post_callback": callbacks.telemetry_section_toggle,
                                            "items": [
                                                {"name": _("IMU"), "value": "imu"},
                                                {"name": _("SQM"), "value": "sqm"},
                                                {"name": _("Solves"), "value": "solve"},
                                                {
                                                    "name": _("Targets"),
                                                    "value": "target",
                                                },
                                                {
                                                    "name": _("Images"),
                                                    "value": "images",
                                                },
                                            ],
                                        },
                                        {
                                            "name": _("Max Size"),
                                            "class": UITextMenu,
                                            "select": "single",
                                            "config_option": "telemetry_max_session_mb",
                                            "items": [
                                                {"name": _("250 MB"), "value": 250},
                                                {"name": _("500 MB"), "value": 500},
                                                {"name": _("1 GB"), "value": 1024},
                                                {"name": _("2 GB"), "value": 2048},
                                                {"name": _("Unlimited"), "value": 0},
                                            ],
                                        },
                                        {
                                            "name": _("Load"),
                                            "class": UITelemetryList,
                                        },
                                    ],
                                },
                            ],
                        },
                    ],
                },
                {
                    "name": _("Power"),
                    "class": UITextMenu,
                    "select": "Single",
                    "label": "power",
                    "items": [
                        {
                            "name": _("Shutdown"),
                            "class": UITextMenu,
                            "select": "Single",
                            "label": "shutdown",
                            "items": [
                                {"name": _("Confirm"), "callback": callbacks.shutdown},
                                {"name": _("Cancel"), "callback": callbacks.go_back},
                            ],
                        },
                        {
                            "name": _("Restart"),
                            "class": UITextMenu,
                            "select": "Single",
                            "label": "restart",
                            "items": [
                                {
                                    "name": _("Confirm"),
                                    "callback": callbacks.restart_system,
                                },
                                {"name": _("Cancel"), "callback": callbacks.go_back},
                            ],
                        },
                    ],
                },
            ],
        },
    ],
}


# Remove local definition and reactivate the global gettext function (that translates)
del _
