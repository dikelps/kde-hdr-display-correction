#!/usr/bin/env bash
set -euo pipefail

root="$(cd "$(dirname "$0")/.." && pwd -P)"
id=io.github.dikelps.KdeHdrDisplayCorrection
runtime=6.10
output="${1:-$root/dist/kde-hdr-display-correction-x86_64.flatpak}"
case "$output" in
    /*) ;;
    *) output="$PWD/$output" ;;
esac
if [[ "$(uname -m)" != x86_64 ]]; then
    printf '%s\n' "These pinned release wheels target x86-64." >&2
    exit 1
fi
if [[ -e "$output" ]]; then
    printf 'Choose a new output path. This file exists: %s\n' "$output" >&2
    exit 1
fi
for ref in "org.kde.Platform//$runtime" "org.kde.Sdk//$runtime"; do
    if ! flatpak info "$ref" >/dev/null 2>&1; then
        printf 'Install the KDE Flatpak runtime or SDK first: %s\n' "$ref" >&2
        exit 1
    fi
done

work="$(mktemp -d -t kde-hdr-bundle.XXXXXXXX)"
trap 'rm -rf -- "$work"' EXIT
build="$work/build"
flatpak build-init "$build" "$id" org.kde.Sdk org.kde.Platform "$runtime"

dest="$build/files/lib/kde-hdr-display-correction"
mkdir -p "$dest/engine" "$dest/native/protocols" "$build/files/bin"
for name in app capture charts display feedback host_integration icc instrument model verification workflow; do
    cp "$root/$name.py" "$dest/"
done
cp "$root"/engine/*.py "$dest/engine/"
cp "$root/native/build.sh" "$root/native/patch.c" "$dest/native/"
cp "$root"/native/protocols/*.xml "$dest/native/protocols/"
install -Dm755 "$root/packaging/launch" "$build/files/bin/kde-hdr-display-correction"
install -Dm644 "$root/packaging/$id.desktop" "$build/files/share/applications/$id.desktop"
install -Dm644 "$root/packaging/$id.metainfo.xml" "$build/files/share/metainfo/$id.metainfo.xml"
install -Dm644 "$root/icon.png" "$build/files/share/icons/hicolor/128x128/apps/$id.png"
install -Dm644 "$root/LICENSE" "$build/files/share/licenses/$id/LICENSE"
python3 "$root/packaging/fetch-wheels.py" "$build/files/wheels"

flatpak build "$build" sh -ec '
    python3 -m pip install --disable-pip-version-check --no-index --no-deps --no-compile --prefix=/app /app/wheels/*.whl
    rm -r /app/wheels
    /app/lib/kde-hdr-display-correction/native/build.sh
    find /app/lib/kde-hdr-display-correction/native/build -maxdepth 1 -type f ! -name patch -delete
'
flatpak build-finish --command=kde-hdr-display-correction --socket=wayland --device=dri \
    --talk-name=org.freedesktop.Flatpak \
    --filesystem='~/.var/app/net.displaycal.DisplayCAL/data/ArgyllCMS:ro' \
    "$build"
flatpak build-export "$work/repo" "$build"
mkdir -p "$(dirname "$output")"
flatpak build-bundle --runtime-repo=https://dl.flathub.org/repo/flathub.flatpakrepo \
    "$work/repo" "$output" "$id"
printf 'Built %s\n' "$output"
