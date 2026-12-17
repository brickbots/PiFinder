# The NixOS upgrade needs btrfs-progs and zstd. A stock image does not have
# them. Install them now, while the unit is online for this update. The
# upgrade installs them itself when this step fails, so no failure here
# stops the update.
if ! dpkg -s btrfs-progs >/dev/null 2>&1 || ! dpkg -s zstd >/dev/null 2>&1
then
    pifinder_install_upgrade_tools() {
        sudo env DEBIAN_FRONTEND=noninteractive apt-get \
            -o DPkg::Lock::Timeout=120 install -y btrfs-progs zstd
    }
    # The package lists on the card are tried first: a refresh can take
    # minutes on a slow connection.
    if ! pifinder_install_upgrade_tools
    then
        sudo apt-get -o DPkg::Lock::Timeout=120 update || true
        pifinder_install_upgrade_tools || true
    fi
    unset -f pifinder_install_upgrade_tools
fi
