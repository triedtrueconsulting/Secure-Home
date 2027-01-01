#!/usr/bin/env bash
# Build the Linux system that the Windows app runs. As root on Ubuntu or Debian:
#   windows/engine/build.sh [output-folder]
# Makes two files. engine.tar.gz is Ubuntu with Docker, imported once on each PC.
# payload.tar.gz is Secure-Home itself, which every new version of the app replaces.
# Needs debootstrap, pigz, curl, Node.js 20 or newer and npm.
set -euo pipefail

here=$(cd "$(dirname "$0")" && pwd)
repo=$(realpath "$here/../..")
out=$(realpath -m "${1:-$here/build}")
root=$out/root
payload=$out/payload
MODEL=https://github.com/Megvii-BaseDetection/YOLOX/releases/download/0.1.1rc0/yolox_s.onnx
MODEL_SHA256=c5c2d13e59ae883e6af3b45daea64af4833a4951c92d116ec270d9ddbe998063

[ "$(id -u)" = 0 ] || { echo "Run this as root" >&2; exit 1; }
version=$(sed -n 's/^VERSION = //p' "$repo/Makefile")
grep -q "image: ghcr.io/blakeblackshear/frigate:$version\$" "$here/rootfs/opt/secure-home/compose.yml" ||
  { echo "compose.yml must use Frigate $version, like the Makefile" >&2; exit 1; }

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

make_system() {
  if [ ! -e "$root/etc/debian_version" ]; then
    debootstrap --variant=minbase --components=main,restricted,universe noble "$root" \
      http://archive.ubuntu.com/ubuntu
  fi
  cat >"$root/etc/apt/sources.list" <<EOF
deb http://archive.ubuntu.com/ubuntu noble main restricted universe
deb http://archive.ubuntu.com/ubuntu noble-updates main restricted universe
deb http://security.ubuntu.com/ubuntu noble-security main restricted universe
EOF
  # Decides which files the packages unpack, so it comes first.
  cp -r "$here/rootfs/etc/dpkg" "$root/etc/"
  mount -t proc proc "$root/proc"
  mount -t sysfs sys "$root/sys"
  mount --bind /dev "$root/dev"
  mount --bind /dev/pts "$root/dev/pts"
  # Stops packages from starting their services inside the build.
  printf '#!/bin/sh\nexit 101\n' >"$root/usr/sbin/policy-rc.d"
  chmod +x "$root/usr/sbin/policy-rc.d"
  cp --remove-destination /etc/resolv.conf "$root/etc/resolv.conf"
  in_root apt-get update
  in_root apt-get -y dist-upgrade
  # shellcheck disable=SC2046
  in_root apt-get -y install --no-install-recommends $(grep -v '^#' "$here/packages.txt")
  # Leaves out the same files if packages were unpacked before the list was there.
  sed -n 's/^path-exclude=//p' "$root/etc/dpkg/dpkg.cfg.d/secure-home" |
    while read -r pattern; do
      find "$root/usr" -path "$root$pattern" ! -type d ! -name copyright -delete
    done
  in_root sh -ec '
    id secure-home >/dev/null 2>&1 || useradd --system --home-dir /srv/secure-home --shell /usr/sbin/nologin secure-home
    install -d -m 755 -o secure-home -g secure-home /srv/secure-home /srv/secure-home/clips
    install -d -m 755 /var/lib/secure-home /etc/secure-home
    systemctl enable nftables docker.service
    systemctl disable containerd.service docker.socket
    # Windows does these. Waiting for them only delays the start.
    systemctl mask systemd-networkd-wait-online.service systemd-timesyncd.service systemd-resolved.service \
      systemd-udevd.service getty.target console-getty.service tmp.mount
    rm -f /usr/sbin/policy-rc.d
    apt-get clean
  '
  unmount_all
  # Every copy makes its own identity. Windows writes the other files at each start.
  : >"$root/etc/machine-id"
  rm -f "$root/var/lib/dbus/machine-id" "$root/etc/resolv.conf" "$root/etc/hosts" "$root/etc/hostname"
  find "$root/var/lib/apt/lists" "$root/var/log" "$root/var/cache" -type f -delete
  cp "$here/rootfs/etc/wsl.conf" "$root/etc/wsl.conf"
  tar -C "$root" --numeric-owner --one-file-system -c . | pigz -9 >"$out/engine.tar.gz"
}

