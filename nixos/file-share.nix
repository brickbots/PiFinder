# The SMB share of PiFinder_data. Each client logs in as the pifinder user
# with the login password (ADR 0072). There is no guest access.
# Test: nix build -L .#checks.x86_64-linux.file-share
{ pkgs, ... }:
let
  inherit (import ./pkgs/share-password.nix { inherit pkgs; })
    pifinder-set-password
    pifinder-share-password
    ;
  dataShare = {
    path = "/home/pifinder/PiFinder_data";
    "read only" = "no";
    "guest ok" = "no";
    "valid users" = "pifinder";
  };
in
{
  environment.systemPackages = [
    pifinder-set-password
    pifinder-share-password
  ];

  services.samba = {
    enable = true;
    openFirewall = true;
    settings = {
      global = {
        workgroup = "WORKGROUP";
        security = "user";
        # An unknown user gets an error, so Windows, macOS and phones ask for a
        # name and a password. With a guest login, Windows 11 refuses the share
        # and does not ask.
        "map to guest" = "never";
        # The Apple extensions of SMB. Without them, the Files app on iOS can
        # open the share as read-only, and macOS writes ._ files next to the
        # files of the user.
        "vfs objects" = "catia fruit streams_xattr";
        "fruit:metadata" = "stream";
        "fruit:nfs_aces" = "no";
      };
      # The same name as in software 2.x.
      shared = dataShare // {
        browseable = "yes";
      };
      # The name in software 3.1, for the drives that users connected.
      PiFinder_data = dataShare // {
        browseable = "no";
      };
    };
  };

  systemd.services.pifinder-share-password = {
    description = "Give the SMB share the login password";
    after = [ "pifinder-first-password.service" ];
    before = [ "samba-smbd.service" ];
    wantedBy = [ "multi-user.target" ];
    # Each change of /etc/shadow starts it.
    unitConfig.StartLimitIntervalSec = 0;
    serviceConfig = {
      Type = "oneshot";
      ExecStart = "${pifinder-share-password}/bin/pifinder-share-password check";
    };
  };

  # A password change over SSH (passwd) does not go through
  # pifinder-set-password.
  systemd.paths.pifinder-share-password = {
    description = "Watch for a change of the login password";
    wantedBy = [ "multi-user.target" ];
    pathConfig.PathChanged = "/etc/shadow";
  };

  # Advertise the share over mDNS, so that it appears in the "Network" view of
  # Finder and Nautilus. Samba does not publish an _smb._tcp record itself.
  services.avahi.extraServiceFiles.smb = ''
    <?xml version="1.0" standalone='no'?>
    <!DOCTYPE service-group SYSTEM "avahi-service.dtd">
    <service-group>
      <name replace-wildcards="yes">%h</name>
      <service>
        <type>_smb._tcp</type>
        <port>445</port>
      </service>
    </service-group>
  '';
}
