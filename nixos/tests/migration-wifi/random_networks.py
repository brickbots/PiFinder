"""Random WiFi networks for the migration-wifi-random VM test.

gen SEED COUNT DIR
    Writes DIR/wpa_supplicant.conf in the form that Pi OS writes (the
    PiFinder web page and raspi-config), and DIR/expected.json with what
    NetworkManager must have after the repair.

check EXPECTED
    Compares the NetworkManager WiFi client connections with EXPECTED.
    Prints each difference, and exits 1 if there is one.
"""

import json
import random
import string
import subprocess
import sys

PRINTABLE = "".join(chr(c) for c in range(0x20, 0x7F))
# Characters that broke the 2.6.4 converter, so that most networks have one.
NASTY = '#;\\"= \'{}$`'


def rand_text(rng, lo, hi):
    n = rng.randint(lo, hi)
    chars = [rng.choice(PRINTABLE) for _ in range(n)]
    if rng.random() < 0.6:
        chars[rng.randrange(n)] = rng.choice(NASTY)
    return "".join(chars)


def gen(seed, count, out):
    rng = random.Random(seed)
    seen = set()
    lines = [
        "ctrl_interface=DIR=/var/run/wpa_supplicant GROUP=netdev",
        "update_config=1",
        "country=BE",
        "",
    ]
    expected = []
    while len(expected) < count:
        if rng.random() < 0.1:
            # A name with bytes outside ASCII: raspi-config writes it as hex.
            ssid = rand_text(rng, 1, 10) + rng.choice(["é", "ü", "ø", "日本"])
            if len(ssid.encode()) > 32:
                continue
            ssid_line = "ssid=" + ssid.encode().hex()
        else:
            ssid = rand_text(rng, 1, 32)
            ssid_line = f'ssid="{ssid}"'
        if ssid in seen:
            continue
        seen.add(ssid)

        kind = rng.random()
        if kind < 0.65:
            psk = rand_text(rng, 8, 63)
            psk_line, km = f'psk="{psk}"', rng.choice(["WPA-PSK", "WPA-PSK", "", "WPA-PSK SAE"])
            keymgmt = "wpa-psk"
        elif kind < 0.8:
            psk = "".join(rng.choice("0123456789abcdef") for _ in range(64))
            psk_line, km, keymgmt = f"psk={psk}", "WPA-PSK", "wpa-psk"
        elif kind < 0.9:
            psk = rand_text(rng, 8, 63)
            psk_line, km, keymgmt = f'psk="{psk}"', "SAE", "sae"
        else:
            psk, psk_line, km, keymgmt = "", None, "NONE", ""
        hidden = rng.random() < 0.2
        prio = rng.randint(-5, 20) if rng.random() < 0.3 else None

        lines.append("network={")
        lines.append("\t" + ssid_line)
        if psk_line:
            lines.append("\t" + psk_line)
        if hidden:
            lines.append("\tscan_ssid=1")
        if km:
            lines.append(f"\tkey_mgmt={km}")
        if prio is not None:
            lines.append(f"\tpriority={prio}")
        lines.append("}")
        expected.append(
            {
                "ssid": ssid,
                "psk": psk,
                "keymgmt": keymgmt,
                "hidden": hidden,
                "priority": prio or 0,
            }
        )

    with open(f"{out}/wpa_supplicant.conf", "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    with open(f"{out}/expected.json", "w", encoding="utf-8") as f:
        json.dump(expected, f, ensure_ascii=False, indent=1)


def split_terse(line):
    """Split a nmcli -t line at ':' and remove the backslash escapes."""
    fields, cur, i = [], [], 0
    while i < len(line):
        c = line[i]
        if c == "\\" and i + 1 < len(line):
            cur.append(line[i + 1])
            i += 2
            continue
        if c == ":":
            fields.append("".join(cur))
            cur = []
        else:
            cur.append(c)
        i += 1
    fields.append("".join(cur))
    return fields


def nmcli(*args):
    return subprocess.run(
        ["nmcli", *args], check=True, capture_output=True, text=True
    ).stdout


def check(path):
    with open(path, encoding="utf-8") as f:
        expected = {e["ssid"]: e for e in json.load(f)}
    # All connections in 1 call: each nmcli call reads all connections.
    uuids = []
    for line in nmcli("-t", "-f", "UUID,TYPE", "connection", "show").splitlines():
        uuid, ctype = split_terse(line)[:2]
        if ctype == "802-11-wireless":
            uuids.append(uuid)
    blocks = []
    if uuids:
        for row in nmcli("-s", "-t", "connection", "show", *uuids).splitlines():
            key, _, value = row.partition(":")
            if key == "connection.id":
                blocks.append({})
            # The detail view does not escape ':' and '\\': the value is
            # all after the first ':'.
            if blocks:
                blocks[-1][key] = value
    found = {}
    for values in blocks:
        if values.get("802-11-wireless.mode") == "ap":
            continue
        ssid = values.get("802-11-wireless.ssid", "")
        found.setdefault(ssid, []).append((values.get("connection.uuid"), values))

    errors = []
    for ssid, exp in expected.items():
        conns = found.get(ssid, [])
        if len(conns) != 1:
            errors.append(f"{ssid!r}: {len(conns)} connections")
            continue
        _, v = conns[0]
        got = {
            "psk": v.get("802-11-wireless-security.psk", ""),
            "keymgmt": v.get("802-11-wireless-security.key-mgmt", ""),
            "hidden": v.get("802-11-wireless.hidden", "") == "yes",
            "priority": int(v.get("connection.autoconnect-priority", "0") or 0),
        }
        want = {k: exp[k] for k in got}
        if got != want:
            errors.append(f"{ssid!r}: got {got!r}, want {want!r}")
    extra = [s for s in found if s not in expected]
    for ssid in extra:
        errors.append(f"{ssid!r}: a connection for no network")

    for e in errors:
        print(e)
    print(f"{len(expected)} networks, {len(errors)} differences")
    return 1 if errors else 0


if __name__ == "__main__":
    if sys.argv[1] == "gen":
        gen(int(sys.argv[2]), int(sys.argv[3]), sys.argv[4])
    elif sys.argv[1] == "check":
        sys.exit(check(sys.argv[2]))
