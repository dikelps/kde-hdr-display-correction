"""Fetch the exact wheels used by the x86-64 KDE SDK 6.10 build."""
import concurrent.futures
import hashlib
import json
from pathlib import Path
import sys
import urllib.request


def fetch(entry, destination):
    filename = entry["filename"]
    if Path(filename).name != filename:
        raise ValueError("Wheel filenames must be relative to the wheel directory.")
    content = urllib.request.urlopen(entry["url"], timeout=45).read()
    if hashlib.sha256(content).hexdigest() != entry["sha256"]:
        raise ValueError(f"Checksum mismatch for {filename}")
    (destination / filename).write_bytes(content)
    print(filename, flush=True)


def main():
    manifest = Path(__file__).with_name("wheels.json")
    destination = Path(sys.argv[1])
    destination.mkdir(parents=True, exist_ok=True)
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda entry: fetch(entry, destination), json.loads(manifest.read_text())))


if __name__ == "__main__":
    main()
