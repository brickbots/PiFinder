# VM test of the full app: python -m PiFinder.main as a systemd service with
# fake hardware, the debug camera and a headless display. The fake sys_utils
# does no reboot, shutdown or WiFi change, and its login accepts any password.
# - The app starts with an empty data folder, solves and writes its log.
# - Each main menu item, a catalog list and an object page open.
# - A second press at the end of a menu goes to the other end.
# - The brightness, screenshot and debug dump keys work.
# - A GoTo from SkySafari (LX200) opens the target.
# - The web page sets the location and loads the config again.
# - The service stops with no process left, and starts again.
# - systemd starts the app again after a kill of the main process.
# - /api/stop ends all processes.
# After each step the main process is the same one, and the log has no
# traceback. The comet download logs an error, because the VM has no internet.
#
# No workflow runs this test.
#
#   nix build -L .#checks.x86_64-linux.app-smoke
#
# pkgs needs nixos/libcamera-overlay.nix.
{ pkgs, pifinderEnv }:
let
  cedar-detect = import ../../pkgs/cedar-detect.nix { inherit pkgs; };
  pifinder-src = import ../../pkgs/pifinder-src.nix { inherit pkgs; };
in
{
  name = "app-smoke";

  nodes.machine = { lib, ... }: {
    virtualisation.memorySize = 4096;
    virtualisation.cores = 4;

    users.users.pifinder = {
      isNormalUser = true;
      home = "/home/pifinder";
    };

    # The same data folder and source link as nixos/services.nix.
    system.activationScripts.pifinder-home = lib.stringAfter [ "users" ] ''
      mkdir -p /home/pifinder/PiFinder_data
      chown pifinder:users /home/pifinder/PiFinder_data
      ln -sfT ${pifinder-src} /home/pifinder/PiFinder
    '';

    systemd.services.cedar-detect = {
      wantedBy = [ "multi-user.target" ];
      serviceConfig = {
        User = "pifinder";
        ExecStart = "${cedar-detect}/bin/cedar-detect-server --port 50551";
        Restart = "on-failure";
      };
    };

    systemd.services.pifinder = {
      after = [ "cedar-detect.service" ];
      wants = [ "cedar-detect.service" ];
      wantedBy = [ "multi-user.target" ];
      environment = {
        PIFINDER_HOME = "/home/pifinder/PiFinder";
        PIFINDER_DATA = "/home/pifinder/PiFinder_data";
        PIFINDER_USE_FAKE_SYS_UTILS = "1";
        PYTHONPATH = "${pkgs.libcamera}/lib/python3.13/site-packages";
        GI_TYPELIB_PATH = lib.makeSearchPath "lib/girepository-1.0" [
          pkgs.networkmanager
          pkgs.glib.out
          pkgs.gobject-introspection
        ];
      };
      serviceConfig = {
        Type = "notify";
        TimeoutStartSec = 300;
        User = "pifinder";
        Group = "users";
        WorkingDirectory = "/home/pifinder/PiFinder/python";
        ExecStart = "${pifinderEnv}/bin/python -m PiFinder.main -fh --camera debug --keyboard none --display headless";
        AmbientCapabilities = "CAP_NET_BIND_SERVICE";
        Restart = "on-failure";
        RestartSec = 5;
      };
    };
  };

  testScript = builtins.readFile ./test_script.py;
}
