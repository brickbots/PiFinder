# rsyslog with the file, socket and network parts only. The nixpkgs
# build also has the database and message bus clients: 560 MiB with its
# dependencies.
{ pkgs }:
pkgs.rsyslog.override {
  # libfastjson uses libm but does not link it. The nixpkgs build works because
  # a database client loads libm first. Without this, rsyslogd crashes at start.
  libfastjson = pkgs.libfastjson.overrideAttrs (old: {
    env = (old.env or { }) // { NIX_LDFLAGS = "--no-as-needed -lm"; };
  });
  withKrb5 = false;
  withSystemd = false;
  withJemalloc = false;
  withMysql = false;
  withPostgres = false;
  withDbi = false;
  withNetSnmp = false;
  withCurl = false;
  withGnutls = false;
  withGcrypt = false;
  withLognorm = false;
  withMaxminddb = false;
  withOpenssl = false;
  withRelp = false;
  withLogging = false;
  withNet = false;
  withRdkafka = false;
  withMongo = false;
  withCzmq = false;
  withRabbitmq = false;
  withHiredis = false;
}
