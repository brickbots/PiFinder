# arp-conflict

Tests `nixos/networkmanager-patch.nix`. Another device claims the IPv4 address
of the PiFinder two times in 10 seconds. The PiFinder must keep its route to the
local network, and a client must still reach it.

    nix build -L .#checks.x86_64-linux.arp-conflict
