# VM test of nixos/pkgs/camera-switch.nix with fake systems:
# - Each fake system has a kernel, an init, the specialisation/ folder and a
#   switch-to-configuration that runs the real generic-extlinux builder.
# - The base system boots imx462. Its specialisations boot imx296 and imx477.
#   There are two builds, A and B.
# - The test runs pifinder-switch-camera of the fake running system and reads
#   the system of the DEFAULT entry from /boot/extlinux/extlinux.conf.
#
# It covers a switch from the base system and from each specialisation, a
# profile that a rollback set to a specialisation, a base system that only
# the store knows, two builds in the profile and an unknown camera.
#
#   nix build -L .#checks.x86_64-linux.camera-switch
{ pkgs, ... }:
let
  baseCamera = "imx462";
  builder = import "${pkgs.path}/nixos/modules/system/boot/loader/generic-extlinux-compatible/extlinux-conf-builder.nix" {
    inherit pkgs;
    inherit (pkgs) lib;
  };

  # A fake system toplevel. specs maps a camera to its specialisation.
  mkSystem = { build, camera, isSpecialisation, specs ? { } }:
    let
      scripts = import ../../pkgs/camera-switch.nix {
        inherit pkgs baseCamera isSpecialisation;
        currentSystem = "/run/fake-system";
        reboot = "touch /run/fake-rebooted";
      };
      name = "fake-system-${build}-${camera}" + pkgs.lib.optionalString isSpecialisation "-spec";
    in
    pkgs.runCommand name { } ''
      mkdir -p $out/bin $out/sw/bin $out/specialisation
      echo "kernel ${build} ${camera}" > $out/kernel
      echo "initrd ${build} ${camera}" > $out/initrd
      echo "init ${build} ${camera}" > $out/init
      echo "${build}" > $out/nixos-version
      echo "camera=${camera}" > $out/kernel-params
      cat > $out/bin/switch-to-configuration <<EOF
      #!${pkgs.runtimeShell}
      set -e
      [ "\$1" = boot ]
      exec ${builder} -g 3 -t 0 -d /boot -c $out
      EOF
      chmod +x $out/bin/switch-to-configuration
      ln -s ${scripts.pifinder-switch-camera}/bin/pifinder-switch-camera $out/sw/bin/
      ln -s ${scripts.set-extlinux-default}/bin/set-extlinux-default $out/sw/bin/
      ${pkgs.lib.concatStrings (pkgs.lib.mapAttrsToList (cam: spec: ''
        ln -s ${spec} $out/specialisation/${cam}
      '') specs)}
    '';

  mkBuild = build:
    let
      specs = {
        imx296 = mkSystem { inherit build; camera = "imx296"; isSpecialisation = true; };
        imx477 = mkSystem { inherit build; camera = "imx477"; isSpecialisation = true; };
      };
    in
    {
      base = mkSystem { inherit build specs; camera = baseCamera; isSpecialisation = false; };
      inherit (specs) imx296 imx477;
    };

  a = mkBuild "a";
  b = mkBuild "b";
  # A specialisation with no base system in the store.
  orphan = mkSystem { build = "orphan"; camera = "imx296"; isSpecialisation = true; };
