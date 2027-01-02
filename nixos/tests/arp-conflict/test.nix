# VM test of an address conflict on the local network. The server gives the
# PiFinder an address with DHCP, then sends ARP packets that claim the same
# address for a different MAC address.
#
#   nix build -L .#checks.x86_64-linux.arp-conflict
{ pkgs, ... }:
let
  claimAddress = pkgs.writers.writePython3 "claim-address" { } ''
    import socket
    import sys

    BROADCAST = b"\xff" * 6
    OTHER_MAC = bytes.fromhex("020000000099")
    ARP_ETHERTYPE = bytes.fromhex("0806")
    # Ethernet, IPv4, address lengths 6 and 4, reply.
    ARP_REPLY = bytes.fromhex("0001080006040002")

    address = socket.inet_aton(sys.argv[1])
    packet = BROADCAST + OTHER_MAC + ARP_ETHERTYPE + ARP_REPLY
    packet += OTHER_MAC + address + BROADCAST + address
    with socket.socket(socket.AF_PACKET, socket.SOCK_RAW) as link:
        link.bind(("eth1", 0))
        link.send(packet.ljust(60, b"\0"))
  '';
in
{
  name = "arp-conflict";

  nodes = {
    server = { lib, ... }: {
      networking = {
        useDHCP = false;
        firewall.enable = false;
        interfaces = lib.mkForce { };
      };
      systemd.network = {
        enable = true;
        networks."10-lan" = {
          matchConfig.Name = "eth1";
          address = [ "192.168.5.1/24" ];
        };
      };
      services.dnsmasq = {
        enable = true;
        settings = {
          interface = "eth1";
          bind-dynamic = true;
          port = 0;
          dhcp-range = [ "192.168.5.50,192.168.5.99,24h" ];
          dhcp-option = [ "3,192.168.5.1" ];
        };
      };
    };

    device = { lib, ... }: {
      imports = [ ../../networkmanager-patch.nix ];
      networking = {
        useDHCP = false;
        firewall.enable = false;
        interfaces = lib.mkForce { };
        networkmanager = {
          enable = true;
          plugins = lib.mkForce [ ];
          unmanaged = [ "interface-name:eth0" ];
          logLevel = "TRACE";
        };
      };
    };
  };

  testScript = ''
    def local_route() -> str:
        return device.succeed("ip -4 route show 192.168.5.0/24 dev eth1").strip()


    start_all()
    server.wait_for_unit("dnsmasq.service")
    device.wait_until_succeeds("ip -4 route show dev eth1 | grep '^192.168.5.0/24'", timeout=90)
    address = device.succeed(
        "ip -4 -o addr show dev eth1 | awk '{print $4}' | cut -d/ -f1"
    ).strip()
    # NetworkManager starts to defend the address after the first commit.
    device.wait_until_succeeds(
        "journalctl -b -u NetworkManager | grep 'start announcing'", timeout=60
    )

    with subtest("The route stays after two claims in 10 seconds"):
        server.succeed("${claimAddress} " + address)
        device.sleep(2)
        server.succeed("${claimAddress} " + address)
        # The claims must reach NetworkManager, or the test shows nothing.
        device.wait_until_succeeds(
            "journalctl -b -u NetworkManager"
            " | grep -cE 'acd.*(defended from|conflict for).*02:00:00:00:00:99'"
            " | grep -qx 2",
            timeout=20,
        )
        device.sleep(3)
        assert local_route(), "NetworkManager removed the route to the local network"

    with subtest("The server reaches the device"):
        server.succeed(f"ping -c 3 -W 2 {address}")
  '';
}
