# NetworkManager with the upstream fix e676f2458 ("l3cfg: update the ACD defend
# type of already configured addresses").
#
# Without the fix, two ARP packets from another device that claim the IPv4
# address of the PiFinder within 10 seconds make NetworkManager remove the
# route to the local network. The connection stays "connected", but the web
# interface, SSH and SkySafari do not work over IPv4.
#
# Remove this file and the patch when the NetworkManager in nixpkgs has the fix.
# Versions 1.56.0 and 1.58.1 do not have it.
# Test: nix build -L .#checks.x86_64-linux.arp-conflict
{ lib, pkgs, ... }:
{
  networking.networkmanager.package = lib.mkDefault (
    pkgs.networkmanager.overrideAttrs (old: {
      patches = (old.patches or [ ]) ++ [ ./patches/networkmanager-acd-defend.patch ];
    })
  );
}
