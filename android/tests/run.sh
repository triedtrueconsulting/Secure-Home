#!/usr/bin/env bash
# Run by build.sh test. The app runs in Robolectric, a pretend Android, and talks to the
# laptop's real programs. Pictures of its pages are kept in build/pictures.
# PYTHON has to have PyYAML and ruamel.yaml.
set -euo pipefail

here=$(cd "$(dirname "$0")" && pwd)
out=$here/../build
tools=${ANDROID_TOOLS_FOLDER:-/var/tmp/secure-home-android}
libraries=$tools/robolectric-4.16.1
framework=android-all-14-robolectric-10818077.jar

[ -d "$libraries" ] || {
  mvn -q -B -f "$here/pom.xml" dependency:copy-dependencies \
    -DoutputDirectory="$libraries.part"
  mv "$libraries.part" "$libraries"
}

mkdir -p "$out/tests" "$out/test-config/com/android/tools"
aapt2 link -I "$tools/$framework" --manifest "$here/../app/AndroidManifest.xml" \
  --min-sdk-version 26 --target-sdk-version 34 -o "$out/resources.apk" "$out/res.zip"
cat >"$out/test-config/com/android/tools/test_config.properties" <<EOF
android_merged_manifest=$here/../app/AndroidManifest.xml
android_resource_apk=$out/resources.apk
android_custom_package=com.triedtrueconsulting.securehome
EOF
find "$here/java" "$here/stubs" -name '*.java' >"$out/test-sources.txt"
classes=$out/classes:$libraries/*:$tools/$framework
javac -nowarn -encoding UTF-8 -classpath "$classes" -d "$out/tests" "@$out/test-sources.txt"

for kind in h264:libx264 hevc:libx265; do
  ffmpeg -nostdin -loglevel error -y -f lavfi -i testsrc2=s=640x360:r=15 -t 3 \
    -c:v "${kind#*:}" -tune zerolatency -g 15 -keyint_min 15 -x265-params log-level=error \
    -movflags empty_moov+default_base_moof+frag_every_frame "$out/${kind%:*}.mp4"
done

java -ea -Drobolectric.offline=true -Drobolectric.dependency.dir="$tools" \
  -Drobolectric.usePreinstrumentedJars=false \
  -Dpython="${PYTHON:-python3}" -Dlaptop="$here/laptop.py" \
  -Dpictures="$out/pictures" -Dvideos="$out" \
  -cp "$out/test-config:$out/tests:$out/classes:$libraries/*:$tools/$framework" \
  org.junit.runner.JUnitCore com.triedtrueconsulting.securehome.AppTest
