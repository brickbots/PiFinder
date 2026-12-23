# Receives the telemetry of PiFinders with rsyslog, on the computer of a
# developer (docs/adr/0064). Each session is one directory, with the same
# session.jsonl as on the card of the PiFinder:
#
#   /var/lib/pifinder-telemetry/<device>/<session>/session.jsonl
#
# There is no encryption and no password: only for your own network.
{ config, lib, pkgs, ... }:
let
  cfg = config.services.pifinder-telemetry-server;
  directory = "/var/lib/pifinder-telemetry";
  file = name: ''string="${directory}/%hostname%/%procid%/${name}.jsonl"'';
  conf = pkgs.writeText "pifinder-telemetry-server.conf" ''
    global(workDirectory="${directory}" maxMessageSize="64k")
    module(load="imtcp" keepAlive="on")
    input(type="imtcp" port="${toString cfg.port}")
    template(name="line" type="string" string="%msg%\n")
    template(name="events" type="string" ${file "session"})
    template(name="images" type="string" ${file "images"})
    # The names of the device and the session become directories.
    if $app-name == "pifinder-telemetry"
      and re_match($hostname, "^[A-Za-z0-9][A-Za-z0-9.-]*\$")
      and re_match($procid, "^[0-9]+_[0-9]+\$") then {
      if $msgid == "image" then
        action(type="omfile" dynaFile="images" template="line")
      else
        action(type="omfile" dynaFile="events" template="line")
    }
  '';
in
{
  options.services.pifinder-telemetry-server = {
    enable = lib.mkEnableOption "the receiver of PiFinder telemetry";
    port = lib.mkOption {
      type = lib.types.port;
      default = 5140;
    };
    network = lib.mkOption {
      type = lib.types.str;
      example = "192.168.1.0/24";
      description = "The IPv4 network that can use the port.";
    };
    user = lib.mkOption {
      type = lib.types.str;
      description = "The user that owns the files.";
    };
  };

  config = lib.mkIf cfg.enable {
    networking.firewall.extraCommands = ''
      iptables -A nixos-fw -p tcp -s ${cfg.network} --dport ${toString cfg.port} -j nixos-fw-accept
    '';
    systemd.services.pifinder-telemetry-server = {
      description = "Receive PiFinder telemetry";
      wantedBy = [ "multi-user.target" ];
      serviceConfig = {
        ExecStart = "${pkgs.rsyslog}/bin/rsyslogd -n -i NONE -f ${conf}";
        User = cfg.user;
        StateDirectory = "pifinder-telemetry";
        Restart = "on-failure";
        ProtectSystem = "strict";
        ProtectHome = true;
        PrivateTmp = true;
        NoNewPrivileges = true;
      };
    };
  };
}
