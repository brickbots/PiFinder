# VM test of the SMB share and its login (ADR 0072).
#
#   nix build -L .#checks.x86_64-linux.file-share
{ ... }:
{
  name = "file-share";

  nodes = {
    device = {
      imports = [
        ../../first-password.nix
        ../../file-share.nix
      ];
      # As in nixos/hardware.nix.
      users.users.pifinder = {
        isNormalUser = true;
        initialPassword = "solveit";
      };
      systemd.tmpfiles.rules = [ "d /home/pifinder/PiFinder_data 0755 pifinder users -" ];
    };
    client = { pkgs, ... }: {
      environment.systemPackages = [ pkgs.samba ];
      environment.etc."samba/smb.conf".text = "[global]\n";
    };
  };

  testScript = ''
    import shlex

    FILE = "/var/lib/pifinder/login/password"


    def smb(login: str, command: str = "ls", share: str = "shared", options: str = ""):
        return client.execute(
            f"smbclient //device/{share} {options} {login} -c {shlex.quote(command)} 2>&1"
        )


    def user(password: str, name: str = "pifinder") -> str:
        return "-U " + shlex.quote(f"{name}%{password}")


    def accepts(password: str) -> bool:
        status, output = smb(user(password))
        assert status == 0 or "NT_STATUS_LOGON_FAILURE" in output, output
        return status == 0


    def share_loses(password: str) -> None:
        retry(lambda _: not accepts(password), timeout_seconds=30)


    def ready() -> None:
        device.wait_for_unit("multi-user.target")
        device.wait_for_open_port(445)


    start_all()
    ready()
    client.wait_until_succeeds("ping -c 1 device")
    client.succeed("echo list > /tmp/list.txt")

    with subtest("An updated device: the old default password"):
        assert accepts("solveit")

    with subtest("No access without the password"):
        for login in ["-N", "-N -U guest%", user("solveit", "someone"), user("wrong"), user("")]:
            for share in ["shared", "PiFinder_data"]:
                status, output = smb(login, share=share)
                assert status != 0, f"{login} on {share}: {output}"

    with subtest("A client can write and delete, also with signing and encryption"):
        for options in [
            "",
            "--option='client signing=required'",
            "--client-protection=encrypt",
        ]:
            status, output = smb(
                user("solveit"), "put /tmp/list.txt list.txt", options=options
            )
            assert status == 0, output
            owner = device.succeed("stat -c %U /home/pifinder/PiFinder_data/list.txt")
            assert owner.strip() == "pifinder"
            status, output = smb(user("solveit"), "del list.txt", options=options)
            assert status == 0, output
            device.fail("test -e /home/pifinder/PiFinder_data/list.txt")

    with subtest("The share list has one name, and the name of 3.1 works"):
        names = client.succeed(f"smbclient -L //device -g {user('solveit')} 2>/dev/null")
        assert "Disk|shared|" in names and "PiFinder_data" not in names, names
        assert smb(user("solveit"), share="PiFinder_data")[0] == 0

    with subtest("The extra data of a Mac or an iPhone makes no second file"):
        status, output = smb(
            user("solveit"),
            "put /tmp/list.txt list.txt; put /tmp/list.txt list.txt:extra; allinfo list.txt",
        )
        assert status == 0 and "extra" in output, output
        files = device.succeed("ls -A /home/pifinder/PiFinder_data").split()
        assert files == ["list.txt"], files

    with subtest("The web interface changes the password"):
        device.succeed("echo web-password | pifinder-set-password", f"truncate -s 0 {FILE}")
        assert accepts("web-password")
        assert not accepts("solveit")

    with subtest("A change over SSH: the old password stops, the web login gives the new one"):
        device.succeed("echo pifinder:ssh-password | chpasswd")
        share_loses("web-password")
        assert not accepts("ssh-password")
        device.fail("echo wrong | pifinder-share-password sync")
        assert not accepts("wrong")
        device.succeed("echo ssh-password | pifinder-share-password sync")
        assert accepts("ssh-password")

    with subtest("A restart keeps the password"):
        device.succeed("sync")
        device.shutdown()
        device.start()
        ready()
        assert accepts("ssh-password")

    with subtest("A new SD image: the random password"):
        device.succeed(f"rm {FILE}", "touch /var/lib/pifinder/password-provision", "sync")
        device.shutdown()
        device.start()
        ready()
        password = device.succeed(f"cat {FILE}").strip()
        retry(lambda _: accepts(password), timeout_seconds=30)
        assert not accepts("ssh-password")
        assert not accepts("solveit")
        device.fail(f"journalctl -b | grep -F -e {password}")
  '';
}
