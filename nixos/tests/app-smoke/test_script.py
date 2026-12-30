"""The test script of test.nix. The test driver runs it and gives it
`machine` and `subtest`."""

import json
import time

CURL = "curl -sf -b /tmp/jar -c /tmp/jar"
URL = "http://localhost"
LOG = "/home/pifinder/PiFinder_data/pifinder.log"


def props():
    """The state, the number of restarts and the main PID of the service."""
    out = machine.succeed("systemctl show pifinder -p NRestarts -p MainPID -p ActiveState")
    p = dict(line.split("=", 1) for line in out.split())
    return p["ActiveState"], p["NRestarts"], p["MainPID"]


def healthy(expected):
    """The app did not restart, and its logs have no traceback."""
    now = props()
    assert now == expected, f"{expected} -> {now}"
    bad = machine.execute(
        f"grep -nE -A15 'Traceback|Aborting program|Fault in the main process' {LOG};"
        f" journalctl -u pifinder --since @{START} | grep -E -A15 'Traceback|Aborting program'"
    )[1]
    assert not bad.strip(), bad[:4000]


def up():
    """Wait for the app, log in to the web page and wait for a solve."""
    global START
    machine.wait_for_unit("pifinder.service", timeout=600)
    machine.wait_until_succeeds(f"curl -sf -o /dev/null {URL}/login", timeout=120)
    machine.succeed(f"{CURL} -o /dev/null -X POST -d password=solveit {URL}/login")
    machine.wait_until_succeeds(f"curl -sf {URL}/api/solution", timeout=300)
    return props()


def key(button, pause=0.5):
    machine.succeed(
        f"{CURL} -o /dev/null -X POST -H 'Content-Type: application/json' "
        f"-d '{json.dumps({'button': button})}' {URL}/key_callback"
    )
    time.sleep(pause)


def state():
    return json.loads(machine.succeed(f"{CURL} {URL}/api/current-selection"))


def name(s):
    item = s.get("current_item")
    return item.get("name") if isinstance(item, dict) else item


def to_end(button):
    """Press UP or DOWN until the item stays the same: the end of the list.
    One more press goes to the other end."""
    last = name(state())
    for _ in range(40):
        key(button, 0.3)
        now = name(state())
        if now == last:
            return now
        last = now
    raise Exception(f"no end of the list after 40 times {button}, at {last}")


def select(wanted):
    """Open the menu item with this name."""
    seen = []
    to_end("UP")
    for _ in range(40):
        s = state()
        if name(s) == wanted:
            key("RIGHT", 2)
            return
        seen.append(name(s))
        key("DOWN", 0.3)
    raise Exception(f"{wanted} not found, seen {seen}, state {s}")


def lx200(*commands):
    text = "".join(commands)
    return machine.succeed(f"printf '%s' '{text}' | nc -w 3 localhost 4030")


# The logs before this time (seconds) belong to an earlier start.
START = 0
machine.wait_for_unit("multi-user.target")

with subtest("first start with an empty data folder, and a solve"):
    first = up()
    healthy(first)
    print(machine.succeed("systemctl status pifinder --no-pager -n 0 | cat"))

with subtest("the main process writes to pifinder.log"):
    print(machine.succeed(f"grep MainProcess {LOG} | tail -5"))

with subtest("open each item of the main menu"):
    key("LNG_LEFT", 1)
    to_end("UP")
    items = []
    for _ in range(20):
        n = name(state())
        if n in items:
            break
        items.append(n)
        key("RIGHT", 2)
        print(n, "->", json.dumps(state())[:160])
        key("LNG_LEFT", 1)
        key("DOWN", 0.4)
    print("menu:", items)
    assert len(items) >= 4, items
    healthy(first)

