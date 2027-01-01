#!/usr/bin/env bash
# Run the checks from .github/workflows on this computer, without GitHub.
#
#   scripts/check.sh            everything
#   scripts/check.sh python     one group: python, parts, web, android or
#                               windows
#
# Run it as root in a throwaway Linux container or virtual machine, because
# Frigate's tests need a few files outside the repository. It needs bash, git,
# curl, uv, Python 3.11, Node 20 or newer, Go, FFmpeg, D-Bus and Chromium.
# Tools and results are kept in /var/tmp/secure-home-checks.
#
# Not covered: the Docker images (docker/) and the ESP32 firmware.
set -uo pipefail

root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
work=${CHECK_FOLDER:-/var/tmp/secure-home-checks}
venv=$work/venv
python=$venv/bin/python
logs=$work/logs
go2rtc_version=v1.9.14
failed=()

[ "$(id -u)" = 0 ] || { echo "Run this as root in a throwaway container"; exit 2; }
mkdir -p "$logs"
cd "$root" || exit 2

# check <name> <folder> <command...>: run it, keep the output, note a failure
check() {
  local name=$1 folder=$2 log
  shift 2
  log=$logs/${name//[^a-zA-Z0-9]/-}.log
  local started=$SECONDS
  if (cd "$folder" && "$@") >"$log" 2>&1; then
    echo "pass  $name ($((SECONDS - started)) s)"
  else
    echo "FAIL  $name: see $log"
    tail -n 25 "$log" | sed 's/^/      /'
    failed+=("$name")
  fi
}

setup_python() {
  local wanted
  wanted=$(cat docker/main/requirements-wheels.txt docker/main/requirements-dev.txt "$0" | sha256sum)
  [ "$(cat "$work/python-ready" 2>/dev/null)" = "$wanted" ] && return
  rm -f "$work/python-ready"
  # Python 3.11 is what the Docker image uses. The skipped packages come from
  # GitHub, and a stand-in from PyPI takes their place.
  uv venv -q --clear -p 3.11 "$venv" &&
    grep -vE 'git\+|^tflite_runtime' docker/main/requirements-wheels.txt >"$work/wheels.txt" &&
    uv pip install -q -p "$python" -r "$work/wheels.txt" -r docker/main/requirements-dev.txt \
      py3nvml ai-edge-litert sqlite-vec==0.1.9 "numpy==1.26.*" \
      pytapo==3.4.46 PyYAML dbus-next &&
    # Two OpenCV packages share one folder. Frigate needs the larger one on top.
    uv pip install -q -p "$python" --reinstall --no-deps "opencv-contrib-python==4.11.0.*" &&
    echo "$wanted" >"$work/python-ready"
}

setup_go2rtc() {
  [ -x "$work/go2rtc" ] && return
  local source
  source=$(cd "$work" && GOFLAGS=-mod=mod go mod download -json "github.com/AlexxIT/go2rtc@$go2rtc_version" |
    sed -n 's/^\t"Dir": "\(.*\)",$/\1/p')
  [ -n "$source" ] || return 1
  rm -rf "$work/go2rtc-source"
  cp -r "$source" "$work/go2rtc-source"
  chmod -R u+w "$work/go2rtc-source"
  # Only used to regenerate code, and refused by the Go compiler without cgo
  find "$work/go2rtc-source" -name '*_arch.c' -delete
  (cd "$work/go2rtc-source" && CGO_ENABLED=0 go build -o "$work/go2rtc" .)
}

# Where the Docker image keeps them
setup_system_files() {
  cp labelmap.txt audio-labelmap.txt /
  # A running Frigate would crash if the file in use changed.
  cp --remove-destination "$("$python" -c 'import sqlite_vec; print(sqlite_vec.loadable_path())').so" /usr/local/lib/vec0.so
  mkdir -p /opt /config /media/frigate /tmp/cache
  ln -sfn "$root" /opt/frigate
  [ -e frigate/version.py ] || echo 'VERSION = "local-check"' >frigate/version.py
}

frigate_tests() {
  printf 'api:\n  listen: 127.0.0.1:1984\nrtsp:\n  listen: ""\nwebrtc:\n  listen: ""\n' >"$work/go2rtc.yml"
  "$work/go2rtc" -config "$work/go2rtc.yml" >"$logs/go2rtc.log" 2>&1 &
  local server=$! result
  NO_PROXY=127.0.0.1,localhost "$python" -u -m unittest
  result=$?
  kill "$server"
  return "$result"
}

browser_tests() {
  local config=e2e/check.config.ts browser result
  browser=${CHROMIUM:-$(ls /opt/pw-browsers/chromium 2>/dev/null || command -v chromium)}
  cat >"$config" <<EOF
import base from "./playwright.config";
export default { ...base, use: { ...base.use, launchOptions: { executablePath: "$browser" } } };
EOF
  npm run e2e:build && npx playwright test --config "$config" --reporter=line --trace off
  result=$?
  rm -f "$config"
  return "$result"
}

run_python() {
  check "Frigate formatting" . "$venv/bin/ruff" format --check frigate migrations docker ./*.py
  check "Frigate lint" . "$venv/bin/ruff" check frigate migrations docker ./*.py
  check "Frigate types" . "$python" -u -m mypy --config-file frigate/mypy.ini frigate
  check "API description" . "$python" generate_api_auth_spec.py --check
  check "Frigate tests" . frigate_tests
}

run_parts() {
  check "Tapo bridge tests" tapo-bridge "$python" -m unittest discover
  check "USB system tests" usb-os env PYTHONPATH=../tapo-bridge "$python" -m unittest discover -s tests
  check "TrueNAS app tests" truenas "$python" -m unittest discover -s tests
  check "Formatting of the parts" . "$venv/bin/ruff" format --check tapo-bridge usb-os truenas android
  # D-Bus type names such as "as" look like broken Python to F722.
  check "Unused code in the parts" . "$venv/bin/ruff" check --select F --ignore F722 tapo-bridge usb-os truenas android
}

run_web() {
  check "Web packages" web npm ci --no-audit --no-fund
  check "Web lint" web npm run lint
  check "Web translations" web npm run i18n:extract:ci
  check "Web build" web npm run build
  check "Web browser tests" web browser_tests
}

run_android() {
  # Needs a few more tools: see android/build.sh
  check "Android app" . env PYTHON="$python" android/build.sh test
}

run_windows() {
  # The app's own logic. Making the installer needs more tools: see windows/README.md
  check "Windows app tests" windows/app node --test
  check "Windows engine scripts" windows bash -c 'for file in engine/build.sh app/prepare.sh msi/build.sh engine/rootfs/usr/local/sbin/* engine/rootfs/usr/lib/secure-home/pipe; do bash -n "$file" || exit 1; done'
}

group=${1:-all}
case $group in
  all | python | parts | web | android | windows) ;;
  *) echo "Unknown group: $group. Use python, parts, web, android or windows"; exit 2 ;;
esac
if [ "$group" != web ] && [ "$group" != windows ]; then
  setup_python && setup_system_files || { echo "Could not install the Python tools"; exit 1; }
fi
if [ "$group" = all ] || [ "$group" = python ]; then
  setup_go2rtc || { echo "Could not build go2rtc"; exit 1; }
  run_python
fi
if [ "$group" = all ] || [ "$group" = parts ]; then run_parts; fi
if [ "$group" = all ] || [ "$group" = web ]; then run_web; fi
if [ "$group" = all ] || [ "$group" = android ]; then run_android; fi
if [ "$group" = all ] || [ "$group" = windows ]; then run_windows; fi

echo
if [ ${#failed[@]} -gt 0 ]; then
  echo "${#failed[@]} failed: $(IFS=,; echo "${failed[*]}")"
  exit 1
fi
echo "All checks passed at $(git rev-parse --short HEAD)"
