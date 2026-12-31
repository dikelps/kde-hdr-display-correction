"""KWin display profiles. The B2A1 table maps XYZ D50 to the HDR wire signal."""

import ctypes as ct
import datetime
import struct
from pathlib import Path

import numpy as np

from engine.radiometry import BT2020, D65, pq, unpq

D50 = np.array([0.9642, 1.0, 0.8249])
BRADFORD = np.array([[0.8951, 0.2664, -0.1614], [-0.7502, 1.7135, 0.0367], [0.0389, -0.0685, 1.0296]])
ADAPT = np.linalg.solve(BRADFORD, np.diag((BRADFORD @ D50) / (BRADFORD @ D65)) @ BRADFORD)
# ICC lut16 PCS XYZ 1.0 is encoded at 0x8000.
PCS_TO_WORK = np.linalg.inv(ADAPT @ BT2020) * (65535 / 32768)
DRIVE = 400.0
TABLE_SIZE = 4096
T = np.linspace(0.0, 1.0, TABLE_SIZE)
SHAPER = T**0.35
PROBE_SHAPER = np.sqrt(T)
NATIVE = np.array([[0.675781, 0.311523], [0.276367, 0.656250], [0.153320, 0.067383]])


def grid(side):
    return np.moveaxis(np.indices((side,) * 3, dtype=float), 0, -1) / (side - 1)


def fixed(v):
    return np.rint(np.array(v) * 65536).astype(">i4").tobytes()


def u16(v):
    if not np.isfinite(v).all():
        raise ValueError("Nonfinite LUT entry")
    return np.rint(np.clip(v, 0, 1) * 65535).astype(">u2").tobytes()


def xyz(v):
    return b"XYZ \0\0\0\0" + fixed(v)


def desc(s):
    b = s.encode("ascii", "replace")[:100] + b"\0"
    return b"desc" + bytes(4) + struct.pack(">I", len(b)) + b + bytes(78)


def profile_bytes(name, peak, cube, native=NATIVE, drive=DRIVE, shaper=SHAPER):
    side = len(cube)
    if cube.shape != (side, side, side, 3) or side < 2 or side > 129:
        raise ValueError("Invalid ICC cube")
    if not 40 <= peak <= 4000 or cube.min() < -1e-7 or cube.max() > 1 + 1e-7:
        raise ValueError("Invalid display range")
    # mft2: matrix, 3 input shapers, RGB cube (B varies fastest), 3 output tables.
    # PQ encoding here lets the cube interpolate smooth square-root drive levels.
    lut = (
        b"mft2"
        + bytes(4)
        + bytes([3, 3, side, 0])
        + fixed(PCS_TO_WORK)
        + struct.pack(">HH", TABLE_SIZE, TABLE_SIZE)
        + u16(shaper) * 3
        + u16(cube)
        + u16(pq(drive * T * T)) * 3
    )
    native = np.asarray(native)
    prim = np.column_stack([native, 1 - native.sum(1)]).T
    prim = prim @ np.diag(np.linalg.solve(prim, D65))
    tags = {
        b"desc": desc(name),
        b"cprt": b"text" + bytes(4) + b"KDE HDR Calibration\0",
        b"wtpt": xyz(D65),
        b"bkpt": xyz([0, 0, 0]),
        b"lumi": xyz([0, peak, 0]),
        b"chrm": b"chrm" + bytes(4) + struct.pack(">HH", 3, 0) + fixed(native),
        b"B2A1": lut,
        b"B2A0": lut,
    }
    # Matrix/TRC approximation for readers requiring a forward direction.
    trc = b"curv" + bytes(4) + struct.pack(">I", TABLE_SIZE) + u16(unpq(T) / peak)
    for channel, col in zip((b"r", b"g", b"b"), (ADAPT @ prim).T, strict=True):
        tags[channel + b"XYZ"] = xyz(col)
        tags[channel + b"TRC"] = trc
    header = bytearray(128)
    header[8:24] = b"\x02\x20\0\0mntrRGB XYZ "
    now = datetime.datetime.now(datetime.timezone.utc)
    struct.pack_into(">6H", header, 24, *now.timetuple()[:6])
    header[36:40] = b"acsp"
    header[64:68] = struct.pack(">I", 1)
    header[68:80] = fixed(D50)
    header[80:84] = b"KHDR"
    data = header + struct.pack(">I", len(tags)) + bytes(12 * len(tags))
    offsets = {}
    for i, (tag, value) in enumerate(tags.items()):
        if value not in offsets:
            offsets[value] = len(data)
            data.extend(value)
            data.extend(bytes(-len(data) % 4))
        struct.pack_into(">4sII", data, 132 + 12 * i, tag, offsets[value], len(value))
    struct.pack_into(">I", data, 0, len(data))
    return data


def write_profile(path, name, peak, cube, native=NATIVE, shaper=SHAPER):
    data = profile_bytes(name, peak, cube, native, shaper=shaper)
    lib = ct.CDLL("liblcms2.so.2")
    lib.cmsOpenProfileFromMem.restype = ct.c_void_p
    lib.cmsReadTag.restype = ct.c_void_p
    handle = ct.c_void_p(lib.cmsOpenProfileFromMem(bytes(data), len(data)))
    if not handle:
        raise ValueError("Little CMS rejected the profile")
    try:
        for sig in [b"wtpt", b"lumi", b"chrm", b"B2A1", b"B2A0"]:
            if not lib.cmsReadTag(handle, int.from_bytes(sig, "big")):
                raise ValueError(f"Unreadable ICC tag {sig!r}")
    finally:
        lib.cmsCloseProfile(handle)
    path = Path(path)
    part = path.with_suffix(".part")
    part.write_bytes(data)
    part.replace(path)
    return path
