{ config, ... }:
{
  # ---------------------------------------------------------------------------
  # System clock from GPS and NTP (chrony)
  # ---------------------------------------------------------------------------
  # timesyncd only asks NTP servers, so in the field (no internet, AP mode) the
  # system clock of an RTC-less Pi 4 stays wrong. chrony also reads the GPS time
  # that gpsd writes to shared memory segment 0, and selects the better source
  # when NTP is reachable too. Enabling chrony disables timesyncd.
  #
  # Only the full system imports this module. The migration image has no gpsd
  # and keeps timesyncd (networking.nix), and device.nix waits for timesyncd.
  services.chrony = {
    enable = true;
    # The same pool servers as timesyncd (networking.nix).
    servers = config.services.timesyncd.servers;
    # The Pi 4 has no RTC to trim. This also permits rtcsync below.
    enableRTCTrimming = false;
    # At start, set the clock forward to the time of the drift file, which
    # chronyd writes on clean stop (and roughly hourly while running). A cold
    # boot then starts near the last recorded time, not at the build date.
    extraFlags = [ "-s" ];
    # Allow a step (>1 s) on the first 3 clock updates. chrony counts clock
    # updates, not wall time since boot, so this stays armed even if the first
    # GPS fix takes many minutes offline — while preventing a later receiver
    # glitch or leap-second hiccup from stepping the clock backward mid-session.
    makestep = {
      enable = true;
      threshold = 1;
      limit = 3;
    };
    extraConfig = ''
      # GPS time from gpsd, without a PPS signal. NMEA/UBX time arrives about
      # 0.1 s to 0.5 s late and jitters, so the large delay keeps a reachable
      # NTP server preferred.
      refclock SHM 0 refid GPS precision 1e-1 offset 0.0 delay 0.5
      # Secondary SHM slot for USB GPS receivers: uart3 (/dev/gpsuart) exists
      # on every Pi 4 and claims SHM 0 when gpsd starts with -n, so a hotplugged
      # USB GPS is allocated SHM 2. An unused slot stays at reach=0.
      refclock SHM 2 refid GPS2 precision 1e-1 offset 0.0 delay 0.5
      # Clears the kernel "unsynchronised" flag, so timedatectl shows
      # NTPSynchronized=yes, and keeps an RTC (Pi 5) in sync.
      rtcsync
    '';
  };
}