with subtest("a second press at the end of a menu goes to the other end"):
    key("LNG_LEFT", 1)
    top = to_end("UP")
    key("UP", 0.3)
    bottom = name(state())
    assert [top, bottom] == [items[0], items[-1]], (top, bottom, items)
    time.sleep(3)
    assert to_end("DOWN") == bottom
    key("DOWN", 0.3)
    assert name(state()) == top, state()
    # After the hint is gone, a press shows it again and does not move.
    assert to_end("UP") == top
    time.sleep(3)
    key("UP", 0.3)
    assert name(state()) == top, state()
    healthy(first)

with subtest("catalog list, object details"):
    key("LNG_LEFT", 1)
    select("Objects")
    select("By Catalog")
    select("Messier")
    for _ in range(5):
        key("DOWN", 0.2)
    key("RIGHT", 2)
    print(json.dumps(state())[:300])
    healthy(first)

with subtest("brightness, screenshot and debug dump keys"):
    machine.succeed("find /home/pifinder/PiFinder_data -type f | sort > /tmp/before")
    for k in ("ALT_PLUS", "ALT_MINUS", "ALT_0", "ALT_LEFT"):
        key(k, 2)
    time.sleep(5)
    new = machine.succeed(
        "find /home/pifinder/PiFinder_data -type f | sort | comm -13 /tmp/before -"
    )
    print(new)
    assert "screenshots" in new, new
    healthy(first)

with subtest("GoTo from SkySafari (LX200)"):
    key("LNG_LEFT", 1)
    print(repr(lx200(":Sr05:35:17#", ":Sd-05*23:28#", ":MS#")))
    time.sleep(4)
    s = state()
    print(json.dumps(s)[:400])
    assert abs(s["object"]["ra"] - 83.46) < 0.1 and abs(s["object"]["dec"] + 5.40) < 0.1, s
    healthy(first)

with subtest("web page changes: GPS location, config reload"):
    machine.succeed(
        f"{CURL} -o /dev/null -X POST -d latitudeDecimal=50.9 -d longitudeDecimal=4.4"
        f" -d altitude=30 -d date=2026-12-22 -d time=20:00:00 -d gmt_date=2026-12-22"
        f" -d gmt_time=20:00:00 {URL}/gps/update"
    )
    machine.succeed(f"{CURL} -o /dev/null {URL}/equipment/set_active_instrument/0")
    time.sleep(3)
    loc = machine.succeed(f"curl -sf {URL}/api/location")
    print(loc)
    assert "50.9" in loc, loc
    healthy(first)

with subtest("the app stays up for 60 s"):
    time.sleep(60)
    healthy(first)
    machine.succeed(f"curl -sf {URL}/api/solution")

with subtest("systemctl stop leaves no process, then a normal start"):
    t = time.monotonic()
    machine.succeed("systemctl stop pifinder")
    print(f"stop took {time.monotonic() - t:.1f} s")
    left = machine.execute("pgrep -u pifinder -af PiFinder.main")[1]
    assert not left.strip(), left
    machine.fail("journalctl -u pifinder | grep -E 'timed out. Killing|SIGKILL'")
    machine.succeed(f"mv {LOG} /tmp/first.log")
    machine.succeed("systemctl start pifinder")
    START = int(machine.succeed("date +%s")) - 5
    second = up()
    print("second start", second)

with subtest("systemd starts the app again after a kill of the main process"):
    machine.succeed(f"kill -9 {second[2]}")
    machine.wait_until_succeeds(
        "test $(systemctl show pifinder -p NRestarts --value) = 1", timeout=60
    )
    third = up()
    print("after kill", third)
    count = machine.succeed("pgrep -u pifinder -fc PiFinder.main").strip()
    print("processes:", count)
    assert third[0] == "active" and third[2] != second[2], third

with subtest("api/stop ends all processes"):
    machine.succeed(f"{CURL} -o /dev/null -X POST {URL}/api/stop")
    machine.wait_until_fails("pgrep -u pifinder -f PiFinder.main", timeout=40)
    print(props(), machine.succeed("systemctl show pifinder -p Result -p ExecMainStatus"))
