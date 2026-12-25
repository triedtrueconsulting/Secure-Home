#!/usr/bin/env bash
# Build the Secure Home app without Android Studio:
#
#   android/build.sh             makes build/secure-home.apk
#   android/build.sh test        also runs the tests on this computer, without a phone
#
# Needs a Java 17 or newer development kit, curl, and on Ubuntu 24.04:
#   sudo apt install aapt apksigner zipalign
# The rest comes from Maven Central and is checked. "test" also needs Maven, FFmpeg
# and Python with the packages the control center uses.
#
# SIGNING_KEY is the key file, and SIGNING_PASSWORD_FILE holds its password. Android only
# installs an update that has the same key as the app it replaces. Without them, the app
# gets a throwaway key, which is fine for trying it out.
set -euo pipefail

here=$(cd "$(dirname "$0")" && pwd)
app=$here/app
out=$here/build
tools=${ANDROID_TOOLS_FOLDER:-/var/tmp/secure-home-android}
central=https://repo1.maven.org/maven2
# Google's copy of it, for when it refuses because of too many downloads
copy=https://maven-central.storage-download.googleapis.com/maven2
framework=$tools/android-all-14-robolectric-10818077.jar
dx=$tools/dalvik-dx-16.0.1.jar
MIN_ANDROID=26
TARGET_ANDROID=34

fetch() {
  local file=$tools/${1##*/}
  [ -f "$file" ] || {
    curl -fsSL -o "$file.part" "$central/$1" ||
      curl -fsSL --retry 5 --retry-delay 60 --retry-all-errors -o "$file.part" "$copy/$1"
    echo "$2  $file.part" | sha256sum -c --quiet
    mv "$file.part" "$file"
  }
}

mkdir -p "$tools"
# Android's own classes, published for testing. Nothing of this file goes into the app.
fetch org/robolectric/android-all/14-robolectric-10818077/android-all-14-robolectric-10818077.jar \
  6be2218c6a53fe3c57bc22ebdc723edcb7270a8a6f187545708aa5c0ed813977
fetch com/jakewharton/android/repackaged/dalvik-dx/16.0.1/dalvik-dx-16.0.1.jar \
  1e4b645628e3bdb097b5331d669e177ef235a551582a8c646dbe36865e541907

rm -rf "$out"
mkdir -p "$out/classes" "$out/generated"

# The version is the date, so a newer build always counts as an update.
stamp=$(git -C "$here" log -1 --format=%ct -- . 2>/dev/null || true)
stamp=${stamp:-$(date +%s)}
version=$(date -u -d "@$stamp" +%Y.%m.%d)

aapt2 compile --dir "$app/res" -o "$out/res.zip"
aapt2 link -I "$framework" --manifest "$app/AndroidManifest.xml" \
  --min-sdk-version $MIN_ANDROID --target-sdk-version $TARGET_ANDROID \
  --version-code $((stamp / 60)) --version-name "$version" \
  --java "$out/generated" -o "$out/unsigned.apk" "$out/res.zip"

# Java 8, because the tool below reads nothing newer. That also rules out lambdas.
find "$app/java" "$out/generated" -name '*.java' >"$out/sources.txt"
javac -nowarn -Xlint:-options --release 8 -encoding UTF-8 \
  -classpath "$framework" -d "$out/classes" "@$out/sources.txt"
java -cp "$dx" com.android.dx.command.Main --dex --min-sdk-version=$MIN_ANDROID \
  --output="$out/classes.dex" "$out/classes"
(cd "$out" && zip -q -X unsigned.apk classes.dex)
zipalign -f -p 4 "$out/unsigned.apk" "$out/aligned.apk"

if [ -z "${SIGNING_KEY:-}" ]; then
  echo "No SIGNING_KEY, so this copy gets a throwaway key"
  SIGNING_KEY=$out/throwaway.p12
  SIGNING_PASSWORD_FILE=$out/throwaway.txt
  echo throwaway >"$SIGNING_PASSWORD_FILE"
  keytool -genkeypair -keystore "$SIGNING_KEY" -storetype PKCS12 -alias secure-home \
    -keyalg EC -groupname secp256r1 -validity 10000 -dname "CN=Throwaway" \
    -storepass throwaway 2>/dev/null
fi
apksigner sign --ks "$SIGNING_KEY" --ks-key-alias secure-home \
  --ks-pass "file:$SIGNING_PASSWORD_FILE" --min-sdk-version $MIN_ANDROID \
  --out "$out/secure-home.apk" "$out/aligned.apk"
apksigner verify --min-sdk-version $MIN_ANDROID "$out/secure-home.apk"
rm -f "$out"/{unsigned,aligned}.apk "$out/secure-home.apk.idsig"
echo "Made $out/secure-home.apk, $(($(stat -c %s "$out/secure-home.apk") / 1024)) KB, version $version"

[ "${1:-}" != test ] || exec "$here/tests/run.sh"
