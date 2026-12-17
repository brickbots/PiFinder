# VM test of nixos_migration_init.sh, the script that a Pi OS device runs
# from the migration initramfs. The script runs in a chroot with busybox, on
# a second disk with a small Pi OS card: a FAT partition and an ext4 root.
#
# The test stops the script at a set command and then stops the VM without
# a clean shutdown, which is a power loss for the card. The script runs
# again after the start of the VM and must finish the migration with each
# file of PiFinder_data and each setting in place.
#
#   nix build -L .#checks.x86_64-linux.migration-init
#
# What the test does not cover: the Pi OS versions of the tools
# (btrfs-progs 5.10, busybox 1.30) and the firmware of the Pi. The
# migration-e2e test has these.
{ pkgs, ... }:
let
  initScript = ../../../python/scripts/nixos_migration_init.sh;

  disk = "/dev/vdb";
  state = "/var/lib/card-test";
  passwordHash = "$6$testsalt$Zm9vYmFyYmF6cXV1eGZvb2JhcmJhenF1dXhmb29iYXJiYXpxdXV4Zm9vYmFyYmF6";

  # Tools that the initramfs takes from Pi OS, and the busybox applets that
  # the test can stop at.
  storeTools = {
    btrfs = "${pkgs.btrfs-progs}/bin/btrfs";
    btrfs-convert = "${pkgs.btrfs-progs}/bin/btrfs-convert";
    gcp = "${pkgs.coreutils}/bin/cp";
    zstd = "${pkgs.zstd}/bin/zstd";
    "mkfs.vfat" = "${pkgs.dosfstools}/bin/mkfs.vfat";
    sfdisk = "${pkgs.util-linux}/bin/sfdisk";
    e2fsck = "${pkgs.e2fsprogs}/bin/e2fsck";
    resize2fs = "${pkgs.e2fsprogs}/bin/resize2fs";
  };
  hookedApplets = [ "rm" "mv" "cp" "tar" "chown" ];

  # Each tool in the chroot goes through this script. The test writes a
  # pattern for the command line into a file in /hold:
  #   stop-before  stop before the command
  #   stop-after   run the command, then stop
  #   partial      do a part of the work of the command, then stop
  #   fail-on      the command fails with code 8 (for e2fsck: an error that it did not correct)
  # With /hold/sync-first the data goes to the card before the stop.
  hook = pkgs.writeText "hook" ''
    #!/bin/busybox sh
    tool=$1
    real=$2
    shift 2
    line="$tool $*"
    run() {
        if [ "$real" = applet ]; then
            /bin/busybox "$tool" "$@"
        else
            "$real" "$@"
        fi
    }
    match() {
        [ -f "/hold/$1" ] || return 1
        # shellcheck disable=SC2254
        case "$line" in
            $(/bin/busybox cat "/hold/$1")) return 0 ;;
        esac
        return 1
    }
    hang() {
        if [ -e /hold/sync-first ]; then
            /bin/busybox sleep 2
            /bin/busybox sync
        fi
        echo "$line" > /hold/reached
        exec /bin/busybox sleep 1000000
    }
    match stop-before && hang
    match fail-on && exit 8
    if match partial; then
        case "$tool" in
            gcp)
                for last in "$@"; do :; done
                /bin/busybox mkdir -p "''${last}catalog_images"
                echo partial > "''${last}catalog_images/PARTIAL-COPY"
                echo partial > "''${last}PARTIAL-COPY"
                ;;
            zstd)
                run "$@" | /bin/busybox head -c 20000000
                ;;
        esac
        hang
    fi
    run "$@"
    rc=$?
    match stop-after && hang
    exit $rc
  '';

  wrapper = tool: real: ''
    printf '#!/bin/busybox sh\nexec /bin/busybox sh /hook %s %s "$@"\n' '${tool}' '${real}' > "$R/bin/${tool}"
  '';

  # The chroot of the initramfs, in /run. /hold is the directory that the
  # test and the tools in the chroot share.
  prepareInitroot = pkgs.writeShellScriptBin "prepare-initroot" ''
    set -euo pipefail
    R=/run/initroot
    rm -rf "$R"
    mkdir -p "$R"/{bin,proc,sys,dev,tmp,mnt,nix/store,hold,wifi-staged} /run/hold
    cp ${pkgs.busybox}/bin/busybox "$R/bin/busybox"
    cp ${initScript} "$R/init"
    cp ${hook} "$R/hook"
    cp ${state}/migration_meta "$R/migration_meta"
    cp ${state}/HomeNet.nmconnection "$R/wifi-staged/"

    ${pkgs.lib.concatStrings (pkgs.lib.mapAttrsToList wrapper storeTools)}
    ${pkgs.lib.concatMapStrings (tool: wrapper tool "applet") hookedApplets}

    # The stand-ins do not return, as the real commands do not.
    printf '#!/bin/busybox sh\necho "reboot $*" > /hold/rebooted\nexec /bin/busybox sleep 1000000\n' > "$R/bin/reboot"
    printf '#!/bin/busybox sh\necho shell > /hold/shell\nexec /bin/busybox sleep 1000000\n' > "$R/bin/sh"
    # The display server: each line that the script sends goes to a file.
    printf '#!/bin/busybox sh\nexec /bin/busybox cat >> /hold/display.log\n' > "$R/bin/migration_progress"
    chmod +x "$R"/bin/*

    for applet in $("$R/bin/busybox" --list); do
      [ -e "$R/bin/$applet" ] || ln -s busybox "$R/bin/$applet"
    done
  '';

  # Runs the init as process 1 of its own process namespace, with its own
  # mounts. The stop of the unit removes each process and each mount.
  initRunner = pkgs.writeShellScript "init-runner" ''
    R=/run/initroot
    ${pkgs.util-linux}/bin/mount --bind /nix/store "$R/nix/store"
    ${pkgs.util-linux}/bin/mount --bind /run/hold "$R/hold"
    ${pkgs.coreutils}/bin/env -i PATH=/sbin:/usr/sbin:/bin:/usr/bin \
      MIGRATION_BOOT_DEV=${disk}1 MIGRATION_ROOT_DEV=${disk}2 MIGRATION_SD_DEV=${disk} \
      ${pkgs.util-linux}/bin/unshare --pid --fork -- \
      ${pkgs.coreutils}/bin/chroot "$R" /bin/busybox sh /init >> /run/hold/init.log 2>&1 < /dev/null
    echo $? > /run/hold/exited
  '';

  runInit = pkgs.writeShellScriptBin "run-init" ''
    set -euo pipefail
    stop-init
    rm -f /run/hold/{reached,rebooted,shell,exited}
    systemd-run --unit=migration-init --collect --quiet \
      -p KillSignal=SIGKILL \
      ${pkgs.util-linux}/bin/unshare --mount -- ${initRunner}
  '';

  stopInit = pkgs.writeShellScriptBin "stop-init" ''
    systemctl stop migration-init 2>/dev/null || true
    systemctl reset-failed migration-init 2>/dev/null || true
    udevadm settle
  '';

  # A Pi OS card: the FAT with the migration staged, and an ext4 root of
  # 1 GiB on a 3 GiB disk with user data, settings and the tarball.
  makeCard = pkgs.writeShellScriptBin "make-card" ''
    set -euo pipefail
    stop-init
    rm -rf /run/hold
    mkdir -p /run/hold
    umount /mnt/card /mnt/fat 2>/dev/null || true
    wipefs -q -a ${disk}2 ${disk}1 2>/dev/null || true
    wipefs -q -a ${disk}
    printf 'label: dos\n, 256M, c\n, 1G, 83\n' | sfdisk -q ${disk}
    udevadm settle
    dd if=/dev/zero of=${disk}2 bs=1M count=1 status=none
    mkfs.vfat -F 32 -n bootfs ${disk}1 > /dev/null
    mkfs.ext4 -q -F -L rootfs ${disk}2

    rm -rf ${state}
    mkdir -p ${state} /mnt/card /mnt/fat
    mount ${disk}2 /mnt/card
    cd /mnt/card
    mkdir -p etc/ssh etc/hostapd etc/wpa_supplicant etc/NetworkManager/system-connections \
      home/pifinder/.ssh home/pifinder/PiFinder/python home/other usr/bin var/log \
      home/pifinder/PiFinder_data/catalog_images home/pifinder/PiFinder_data/.hidden

    # Settings.
    printf 'pifinder-test \n' > etc/hostname
    printf 'root:*:19000:0:99999:7:::\npifinder:%s:19000:0:99999:7:::\n' '${passwordHash}' > etc/shadow
    ssh-keygen -q -t ed25519 -N "" -f etc/ssh/ssh_host_ed25519_key
    ssh-keygen -q -t rsa -b 2048 -N "" -f etc/ssh/ssh_host_rsa_key
    printf 'interface=wlan0\nssid=PiFinderTest\nchannel=7\n' > etc/hostapd/hostapd.conf
    printf 'country=BE\nnetwork={\n\tssid="HomeNet"\n\tpsk="Sterren#2024"\n\tscan_ssid=1\n}\n' \
      > etc/wpa_supplicant/wpa_supplicant.conf
    printf '[connection]\nid=Old\ntype=wifi\n' > etc/NetworkManager/system-connections/Old.nmconnection
    printf 'ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAItestkey user@test\n' > home/pifinder/.ssh/authorized_keys
    cp -a etc/ssh ${state}/ssh

    # User data.
    D=home/pifinder/PiFinder_data
    head -c 1M /dev/urandom > $D/observations.db
    echo '{"menu": 1}' > $D/config.json
    echo hidden > $D/.hidden/file
    echo space > "$D/a file with spaces.txt"
    head -c 64M /dev/urandom > $D/catalog_images/big.bin
    for i in $(seq 300); do
      head -c 4096 /dev/urandom > $D/catalog_images/img$i.jpg
    done
    ln -s observations.db $D/link
    (cd $D && find . -type f -print0 | sort -z | xargs -0 sha256sum) > ${state}/data.sha256

    # Pi OS files that must go.
    echo apt > usr/bin/apt
    echo x > .hidden-root
    echo x > home/other/file
    echo x > home/pifinder/.bashrc
    echo x > home/pifinder/PiFinder/python/main.py
    echo x > var/log/syslog

    # The tarball: boot/ is for the firmware partition, rootfs/ is the root.
    T=${state}/tar
    mkdir -p $T/boot/overlays $T/rootfs/boot/extlinux $T/rootfs/nix/store/aaaa-test/bin \
      $T/rootfs/nix/store/bbbb-bulk $T/rootfs/nix/var/nix/db $T/rootfs/etc \
      $T/rootfs/home/pifinder $T/rootfs/var/lib/pifinder
    echo "enable_uart=1" > $T/boot/config.txt
    head -c 2M /dev/urandom > $T/boot/u-boot-rpi4.bin
    echo dtbo > $T/boot/overlays/test.dtbo
    echo "LABEL nixos" > $T/rootfs/boot/extlinux/extlinux.conf
    echo hello > $T/rootfs/nix/store/aaaa-test/bin/hello
    head -c 48M /dev/urandom > $T/rootfs/nix/store/bbbb-bulk/blob
    echo db > $T/rootfs/nix/var/nix/db/db.sqlite
    echo "ID=nixos" > $T/rootfs/etc/os-release
    echo x > $T/rootfs/home/pifinder/.from-tarball
    echo x > $T/rootfs/var/lib/pifinder/.keep
    echo x > $T/rootfs/.dot-in-root
    TARBALL=home/pifinder/pifinder-nixos-migration.tar.zst
    tar --sort=name --owner=1000 --group=100 -C $T -cf - boot rootfs | zstd -q -1 > $TARBALL
    (cd $T && find . -type f -print0 | sort -z | xargs -0 sha256sum) > ${state}/tar.sha256
    rm -rf $T

    printf 'TARBALL_PATH=/%s\nTARBALL_SIZE=%s\nTARBALL_SHA256=%s\nPIFINDER_DATA_PATH=/home/pifinder/PiFinder_data\nDISPLAY_CLASS=DeviceWrapper\nDISPLAY_RESOLUTION=128x128\n' \
      "$TARBALL" "$(stat -c %s $TARBALL)" "$(sha256sum $TARBALL | cut -d' ' -f1)" > ${state}/migration_meta
    printf '[connection]\nid=HomeNet\ntype=wifi\n' > ${state}/HomeNet.nmconnection
    cd /
    umount /mnt/card

    # The firmware partition, as nixos_migration.sh leaves it.
    mount ${disk}1 /mnt/fat
    printf 'dtparam=spi=on\ndtoverlay=imx290,clock-frequency=74250000\n\n[all]\n' > /mnt/fat/config.txt.premigration
    cp /mnt/fat/config.txt.premigration /mnt/fat/config.txt
    printf '\n[all]\ninitramfs initramfs-migration.gz followkernel\n' >> /mnt/fat/config.txt
    echo "console=serial0 root=PARTUUID=x rootfstype=ext4" > /mnt/fat/cmdline.txt
    head -c 1M /dev/urandom > /mnt/fat/kernel8.img
    echo initramfs > /mnt/fat/initramfs-migration.gz
    : > /mnt/fat/nixos_migration
    umount /mnt/fat
    sync
    prepare-initroot
  '';

  # The card after a complete migration.
  verifyCard = pkgs.writeShellScriptBin "verify-card" ''
    set -euo pipefail
    stop-init
    die() { echo "verify-card: $*" >&2; exit 1; }
    [ "$(blkid -o value -s TYPE ${disk}2)" = btrfs ] || die "partition 2 is not btrfs"
    [ "$(blkid -o value -s LABEL ${disk}2)" = PIFINDER_SD ] || die "the label of partition 2 is not PIFINDER_SD"
    [ "$(blkid -o value -s TYPE ${disk}1)" = vfat ] || die "partition 1 is not FAT"
    [ "$(blkid -o value -s LABEL ${disk}1)" = FIRMWARE ] || die "the label of partition 1 is not FIRMWARE"
    # Partition 2 has the remainder of the 3 GiB disk.
    [ "$(blockdev --getsize64 ${disk}2)" -gt $((2600 * 1024 * 1024)) ] || die "partition 2 did not grow"

    mkdir -p /mnt/card /mnt/fat
    umount /mnt/card /mnt/fat 2>/dev/null || true
    mount -o ro ${disk}2 /mnt/card
    mount -o ro ${disk}1 /mnt/fat
    trap 'umount /mnt/card /mnt/fat' EXIT
    C=/mnt/card
    D=$C/home/pifinder/PiFinder_data

    # User data: a subvolume with each file, and no other file.
    btrfs subvolume show $D > /dev/null || die "PiFinder_data is not a subvolume"
    [ "$(df --output=size -B1 $C | tail -n 1)" -gt $((2600 * 1024 * 1024)) ] || die "the btrfs did not grow"
    (cd $D && sha256sum --quiet -c ${state}/data.sha256) || die "a file of PiFinder_data is not correct"
    (cd $D && find . -type f | sort) > /tmp/data.found
    { sed 's/^[0-9a-f]*  //' ${state}/data.sha256; echo ./hostname; echo ./ap_name; } | sort > /tmp/data.expected
    diff /tmp/data.expected /tmp/data.found || die "PiFinder_data has other files"
    [ "$(readlink $D/link)" = observations.db ] || die "the symlink is gone"
    [ "$(stat -c %u:%g $D/observations.db)" = 1000:100 ] || die "wrong owner of the user data"
    [ ! -e $C/home/pifinder/PiFinder_data.subvol ] || die "PiFinder_data.subvol is still there"

    # Settings.
    [ "$(cat $D/hostname)" = pifinder-test ] || die "hostname: $(cat $D/hostname)"
    [ "$(cat $D/ap_name)" = PiFinderTest ] || die "ap_name: $(cat $D/ap_name)"
    N=$C/etc/NetworkManager/system-connections
    for f in HomeNet Old; do
      [ "$(stat -c %a:%u $N/$f.nmconnection)" = 600:0 ] || die "keyfile $f: wrong mode or owner, or not there"
    done
    W=$C/var/lib/pifinder/migrated-wifi
    grep -q 'psk="Sterren#2024"' $W/wpa_supplicant.conf || die "wpa_supplicant.conf was not kept"
    grep -q '^ssid=PiFinderTest' $W/hostapd.conf || die "hostapd.conf was not kept"
    [ -e $W/complete ] || die "the kept WiFi files are not marked complete"
    M=$C/var/lib/pifinder/migrated
    [ "$(cat $M/password-hash)" = '${passwordHash}' ] || die "the password hash was not kept"
    [ "$(stat -c %a:%u $M)" = 700:0 ] || die "wrong mode or owner of the migrated directory"
    for k in ssh_host_ed25519_key ssh_host_ed25519_key.pub ssh_host_rsa_key ssh_host_rsa_key.pub; do
      cmp -s ${state}/ssh/$k $M/ssh/$k || die "the SSH host key $k was not kept"
    done
    [ "$(stat -c %a $M/ssh/ssh_host_ed25519_key)" = 600 ] || die "wrong mode of the SSH host key"
    A=$C/home/pifinder/.ssh/authorized_keys
    grep -q 'user@test' $A || die "authorized_keys was not kept"
    [ "$(stat -c %a:%u:%g $A)" = 600:1000:100 ] || die "wrong mode or owner of authorized_keys"
    [ "$(cat $C/var/lib/pifinder/camera-type)" = imx462 ] || die "camera-type is not imx462"

    # The new system: each file of the tarball.
    sed -n 's|  \./rootfs/|  |p' ${state}/tar.sha256 > /tmp/rootfs.sha256
    (cd $C && sha256sum --quiet -c /tmp/rootfs.sha256) || die "a file of the new root is not correct"
    [ "$(stat -c %u:%g $C/nix/store/bbbb-bulk/blob)" = 0:0 ] || die "the store is not owned by root"
    sed -n 's|  \./boot/|  |p' ${state}/tar.sha256 > /tmp/boot.sha256
    (cd /mnt/fat && sha256sum --quiet -c /tmp/boot.sha256) || die "a file of the firmware partition is not correct"

    # Nothing of Pi OS and nothing of the migration is left.
    for gone in usr .hidden-root home/other home/pifinder/.bashrc home/pifinder/PiFinder var/log \
        etc/shadow etc/hostname .migration-state .fw-staging .migration.tar.zst rootfs \
        home/pifinder/pifinder-nixos-migration.tar.zst; do
      [ ! -e "$C/$gone" ] || die "$gone is still on the root"
    done
    for gone in nixos_migration kernel8.img initramfs-migration.gz config.txt.premigration cmdline.txt; do
      [ ! -e "/mnt/fat/$gone" ] || die "$gone is still on the firmware partition"
    done
    [ -e $C/ext2_saved/image ] || die "the rollback image is gone"

    # The display: 19 steps, each number in order, the last one is the end.
    # The file can hold more than one run; each run starts at step 1.
    awk '$2 == 1 { last = 0 }
         $2 > 0 { if ($2 < last || $2 > $3 || $3 != 19) { print "bad line: " $0; bad = 1 } last = $2 }
         END { exit bad }' /run/hold/display.log || die "the step numbers are not correct"
    tail -n 1 /run/hold/display.log | grep -qx -- '-1 19 19 Done, restarting' \
      || die "the last display line: $(tail -n 1 /run/hold/display.log)"
    grep -q '^reboot -f$' /run/hold/rebooted || die "no reboot at the end"
    echo "verify-card: the card is correct"
  '';

  # The card after a failure before the conversion: Pi OS starts again.
  verifyPios = pkgs.writeShellScriptBin "verify-pios" ''
    set -euo pipefail
    stop-init
    die() { echo "verify-pios: $*" >&2; exit 1; }
    [ "$(blkid -o value -s TYPE ${disk}2)" = ext4 ] || die "partition 2 is not ext4"
    mkdir -p /mnt/card /mnt/fat
    mount -o ro ${disk}2 /mnt/card
    mount -o ro ${disk}1 /mnt/fat
    trap 'umount /mnt/card /mnt/fat' EXIT
    [ -e /mnt/card/usr/bin/apt ] || die "Pi OS is not intact"
    (cd /mnt/card/home/pifinder/PiFinder_data && sha256sum --quiet -c ${state}/data.sha256) \
      || die "a file of PiFinder_data is not correct"
    cmp -s /mnt/fat/config.txt /mnt/fat/config.txt.premigration || die "config.txt was not restored"
    ! grep -q initramfs /mnt/fat/config.txt || die "config.txt starts the initramfs again"
    [ ! -e /mnt/fat/nixos_migration ] || die "the migration flag is still there"
    [ -e /mnt/fat/kernel8.img ] || die "the Pi OS kernel is gone"
    grep -q "$1" /mnt/fat/nixos_migration_failed.txt || die "the report does not have: $1"
    grep -q '^Pi OS intact: yes$' /mnt/fat/nixos_migration_failed.txt || die "the report does not say that Pi OS is intact"
    grep -q '^reboot -f$' /run/hold/rebooted || die "no reboot"
    echo "verify-pios: Pi OS is intact"
  '';
in
{
  name = "migration-init";

  nodes.machine = { ... }: {
    boot.supportedFilesystems = [ "btrfs" "vfat" "ext4" ];
    boot.kernelModules = [ "btrfs" "vfat" "nls_cp437" "nls_iso8859-1" ];
    virtualisation.memorySize = 2048;
    virtualisation.diskSize = 2048;
    virtualisation.emptyDiskImages = [ 3072 ];
    environment.systemPackages = with pkgs; [
      btrfs-progs
      dosfstools
      e2fsprogs
      gnutar
      openssh
      zstd
      makeCard
      prepareInitroot
      runInit
      stopInit
      verifyCard
      verifyPios
    ];
  };

  testScript = ''
    import shlex

    OUTCOMES = ("reached", "rebooted", "shell", "exited")

    def boot():
        machine.start()
        machine.wait_for_unit("multi-user.target")
        machine.succeed("prepare-initroot")

    def run_init(expect):
        machine.succeed("run-init")
        machine.wait_until_succeeds(
            " || ".join(f"test -e /run/hold/{name}" for name in OUTCOMES), timeout=900
        )
        got = [name for name in OUTCOMES if machine.execute(f"test -e /run/hold/{name}")[0] == 0]
        if got != [expect]:
            print(machine.succeed("tail -n 60 /run/hold/init.log; cat /run/hold/exited 2>/dev/null || true"))
        assert got == [expect], f"the init ended with {got}, not {expect}"

    def hold(kind, pattern):
        machine.succeed(f"printf '%s' {shlex.quote(pattern)} > /run/hold/{kind}")

    def power_loss(kind, pattern, sync):
        """Stop the init at a command, stop the VM, and run the init again."""
        machine.succeed("make-card")
        hold(kind, pattern)
        if sync:
            machine.succeed("touch /run/hold/sync-first")
        run_init("reached")
        print(machine.succeed("cat /run/hold/reached; tail -n 3 /run/hold/display.log"))
        machine.crash()
        boot()
        run_init("rebooted")
        print(machine.succeed("verify-card; grep -c . /run/hold/display.log"))

    NEW = "/mnt/new"
    DATA = f"{NEW}/home/pifinder/PiFinder_data"

    machine.wait_for_unit("multi-user.target")

    with subtest("a run with no fault"):
        machine.succeed("make-card")
        run_init("rebooted")
        print(machine.succeed("verify-card; cat /run/hold/display.log"))

    with subtest("the tarball has a wrong size: Pi OS starts again"):
        machine.succeed("make-card && sed -i 's/^TARBALL_SIZE=.*/TARBALL_SIZE=12345/' /run/initroot/migration_meta")
        run_init("rebooted")
        print(machine.succeed("verify-pios 'Download incomplete'; cat /mnt/fat/nixos_migration_failed.txt 2>/dev/null || true"))

    with subtest("the tarball has a wrong checksum: Pi OS starts again"):
        machine.succeed(
            "make-card && sed -i 's/^TARBALL_SHA256=.*/TARBALL_SHA256=" + "0" * 64 + "/' /run/initroot/migration_meta"
        )
        run_init("rebooted")
        machine.succeed("verify-pios 'Download damaged'")

    with subtest("the card check fails: Pi OS starts again"):
        machine.succeed("make-card")
        hold("fail-on", "e2fsck *")
        run_init("rebooted")
        machine.succeed("verify-pios 'Card check failed'")

    with subtest("the root has too little free space: Pi OS starts again"):
        machine.succeed("make-card")
        machine.succeed(
            "echo ', +' | sfdisk -q -N 2 ${disk} && udevadm settle"
            " && e2fsck -fy ${disk}2 > /dev/null && resize2fs ${disk}2 && mount ${disk}2 /mnt/card"
            " && fallocate -l $(( $(df --output=avail -B1M /mnt/card | tail -n 1) - 300 ))M /mnt/card/fill"
            " && umount /mnt/card"
        )
        run_init("rebooted")
        machine.succeed("verify-pios 'Card too full'")

    with subtest("a fault after the conversion: the next run continues"):
        machine.succeed("make-card")
        hold("fail-on", "zstd -dcq *")
        run_init("shell")
        machine.succeed("stop-init && mount -o ro ${disk}1 /mnt/fat")
        print(machine.succeed("cat /mnt/fat/nixos_migration_failed.txt"))
        machine.succeed(
            "grep -q 'Extract failed' /mnt/fat/nixos_migration_failed.txt"
            " && grep -q '^Pi OS intact: no$' /mnt/fat/nixos_migration_failed.txt"
            " && grep -q '^initramfs initramfs-migration.gz' /mnt/fat/config.txt"
            " && test -e /mnt/fat/nixos_migration && umount /mnt/fat"
        )
        machine.succeed("rm /run/hold/fail-on")
        run_init("rebooted")
        machine.succeed("verify-card")
        machine.succeed("grep -q 'Continuing upgrade' /run/hold/display.log")

    with subtest("the firmware files cannot be written: the Pi OS files go back"):
        machine.succeed("make-card")
        hold("fail-on", f"cp -r {NEW}/.fw-staging/. *")
        run_init("shell")
        machine.succeed("stop-init && mount -o ro ${disk}1 /mnt/fat")
        print(machine.succeed("cat /mnt/fat/nixos_migration_failed.txt"))
        machine.succeed(
            "grep -q 'the Pi OS files are back' /mnt/fat/nixos_migration_failed.txt"
            " && grep -q '^initramfs initramfs-migration.gz' /mnt/fat/config.txt"
            " && test -e /mnt/fat/nixos_migration && test -e /mnt/fat/kernel8.img"
            " && test -e /mnt/fat/config.txt.premigration && umount /mnt/fat"
        )
        machine.succeed("rm /run/hold/fail-on")
        run_init("rebooted")
        machine.succeed("verify-card")

    with subtest("the firmware partition cannot be formatted: the display says so"):
        machine.succeed("make-card")
        hold("fail-on", "mkfs.vfat *")
        run_init("shell")
        machine.wait_until_succeeds("grep -q 'Card needs new image' /run/hold/display.log", timeout=60)
        machine.succeed("grep -q 'it has no files that start' /run/hold/init.log")
        machine.fail("grep -q 'Power off+on to retry' /run/hold/display.log")

    with subtest("power loss after the conversion"):
        power_loss("stop-before", "btrfs filesystem resize *", sync=False)

    with subtest("power loss while the settings are saved"):
        power_loss(
            "stop-before",
            f"cp -p {NEW}/etc/ssh/ssh_host_rsa_key {NEW}/.migration-state/carry/ssh/",
            sync=True,
        )

    with subtest("power loss in the copy of the user data, not on the card"):
        power_loss("partial", "gcp *", sync=False)

    with subtest("power loss in the copy of the user data, on the card"):
        power_loss("partial", "gcp *", sync=True)

    with subtest("power loss after the copy of the user data"):
        power_loss("stop-after", "gcp *", sync=True)

    with subtest("power loss before the old user data goes"):
        power_loss("stop-before", f"rm -rf {DATA}", sync=True)

    with subtest("power loss after the old user data is gone"):
        power_loss("stop-after", f"rm -rf {DATA}", sync=True)

    with subtest("power loss while Pi OS is removed, not on the card"):
        power_loss("stop-after", f"rm -rf {NEW}/usr", sync=False)

    with subtest("power loss while Pi OS is removed, on the card"):
        power_loss("stop-after", f"rm -rf {NEW}/usr", sync=True)

    with subtest("power loss in the extraction"):
        power_loss("partial", "zstd -dcq *", sync=True)

    with subtest("power loss while the new system moves to its place"):
        power_loss("stop-after", f"mv etc {NEW}/", sync=True)

    with subtest("power loss while the settings are restored"):
        power_loss("stop-before", f"chown -R 1000:100 {NEW}/home/pifinder", sync=True)

    with subtest("power loss while the Pi OS firmware files are kept"):
        power_loss("stop-after", "cp -r /mnt/boot/. *", sync=False)

    with subtest("power loss before the firmware partition is written"):
        power_loss("stop-before", "mkfs.vfat *", sync=False)
  '';
}
