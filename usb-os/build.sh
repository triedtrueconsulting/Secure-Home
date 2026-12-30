#!/usr/bin/env bash
# Build the Secure-Home installer (.iso) and USB image (.img). Run as root on Ubuntu or Debian:
#   sudo ./build.sh [output-folder]
# SIGNING_KEY=<private key> makes an .iso that can also update installed computers.
# It only writes to the output folder. It never touches a disk or USB stick.
set -euo pipefail

SUITE=noble
MIRROR=${MIRROR:-http://archive.ubuntu.com/ubuntu}
BOOT_MB=256
ROOT_LABEL=SECUREHOME
BOOT_LABEL=SH-BOOT
# Checked by Go against its public list of checksums
TAILSCALE=v1.106.8

here=$(cd "$(dirname "$0")" && pwd)
bridge=${TAPO_BRIDGE_DIR:-$here/../tapo-bridge}
out=$(realpath -m "${1:-$here/build}")
root=$out/root
image=$out/secure-home.img
iso=$out/secure-home.iso
# An update has to have a higher number than the version it replaces.
build=$(($(date +%s) / 60))
version=$(date -u +%Y.%m.%d.%H%M)

[ "$(id -u)" = 0 ] || { echo "Run this with sudo." >&2; exit 1; }
[ -d "$bridge/tapo_bridge" ] || { echo "tapo-bridge not found at $bridge" >&2; exit 1; }
for tool in debootstrap mke2fs mkfs.vfat mcopy sfdisk mksquashfs xorriso xz go; do
  command -v "$tool" >/dev/null || {
    echo "Missing $tool. Install: golang-go debootstrap e2fsprogs dosfstools mtools fdisk squashfs-tools xorriso xz-utils" >&2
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
  # A package's setup fails without this file, which that list leaves out.
  mkdir -p "$root/usr/share/sounds/sf2"
  touch "$root/usr/share/sounds/sf2/TimGM6mb.sf2"
  mount_all
  # Before the packages, which take the next free numbers for their own users. The numbers
  # of our users are the same in every version, because an update keeps their files.
  in_root groupadd --system --gid 990 secure-home
  in_root useradd --system --uid 999 --gid 990 --home-dir /srv/secure-home \
    --shell /usr/sbin/nologin secure-home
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
  make_tailscale
  find "$root/usr/lib/secure-home" -name '*.pyc' -delete

  cp "$bridge/requirements.txt" "$root/var/tmp/requirements.txt"
  # Set where the build machine reaches the internet through a proxy with its own certificate.
  cp "${PIP_CERT:-/etc/ssl/certs/ca-certificates.crt}" "$root/var/tmp/pip-ca.pem"
  in_root python3 -m venv /opt/secure-home/venv
  in_root /opt/secure-home/venv/bin/pip install --no-cache-dir --cert /var/tmp/pip-ca.pem \
    -r /var/tmp/requirements.txt
  rm "$root/var/tmp/requirements.txt" "$root/var/tmp/pip-ca.pem"

  # Leaves out the same files if the packages were unpacked with an older list.
  sed -n 's/^path-exclude=//p' "$root/etc/dpkg/dpkg.cfg.d/secure-home" |
    grep -E '^/usr/(lib/(firmware|modules)|share/(icons|sounds)|libexec)/' |
    while read -r pattern; do find "$root/usr" -path "$root$pattern" ! -type d -delete; done
  in_root sh -c 'for version in /usr/lib/modules/*; do depmod "$(basename "$version")"; done'

  in_root sh -ec '
    id kiosk >/dev/null 2>&1 || useradd --uid 1000 --create-home --shell /bin/bash --groups video,audio,input,render kiosk
    # The password is chosen on the first start. Until then the account is locked.
    id owner >/dev/null 2>&1 || useradd --uid 1001 --create-home --shell /bin/bash --groups sudo owner
    chown -R kiosk:kiosk /home/kiosk
    install -d -m 755 -o secure-home -g secure-home /srv/secure-home /srv/secure-home/clips
    install -d -m 755 /var/lib/secure-home /etc/secure-home
    rm -f /etc/nginx/sites-enabled/default
    systemctl disable nginx.service NetworkManager-wait-online.service
    # The Bluetooth sensor talks to the adapter itself.
    systemctl disable bluetooth.service
    systemctl enable NetworkManager systemd-resolved chrony avahi-daemon nftables
    cd /etc/systemd/system
    systemctl enable $(ls secure-home-*.service | grep -v installer)
    update-initramfs -u -k all
  '
  cat >"$root/etc/fstab" <<EOF
LABEL=$ROOT_LABEL / ext4 noatime,commit=30,errors=remount-ro 0 1
LABEL=$BOOT_LABEL /boot/efi vfat umask=0077,nofail 0 2
EOF
  mkdir -p "$root/boot/efi" "$root/disk"
  printf '{"version": "%s", "build": %s}\n' "$version" "$build" >"$root/usr/lib/secure-home/version.json"
  echo secure-home >"$root/etc/hostname"
  printf '127.0.0.1 localhost\n127.0.1.1 secure-home\n' >"$root/etc/hosts"
  sed -i 's/^PRETTY_NAME=.*/PRETTY_NAME="Secure-Home OS (based on Ubuntu 24.04)"/' "$root/usr/lib/os-release"
  printf 'Secure-Home OS\nMaintenance screen. Press Ctrl+Alt+F1 for the dashboard.\n\n' >"$root/etc/issue"

  # Every copy must make its own identity, and nothing from the build may stay behind.
  : >"$root/etc/machine-id"
  rm -f "$root/var/lib/dbus/machine-id" "$root/etc/resolv.conf"
  ln -s ../run/systemd/resolve/stub-resolv.conf "$root/etc/resolv.conf"
  [ "$(for user in kiosk secure-home owner; do in_root id -u $user; in_root id -g $user; done | xargs)" = \
    "1000 1000 999 990 1001 1001" ]
  in_root apt-get clean
  find "$root/var/lib/apt/lists" "$root/var/log" -type f -delete
}

# Tailscale from its source, with only what the laptop needs: a quarter of the usual size,
# and it reports nothing to the company. The one program is also the command for it.
make_tailscale() {
  local made=$out/tailscaled-$TAILSCALE source tags
  local parts=cli,osrouter,nattraversal,udptransport,portmapper,health,ipnbus,qrcodes
  if [ ! -x "$made" ]; then
    export GOFLAGS=-mod=mod GOTOOLCHAIN=auto CGO_ENABLED=0
    source=$(cd "$out" && go mod download -json "tailscale.com@$TAILSCALE" |
      sed -n 's/^\t"Dir": "\(.*\)",$/\1/p')
    [ -n "$source" ] || { echo "Could not download Tailscale" >&2; exit 1; }
    (
      cd "$source"
      tags=$(go run ./cmd/featuretags --min \
        --add="$parts,sdnotify,unixsocketidentity,dnsresolvecache,cachenetmap,gro")
      stamp=tailscale.com/version
      GOOS=linux GOARCH=amd64 GOAMD64=v1 go build -trimpath -tags "$tags" -o "$made" \
        -ldflags "-w -s -X $stamp.longStamp=${TAILSCALE#v} -X $stamp.shortStamp=${TAILSCALE#v}" \
        ./cmd/tailscaled
    )
    cp "$source/LICENSE" "$out/tailscale-license"
  fi
  install -m 755 "$made" "$root/usr/lib/secure-home/tailscaled"
  ln -sfn tailscaled "$root/usr/lib/secure-home/tailscale"
  install -m 644 "$out/tailscale-license" "$root/usr/lib/secure-home/tailscale-license.txt"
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

  local modules="part_msdos part_gpt fat iso9660 ext2 search search_label normal configfile linux all_video gfxterm loadenv echo test sleep reboot halt"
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
  # The installer puts these on the computer's drive.
  mkdir -p "$root/usr/lib/secure-home/boot"
  cp -r "$boot/boot.img" "$boot/core.img" "$boot/esp/EFI" "$root/usr/lib/secure-home/boot/"

  # Computers installed with an older version don't have this in their start-up file.
  for platform in i386-pc i386-efi; do
    mkdir -p "$root/boot/grub/$platform"
    # loadenv needs disk.
    cp "$grub/$platform"/{loadenv,disk}.mod "$root/boot/grub/$platform/"
  done

  # The same for the installer .iso, which is found by a file on it.
  local cd=$boot/iso
  mkdir -p "$cd/boot/grub" "$cd/secure-home"
  cp -r "$boot/esp/EFI" "$cd/"
  cat >"$cd/EFI/ubuntu/grub.cfg" <<'EOF'
search --no-floppy --file /secure-home/system.squashfs --set=root
set prefix=($root)/boot/grub
configfile $prefix/grub.cfg
EOF
  {
    echo 'set firmware_options="efi=noruntime"'
    echo 'export firmware_options'
    cat "$cd/EFI/ubuntu/grub.cfg"
  } >"$boot/ia32-iso.cfg"
  # shellcheck disable=SC2086
  "$mkimage" -d "$grub/i386-efi" -O i386-efi -p /EFI/ubuntu -c "$boot/ia32-iso.cfg" \
    -o "$cd/EFI/BOOT/BOOTIA32.EFI" $modules
  # shellcheck disable=SC2086
  "$mkimage" -d "$grub/i386-pc" -O i386-pc-eltorito -p /boot/grub -c "$cd/EFI/ubuntu/grub.cfg" \
    -o "$cd/boot/grub/bios.img" $modules biosdisk
  cat >"$cd/boot/grub/grub.cfg" <<'EOF'
set timeout=5
set default=0
insmod all_video
set options="boot=secure-home systemd.unit=secure-home-installer.target $firmware_options"

menuentry "Install Secure-Home on this computer" {
  echo "Starting the installer. This can take a minute."
  linux /secure-home/vmlinuz $options quiet loglevel=3 vt.global_cursor_default=0
  initrd /secure-home/initrd.img
}
menuentry "Install Secure-Home, simple graphics (if the screen stays black)" {
  echo "Starting the installer. This can take a minute."
  linux /secure-home/vmlinuz $options nomodeset
  initrd /secure-home/initrd.img
}
EOF
}

make_iso() {
  unmount_all
  local cd=$out/boot/iso kernel
  kernel=$(basename "$(readlink "$root/boot/vmlinuz")" | sed 's/^vmlinuz-//')
  echo "$kernel" >"$cd/secure-home/kernel-version"
  cp "$root/boot/vmlinuz-$kernel" "$cd/secure-home/vmlinuz"
  cp "$root/boot/initrd.img-$kernel" "$cd/secure-home/initrd.img"
  rm -f "$cd/secure-home/system.squashfs" "$iso" "$out/iso-efi.part"
  # The kernel is on the .iso already. The installer copies it from there.
  mksquashfs "$root" "$cd/secure-home/system.squashfs" -quiet -no-progress -comp xz -Xbcj x86 -b 1M \
    -wildcards -e "boot/vmlinuz-*" "boot/initrd.img-*"
  rm -f "$cd"/secure-home/manifest.*
  if [ -n "${SIGNING_KEY:-}" ]; then
    printf '{"product": "secure-home-laptop", "version": "%s", "build": %s, "kernel": "%s", "unpacked": %s}\n' \
      "$version" "$build" "$kernel" "$(du -sB1 "$root" | cut -f1)" >"$out/details.json"
    (cd "$here" && python3 -m secure_home.signed "$SIGNING_KEY" "$cd/secure-home" "$out/details.json")
  else
    echo "No SIGNING_KEY, so this .iso can install Secure-Home but not update it." >&2
  fi
  truncate -s 12M "$out/iso-efi.part"
  mkfs.vfat -n SH-INSTALL "$out/iso-efi.part" >/dev/null
  mcopy -s -i "$out/iso-efi.part" "$cd/EFI" ::
  xorriso -as mkisofs -quiet -V SECURE_HOME -J -joliet-long -r -o "$iso" \
    --grub2-mbr "$out/boot/debs/usr/lib/grub/i386-pc/boot_hybrid.img" -partition_offset 16 \
    --mbr-force-bootable -append_partition 2 0xef "$out/iso-efi.part" -appended_part_as_gpt \
    -c boot/boot.cat -b boot/grub/bios.img -no-emul-boot -boot-load-size 4 -boot-info-table \
    --grub2-boot-info -eltorito-alt-boot -e --interval:appended_partition_2:all:: -no-emul-boot "$cd"
  rm "$out/iso-efi.part"
  (cd "$out" && sha256sum secure-home.iso >secure-home.iso.sha256)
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
make_iso
[ -n "${ISO_ONLY:-}" ] || make_image
