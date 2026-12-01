#!/usr/bin/env python3
"""
Cross-correlation check of a registration on the IMAGE DATA: how far apart are two registered views really?

Independent of the interest points: every view is fused ALONE into the same box of the global frame (BigStitcher-Spark
`fusion`, one view per channel), the volumes are band-passed, and for every pair the 3-D shift that maximises their
normalised cross-correlation is reported. A perfect registration gives a shift of 0. Use it when a pair has few or no
correspondences, when the pictures are inconclusive, or to compare candidate registrations of the same data.
It is a CHECK, not a registration: do not apply the shift it reports (then nothing independent is left to check with).

Driven by crosscorrelate_pairs.sh, which calls the two steps of this script around the fusion:

  crosscorrelation.py plan XML OUTDIR [--setups 0-5] [--timepoint T] [--pairs 'A,B;C,D'] [--box x0,y0,z0,x1,y1,z1]
                                      [--max-voxels 3e8] [--max-pairs 12]
      XML is a WORKING COPY of the project (it is rewritten): adds one <BoundingBoxDefinition> per box to it and
      writes OUTDIR/plan.json and OUTDIR/plan.tsv (what to fuse). Boxes are in global px, max inclusive. Without
      --box every pair gets the intersection of its two registered bounding boxes, cut down around its centre to
      --max-voxels; with --box all pairs share that one box (put it where the sample is).

  crosscorrelation.py measure OUTDIR [--downsample 2] [--search 40] [--sigmas 1.5,8] [--min-overlap 0.3]
                                     [--keep-zeros] [--no-pictures] [--json OUT.json]
      reads the fused containers named in plan.json (OME-Zarr v2, uncompressed or gzip) and prints, per pair:
      the shift (x, y, z, global px) by which view A is displaced against view B, its length, its part along and
      across the optical (z) axis of the more coarsely sliced view, the correlation at the peak, at zero shift and
      the best value elsewhere, and the common volume. Writes OUTDIR/crosscorrelation.json and, with Pillow,
      magenta / green projections of the band-passed pair (cc_sA_sB_xy.png, _xz.png).

How it measures: the fused volumes are block-averaged to a grid of --downsample global px; a voxel counts for a view
only where the view has data (from the XML: inside its image, one pixel in from the border; and not exactly 0, the
padding of a deskewed or cropped stack, unless --keep-zeros); band-pass = difference
of two Gaussians (--sigmas, in grid steps) normalised by the mask; then the Pearson correlation of the two volumes
over their common voxels for every shift up to --search px per axis (FFT), its maximum refined by a parabola per axis.
Shifts that leave less than --min-overlap of the common volume are not considered.

Reading the result (details: references/quality-metrics.md, section 4):
  * the method has its own scatter, largest along the optical axis of a view with coarse z sampling or a long PSF:
    measure a pair that is known to be good in the same dataset first and read every other pair against it
  * a peak that barely exceeds the "elsewhere" value is a broad or ambiguous peak: trust the direction, not the px
  * it reports ONE shift per box: scale, shear, rotation or a local error inside the box are not seen

Needs numpy; scipy (faster FFT) and Pillow (pictures) are used when present.
"""
import argparse
import json
import math
import os
import sys
import xml.etree.ElementTree as ET
import zlib

try:
    import numpy as np
except ImportError:
    sys.exit("crosscorrelation.py needs numpy (pip install numpy); point PY at a python that has it")

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from registration_report import aabb, load, parse_ids  # noqa: E402

try:
    import scipy.fft as _fft
    _FFT_KW = {"workers": -1}
except ImportError:
    _fft = np.fft
    _FFT_KW = {}

BOX_PREFIX = "cc_"


# ------------------------------------------------------------------------------------------------------------ plan

def crop_to_budget(lo, hi, max_voxels, keep=64):
    """Shrink an integer box (max inclusive) around its centre until it holds at most max_voxels. The long sides are
    cut first, down to a common length, so the box becomes as cubic as the budget allows; no side below `keep` px."""
    ext = [h - l + 1 for l, h in zip(lo, hi)]
    if ext[0] * ext[1] * ext[2] <= max_voxels:
        return list(lo), list(hi)
    e = sorted(ext)
    side = max_voxels ** (1 / 3)                          # all three sides cut to one length ...
    if side > e[0]:
        side = (max_voxels / e[0]) ** 0.5                 # ... or the two longer ones ...
        if side > e[1]:
            side = max_voxels / (e[0] * e[1])             # ... or only the longest
    side = max(keep, int(side))
    lo, hi = list(lo), list(hi)
    for d in range(3):
        if ext[d] > side:
            c = (lo[d] + hi[d]) // 2
            lo[d], hi[d] = c - side // 2, c - side // 2 + side - 1
    return lo, hi


