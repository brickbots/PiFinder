# VM test of the data packs on the device (ADR 0040, nixos/packs.nix and
# python/PiFinder/pack_service.py):
# - The pack list names the pack, but the pack is not in the store.
# - A migrated card adopts the shard whose kept files match, deletes those
#   files and downloads only the other shard and the pack. The files are
#   readable through the profile. After the install, the old folder is gone.
# - A system with a new pack version updates the pack. The old version stays
#   while a kept system generation lists it.
# - "Delete" removes the profile and deletes the pack and its shards.
# - "Delete" and "Download" come from the pifinder user, as from the app.
#   Without the cache, "Download" fails with the error "offline".
#
# The node "cache" serves two versions of a small test pack with nix-serve.
# No step needs the internet.
#
#   nix build -L .#checks.x86_64-linux.packs
#
# pkgs needs nixos/libcamera-overlay.nix.
{ pkgs, pifinderEnv }:
let
  inherit (pkgs) lib;

  # A test key. It signs only the test cache.
  publicKey = "packs-test-1:RP0lQSod/e8Jbpc/7Vbj+KWRNdidlOvR4ka18Ro/fAU=";
  secretKey = pkgs.writeText "packs-test.sec"
    "packs-test-1:fx5X35umxRpWEB0eiuwt4OflL/v/Os4oSIFuBRtp0ZJE/SVBKh397wlulz/tVuP4pZE12J2U69HiRrXxGj98BQ==";

  # A fixed-output shard with one file, like nixos/pkgs/data-pack.nix. The
  # NAR hash and size come from `nix hash path` and `nix-store --dump`.
  shard = name: file: content: narHash: pkgs.runCommand name {
    outputHashMode = "recursive";
    outputHashAlgo = "sha256";
    outputHash = narHash;
    passthru = { inherit narHash; narSize = 464; };
  } ''
    mkdir -p $out/0
    printf '%s' '${content}' > $out/0/${file}
  '';

  shardA1 = shard "catalog-images-0-0" "M20_POSS.jpg" "a1" "sha256-GzJMJ0VKs6g0oX/VSOI4tWjkpY9LXqDwvr0ZUiDeuyk=";
  shardA2 = shard "catalog-images-0-0" "M20_POSS.jpg" "a2" "sha256-G0xQZX3IAR8CyhBWsH3S8yUkeIZmnuNlYkjpVjIYHig=";
  shardB = shard "catalog-images-0-2" "M10_POSS.jpg" "b1" "sha256-5kmqA97ZKlyn5NA7BB9MD2bqV8bY15XiYnhq/xbo58A=";
  shardC = shard "catalog-images-0-3" "M30_POSS.jpg" "c1" "sha256-ILP18PgWsyflZDfEbg7kMfXdcLmGvZJCJbqdnPS69bk=";
  # An earlier version of shard 0-3. It is not in the cache of the test.
  shardC0 = shard "catalog-images-0-3" "M30_POSS.jpg" "c0" "sha256-maCUKFR1H3sFp8eeZZAisLFM+20EtWGs4435xcdR9xA=";

  mkPack = version: shards: import ../../pkgs/mk-data-pack.nix {
    inherit pkgs shards;
    name = "pifinder-catalog-images-${version}";
    packName = "catalog-images";
    formatVersion = 1;
    shardInfo = lib.mapAttrs (_: s: { inherit (s) narHash narSize; }) shards // {
      catalog-images-0-3 = {
        inherit (shardC) narHash narSize;
        earlier = [ { storePath = shardC0.outPath; inherit (shardC0) narHash narSize; } ];
      };
    };
    bytes = 6;
    paths = builtins.attrValues shards;
  };
  packV1 = mkPack "v1" { catalog-images-0-0 = shardA1; catalog-images-0-2 = shardB; catalog-images-0-3 = shardC; };
  packV2 = mkPack "v2" { catalog-images-0-0 = shardA2; catalog-images-0-2 = shardB; catalog-images-0-3 = shardC; };

  # The app and its Python as on the device, so each module that the pack
  # service loads is there.
  pythonSrc = "${import ../../pkgs/pifinder-src.nix { inherit pkgs; }}/python";
  # data_packs.request_selection as the app calls it.
  packRequest = pkgs.writeShellScriptBin "pack-request" ''
    cd ${pythonSrc}
    exec ${pifinderEnv}/bin/python -c '
    import sys
    from PiFinder import data_packs
    sys.exit(0 if data_packs.request_selection(sys.argv[1], sys.argv[2] == "on") else 1)
    ' "$@"
  '';
  storePath = drv: builtins.unsafeDiscardStringContext "${drv}";
