#!/usr/bin/env bash
# Wrap the installer in an .msi, for computers or tools that want one. Needs wixl.
#   windows/msi/build.sh <Secure-Home-Setup-x.y.z.exe> [output-folder]
set -euo pipefail

here=$(cd "$(dirname "$0")" && pwd)
installer=$(realpath "$1")
version=$(basename "$installer" .exe)
version=${version##*-}
[[ $version =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || { echo "No version in the name of $installer" >&2; exit 1; }
out=$(realpath -m "${2:-$(dirname "$installer")}")/Secure-Home-Setup-$version.msi
wixl -a x64 -D "Version=$version" -D "Installer=$installer" -o "$out" "$here/secure-home.wxs"
# Run the installer without its window. Type 3074 is a program inside the .msi (2) that runs
# at its place in the installation (1024) as the system (2048), because it writes to Program
# Files. If it fails, the .msi fails too.
msibuild "$out" -q \
  "INSERT INTO \`CustomAction\` (\`Action\`, \`Type\`, \`Source\`, \`Target\`) VALUES ('RunInstaller', 3074, 'Installer', '/S')" \
  "INSERT INTO \`InstallExecuteSequence\` (\`Action\`, \`Sequence\`) VALUES ('RunInstaller', 1650)" \
  "INSERT INTO \`ActionText\` (\`Action\`, \`Description\`) VALUES ('RunInstaller', 'Installing Secure Home. This can take a few minutes.')"
# Leave nothing about the .msi itself in Windows, only the program that it installed.
for action in RegisterUser RegisterProduct PublishFeatures PublishProduct UnpublishFeatures; do
  msibuild "$out" -q "DELETE FROM \`InstallExecuteSequence\` WHERE \`Action\` = '$action'"
done
ls -lh "$out"
