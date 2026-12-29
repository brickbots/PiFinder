# packs

Tests the data packs on the device (ADR 0040, `nixos/packs.nix`,
`python/PiFinder/pack_service.py`):

- A migrated card adopts the shards that match its kept catalog images and
  downloads only the rest.
- A new pack version replaces the old one.
- "Delete" and "Download" work from the app user. Without the cache,
  "Download" fails with "offline".

A second VM serves a small test pack, so the test needs no internet.

    nix build -L .#checks.x86_64-linux.packs
