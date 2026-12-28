{ pkgs, manifestFile }:

# A data pack (ADR 0040) from its shard list.
#
# manifestFile comes from python/scripts/make_pack_shards.py. Each shard is a
# fixed-output derivation that fetches its tar.zst and unpacks it. Its store
# path depends only on its name and its hash, so a shard whose files do not
# change keeps its store path. Its name stays the same from one version to
# the next, so the differ (ADR 0036) can patch a changed shard from the old
# one. Each shard is below 256 MiB, the patch window. `hash` is the NAR hash
# of the unpacked shard.
#
# The pack joins the shards into one folder tree. The unpack runs on the
# builder; a device only substitutes the finished paths.
let
  manifest = builtins.fromJSON (builtins.readFile manifestFile);

  shard =
    name: info:
    pkgs.fetchurl {
      inherit name;
      url = "${manifest.base_url}/${info.file}";
      hash = info.hash;
      recursiveHash = true;
      downloadToTemp = true;
      nativeBuildInputs = [ pkgs.zstd ];
      postFetch = ''
        mkdir "$out"
        tar --zstd -xf "$downloadedFile" -C "$out"
      '';
    };

  shards = pkgs.lib.mapAttrs shard manifest.shards;
  # Per shard the NAR hash and the NAR size. The adoption on a migrated
  # card compares its own files with these values, and with those of the
  # earlier versions of the shard.
  shardInfo = pkgs.lib.mapAttrs (name: info: {
    narHash = info.hash;
    narSize = info.nar_size;
    # The store path depends only on the name and the hash.
    earlier = map (old: {
      storePath = (shard name (old // { file = "earlier"; })).outPath;
      narHash = old.hash;
      narSize = old.nar_size;
    }) (info.earlier or [ ]);
  }) manifest.shards;
  bytes = pkgs.lib.foldl' (sum: info: sum + info.bytes) 0 (
    builtins.attrValues manifest.shards
  );
in
import ./mk-data-pack.nix {
  inherit pkgs shards shardInfo bytes;
  packName = manifest.pack;
  formatVersion = manifest.format_version;
  paths = builtins.attrValues shards;
}
