# Sends telemetry recordings to a server (docs/adr/0064).
#
# With Telemetry > Save to > Server or Both, PiFinder gives each line of a
# recording to the socket of this rsyslog (python/PiFinder/telemetry_remote.py). rsyslog
# keeps the lines in memory until the server has them. It writes them to the
# card only when the memory queue is almost full, or when it stops with lines
# in the queue.
#
# The service runs only during a recording that goes to a server.
{ pkgs, ... }:
let
  # The web page "Tools" writes the address (python/PiFinder/telemetry_remote.py):
  # TELEMETRY_HOST and TELEMETRY_PORT.
  addressDir = "/var/lib/pifinder/telemetry";
  addressFile = "${addressDir}/server";
  rsyslog = import ./pkgs/rsyslog.nix { inherit pkgs; };
  # An action that sends to the server. It has its own queue of `size` messages,
  # and goes to the card above 80 % of that. At a stop, rsyslog has 1 second to
  # send the rest, then it saves it.
  forward = name: size: maxDisk: ''action(
      type="omfwd"
      target=`echo $TELEMETRY_HOST`
      port=`echo $TELEMETRY_PORT`
      protocol="tcp"
      TCP_Framing="octet-counted"
      template="RSYSLOG_SyslogProtocol23Format"
      keepAlive="on"
      action.resumeRetryCount="-1"
      action.resumeInterval="10"
      action.resumeIntervalMax="60"
      queue.type="LinkedList"
      queue.size="${toString size}"
      queue.highWatermark="${toString (size * 8 / 10)}"
      queue.lowWatermark="${toString (size * 2 / 10)}"
      queue.filename="unsent-${name}"
      queue.maxDiskSpace="${maxDisk}"
      queue.saveOnShutdown="on"
      queue.timeoutShutdown="1000"
      queue.timeoutActionCompletion="200"
    )'';
  conf = pkgs.writeText "telemetry-rsyslog.conf" ''
    global(
      workDirectory="/var/lib/pifinder-telemetry"
      maxMessageSize="64k"
      net.ipprotocol="ipv4-only"
    )
    module(load="imuxsock" SysSock.Use="off")
    input(
      type="imuxsock"
      Socket="/run/pifinder-telemetry/log.sock"
      UseSpecialParser="off"
      ParseHostname="on"
      RateLimit.Interval="0"
    )
    if $msgid == "image" then {
      ${forward "image" 1000 "2g"}
    } else {
      ${forward "event" 60000 "500m"}
    }
  '';
in
{
  systemd.tmpfiles.rules = [ "d ${addressDir} 0755 pifinder users -" ];

  systemd.services.pifinder-telemetry-log = {
    description = "Send PiFinder telemetry to a server";
    # PiFinder starts and stops it with the recording. When PiFinder stops, it
    # stops after PiFinder, which gives it the last lines.
    partOf = [ "pifinder.service" ];
    before = [ "pifinder.service" ];
    serviceConfig = {
      EnvironmentFile = addressFile;
      ExecStart = "${rsyslog}/bin/rsyslogd -n -i NONE -f ${conf}";
      # Not DynamicUser: that makes the state directory a symbolic link, and
      # rsyslog then never ends when it saves the queue.
      User = "pifinder";
      Group = "users";
      ProtectSystem = "strict";
      PrivateTmp = true;
      NoNewPrivileges = true;
      RuntimeDirectory = "pifinder-telemetry";
      StateDirectory = "pifinder-telemetry";
      Restart = "on-failure";
      TimeoutStopSec = 5;
      RestartSec = 10;
      Nice = 10;
      MemoryMax = "250M";
      ProtectHome = true;
    };
  };

  security.sudo.extraRules = [{
    users = [ "pifinder" ];
    commands = map (action: {
      command = "/run/current-system/sw/bin/systemctl ${action} --no-block pifinder-telemetry-log.service";
      options = [ "NOPASSWD" ];
    }) [ "start" "stop" "try-restart" ];
  }];
}
