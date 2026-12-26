#!/bin/sh
# Build "Z7 Color Lab.app" and a disk image for one kind of Mac: scripts/make_dmg.sh [arm64|x86_64]
# Needs Xcode's command line tools and uv. Run scripts/build_looks.py first for instant previews.
# Set SIGN_IDENTITY to a "Developer ID Application" certificate to sign for distribution.
# With NOTARIZE=1 as well, Apple checks the app and the disk image (needs https://asccli.sh, signed in).
set -eu
cd "$(dirname "$0")/.."
arch=${1:-$(uname -m)}
case $arch in arm64) python=aarch64 ;; x86_64) python=x86_64 ;; *) echo "unknown kind of Mac: $arch"; exit 1 ;; esac
version=$(sed -n 's/^version = "\(.*\)"/\1/p' pyproject.toml)
work=build/$arch app="build/$arch/Z7 Color Lab.app"
mkdir -p "$work"; find "$work" -mindepth 1 -maxdepth 1 ! -name venv -exec rm -rf {} +
mkdir -p "$work/data/looks" "$work/art/Icon.iconset" dist

[ -d "$work/venv" ] || uv venv -q --managed-python --python "cpython-3.13-macos-$python" "$work/venv"
uv pip install -q --reinstall-package z7-color-lab --python "$work/venv/bin/python" --python-platform "$python-apple-darwin" --only-binary rawpy --only-binary numpy --only-binary pillow . pyinstaller dmgbuild

find build/looks \( -name '*.npy' -o -name 'example*.jpg' -o -name signatures.npz \) -exec cp {} "$work/data/looks/" \;
root=$PWD
"$work/venv/bin/pyinstaller" --log-level ERROR --noconfirm --onedir --console --name z7colorlab \
  --distpath "$work" --workpath "$work/pyinstaller" --specpath "$work" --target-arch "$arch" \
  --collect-data z7colorlab --add-data "$root/filters:filters" --add-data "$root/samples:samples" --add-data "$root/$work/data/looks:build/looks" \
  --exclude-module tkinter --exclude-module matplotlib --exclude-module scipy launcher.py

# Homebrew's Python, for one, only runs on the system it was built for.
find "$work/z7colorlab" -type f | while read -r file; do
  system=$(vtool -show-build "$file" 2>/dev/null | awk '/minos|^ *version [0-9]/ { print int($2); exit }')
  if [ "${system:-0}" -gt 13 ]; then echo "needs macOS $system: $file"; exit 1; fi
done

mkdir -p "$app/Contents/MacOS" "$app/Contents/Resources/licenses"
swiftc -O -target "$arch-apple-macosx13.0" mac/main.swift -o "$app/Contents/MacOS/Z7 Color Lab"
swift mac/icon.swift "$work/art/Icon.iconset"
iconutil -c icns "$work/art/Icon.iconset" -o "$app/Contents/Resources/Icon.icns"
sed "s/VERSION/$version/" mac/Info.plist > "$app/Contents/Info.plist"
mv "$work/z7colorlab" "$app/Contents/Resources/program"
cp LICENSE THIRD_PARTY_NOTICES.md licenses/* "$app/Contents/Resources/licenses/"
for info in "$work"/venv/lib/python3.13/site-packages/*.dist-info; do
  name=$(basename "$info" .dist-info)
  case $name in numpy-*|pillow-*|rawpy-*|tifffile-*|pyinstaller-*)
    find "$info" -type f \( -iname '*licen*' -o -iname '*copying*' -o -iname '*notice*' \) | while read -r file; do
      cp "$file" "$app/Contents/Resources/licenses/$name-$(basename "$file")"; done ;;
  esac
done
cp "$("$work/venv/bin/python" -c 'import sys; print(sys.base_prefix)')/lib/python3.13/LICENSE.txt" "$app/Contents/Resources/licenses/python.txt"

identity=${SIGN_IDENTITY:--}
if [ "$identity" = - ]; then options=; else options="--options runtime --timestamp"; fi
sign() {  # Apple's timestamp server sometimes fails to answer
  for wait in 2 5 15 0; do
    codesign --force $options --sign "$identity" "$1" 2> "$work/codesign.log" && return 0
    sleep $wait
  done
  cat "$work/codesign.log"; exit 1
}
find "$app/Contents/Resources/program" -type f | while read -r file; do
  case $(file -b "$file") in Mach-O*) sign "$file" ;; esac
done
sign "$app"
codesign --verify --deep --strict "$app"

notarize() {  # file to send, file that gets Apple's ticket
  [ "${NOTARIZE:-}" = 1 ] || return 0
  asc notarization submit --file "$1" --wait --timeout 30m --output json | tee "$work/notarization.json"
  grep -q '"Accepted"' "$work/notarization.json" || { echo "Apple did not accept $1"; exit 1; }
  xcrun stapler staple -q "$2"
}
if [ "${NOTARIZE:-}" = 1 ]; then ditto -c -k --keepParent "$app" "$work/app.zip"; fi
notarize "$work/app.zip" "$app"

swift mac/background.swift "$work/art"
case $arch in arm64) name=Apple-silicon ;; *) name=Intel ;; esac
image="dist/Z7-Color-Lab-$name.dmg"  # no version, so download links stay the same
rm -f "$image"
"$work/venv/bin/dmgbuild" -s mac/dmg.py -D app="$app" -D icon="$app/Contents/Resources/Icon.icns" -D background="$work/art/background.png" "Z7 Color Lab" "$image" >/dev/null
if [ "$identity" != - ]; then codesign --timestamp --sign "$identity" "$image"; fi
notarize "$image" "$image"
ls -lh "$image"
