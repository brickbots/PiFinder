# VM test of nixos/stop-log.nix:
# - A restart and a power-off each write a record with the type, the requests
#   that the app noted and the journal. The record is there after the boot.
# - stop-1.txt is the newest record. The 5 newest stay.
# - A stop of the service alone writes no record.
#
#   nix build -L .#checks.x86_64-linux.stop-log
{ pkgs, ... }:
let
  # stop_request.py needs only the Python standard library.
  note = pkgs.writeShellScriptBin "note" ''
    cd ${../../../python}
    exec ${pkgs.python3}/bin/python3 -B -c \
      'import sys; from PiFinder import stop_request; stop_request.note(sys.argv[1])' "$1"
  '';
in
{
  name = "stop-log";
  globalTimeout = 600;

  nodes.machine = {
    imports = [ ../../stop-log.nix ];
    services.journald.settings.Journal.Storage = "volatile";
    users.users.pifinder = { isNormalUser = true; group = "users"; };
    systemd.tmpfiles.rules = [ "d /run/pifinder 0755 pifinder users -" ];
    environment.systemPackages = [ note ];
    # It stands in for the app and writes a last line when it stops.
    systemd.services.pifinder = {
      wantedBy = [ "multi-user.target" ];
      serviceConfig = {
        ExecStart = "${pkgs.coreutils}/bin/sleep infinity";
        ExecStop = "${pkgs.coreutils}/bin/echo the-app-stops";
      };
    };
  };

  testScript = ''
    DIR = "/var/lib/pifinder/stop-logs"

    machine.start(allow_reboot=True)
    machine.wait_for_unit("multi-user.target")

    with subtest("a stop of the service alone writes no record"):
        machine.succeed("systemctl restart pifinder-stop-log")
        machine.fail(f"ls {DIR}/stop-1.txt")

    with subtest("a restart writes a record with the request"):
        machine.succeed("runuser -u pifinder -- note 'test menu'")
        machine.succeed("echo marker-one > /dev/kmsg")
        machine.reboot()
        machine.wait_for_unit("multi-user.target")
        text = machine.succeed(f"cat {DIR}/stop-1.txt")
        print(text[:600])
        assert "reboot.target" in text
        assert "after boot: test menu" in text
        assert "marker-one" in text
        assert "the-app-stops" in text

    with subtest("a power-off without a request says so"):
        for i in range(5):
            machine.shutdown()
            machine.start()
            machine.wait_for_unit("multi-user.target")
        text = machine.succeed(f"cat {DIR}/stop-1.txt")
        assert "poweroff.target" in text
        assert "software ==\nnone" in text
        assert machine.succeed(f"ls {DIR}").split() == [f"stop-{n}.txt" for n in range(1, 6)]
        assert "test menu" not in machine.succeed(f"cat {DIR}/stop-5.txt")
  '';
}