make_payload() {
  rm -rf "$payload"
  mkdir -p "$payload/usr/lib/secure-home" "$payload/opt/secure-home/models" "$payload/opt/secure-home/frigate-app"
  cp -r "$here/rootfs/." "$payload/"
  rm -r "$payload/etc/wsl.conf"

  local units=$repo/usb-os/rootfs/etc/systemd/system
  for unit in control phones incidents bridge copies; do
    cp "$units/secure-home-$unit.service" "$payload/etc/systemd/system/"
  done
  # Started by secure-home.target here, once Windows has said what the PC looks like.
  # Each needs the condition itself: a target's Wants start even if its own is not met,
  # and a program that starts too early keeps the wrong time zone, so night is wrong.
  sed -i -e '/^\[Install\]/,$d' -e '/^\[Unit\]/a ConditionPathExists=/etc/secure-home/ready' \
    "$payload"/etc/systemd/system/secure-home-*.service
  cp "$repo/usb-os/rootfs/usr/local/sbin/secure-home-mode" "$payload/usr/local/sbin/"
  chmod +x "$payload"/usr/local/sbin/* "$payload"/usr/lib/secure-home/{link,pipe}
  cp -r "$repo/usb-os/secure_home" "$repo/tapo-bridge/tapo_bridge" "$payload/usr/lib/secure-home/"

  # The bridge's own packages, made with the same Python they will run on
  rm -rf "$root/opt/secure-home"
  cp "$repo/tapo-bridge/requirements.txt" "$root/var/tmp/requirements.txt"
  cp "${PIP_CERT:-/etc/ssl/certs/ca-certificates.crt}" "$root/var/tmp/pip-ca.pem"
  cp /etc/resolv.conf "$root/etc/resolv.conf"
  in_root python3 -m venv /opt/secure-home/venv
  in_root /opt/secure-home/venv/bin/pip install -q --no-cache-dir --cert /var/tmp/pip-ca.pem \
    -r /var/tmp/requirements.txt
  rm "$root/var/tmp/requirements.txt" "$root/var/tmp/pip-ca.pem" "$root/etc/resolv.conf"
  mv "$root/opt/secure-home/venv" "$payload/opt/secure-home/venv"
  rm -rf "$root/opt/secure-home"

  curl -sSfL -o "$payload/opt/secure-home/models/yolox_s.onnx" "$MODEL"
  echo "$MODEL_SHA256  $payload/opt/secure-home/models/yolox_s.onnx" | sha256sum -c --quiet

  # This repository's Frigate, laid over the official image as in truenas/package.sh
  local app=$payload/opt/secure-home/frigate-app commit
  commit=$(git -C "$repo" rev-parse --short HEAD)
  (
    cd "$repo/web"
    [ -d node_modules ] || npm ci --no-audit --no-fund
    npm run build
  )
  cp -r "$repo/frigate" "$repo/migrations" "$repo/LICENSE" "$app/"
  rm -rf "$app/frigate/test"
  echo "VERSION = \"$version-$commit\"" >"$app/frigate/version.py"
  cp -r "$repo/web/dist" "$app/web"
  mv "$app"/web/BASE_PATH/monacoeditorwork/* "$app/web/assets/"
  rm -rf "$app/web/BASE_PATH"

  find "$payload" -name __pycache__ -prune -exec rm -rf {} +
  chown -R 0:0 "$payload"
  # Changes with every build, so that a new installer always brings its own.
  echo "$commit-$(date -u +%Y%m%d%H%M)" >"$payload/usr/lib/secure-home/version"
  cp "$payload/usr/lib/secure-home/version" "$out/engine-version.txt"
  # Only what belongs to Secure-Home, so that unpacking never touches other folders' owners.
  (cd "$payload" && find . ! -type d -print0 | sort -z |
    tar --null --no-recursion --numeric-owner -cT -) | pigz -9 >"$out/payload.tar.gz"
}

mkdir -p "$out"
[ -e "$out/engine.tar.gz" ] || make_system
make_payload
ls -lh "$out"/*.tar.gz