def plan(a):
    setups, views, missing = load(a.xml)
    tps = sorted({t for t, _ in views})
    tp = a.timepoint if a.timepoint is not None else tps[0]
    sel = parse_ids(a.setups) if a.setups else None
    ids = sorted(s for t, s in views if t == tp and (t, s) not in missing and (sel is None or s in sel)
                 and setups.get(s, {}).get("size"))
    if len(ids) < 2:
        sys.exit(f"fewer than two views at timepoint {tp}" + (f" within setups {a.setups}" if a.setups else ""))
    box = {s: aabb(views[(tp, s)]["M"], setups[s]["size"]) for s in ids}

    def overlap(p, q):
        lo, hi = np.maximum(box[p][0], box[q][0]), np.minimum(box[p][1], box[q][1])
        return (lo, hi) if np.all(hi - lo > 1) else None

    if a.pairs and a.pairs != "overlapping":
        pairs = [tuple(int(x) for x in p.split(",")) for p in a.pairs.split(";") if p.strip()]
        for p, q in pairs:
            if p not in box or q not in box:
                sys.exit(f"pair {p},{q}: not both among the selected views {ids}")
    else:
        pairs = [(p, q) for i, p in enumerate(ids) for q in ids[i + 1:] if overlap(p, q)]
        if len(pairs) > a.max_pairs:
            sys.exit(f"{len(pairs)} overlapping pairs; name the ones to check with --pairs 'A,B;C,D' (pick_pairs.py), "
                     f"or raise --max-pairs")
    if not pairs:
        sys.exit("no overlapping pair of views")

    boxes = []
    if a.box:
        v = [int(round(float(x))) for x in a.box.split(",")]
        if len(v) != 6 or any(v[i + 3] <= v[i] for i in range(3)):
            sys.exit("--box wants x0,y0,z0,x1,y1,z1 in global px with x1 > x0, ...")
        lo, hi = v[:3], v[3:]
        inside = [s for s in ids if np.all(box[s][1] > lo) and np.all(box[s][0] < hi)]
        use = [(p, q) for p, q in pairs if p in inside and q in inside]
        if not use:
            sys.exit("no selected pair has both views inside --box")
        boxes.append({"name": BOX_PREFIX + "0", "min": lo, "max": hi, "pairs": use})
    else:
        for i, (p, q) in enumerate(pairs):
            o = overlap(p, q)
            if o is None:
                print(f"skipping pair {p},{q}: the registered bounding boxes do not intersect", file=sys.stderr)
                continue
            lo = [int(math.ceil(x)) for x in o[0]]
            hi = [int(math.floor(x)) for x in o[1]]
            full = [h - l + 1 for l, h in zip(lo, hi)]
            lo, hi = crop_to_budget(lo, hi, a.max_voxels)
            b = {"name": f"{BOX_PREFIX}{i}", "min": lo, "max": hi, "pairs": [(p, q)]}
            if [h - l + 1 for l, h in zip(lo, hi)] != full:
                b["cropped_from"] = full
            boxes.append(b)
    for b in boxes:
        b["views"] = sorted({s for pr in b["pairs"] for s in pr})
        b["container"] = f"fused_{b['name']}.zarr"
        b["size"] = [h - l + 1 for l, h in zip(b["min"], b["max"])]

    # the boxes go into the working copy of the XML, in global coordinates
    tree = ET.parse(a.xml)
    root = tree.getroot()
    bbs = root.find("BoundingBoxes")
    if bbs is None:
        bbs = ET.SubElement(root, "BoundingBoxes")
    for e in [e for e in bbs.findall("BoundingBoxDefinition") if (e.get("name") or "").startswith(BOX_PREFIX)]:
        bbs.remove(e)
    for b in boxes:
        e = ET.SubElement(bbs, "BoundingBoxDefinition", {"name": b["name"]})
        ET.SubElement(e, "min").text = " ".join(str(x) for x in b["min"])
        ET.SubElement(e, "max").text = " ".join(str(x) for x in b["max"])
    tree.write(a.xml, encoding="UTF-8", xml_declaration=True)

    os.makedirs(a.out, exist_ok=True)
    out = {"xml": os.path.abspath(a.xml), "timepoint": tp, "boxes": boxes,
           "views": {str(s): {"name": setups[s]["name"], "size": setups[s]["size"], "M": views[(tp, s)]["M"].tolist()} for s in ids}}
    with open(os.path.join(a.out, "plan.json"), "w") as f:
        json.dump(out, f, indent=1)
    # for the shell: BOX name container channels signature / VIEW name channel timepoint setup
    with open(os.path.join(a.out, "plan.tsv"), "w") as f:
        for b in boxes:
            sig = ",".join(str(x) for x in b["min"] + b["max"]) + ":" + ",".join(str(s) for s in b["views"])
            f.write(f"BOX\t{b['name']}\t{b['container']}\t{len(b['views'])}\t{sig}\n")
            for c, s in enumerate(b["views"]):
                f.write(f"VIEW\t{b['name']}\t{c}\t{tp}\t{s}\n")
    total = 0
    for b in boxes:
        vox = b["size"][0] * b["size"][1] * b["size"][2]
        total += vox * len(b["views"])
        crop = f" (cut down from {'x'.join(map(str, b['cropped_from']))} around the centre)" if "cropped_from" in b else ""
        print(f"box {b['name']}: {b['min']} .. {b['max']} = {'x'.join(map(str, b['size']))} px{crop}; views {b['views']}; "
              f"pairs {' '.join(f's{p}-s{q}' for p, q in b['pairs'])}")
    print(f"{len(boxes)} box(es), {sum(len(b['views']) for b in boxes)} single-view fusions, "
          f"{total * 4 / 1e9:.1f} GB of float32 to write; timepoint {tp}")


