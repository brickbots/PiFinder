# VM test of the password of the pifinder user (nixos/first-password.nix).
# - A device without the file password-provision (an update or a migration)
#   keeps its password.
# - With the file (a new SD image), the boot makes a random password before
#   SSH starts. The old default password does not work after that.
# - A power loss before the end gives the same password at the next boot.
# - The next boots keep a password that the user set.
#
#   nix build -L .#checks.x86_64-linux.first-password
{ ... }:
{
  name = "first-password";

  nodes.machine = { pkgs, ... }: {
    imports = [ ../../first-password.nix ];
    virtualisation.vlans = [ ];
    environment.systemPackages = [ pkgs.sshpass ];
    # As in nixos/hardware.nix and nixos/services.nix.
    users.users.pifinder = {
      isNormalUser = true;
      initialPassword = "solveit";
    };
    services.openssh = {
      enable = true;
      settings.PasswordAuthentication = true;
      # The test logs in with wrong passwords many times.
      settings.PerSourcePenalties = "no";
    };
  };

  testScript = ''
    import re
    import shlex

    FILE = "/var/lib/pifinder/login/password"
    MARKER = "/var/lib/pifinder/password-provision"

    def ready():
        machine.wait_for_unit("multi-user.target", timeout=1800)
        machine.wait_for_open_port(22, timeout=300)

    def reboot():
        machine.succeed("sync")
        machine.shutdown()
        machine.start()
        ready()

    def login(password):
        status, _ = machine.execute(
            f"sshpass -p {shlex.quote(password)} ssh -o StrictHostKeyChecking=no"
            " -o UserKnownHostsFile=/dev/null -o PubkeyAuthentication=no"
            " -o NumberOfPasswordPrompts=1 pifinder@localhost true"
        )
        return status == 0

    ready()

    with subtest("no password-provision file: the password stays"):
        assert login("solveit")
        machine.fail(f"test -e {FILE}")

    with subtest("a new SD image: a random password"):
        machine.succeed(f"touch {MARKER}")
        reboot()
        password = machine.succeed(f"cat {FILE}").strip()
        assert re.fullmatch(r"([a-hjkmnp-z2-9]{4}-){2}[a-hjkmnp-z2-9]{4}", password), "format"
        machine.fail(f"test -e {MARKER}")
        assert login(password)
        assert not login("solveit")

    with subtest("only the pifinder user reads the password"):
        assert machine.succeed(f"stat -c '%a %U' {FILE}").strip() == "600 pifinder"
        machine.succeed(f"su pifinder -c 'cat {FILE}'")
        machine.fail(f"su nobody -s /bin/sh -c 'cat {FILE}'")
        machine.fail(f"journalctl -b | grep -F -e {password}")

    with subtest("a power loss before the end keeps the password"):
        machine.succeed("echo pifinder:solveit | chpasswd", f"touch {MARKER}")
        reboot()
        assert machine.succeed(f"cat {FILE}").strip() == password
        assert login(password)

    with subtest("a password of the user stays"):
        machine.succeed("echo pifinder:my-own-password | chpasswd", f"truncate -s 0 {FILE}")
        reboot()
        assert login("my-own-password")
        assert not login(password)
        assert machine.succeed(f"cat {FILE}") == ""
  '';
}
