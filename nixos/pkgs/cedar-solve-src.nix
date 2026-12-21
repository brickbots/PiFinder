# The cedar-solve source, at the revision that python/uv.lock holds.
#
# uv2nix gets a git dependency with builtins.fetchGit and no hash, so each
# evaluation without a Nix fetcher cache needs GitHub. This source has a hash:
# an evaluation needs no network, and Nix downloads the source only when it
# builds cedar-solve.
#
# A new revision: change it in python/pyproject.toml, run `uv lock` in the dev
# shell, set `hash` to "" and build. The error message gives the new hash.
{ pkgs, lib ? pkgs.lib }:
let
  lock = builtins.fromTOML (builtins.readFile ../../python/uv.lock);
  package = lib.findFirst (p: p.name == "cedar-solve")
    (throw "python/uv.lock has no cedar-solve package") lock.package;
  # source.git is "https://github.com/OWNER/REPO?rev=REV#REV".
  url = lib.head (lib.splitString "?" package.source.git);
  rev = lib.last (lib.splitString "#" package.source.git);
in
pkgs.fetchzip {
  # The name holds the revision. With a new revision and the hash of the old
  # one, Nix does not find the old source in the store, and the hash check
  # fails.
  name = "cedar-solve-${rev}-source";
  url = "${url}/archive/${rev}.tar.gz";
  hash = "sha256-ARUMRGGqUWugpGBUyPiNy3cPFhG+zXQCgIf1hI/FmRM=";
}
