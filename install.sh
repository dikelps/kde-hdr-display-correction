#!/usr/bin/env bash
set -eu
base="$(cd "$(dirname "$0")" && pwd -P)"
cd "$base"
if [[ ! -x .venv/bin/python ]]; then
    python3 -m venv .venv
fi
.venv/bin/python -m pip install --disable-pip-version-check -r requirements.txt
./native/build.sh
chmod +x hdr-calibration
desktop_dir="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
bin_dir="$HOME/.local/bin"
mkdir -p "$desktop_dir" "$bin_dir"
dest="$bin_dir/kde-hdr-display-correction"
if [[ -e "$dest" && "$(readlink -f "$dest")" != "$base/hdr-calibration" ]]; then
    echo "An unrelated file already exists at $dest" >&2
    exit 1
fi
ln -sfn "$base/hdr-calibration" "$dest"
file="$desktop_dir/io.github.dikelps.KdeHdrDisplayCorrection.desktop"
cat > "$file" <<ENTRY
[Desktop Entry]
Version=1.0
Type=Application
Name=KDE HDR Display Correction
Comment=Measure a display, build a KDE HDR ICC profile and verify its tone curve
Exec="$base/hdr-calibration"
Icon=$base/icon.svg
Terminal=false
StartupNotify=true
Categories=Graphics;
Keywords=HDR;ICC;Display;Color;Calibration;KWin;
ENTRY
if command -v desktop-file-validate >/dev/null; then desktop-file-validate "$file"; fi
if command -v kbuildsycoca6 >/dev/null; then kbuildsycoca6 --noincremental >/dev/null 2>&1 || true; fi
printf 'Installed %s\n' "$file"