in
{
  name = "camera-switch";

  nodes.machine = {
    virtualisation.additionalPaths = [ a.base b.base orphan ];
  };

  testScript = ''
    import re

    A = {"base": "${a.base}", "imx296": "${a.imx296}", "imx477": "${a.imx477}"}
    B = {"base": "${b.base}", "imx296": "${b.imx296}", "imx477": "${b.imx477}"}
    ORPHAN = "${orphan}"
    PROFILE = "/nix/var/nix/profiles/system"

    def set_profile(path):
        machine.succeed(f"nix-env -p {PROFILE} --set {path}")

    def reset(*profile):
        machine.succeed(f"rm -rf {PROFILE} {PROFILE}-*-link /boot /run/fake-rebooted /var/lib/pifinder")
        machine.succeed("mkdir -p /boot")
        for path in profile:
            set_profile(path)

    def switch(running, camera):
        machine.succeed(f"ln -sfn {running} /run/fake-system")
        return machine.execute(f"{running}/sw/bin/pifinder-switch-camera {camera} 2>&1")

    def boot_system():
        conf = machine.succeed("cat /boot/extlinux/extlinux.conf")
        default = re.search(r"^DEFAULT (\S+)$", conf, re.M)
        assert default, conf
        entry = conf.split(f"LABEL {default.group(1)}\n", 1)[1]
        init = re.search(r"APPEND init=(\S+)/init", entry)
        assert init, conf
        return init.group(1)

    def check_switch(running, camera, expected):
        machine.succeed("rm -f /run/fake-rebooted")
        status, out = switch(running, camera)
        assert status == 0, out
        got = boot_system()
        assert got == expected, f"{camera} from {running}: boots {got}, expected {expected}\n{out}"
        machine.succeed("test -e /run/fake-rebooted")
        saved = machine.succeed("cat /var/lib/pifinder/camera-type").strip()
        assert saved == camera, saved

    def profile_target():
        return machine.succeed(f"readlink -f {PROFILE}").strip()

    machine.wait_for_unit("multi-user.target")

    with subtest("switch from the base system to each camera"):
        reset(A["base"])
        for camera, expected in [("imx296", A["imx296"]), ("imx477", A["imx477"]), ("imx462", A["base"])]:
            check_switch(A["base"], camera, expected)
        assert profile_target() == A["base"]

    with subtest("switch from each specialisation to each camera"):
        reset(A["base"])
        for running in ["imx296", "imx477"]:
            for camera, expected in [("imx296", A["imx296"]), ("imx477", A["imx477"]), ("imx462", A["base"])]:
                check_switch(A[running], camera, expected)
        assert profile_target() == A["base"]

    with subtest("a profile on a specialisation is set to the base system again"):
        reset(A["base"], A["imx296"])
        check_switch(A["imx296"], "imx477", A["imx477"])
        assert profile_target() == A["base"]
        conf = machine.succeed("cat /boot/extlinux/extlinux.conf")
        assert re.search(r"^LABEL nixos-3-imx296$", conf, re.M), conf
        reset(A["base"], A["imx296"])
        check_switch(A["imx296"], "imx462", A["base"])
        assert profile_target() == A["base"]

    with subtest("the base system is found in the store when no generation has it"):
        reset(A["imx296"])
        check_switch(A["imx296"], "imx462", A["base"])
        assert profile_target() == A["base"]

    with subtest("the switch keeps the build that runs"):
        reset(A["base"], B["base"])
        check_switch(A["imx296"], "imx477", A["imx477"])
        check_switch(A["imx477"], "imx462", A["base"])
        assert profile_target() == B["base"]

    with subtest("set-extlinux-default of a specialisation knows the base camera"):
        reset(A["base"])
        machine.succeed(f"{A['base']}/bin/switch-to-configuration boot")
        machine.succeed(f"{A['imx296']}/sw/bin/set-extlinux-default imx477")
        assert boot_system() == A["imx477"], boot_system()
        machine.succeed(f"{A['imx296']}/sw/bin/set-extlinux-default imx462")
        assert boot_system() == A["base"], boot_system()

    with subtest("an unknown camera fails and does not reboot"):
        reset(A["base"])
        machine.succeed(f"{A['base']}/bin/switch-to-configuration boot")
        before = machine.succeed("cat /boot/extlinux/extlinux.conf")
        status, out = switch(A["imx296"], "imx999")
        assert status != 0 and "Unknown camera" in out, out
        machine.fail("test -e /run/fake-rebooted")
        assert machine.succeed("cat /boot/extlinux/extlinux.conf") == before

    with subtest("a specialisation with no base system fails and does not reboot"):
        reset(ORPHAN)
        status, out = switch(ORPHAN, "imx462")
        assert status != 0 and "no base system found" in out, out
        machine.fail("test -e /run/fake-rebooted")
  '';
}
