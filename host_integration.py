"""The small host-tool interface shared by the native and Flatpak entry points."""
import os
from pathlib import Path

IN_FLATPAK = Path("/.flatpak-info").exists()
HOST_CONFIG = (
    Path(os.environ.get("HOST_XDG_CONFIG_HOME") or Path.home() / ".config")
    if IN_FLATPAK
    else Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
)
KWIN_CONFIG = HOST_CONFIG / "kwinoutputconfig.json"
HOST_TOOLS = frozenset({"kscreen-doctor", "wayland-info", "busctl", "ddcutil", "spotread", "flatpak"})


def command(name, *args):
    if name not in HOST_TOOLS and (name != "cat" or list(map(str, args)) != [str(KWIN_CONFIG)]):
        raise ValueError(f"Unknown calibration tool {name}")
    arguments = [name, *map(str, args)]
    if IN_FLATPAK:
        return [
            "flatpak-spawn", "--host", "--watch-bus", f"--directory={Path.home()}",
            "--env=LC_ALL=C.UTF-8", "--", *arguments,
        ]
    return arguments
