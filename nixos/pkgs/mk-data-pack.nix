# Shared builder for PiFinder data packs (ADR 0040).
#
# Every data pack — whether joined from sharded folder trees (`paths`, via
# symlinkJoin) or mounted as named entries (`links`, e.g. gaia-stars) — goes
# through this builder so all packs share the exact same store-path naming,
# `.pifinder-pack.json` format stamp, and `passthru` contract expected by
# `nixos/packs.nix`.
{
  pkgs,
  packName,
  formatVersion,
  shards,
  shardInfo,
  name ? "pifinder-${packName}",
  bytes ? null,
  paths ? null,
  links ? null,
}:
assert (paths != null) != (links != null);
let
  totalNarSize = pkgs.lib.foldl' (sum: info: sum + info.narSize) 0 (
    builtins.attrValues shardInfo
  );
  totalBytes = if bytes != null then bytes else totalNarSize;
  metaJson = builtins.toJSON {
    name = packName;
    inherit formatVersion;
  };
  passthru = {
    inherit shards shardInfo packName formatVersion;
    bytes = totalBytes;
    narSize = totalNarSize;
  };
in
if paths != null then
  pkgs.symlinkJoin {
    inherit name paths passthru;
    postBuild = ''
      cat > "$out/.pifinder-pack.json" <<'EOF'
      ${metaJson}
      EOF
    '';
  }
else
  pkgs.runCommand name { inherit passthru; } ''
    mkdir -p "$out"
    ${pkgs.lib.concatMapStringsSep "\n" (link: ''
      mkdir -p "$out/$(dirname ${pkgs.lib.escapeShellArg link.name})"
      ln -s ${pkgs.lib.escapeShellArg "${link.path}"} "$out/"${pkgs.lib.escapeShellArg link.name}
    '') links}
    cat > "$out/.pifinder-pack.json" <<'EOF'
    ${metaJson}
    EOF
  ''
