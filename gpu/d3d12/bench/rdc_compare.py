"""Whether RenderDoc's replay draws what the game drew (docs/d3d12-tools.md, section 6): the targets rdc_check.py saved from the
replay against the game's own dump of the same frame (RX_D3D12_DUMP_TARGETS), byte for byte and, where they differ, by value.

    python -I rdc_compare.py <rdc_check's folder> <dump folder>     each dump file against its best match in the replay
    python -I rdc_compare.py --pair <folder A> <folder B>           two replays of one capture against each other

Prints the targets that differ and a summary; writes compare.json (pair.json) into the (first) folder. Needs numpy. What it
reads and writes is made from the game: it stays on this PC.
"""
import json
import os
import struct
import sys

import numpy as np

TYPED = {1: 2, 9: 10, 19: 41, 20: 41, 23: 24, 27: 28, 33: 34, 39: 41, 45: 41, 47: 49, 53: 54, 55: 56, 60: 61}   # typeless -> typed


def f11(v, mbits):
    e = (v >> mbits) & 0x1f
    m = v & ((1 << mbits) - 1)
    out = np.where(e == 0, m / (1 << mbits) * 2.0 ** -14, (1 + m / (1 << mbits)) * 2.0 ** (e.astype(np.float64) - 15))
    return np.where(e == 31, np.inf, out)


def load(path):
    """(bytes of mip 0's layers, DXGI format, width, height, layers): DX10 headers alone, as both write them"""
    b = open(path, "rb").read()
    h, w = struct.unpack_from("<II", b, 12)
    if b[84:88] != b"DX10":
        raise SystemExit("%s: not a DX10 DDS" % path)
    fmt, dim, misc, arr = struct.unpack_from("<IIII", b, 128)
    n = struct.unpack_from("<I", b, 24)[0] if dim == 4 else max(1, arr) * (6 if misc & 4 else 1)   # (a cube's arraySize counts cubes)
    return b[148:], TYPED.get(fmt, fmt), w, h, n


def values(d, fmt, w, h, n):
    """the texels as floats (n, h, w, channels), or None for a format not read here"""
    k = w * h * n
    if fmt == 26:
        v = np.frombuffer(d[: k * 4], np.uint32).reshape(n, h, w)
        return np.stack([f11(v & 0x7ff, 6), f11((v >> 11) & 0x7ff, 6), f11((v >> 22) & 0x3ff, 5)], -1)
    table = {2: (np.float32, 4, 1), 10: (np.float16, 4, 1), 28: (np.uint8, 4, 255), 29: (np.uint8, 4, 255), 87: (np.uint8, 4, 255),
             34: (np.float16, 2, 1), 41: (np.float32, 1, 1), 40: (np.float32, 1, 1), 54: (np.float16, 1, 1),
             56: (np.uint16, 1, 65535), 49: (np.uint8, 2, 255), 61: (np.uint8, 1, 255)}
    if fmt not in table:
        return None
    t, c, scale = table[fmt]
    return np.frombuffer(d[: k * c * np.dtype(t).itemsize], t).reshape(n, h, w, c).astype(np.float64) / scale


def compare(pa, pb):
    da, fa, wa, ha, na = load(pa)
    db, fb, wb, hb, nb = load(pb)
    row = {"size": "%dx%dx%d" % (wb, hb, nb), "format": fb}
    if (wa, ha, na) != (wb, hb, nb) or len(da) != len(db):
        row["state"] = "sizes differ: %dx%dx%d" % (wa, ha, na)
        return row
    if da == db:
        row["state"] = "identical"
        return row
    texel = len(db) // (wb * hb * nb)
    if texel in (1, 2, 4, 8, 16):
        a, c = np.frombuffer(da, np.uint8).reshape(-1, texel), np.frombuffer(db, np.uint8).reshape(-1, texel)
        row["texels_differ_pct"] = round(float(np.mean(np.any(a != c, axis=1))) * 100, 3)
    va, vb = values(da, fa, wa, ha, na), values(db, fb, wb, hb, nb)
    if va is None or vb is None or va.shape != vb.shape:
        row["state"] = "bytes differ"
        return row
    fin = np.isfinite(va) & np.isfinite(vb)
    diff = np.abs(np.where(fin, va, 0) - np.where(fin, vb, 0))
    row.update(max_abs_diff=float(diff.max()), mean_abs_diff=float(diff.mean()),
               mean_a=float(np.where(np.isfinite(va), va, 0).mean()), mean_b=float(np.where(np.isfinite(vb), vb, 0).mean()),
               nonfinite_mismatch=int(np.sum(np.isfinite(va) != np.isfinite(vb))))
    row["state"] = "values differ" if row["max_abs_diff"] > 1e-3 or row["nonfinite_mismatch"] else "equal within 1e-3"
    return row


def finish(rows, folder, name):
    for r in sorted(rows, key=lambda r: -r.get("mean_abs_diff", 0)):
        if r["state"] != "identical":
            print(json.dumps(r))
    kinds = {}
    for r in rows:
        kinds[r["state"].split(":")[0]] = kinds.get(r["state"].split(":")[0], 0) + 1
    print("summary: %d targets: %s" % (len(rows), kinds))
    with open(os.path.join(folder, name), "w", encoding="utf-8") as f:
        json.dump({"rows": rows, "summary": kinds}, f, indent=1)


def main():
    if len(sys.argv) == 4 and sys.argv[1] == "--pair":
        a, b = sys.argv[2], sys.argv[3]
        rows = []
        for f in sorted(os.listdir(a)):
            if f.startswith("rdc_") and f.endswith(".dds") and os.path.exists(os.path.join(b, f)):
                rows.append(dict(compare(os.path.join(a, f), os.path.join(b, f)), file=f))
        finish(rows, a, "pair.json")
        return 0
    if len(sys.argv) != 3:
        print(__doc__)
        return 2
    check, dump = sys.argv[1], sys.argv[2]
    with open(os.path.join(check, "report.json"), encoding="utf-8") as f:
        saved = json.load(f).get("saved", [])
    by_dump = {}
    for s in saved:
        by_dump.setdefault(s["dump"], []).append(s["rdc"])
    rows = []
    for f, cands in sorted(by_dump.items()):
        best = None
        for c in cands:   # (a target made again at the same address and size: the closest of them)
            r = dict(compare(os.path.join(check, c), os.path.join(dump, f)), file=c)
            key = (r["state"] != "identical", r.get("mean_abs_diff", float("inf")))
            if best is None or key < best[0]:
                best = (key, r)
        rows.append(best[1])
    print("%d of the dump's %d files are targets the replay has" % (len(rows), len([f for f in os.listdir(dump) if f.endswith(".dds")])))
    finish(rows, check, "compare.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
