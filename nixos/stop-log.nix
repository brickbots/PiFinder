# A record on the SD card of each shutdown and restart.
#
# The journal is in RAM to spare the card, so after a restart nothing shows why
# the system stopped. This service writes one text file when the system stops:
# power-off or restart, the requests that the app noted
# (PiFinder/stop_request.py) and the end of the journal. A loss of power writes
# no record.
#
# The records are stop-1.txt (newest) to stop-5.txt. The names have no time,
# because the Pi has no RTC and can start with an old clock. They are not
# diagnostics records (ADR 0038): a normal shutdown must not push out the
# record of a fault.
{ pkgs, ... }:
let
  stop-log = pkgs.writeShellApplication {
    name = "pifinder-stop-log";
    runtimeInputs = with pkgs; [ coreutils gawk systemd ];
    # No errexit: a step that fails must not stop the next ones.
    bashOptions = [ "nounset" ];
    text = ''
      DIR=/var/lib/pifinder/stop-logs
      REQUESTS=/run/pifinder/stop-requests
      KEEP=5

      TARGET=$(systemctl list-jobs --no-legend --plain 2>/dev/null \
        | awk '$2 ~ /^(poweroff|reboot|halt|kexec|soft-reboot)\.target$/ { print $2; exit }')
      # Only this service stops, for example in an update of the services.
      [ -n "$TARGET" ] || exit 0

      mkdir -p "$DIR" || exit 0
      {
        echo "PiFinder stop record"
        echo "Type:       $TARGET"
        echo "Time (UTC): $(date -u '+%Y-%m-%d %H:%M:%S')"
        echo "Up for:     $(cut -d' ' -f1 /proc/uptime) s"
        echo "System:     $(readlink -f /run/current-system)"
        echo
        echo "== Requests from the PiFinder software =="
        cat "$REQUESTS" 2>/dev/null || echo "none"
        echo
        echo "== Journal: last 400 lines =="
        journalctl -b --no-pager -o short-monotonic -n 400 2>&1
      } > "$DIR/new.tmp"
      for ((i = KEEP - 1; i >= 1; i--)); do
        [ -e "$DIR/stop-$i.txt" ] && mv -f "$DIR/stop-$i.txt" "$DIR/stop-$((i + 1)).txt"
      done
      mv -f "$DIR/new.tmp" "$DIR/stop-1.txt"
      sync -f "$DIR/stop-1.txt"
      exit 0
    '';
  };
in
{
  systemd.services.pifinder-stop-log = {
    description = "Save a record of the shutdown or restart";
    wantedBy = [ "multi-user.target" ];
    # A stop runs in the reverse order: the record is written after the app
    # stops, so it has the last lines of the app.
    before = [ "pifinder.service" ];
    serviceConfig = {
      Type = "oneshot";
      RemainAfterExit = true;
      ExecStart = "${pkgs.coreutils}/bin/true";
      ExecStop = "${stop-log}/bin/pifinder-stop-log";
      TimeoutStopSec = 20;
    };
  };
}
