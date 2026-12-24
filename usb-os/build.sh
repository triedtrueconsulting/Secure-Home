#!/usr/bin/env bash
# Build the Secure-Home USB image. Run as root on Ubuntu or Debian:
#   sudo ./build.sh [output-folder]
# It only writes to the output folder. It never touches a disk or USB stick.
set -euo pipefail

SUITE=noble
MIRROR=${MIRROR:-http://archive.ubuntu.com/ubuntu}
BOOT_MB=256
ROOT_LABEL=SECUREHOME
BOOT_LABEL=SH-BOOT

here=$(cd "$(dirname "$0")" && pwd)
bridge=${TAPO_BRIDGE_DIR:-$here/../tapo-bridge}
out=$(realpath -m "${1:-$here/build}")
root=$out/root
image=$out/secure-home.img

[ "$(id -u)" = 0 ] || { echo "Run this with sudo." >&2; exit 1; }
[ -d "$bridge/tapo_bridge" ] || { echo "tapo-bridge not found at $bridge" >&2; exit 1; }
for tool in debootstrap mke2fs mkfs.vfat mcopy sfdisk xz; do
  command -v "$tool" >/dev/null || {
    echo "Missing $tool. Install: debootstrap e2fsprogs dosfstools mtools fdisk xz-utils" >&2
    exit 1
  }
done

mount_all() {
  mount -t proc proc "$root/proc"
  mount -t sysfs sys "$root/sys"
  mount --bind /dev "$root/dev"
  mount --bind /dev/pts "$root/dev/pts"
}

unmount_all() {
  for path in dev/pts dev sys proc; do
    mountpoint -q "$root/$path" && umount "$root/$path"
  done
  return 0
}
trap unmount_all EXIT

in_root() {
  chroot "$root" /usr/bin/env -i PATH=/usr/sbin:/usr/bin:/sbin:/bin HOME=/root LANG=C.UTF-8 \
    DEBIAN_FRONTEND=noninteractive HTTPS_PROXY="${HTTPS_PROXY:-}" "$@"
}

install_packages() {
  mkdir -p "$out"
  debootstrap --variant=minbase --components=main,restricted,universe "$SUITE" "$root" "$MIRROR"
  cat >"$root/etc/apt/sources.list" <<EOF
deb http://archive.ubuntu.com/ubuntu $SUITE main restricted universe
deb http://archive.ubuntu.com/ubuntu $SUITE-updates main restricted universe
deb http://security.ubuntu.com/ubuntu $SUITE-security main restricted universe
EOF
  # Must be in place before the packages, because it decides which files they unpack.
  cp -r "$here/rootfs/etc/dpkg" "$root/etc/"
  mount_all
  # Stops packages from starting their services inside the build.
  printf '#!/bin/sh\nexit 101\n' >"$root/usr/sbin/policy-rc.d"
  chmod +x "$root/usr/sbin/policy-rc.d"
  in_root apt-get update
  in_root apt-get -y dist-upgrade
  # shellcheck disable=SC2046
  in_root apt-get -y install --no-install-recommends $(grep -v '^#' "$here/packages.txt")
  # Only used to make the boot files below, so not part of the running system.
  mkdir -p "$out/boot-debs" "$root/var/tmp/boot-debs"
  in_root sh -c 'cd /var/tmp/boot-debs && apt-get -o APT::Sandbox::User=root download \
    grub-pc-bin grub-efi-ia32-bin grub-efi-amd64-signed shim-signed grub-common'
  mv "$root"/var/tmp/boot-debs/*.deb "$out/boot-debs/"
  rmdir "$root/var/tmp/boot-debs"
  touch "$out/packages-installed"
}

add_secure_home() {
  cp -r --no-preserve=ownership "$here/rootfs/." "$root/"
  chmod 755 "$root"/usr/local/sbin/secure-home-*
  mkdir -p "$root/usr/lib/secure-home"
  cp -r --no-preserve=ownership "$here/secure_home" "$bridge/tapo_bridge" "$root/usr/lib/secure-home/"
  make_alert_sound "$root/usr/lib/secure-home/alert.wav"
  find "$root/usr/lib/secure-home" -name '*.pyc' -delete

  cp "$bridge/requirements.txt" "$root/var/tmp/requirements.txt"
  # Set where the build machine reaches the internet through a proxy with its own certificate.
  cp "${PIP_CERT:-/etc/ssl/certs/ca-certificates.crt}" "$root/var/tmp/pip-ca.pem"
  in_root python3 -m venv /opt/secure-home/venv
  in_root /opt/secure-home/venv/bin/pip install --no-cache-dir --cert /var/tmp/pip-ca.pem \
    -r /var/tmp/requirements.txt
  rm "$root/var/tmp/requirements.txt" "$root/var/tmp/pip-ca.pem"

  in_root sh -ec '
    id kiosk >/dev/null 2>&1 || useradd --create-home --shell /bin/bash --groups video,audio,input,render kiosk
    id secure-home >/dev/null 2>&1 || useradd --system --home-dir /srv/secure-home --shell /usr/sbin/nologin secure-home
    # The password is chosen on the first start. Until then the account is locked.
    id owner >/dev/null 2>&1 || useradd --create-home --shell /bin/bash --groups sudo owner
    chown -R kiosk:kiosk /home/kiosk
    install -d -m 755 -o secure-home -g secure-home /srv/secure-home /srv/secure-home/clips
    install -d -m 755 /var/lib/secure-home /etc/secure-home
    rm -f /etc/nginx/sites-enabled/default
    systemctl disable nginx.service docker.service docker.socket NetworkManager-wait-online.service
    # The Bluetooth sensor talks to the adapter itself.
    systemctl disable bluetooth.service
    systemctl enable NetworkManager systemd-resolved chrony avahi-daemon nftables
    cd /etc/systemd/system && systemctl enable secure-home-*.service
    update-initramfs -u -k all
  '
  cat >"$root/etc/fstab" <<EOF
LABEL=$ROOT_LABEL / ext4 noatime,commit=30,errors=remount-ro 0 1
LABEL=$BOOT_LABEL /boot/efi vfat umask=0077,nofail 0 2
EOF
  mkdir -p "$root/boot/efi"
  echo secure-home >"$root/etc/hostname"
  printf '127.0.0.1 localhost\n127.0.1.1 secure-home\n' >"$root/etc/hosts"
  sed -i 's/^PRETTY_NAME=.*/PRETTY_NAME="Secure-Home OS (based on Ubuntu 24.04)"/' "$root/usr/lib/os-release"
  printf 'Secure-Home OS\nMaintenance screen. Press Ctrl+Alt+F1 for the dashboard.\n\n' >"$root/etc/issue"

  # Every copy must make its own identity, and nothing from the build may stay behind.
  : >"$root/etc/machine-id"
  rm -f "$root/var/lib/dbus/machine-id" "$root/etc/resolv.conf"
  ln -s ../run/systemd/resolve/stub-resolv.conf "$root/etc/resolv.conf"
  in_root apt-get clean
  find "$root/var/lib/apt/lists" "$root/var/log" -type f -delete
}

make_alert_sound() {
  python3 - "$1" <<'EOF'
import math, struct, sys, wave
RATE = 22050
samples = []
for tone in (880, 0, 880, 0, 660):
    length = int(RATE * (0.35 if tone else 0.12))
    for n in range(length):
        fade = min(1, n / 400, (length - n) / 400)
        samples.append(int(24000 * fade * math.sin(2 * math.pi * tone * n / RATE)))
with wave.open(sys.argv[1], "wb") as sound:
    sound.setparams((1, 2, RATE, 0, "NONE", ""))
    sound.writeframes(struct.pack(f"<{len(samples)}h", *samples))
EOF
}

make_boot_files() {
  local boot=$out/boot
  local grub=$boot/debs/usr/lib/grub efi=$boot/esp/EFI
  mkdir -p "$boot/debs" "$efi/BOOT" "$efi/ubuntu"
  for deb in "$out"/boot-debs/*.deb; do dpkg-deb -x "$deb" "$boot/debs"; done

  # All start-up paths find the main partition by name, so the USB port does not matter.
  cat >"$efi/ubuntu/grub.cfg" <<EOF
search --no-floppy --label $ROOT_LABEL --set=root
set prefix=(\$root)/boot/grub
configfile \$prefix/grub.cfg
EOF
  # 64-bit UEFI, with Secure Boot
  cp "$boot/debs/usr/lib/shim/shimx64.efi.signed.latest" "$efi/BOOT/BOOTX64.EFI"
  cp "$boot/debs/usr/lib/shim/mmx64.efi" "$efi/BOOT/mmx64.efi"
  cp "$grub/x86_64-efi-signed/grubx64.efi.signed" "$efi/BOOT/grubx64.efi"

  local modules="part_msdos fat ext2 search search_label normal configfile linux all_video gfxterm echo test sleep reboot halt"
  local mkimage=$boot/debs/usr/bin/grub-mkimage
  # 32-bit UEFI, which many small Atom netbooks have despite a 64-bit processor.
  # Linux can crash when it calls such firmware later on, and nothing here needs that.
  {
    echo 'set firmware_options="efi=noruntime"'
    echo 'export firmware_options'
    cat "$efi/ubuntu/grub.cfg"
  } >"$boot/ia32.cfg"
  # shellcheck disable=SC2086
  "$mkimage" -d "$grub/i386-efi" -O i386-efi -p /EFI/ubuntu -c "$boot/ia32.cfg" \
    -o "$efi/BOOT/BOOTIA32.EFI" $modules
  # Older BIOS
  # shellcheck disable=SC2086
  "$mkimage" -d "$grub/i386-pc" -O i386-pc -p /boot/grub -c "$efi/ubuntu/grub.cfg" \
    -o "$boot/core.img" $modules biosdisk
  cp "$grub/i386-pc/boot.img" "$boot/boot.img"
  # Same change grub-install makes for hard disks: some BIOSes report the wrong drive.
  printf '\x90\x90' | dd of="$boot/boot.img" bs=1 seek=$((0x66)) conv=notrunc status=none
  [ "$(stat -c %s "$boot/core.img")" -lt $((2047 * 512)) ]
}

make_image() {
  unmount_all
  local used_mb root_mb
  used_mb=$(du -sm "$root" | cut -f1)
  root_mb=$((used_mb * 115 / 100 + 400))
  rm -f "$image" "$out/efi.part" "$out/root.part"
  truncate -s "${BOOT_MB}M" "$out/efi.part"
  mkfs.vfat -F 32 -n "$BOOT_LABEL" "$out/efi.part" >/dev/null
  mcopy -s -i "$out/efi.part" "$out/boot/esp/EFI" ::
  mke2fs -q -t ext4 -m 1 -L "$ROOT_LABEL" -d "$root" "$out/root.part" "${root_mb}M"

  truncate -s "$((1 + BOOT_MB + root_mb + 1))M" "$image"
  # An MBR table, because some older BIOSes refuse to start from GPT.
  sfdisk -q "$image" <<EOF
label: dos
start=1MiB, size=${BOOT_MB}MiB, type=ef
start=$((1 + BOOT_MB))MiB, size=${root_mb}MiB, type=83, bootable
EOF
  dd if="$out/boot/boot.img" of="$image" bs=440 count=1 conv=notrunc status=none
  dd if="$out/boot/core.img" of="$image" bs=512 seek=1 conv=notrunc status=none
  dd if="$out/efi.part" of="$image" bs=1M seek=1 conv=notrunc,sparse status=none
  dd if="$out/root.part" of="$image" bs=1M seek=$((1 + BOOT_MB)) conv=notrunc,sparse status=none
  rm "$out/efi.part" "$out/root.part"
  if [ -z "${SKIP_XZ:-}" ]; then
    xz -T0 -6 -kf "$image"
    (cd "$out" && sha256sum secure-home.img.xz >secure-home.img.xz.sha256)
  fi
  ls -lh "$out"
}

# The packages take longest, so a rebuild reuses them. Use a new output folder for a fresh start.
if [ -e "$out/packages-installed" ]; then
  mount_all
  # In case packages.txt changed
  in_root apt-get update
  # shellcheck disable=SC2046
  in_root apt-get -y install --no-install-recommends $(grep -v '^#' "$here/packages.txt")
else
  install_packages
fi
[ "${2:-}" != packages-only ] || exit 0
add_secure_home
make_boot_files
make_image