in
{
  name = "packs";

  nodes.cache = {
    services.nix-serve = {
      enable = true;
      # The default nix-serve of NixOS 26.11 does not start: Nix/Config.pm is
      # missing.
      package = pkgs.nix-serve-ng;
      secretKeyFile = "${secretKey}";
      openFirewall = true;
    };
    # Both versions in the store of the cache.
    system.extraDependencies = [ packV1 packV2 ];
  };

  nodes.pi = { config, ... }: {
    imports = [ ../../packs.nix ];
    options.pifinder.deltaUrl = lib.mkOption { default = ""; };
    config = {
      _module.args.pifinderPythonEnv = pifinderEnv;
      pifinder.packs.catalog-images.package = packV1;
      specialisation.v2.configuration.pifinder.packs.catalog-images.package = lib.mkForce packV2;
      systemd.services.pifinder-packs.serviceConfig.WorkingDirectory = lib.mkForce "${pythonSrc}";
      # The store of this VM is an overlay, so the adoption cannot make a
      # reflink from /home. A PiFinder has both on one btrfs file system.
      systemd.services.pifinder-packs.environment.PIFINDER_ADOPT_COPY = "1";
      # The test starts the service itself.
      systemd.services.pifinder-packs.wantedBy = lib.mkForce [ ];
      # The test cache is the pack cache. Its URL also goes to the service,
      # which asks it for the narinfos of the packs.
      pifinder.packCache = { url = "http://cache:5000"; inherit publicKey; };
      nix.settings = {
        # Only the test cache: the VM has no internet.
        substituters = lib.mkForce [ "http://cache:5000" ];
        trusted-public-keys = lib.mkForce [ publicKey ];
        experimental-features = [ "nix-command" ];
        connect-timeout = 3;
        download-attempts = 1;
      };
      # A store with only the closure of this system. The store of the host
      # would show the test packs as files.
      virtualisation.mountHostNixStore = false;
      virtualisation.useNixStoreImage = true;
      virtualisation.writableStore = true;
      # The service keeps 512 MiB free; a tmpfs upper layer is too small.
      virtualisation.writableStoreUseTmpfs = false;
      environment.systemPackages = [ packRequest ];
      users.users.pifinder = {
        isNormalUser = true;
        group = "users";
      };
      systemd.tmpfiles.rules = [ "d /run/pifinder 0755 pifinder users -" ];
      virtualisation.diskSize = 2048;
    };
  };

  testScript = ''
    import json

    V1 = "${storePath packV1}"
    V2 = "${storePath packV2}"
    A1 = "${storePath shardA1}"
    A2 = "${storePath shardA2}"
    B = "${storePath shardB}"
    C = "${storePath shardC}"
    C0 = "${storePath shardC0}"
    PROFILE = "/nix/var/nix/profiles/packs/catalog-images"

    def status():
        raw = pi.succeed("cat /run/pifinder/packs-status.json")
        return json.loads(raw)["catalog-images"]

    def request(on):
        pi.succeed(f"su pifinder -c 'pack-request catalog-images {on}'")

    def valid(path):
        return pi.execute(f"nix-store --check-validity {path}")[0] == 0

    def run_service():
        pi.succeed("systemctl start pifinder-packs.service")
        pi.wait_until_succeeds(
            "test \"$(systemctl is-active pifinder-packs.service || true)\" = inactive",
            timeout=60,
        )

    def wait_state(state):
        try:
            pi.wait_until_succeeds(
                "test \"$(${pkgs.jq}/bin/jq -r '.\"catalog-images\".state' "
                f"/run/pifinder/packs-status.json)\" = {state}",
                timeout=60,
            )
        except Exception:
            print(pi.execute("cat /run/pifinder/packs-status.json")[1])
            print(pi.execute("journalctl -u pifinder-packs --no-pager")[1])
            print(pi.execute("cat /run/pifinder/packs-nix.log")[1])
            raise

    start_all()
    cache.wait_for_unit("nix-serve.service")
    cache.wait_for_open_port(5000)
    pi.wait_for_unit("multi-user.target")

    with subtest("the list names the pack, which is not in the store"):
        listed = json.loads(pi.succeed("cat /etc/pifinder/packs.json"))["packs"][0]
        assert listed["storePath"] == V1, listed
        assert [s["name"] for s in listed["shards"]] == ["catalog-images-0-0", "catalog-images-0-2", "catalog-images-0-3"]
        assert [e["storePath"] for e in listed["shards"][2]["earlier"]] == [C0], listed
        assert not valid(V1)
        pi.succeed(
            "systemctl show pifinder-packs -p Environment"
            " | grep -q PIFINDER_PACK_CACHE=http://cache:5000"
        )
        pi.fail("systemctl list-unit-files pifinder-packs.timer | grep -q pifinder-packs.timer")
        run_service()
        assert status()["state"] == "off", status()

    with subtest("a migrated card adopts its kept images, then downloads the rest"):
        # M20 has the bytes of shard 0-0. M10 has other bytes than shard
        # 0-2, so that shard downloads. M30 has the bytes of the earlier
        # version of shard 0-3: that version is adopted, and the listed one
        # downloads.
        pi.succeed(
            "su pifinder -c 'mkdir -p ~/PiFinder_data/catalog_images/0"
            " && cd ~/PiFinder_data/catalog_images/0"
            " && printf a1 > M20_POSS.jpg && printf bX > M10_POSS.jpg && printf c0 > M30_POSS.jpg"
            " && printf s > M20_SDSS.jpg'"
        )
        run_service()
        wait_state("installed")
        assert pi.succeed(f"readlink -f {PROFILE}").strip() == V1
        assert pi.succeed(f"cat {PROFILE}/0/M20_POSS.jpg") == "a1"
        assert pi.succeed(f"cat {PROFILE}/0/M10_POSS.jpg") == "b1"
        assert pi.succeed(f"cat {PROFILE}/0/M30_POSS.jpg") == "c1"
        pi.succeed(f"nix-store --verify-path {A1}")
        # The adopted shard has no signature; the downloaded one has one.
        def signatures(path):
            info = json.loads(pi.succeed(f"nix path-info --json {path}"))
            entry = info[0] if isinstance(info, list) else next(iter(info.values()))
            return entry.get("signatures") or []
        assert signatures(A1) == [], signatures(A1)
        assert signatures(B) != [], signatures(B)
        # The installed pack holds all the images that the app reads, so the
        # old folder is gone, also the M10 file that differs and the SDSS file.
        pi.fail("test -e /home/pifinder/PiFinder_data/catalog_images")
        done = json.loads(pi.succeed("cat /var/lib/pifinder/packs-adopted.json"))
        assert done == {"catalog-images": {"adopted": 2, "shards": 3}}, done
        selection = json.loads(pi.succeed("cat /var/lib/pifinder/pack-selection.json"))
        assert selection == {"catalog-images": True}, selection
        # The installed pack refers to the shard, so its adoption root is gone.
        # The adopted earlier version is not in use any more, so it is deleted.
        pi.fail("test -e /nix/var/nix/gcroots/pifinder-packs/catalog-images-0-0")
        pi.fail("test -L /nix/var/nix/gcroots/pifinder-packs/catalog-images-0-3")
        pi.fail(f"test -e {C0}")

    with subtest("a system with a new pack version updates the pack"):
        # A test VM has no system profile. On a PiFinder, the generation of
        # the system before the update is kept.
        pi.succeed("nix-env -p /nix/var/nix/profiles/system --set $(readlink -f /run/booted-system)")
        pi.succeed("/run/current-system/specialisation/v2/bin/switch-to-configuration test")
        run_service()
        wait_state("installed")
        assert pi.succeed(f"readlink -f {PROFILE}").strip() == V2
        assert pi.succeed(f"cat {PROFILE}/0/M20_POSS.jpg") == "a2"
        # The kept system generation lists v1, so a rollback finds it.
        assert valid(V1)
        gens = pi.succeed("ls /nix/var/nix/profiles/packs").split()
        assert "catalog-images-1-link" in gens, gens

    with subtest("Delete removes the profile and deletes the pack and its shards"):
        request("off")
        wait_state("off")
        pi.fail(f"test -e {PROFILE}")
        pi.succeed("test -z \"$(ls /nix/var/nix/profiles/packs)\"")
        for path in [V1, V2, A1, A2, B, C]:
            assert not valid(path), path
            pi.fail(f"test -e {path}")

    with subtest("without the cache, Download fails with the error offline"):
        cache.shutdown()
        request("on")
        wait_state("failed")
        assert status()["error"] == "offline", status()
        pi.fail(f"test -e {PROFILE}")
  '';
}
