{ pkgs }:

# Gaia deep-chart star catalog, catalog_version 3.0 (columnar), 453 MB.
# Delivered as a data pack (ADR 0040), outside the system closure.
# Format and build: docs/ax/catalog/gaia-star-catalog.md.
#
# Each magnitude band is a shard: a fixed-output derivation that fetches the
# band's tar.zst and unpacks it. Its store path depends only on its name and
# hash, so a nixpkgs update changes no shard, and a band whose files do not
# change keeps its store path. A shard name has no catalog version, so the
# differ (ADR 0036) finds the old band of the same name as the patch base.
# Each shard is below 256 MiB, so the delta updater can patch a changed band
# instead of a full download. `hash` is the NAR hash of the unpacked band
# directory (`nix hash path mag_XX_YY`).
#
# The result is a small directory of links to the shards plus metadata.json.
# The pack service installs it into /nix/var/nix/profiles/packs/gaia-stars.
# The unpack runs on the builder; a device substitutes the finished paths
# from the pack cache.
let
  formatVersion = 3;
  baseUrl = "https://files.miker.be/public/pifinder/gaia_stars_v3";

  bands = {
    mag_00_06 = {
      hash = "sha256-SC9Xchl4OR2QaRv0lmizYriWVv6HndVdEga8UeSVOKM=";
      narSize = 3264088;
    };
    mag_06_09 = {
      hash = "sha256-TYV6mR75Fo/03ZEzGhbOW0r9+f6Tk5IWv9V3MSWOr9U=";
      narSize = 3751432;
    };
    mag_09_12 = {
      hash = "sha256-99E4iSC1zK87fXAgxAln7kBw+L2SQJp+xf4xGn5s+L4=";
      narSize = 11905024;
    };
    mag_12_14 = {
      hash = "sha256-cHjgD87lULdyAktp6KQwn9ZtkQi9tSYfHxoQA7wo9sw=";
      narSize = 44206048;
    };
    mag_14_16 = {
      hash = "sha256-OgaOVJ82LLYf40UiFqSwV1F9mRXNC1Id7HKwdfjM7RA=";
      narSize = 186588640;
    };
    mag_16_17 = {
      hash = "sha256-xJ8FELNBNDOvFlZN1WMLUgI977YbP8QmZba99OkGffw=";
      narSize = 203616168;
    };
  };

  # The NAR hash, like the bands (`nix hash path metadata.json`).
  metadataInfo = {
    hash = "sha256-j9rBP/LcyuS2nAR8CRDR+1duj+NpvX19b/TL7GLHCeI=";
    narSize = 1248;
  };

  shard =
    band: info:
    pkgs.fetchurl {
      name = "gaia-stars-${band}";
      url = "${baseUrl}/${band}.tar.zst";
      inherit (info) hash;
      recursiveHash = true;
      downloadToTemp = true;
      nativeBuildInputs = [ pkgs.zstd ];
      postFetch = ''
        unpackDir="$TMPDIR/unpack"
        mkdir "$unpackDir"
        tar --zstd -xf "$downloadedFile" -C "$unpackDir"
        mv "$unpackDir/${band}" "$out"
      '';
    };

  metadata = pkgs.fetchurl {
    name = "gaia-stars-metadata";
    url = "${baseUrl}/metadata.json";
    inherit (metadataInfo) hash;
    recursiveHash = true;
  };

  bandDrvs = pkgs.lib.mapAttrs shard bands;

  shards =
    pkgs.lib.mapAttrs' (band: drv: pkgs.lib.nameValuePair "gaia-stars-${band}" drv) bandDrvs
    // {
      gaia-stars-metadata = metadata;
    };

  shardInfo =
    pkgs.lib.mapAttrs' (
      band: info:
      pkgs.lib.nameValuePair "gaia-stars-${band}" {
        narHash = info.hash;
        inherit (info) narSize;
      }
    ) bands
    // {
      gaia-stars-metadata = {
        narHash = metadataInfo.hash;
        inherit (metadataInfo) narSize;
      };
    };

  totalNarSize = pkgs.lib.foldl' (sum: info: sum + info.narSize) 0 (
    builtins.attrValues shardInfo
  );
in
(pkgs.linkFarm "pifinder-gaia-stars" (
  [
    {
      name = "metadata.json";
      path = metadata;
    }
  ]
  ++ pkgs.lib.mapAttrsToList (band: drv: {
    name = band;
    path = drv;
  }) bandDrvs
)).overrideAttrs (_: {
  passthru = {
    inherit shards shardInfo formatVersion;
    packName = "gaia-stars";
    bytes = totalNarSize;
    narSize = totalNarSize;
  };
})
