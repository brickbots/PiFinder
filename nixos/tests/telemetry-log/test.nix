# VM test of the telemetry upload (nixos/telemetry.nix and
# nixos/telemetry-server.nix):
# - The service runs only during a recording (a RemoteSession).
# - Lines and an image that PiFinder sends while the server is off arrive when
#   it is on, in order and complete. They also survive a restart of the service
#   of the PiFinder.
#
#   nix build -L .#checks.x86_64-linux.telemetry-log
{ pkgs, ... }:
let
  # telemetry_remote.py needs only the Python standard library.
  python = pkgs.writeShellScriptBin "pifinder-python" ''
    cd ${../../../python}
    exec ${pkgs.python3}/bin/python3 -B "$@"
  '';
  send = pkgs.writeText "send.py" ''
    import sys, time
    from pathlib import Path
    from PiFinder.telemetry_remote import PNG_END, RemoteSession
    first, session = int(sys.argv[1]), RemoteSession("20260101_000000")
    if first == 0:
        # A stop of PiFinder without the end of the recording.
        session.close = lambda: None
    session.writelines('{"n": %d}\n' % n for n in range(first, first + 2000))
    image = session.image_dir / "img_1.000.png"
    image.write_bytes(bytes(range(256)) * 1000 + PNG_END)
    session.add_image(image)
    end = time.monotonic() + 30
    while session.busy and time.monotonic() < end:
        session.flush()
        time.sleep(0.01)
    assert not session.busy
    session.close()
  '';
in
{
  name = "telemetry-log";
  # A crash at start must fail the test soon.
  globalTimeout = 300;

  nodes.server = { lib, ... }: {
    imports = [ ../../telemetry-server.nix ];
    users.users.dev.isNormalUser = true;
    environment.systemPackages = [ python ];
    services.pifinder-telemetry-server = { enable = true; user = "dev"; network = "192.168.1.0/24"; };
    # The test starts it.
    systemd.services.pifinder-telemetry-server.wantedBy = lib.mkForce [ ];
  };

  nodes.device = {
    imports = [ ../../telemetry.nix ];
    users.users.pifinder.isNormalUser = true;
    environment.systemPackages = [ python ];
    # It stands in for the app.
    systemd.services.pifinder.serviceConfig.ExecStart = "${pkgs.coreutils}/bin/sleep infinity";
  };

  testScript = ''
    start_all()
    server.wait_for_unit("multi-user.target")
    device.wait_for_unit("multi-user.target")
    device.fail("systemctl is-active pifinder-telemetry-log")

    def save(address):
        device.succeed(
            "su pifinder -c \"pifinder-python -c 'from PiFinder import telemetry_remote as t;"
            f" assert t.set_server_address(\\\"{address}\\\")'\""
        )

    def send(first):
        device.succeed(f"su pifinder -c 'PYTHONPATH=. pifinder-python ${send} {first}'")

    def stopped_within(seconds):
        device.wait_until_succeeds(
            "systemctl show -P ActiveState pifinder-telemetry-log | grep -qxE 'inactive|failed'",
            timeout=seconds,
        )
        # A stop at the time limit gives the result "timeout".
        result = device.succeed("systemctl show -P Result pifinder-telemetry-log").strip()
        assert result == "success", result

    save("server")
    device.fail("systemctl is-active pifinder-telemetry-log")
    device.succeed("systemctl start pifinder")
    send(0)
    print(device.succeed("systemctl show -p MemoryCurrent pifinder-telemetry-log"))
    # The server is off. The lines go to the card when PiFinder stops.
    device.succeed("systemctl stop pifinder")
    stopped_within(6)
    device.succeed("ls /var/lib/pifinder-telemetry | grep unsent-event")

    server.succeed("systemctl start pifinder-telemetry-server")
    server.wait_for_open_port(5140)
    # The next recording sends them too.
    device.succeed("systemctl start pifinder")
    send(2000)
    stopped_within(6)
    folder = server.wait_until_succeeds(
        "ls -d /var/lib/pifinder-telemetry/device-*/20260101_000000", timeout=120
    ).strip()
    server.wait_until_succeeds(f"test $(wc -l < {folder}/session.jsonl) -ge 4000", timeout=120)
    server.wait_until_succeeds(f"test $(wc -l < {folder}/images.jsonl) -ge 18", timeout=60)
    server.succeed(
        f"sort -t: -k2 -n {folder}/session.jsonl > /tmp/got",
        "for n in $(seq 0 3999); do echo \"{\\\"n\\\": $n}\"; done > /tmp/want",
        "diff /tmp/got /tmp/want",
    )
    print(server.succeed(f"su dev -c 'pifinder-python -m PiFinder.telemetry_remote {folder}'"))
    server.succeed(f"test $(stat -c %s {folder}/img_1.000.png) = 256008")

    # A name that is not a name writes nothing.
    device.succeed(
        "echo '<134>1 2026-01-01T00:00:00Z .. pifinder-telemetry 1_1 event - x' > /dev/tcp/$(getent ahostsv4 server | head -1 | cut -d' ' -f1)/5140"
    )
    save("")
    server.fail("test -e /var/lib/1_1")
  '';
}