# --------------------------------------------------------------------------------------------------------- measure

def read_fused(container, channel, f):
    """Channel `channel` of level 0 of an OME-Zarr v2 container written by BigStitcher-Spark (t, c, z, y, x),
    block-averaged by f in every direction. Returns the (z, y, x) float32 volume and, per block, whether none of
    its voxels is exactly 0 (the value of the padding of a deskewed, cropped or masked stack)."""
    level = os.path.join(container, "0")
    meta = json.load(open(os.path.join(level, ".zarray")))
    comp = (meta.get("compressor") or {}).get("id")
    if comp not in (None, "gzip", "zlib"):
        sys.exit(f"{container}: compression '{comp}' is not readable here; create the container with -c Raw (or Gzip)")
    dt = np.dtype(meta["dtype"])
    sep = meta.get("dimension_separator", ".")
    Z, Y, X = meta["shape"][2:]
    cz, cy, cx = meta["chunks"][2:]
    if cz % f or cy % f or cx % f:
        sys.exit(f"--downsample {f} must divide the chunk size {cz},{cy},{cx}")
    Zo, Yo, Xo = Z // f, Y // f, X // f
    out = np.zeros((Zo, Yo, Xo), np.float32)
    nonzero = np.zeros((Zo, Yo, Xo), bool)
    found = 0
    for kz in range(-(-Z // cz)):
        slab = np.zeros((cz, -(-Y // cy) * cy, -(-X // cx) * cx), np.float32)
        for ky in range(-(-Y // cy)):
            for kx in range(-(-X // cx)):
                p = os.path.join(level, sep.join(str(i) for i in (0, channel, kz, ky, kx)))
                if not os.path.exists(p):
                    continue
                raw = open(p, "rb").read()
                if comp == "gzip":
                    raw = zlib.decompress(raw, 31)
                elif comp == "zlib":
                    raw = zlib.decompress(raw)
                slab[:, ky * cy:(ky + 1) * cy, kx * cx:(kx + 1) * cx] = np.frombuffer(raw, dt).reshape(cz, cy, cx)
                found += 1
        z0 = kz * cz
        n = (min(z0 + cz, Zo * f) - z0) // f
        if n > 0:
            blocks = slab[:n * f, :Yo * f, :Xo * f].reshape(n, f, Yo, f, Xo, f)
            out[z0 // f:z0 // f + n] = blocks.mean((1, 3, 5))
            nonzero[z0 // f:z0 // f + n] = (blocks != 0).all((1, 3, 5))
    if not found:
        sys.exit(f"{container}: channel {channel} holds no data (did the fusion of that view run?)")
    return out, nonzero


def view_mask(M, size, box_min, shape, f):
    """Where the view has data, on the grid of read_fused: a block counts when all its voxels lie inside the view's
    image, one pixel in from its border. M maps the view's pixels to the global frame."""
    Zo, Yo, Xo = shape
    Minv = np.linalg.inv(np.array(M))
    xs = box_min[0] + np.arange(Xo * f, dtype=np.float64)
    ys = box_min[1] + np.arange(Yo * f, dtype=np.float64)
    out = np.zeros(shape, bool)
    nb = max(1, 16 // f)                                   # blocks of z per step: bounds the temporary arrays
    for b0 in range(0, Zo, nb):
        b1 = min(Zo, b0 + nb)
        zs = box_min[2] + np.arange(b0 * f, b1 * f, dtype=np.float64)
        inside = np.ones((len(zs), Yo * f, Xo * f), bool)
        for k in range(3):
            loc = (Minv[k, 0] * xs)[None, None, :] + (Minv[k, 1] * ys)[None, :, None] + (Minv[k, 2] * zs)[:, None, None] + Minv[k, 3]
            inside &= (loc >= 1) & (loc <= size[k] - 2)
        out[b0:b1] = inside.reshape(b1 - b0, f, Yo, f, Xo, f).all((1, 3, 5))
    return out


def fast_len(n):
    """smallest FFT-friendly length >= n (factors 2, 3, 5)"""
    while True:
        m = n
        for p in (2, 3, 5):
            while m % p == 0:
                m //= p
        if m == 1:
            return n
        n += 1


def smooth(a, sigma, fs):
    """Gaussian of `sigma` grid steps, by FFT on the zero-padded size fs (so nothing wraps around)"""
    F = _fft.rfftn(a, s=fs, axes=(0, 1, 2), **_FFT_KW)
    for ax, n in enumerate(fs):
        k = np.fft.rfftfreq(n) if ax == 2 else np.fft.fftfreq(n)
        g = np.exp(-2.0 * (np.pi * sigma * k) ** 2)
        F *= g.reshape([-1 if i == ax else 1 for i in range(3)])
    return _fft.irfftn(F, s=fs, axes=(0, 1, 2), **_FFT_KW)[:a.shape[0], :a.shape[1], :a.shape[2]]


def bandpass(a, mask, sigmas):
    """difference of two Gaussians of the masked volume, each normalised by the smoothed mask; 0 outside the mask"""
    m = mask.astype(np.float32)
    am = a * m
    pad = int(math.ceil(3 * max(sigmas)))
    fs = [fast_len(n + pad) for n in a.shape]
    lo, hi = (smooth(am, s, fs) / np.maximum(smooth(m, s, fs), 1e-3) for s in sigmas)
    return np.where(mask, lo - hi, 0).astype(np.float32)


def masked_ncc(b, mb, a, ma, r):
    """Pearson correlation of b(p) with a(p + s) over the voxels where both masks are set, for all shifts |s_i| <= r
    grid steps. Returns (ncc, n) on the FFT grid: index s >= 0 at s, s < 0 at size + s."""
    fs = [fast_len(n + r + 1) for n in a.shape]
    F = lambda x: _fft.rfftn(x, s=fs, axes=(0, 1, 2), **_FFT_KW)

    def corr(x, y):                                        # sum_p x(p) y(p + s)
        return _fft.irfftn(np.conj(F(x)) * F(y), s=fs, axes=(0, 1, 2), **_FFT_KW)
    ma, mb = ma.astype(np.float32), mb.astype(np.float32)
    a, b = a * ma, b * mb
    n = np.maximum(corr(mb, ma), 1e-6)
    sb, sa, sab = corr(b, ma), corr(mb, a), corr(b, a)
    sbb, saa = corr(b * b, ma), corr(mb, a * a)
    den = np.sqrt(np.maximum(sbb - sb ** 2 / n, 0) * np.maximum(saa - sa ** 2 / n, 0))
    return np.where(den > 1e-6, (sab - sa * sb / n) / np.maximum(den, 1e-6), 0), n, fs


def find_peak(ncc, n, fs, r, nmin, far=6):
    """the best shift within +-r grid steps where at least nmin voxels overlap: (shift z,y,x in grid steps with a
    parabola per axis, value at the peak, value at zero shift, best value at least `far` steps away from the peak)"""
    idx = [np.r_[0:r + 1, f - r:f] for f in fs]            # shifts 0..r, -r..-1
    sub = np.where(n[np.ix_(*idx)] >= nmin, ncc[np.ix_(*idx)], -1.0)
    k = np.unravel_index(np.argmax(sub), sub.shape)
    signed = [i if i <= r else i - (2 * r + 1) for i in k]
    shift = []
    for ax in range(3):
        d = 0.0
        if -r < signed[ax] < r:
            lo, hi = list(k), list(k)
            lo[ax] = (k[ax] - 1) % (2 * r + 1)
            hi[ax] = (k[ax] + 1) % (2 * r + 1)
            vl, vm, vh = sub[tuple(lo)], sub[k], sub[tuple(hi)]
            if vl > -1 and vh > -1 and vl - 2 * vm + vh < 0:
                d = 0.5 * (vl - vh) / (vl - 2 * vm + vh)
        shift.append(signed[ax] + d)
    g = np.r_[0:r + 1, -r:0]
    zz, yy, xx = np.meshgrid(g, g, g, indexing="ij")
    away = (zz - signed[0]) ** 2 + (yy - signed[1]) ** 2 + (xx - signed[2]) ** 2 >= far * far
    return shift, float(sub[k]), float(sub[0, 0, 0]), float(sub[away].max()) if away.any() else float("nan")


def write_pictures(out, name, pa, pb, both):
    """magenta (view A) / green (view B) maximum projections of the band-passed volumes inside the common volume"""
    try:
        from PIL import Image
    except ImportError:
        return False
    for axis, plane in ((0, "xy"), (1, "xz")):
        m = both.any(axis)
        chan = []
        for v in (pa, pb):
            p = np.where(both, v, 0).max(axis)
            hi = np.percentile(p[m], 99.7) if m.any() else 1.0
            chan.append(np.clip(p / max(hi, 1e-9), 0, 1))
        rgb = np.stack([chan[0], chan[1], chan[0]], -1)
        Image.fromarray((rgb * 255).astype(np.uint8)).save(os.path.join(out, f"{name}_{plane}.png"))
    return True


def measure(a):
    planned = json.load(open(os.path.join(a.out, "plan.json")))
    f = a.downsample
    r = max(1, int(round(a.search / f)))
    sigmas = [float(x) for x in a.sigmas.split(",")]
    views = planned["views"]
    axis, spacing = {}, {}
    for s, v in views.items():                             # optical (z) axis of every view in the global frame
        col = np.array(v["M"])[:3, 2]
        spacing[s] = float(np.linalg.norm(col))
        axis[s] = col / spacing[s]
    results, pictures = [], None
    for b in planned["boxes"]:
        cont = os.path.join(a.out, b["container"])
        vol, mask, bp = {}, {}, {}
        for c, s in enumerate(b["views"]):
            vol[s], nonzero = read_fused(cont, c, f)
            mask[s] = view_mask(views[str(s)]["M"], views[str(s)]["size"], b["min"], vol[s].shape, f)
            if not a.keep_zeros:
                mask[s] &= nonzero
            bp[s] = bandpass(vol[s], mask[s], sigmas)
        print(f"box {b['name']}: {b['min']} .. {b['max']} = {'x'.join(map(str, b['size']))} px, grid {f} px; data: "
              + ", ".join(f"s{s} {mask[s].mean() * 100:.0f} % of the box" for s in b["views"]))
        for p, q in b["pairs"]:
            both = mask[p] & mask[q]
            res = {"box": b["name"], "a": p, "b": q, "common_voxels": int(both.sum()) * f ** 3}
            if both.sum() < 1000:
                res["status"] = "no common volume"
                print(f"  s{p}-s{q}: no common volume of the two views in this box")
                results.append(res)
                continue
            ncc, n, fs = masked_ncc(bp[q], mask[q], bp[p], mask[p], r)
            sh, peak, zero, other = find_peak(ncc, n, fs, r, a.min_overlap * both.sum())
            s = np.array(sh[::-1]) * f                     # (x, y, z) in global px
            coarse = str(p) if spacing[str(p)] >= spacing[str(q)] else str(q)
            along = float(s @ axis[coarse])
            across = float(np.linalg.norm(s - along * axis[coarse]))
            at_edge = any(abs(v) >= r - 0.5 for v in sh)
            res.update({"status": "ok", "shift": [float(v) for v in s], "length": float(np.linalg.norm(s)),
                        "peak": peak, "zero_shift": zero, "elsewhere": other, "at_search_limit": at_edge,
                        "axis_view": int(coarse), "axis": axis[coarse].tolist(), "axis_spacing": spacing[coarse],
                        "along_axis": along, "across_axis": across,
                        "along": {v: float(s @ axis[v]) for v in (str(p), str(q))}})
            flags = []
            if at_edge:
                flags.append(f"peak at the search limit: raise --search (now {a.search:g} px)")
            if peak < 0.2:
                flags.append("weak correlation: little common structure in this box")
            elif peak - other < 0.03:
                flags.append("peak barely above the best value elsewhere: broad or ambiguous")
            print(f"  s{p}-s{q}: s{p} is displaced by ({s[0]:+.1f}, {s[1]:+.1f}, {s[2]:+.1f}) px against s{q}, length {np.linalg.norm(s):.1f} px"
                  f"  |  along the z axis of s{coarse} ({spacing[coarse]:.1f} px per slice) {along:+.1f} px, across it {across:.1f} px"
                  f"  |  correlation {peak:.3f} at the peak, {zero:.3f} at zero shift, {other:.3f} elsewhere"
                  f"  |  common volume {res['common_voxels'] / 1e6:.0f} Mvox" + ("".join(f"\n      NOTE {x}" for x in flags)))
            res["notes"] = flags
            if not a.no_pictures:
                pictures = write_pictures(a.out, f"cc_s{p}_s{q}", bp[p], bp[q], both)
            results.append(res)
    dst = a.json or os.path.join(a.out, "crosscorrelation.json")
    with open(dst, "w") as fh:
        json.dump({"xml": planned["xml"], "timepoint": planned["timepoint"], "downsample": f, "search": a.search, "sigmas": sigmas,
                   "pairs": results}, fh, indent=1)
    print(f"{len(results)} pair(s); {dst}" + ("; pictures cc_s<A>_s<B>_xy.png / _xz.png (A magenta, B green, band-passed)" if pictures
                                              else ("" if a.no_pictures or pictures is None else "; no pictures (Pillow is not installed)")))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("plan")
    p.add_argument("xml", help="the WORKING COPY of the project XML; the boxes are written into it")
    p.add_argument("out")
    p.add_argument("--setups", help="only these view setups, e.g. 0-5 or 34,35,38")
    p.add_argument("--timepoint", type=int, help="default: the first timepoint of the XML")
    p.add_argument("--pairs", help="'A,B;C,D' (setup ids) or 'overlapping' (default: every pair whose registered boxes intersect)")
    p.add_argument("--box", help="x0,y0,z0,x1,y1,z1 in global px: one box for all pairs instead of each pair's overlap")
    p.add_argument("--max-voxels", type=float, default=3e8, help="largest box that is fused at full resolution (default 3e8 = 1.2 GB per view)")
    p.add_argument("--max-pairs", type=int, default=12, help="refuse more automatic pairs than this (default 12)")
    m = sub.add_parser("measure")
    m.add_argument("out")
    m.add_argument("--downsample", type=int, default=2, help="grid of the correlation in global px, a divisor of the chunk size (default 2)")
    m.add_argument("--search", type=float, default=40, help="largest shift per axis that is looked at, global px (default 40)")
    m.add_argument("--sigmas", default="1.5,8", help="the two Gaussians of the band-pass, in grid steps (default 1.5,8)")
    m.add_argument("--min-overlap", type=float, default=0.3, help="a shift must keep this fraction of the common volume (default 0.3)")
    m.add_argument("--keep-zeros", action="store_true", help="a voxel of value 0 is data (default: it is padding and left out)")
    m.add_argument("--no-pictures", action="store_true")
    m.add_argument("--json", help="default: OUTDIR/crosscorrelation.json")
    a = ap.parse_args()
    plan(a) if a.cmd == "plan" else measure(a)


if __name__ == "__main__":
    main()
