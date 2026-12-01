#!/usr/bin/env python3
"""zoom_pairs.py -- pair pictures of ONE box of the global frame, at a scale that resolves single pixels.

render_pairs.sh shows the whole overlap of a pair: right for errors of tens of px, blind for a few px (a 2000 px wide
overlap is drawn at 0.5 image px per global px, and a projection through the whole depth blurs). This script renders a
box you choose -- where the sample is in focus in both views -- as one slice (or a thin projection) through the box
centre, at 1 to 4 image px per global px, view A magenta and view B green (BigStitcher-Spark `screenshot --transform`).
The frame is given by the box, not by the registration: pictures of two registrations of the same project (before and
after a refinement, two candidates) are congruent pixel for pixel and can be compared directly.

  zoom_pairs.py XML OUTDIR --box x0,y0,z0,x1,y1,z1 [--pairs 'A,B;C,D'] [--setups 0-2] [--timepoint 0]
                [--planes xy,xz] [--depth D] [--scale S] [-- screenshot flags]

    zoom_pairs.py /abs/refined.xml /abs/zoom_after --box 900,0,880,1500,600,1130            # every pair of the project's views
    zoom_pairs.py /abs/refined.xml.before_icp /abs/zoom_before --box 900,0,880,1500,600,1130  # the same frame, the start
    zoom_pairs.py solved.xml zoom --box ... --pairs '34,35' --depth 30 -- --range 34=100:900 --range 35=100:1200

  --box     global px, min and max corner (inclusive), the same grammar as crosscorrelate_pairs.sh: use ONE box for both
            checks. Take it from the overview pictures (screenshots.json lists the box and the scale of every image) or
            from where the interest points lie. A few hundred px per side is enough.
  --planes  xy (looking along z), xz (along y), yz (along x); default xy,xz. The slice goes through the box centre.
  --depth   0 (default) = one slice; D > 0 = maximum projection over D global px around the centre. A thin projection
            (10 to 40 px) helps when the two views have different point spread functions and a single slice shows
            different parts of a structure.
  --scale   image px per global px (default: the box fitted into 1024 px, between 1 and 4)

Display ranges: `screenshot` takes them from each view's whole volume, which leaves a dim box in one colour. With Pillow
installed every image is therefore rendered twice: the 1st and 99.5th percentile of each view INSIDE the first picture
become the ranges of the second (--percentiles LOW,HIGH changes them, --view-ranges keeps the first; the brightest
half percent saturates, which is what makes the fainter structure visible). --ranges-from OTHER/zoom.json reuses the ranges of
another run, so that before and after are drawn alike. Explicit `-- --range S=lo:hi` (or --min / --max) always win.

Output: OUTDIR/zoom_s<A>_s<B>_<plane>.png and zoom.json (box, scale, display ranges, the command of every image).
Reading: white = the views agree; magenta / green doubles = misaligned by the double's distance divided by the scale.
Stdlib only. The XML is only read. Needs the `screenshot` launcher: SCREENSHOT=, BSS=, the xml skill's finder, else the
newest ~/bigstitcher-spark*/. Exit 3: no launcher.
"""
import argparse
import glob
import json
import os
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET

HERE = os.path.dirname(os.path.abspath(__file__))
PLANES = {  # plane -> (horizontal axis, vertical axis, viewing axis, rows of the viewer transform without scale and translation)
    "xy": (0, 1, 2, [[1, 0, 0], [0, 1, 0], [0, 0, 1]]),
    "xz": (0, 2, 1, [[1, 0, 0], [0, 0, 1], [0, -1, 0]]),
    "yz": (1, 2, 0, [[0, 1, 0], [0, 0, 1], [1, 0, 0]]),
}


def find_screenshot():
    s = os.environ.get("SCREENSHOT")
    if s and os.access(s, os.X_OK):
        return s
    b = os.environ.get("BSS")
    if b and os.access(os.path.join(b, "screenshot"), os.X_OK):
        return os.path.join(b, "screenshot")
    finder = os.path.join(HERE, "..", "..", "bigstitcher-xml", "scripts", "find_bigstitcher_spark.sh")
    if os.path.isfile(finder):
        r = subprocess.run(["bash", finder], capture_output=True, text=True)
        d = r.stdout.strip()
        if r.returncode == 0 and os.access(os.path.join(d, "screenshot"), os.X_OK):
            return os.path.join(d, "screenshot")
    for d in sorted(glob.glob(os.path.expanduser("~/bigstitcher-spark*")), reverse=True):
        if os.access(os.path.join(d, "screenshot"), os.X_OK):
            return os.path.join(d, "screenshot")
    print("no 'screenshot' launcher found (BigStitcher-Spark 0.1.4 or later): set SCREENSHOT=/path/to/screenshot or BSS=/dir", file=sys.stderr)
    sys.exit(3)


def parse_ids(spec):
    out = set()
    for tok in spec.split(","):
        tok = tok.strip()
        if "-" in tok:
            a, b = tok.split("-", 1)
            out.update(range(int(a), int(b) + 1))
        elif tok:
            out.add(int(tok))
    return out


def main():
    argv = sys.argv[1:]
    extra = []
    if "--" in argv:
        i = argv.index("--")
        argv, extra = argv[:i], argv[i + 1:]
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("xml")
    ap.add_argument("out")
    ap.add_argument("--box", required=True, help="x0,y0,z0,x1,y1,z1 in global px (min and max corner, inclusive)")
    ap.add_argument("--pairs", help="setup-id pairs 'A,B;C,D' (default: every pair of the selected views)")
    ap.add_argument("--setups", help="view setup ids, e.g. 0-2 (default: all)")
    ap.add_argument("--timepoint", type=int, default=0)
    ap.add_argument("--planes", default="xy,xz")
    ap.add_argument("--depth", type=float, default=0.0, help="0 = one slice (default); D = maximum projection over D global px")
    ap.add_argument("--scale", type=float, default=None, help="image px per global px (default: fit the box into 1024 px, between 1 and 4)")
    ap.add_argument("--view-ranges", action="store_true", help="keep screenshot's per-view display ranges (no second render)")
    ap.add_argument("--percentiles", default="1,99.5", help="percentiles inside the picture that become the display range (default 1,99.5)")
    ap.add_argument("--ranges-from", metavar="ZOOM_JSON", help="use the display ranges of another run's zoom.json (same pairs and planes)")
    a = ap.parse_args(argv)

    shot = find_screenshot()
    xml = os.path.abspath(a.xml)
    if not os.path.isfile(xml):
        sys.exit(f"no such XML: {xml}")
    out = os.path.abspath(a.out)
    os.makedirs(out, exist_ok=True)
    try:
        box = [float(v) for v in a.box.split(",")]
        assert len(box) == 6 and all(box[i + 3] > box[i] for i in range(3))
    except (ValueError, AssertionError):
        sys.exit("--box needs x0,y0,z0,x1,y1,z1 with x1 > x0, y1 > y0, z1 > z0")
    centre = [(box[i] + box[i + 3]) / 2.0 for i in range(3)]
    extent = [box[i + 3] - box[i] + 1 for i in range(3)]
    planes = [p.strip() for p in a.planes.split(",") if p.strip()]
    for p in planes:
        if p not in PLANES:
            sys.exit(f"unknown plane '{p}' (xy, xz, yz)")

    if a.pairs:
        pairs = [tuple(int(v) for v in p.split(",")) for p in a.pairs.split(";") if p.strip()]
    else:
        root = ET.parse(xml).getroot()
        ids = sorted(int(vs.findtext("id")) for vs in root.iter("ViewSetup"))
        if a.setups:
            ids = [i for i in ids if i in parse_ids(a.setups)]
        pairs = [(x, y) for i, x in enumerate(ids) for y in ids[i + 1:]]
        if len(pairs) > 6:
            sys.exit(f"{len(ids)} views give {len(pairs)} pairs: name the pairs to look at with --pairs 'A,B;C,D' (pick_pairs.py), or restrict --setups")
    if not pairs:
        sys.exit("no pair to render")

    longest = max(extent[PLANES[p][i]] for p in planes for i in (0, 1))
    scale = a.scale if a.scale else min(4.0, max(1.0, 1024.0 / longest))
    if scale * longest > 4096:
        scale = 4096.0 / longest
        print(f"NOTE the box is {longest:.0f} px long: drawn at {scale:.2f} image px per global px. Below 1 a shift of a few px cannot be seen: use a smaller box.",
              file=sys.stderr)

    p_lo, p_hi = (float(v) for v in a.percentiles.split(","))
    given = {}
    if a.ranges_from:
        for im in json.load(open(a.ranges_from))["images"]:
            given[(tuple(im["setups"]), im["plane"])] = im["ranges"]
    explicit = any(x in ("--range", "--min", "--max") or x.startswith(("--range=", "--min=", "--max=")) for x in extra)
    try:
        from PIL import Image
    except ImportError:
        Image = None
        if not (explicit or a.view_ranges or a.ranges_from):
            print("NOTE no Pillow: display ranges are those of the whole views; a dim box may show one colour only (-- --range S=lo:hi)", file=sys.stderr)

    def ranges_in_picture(png, ranges, sa, sb):
        """Low / high percentile of each view inside the rendered picture (first view = red channel, second = green)."""
        r, g, _ = Image.open(png).convert("RGB").split()
        new = {}
        for setup, ch in ((sa, r), (sb, g)):
            lo, hi = ranges[str(setup)]
            hist = ch.histogram()
            total, acc, q = float(sum(hist)), 0.0, {}
            for level, n in enumerate(hist):
                acc += n
                for name, frac in (("lo", p_lo / 100.0), ("hi", p_hi / 100.0)):
                    if name not in q and acc >= frac * total:
                        q[name] = level
            a_lo = lo + q["lo"] / 255.0 * (hi - lo)
            a_hi = hi if q["hi"] >= 254 else lo + q["hi"] / 255.0 * (hi - lo)      # clipped: the range was not too wide
            if a_hi - a_lo < 0.02 * (hi - lo):                                      # (almost) nothing of this view in the picture
                a_lo, a_hi = lo, hi
            new[str(setup)] = [round(a_lo, 1), round(a_hi, 1)]
        return new

    env = dict(os.environ, JAVA_TOOL_OPTIONS=(os.environ.get("JAVA_TOOL_OPTIONS", "") + " -Duser.language=en -Duser.country=US").strip())
    tmp = os.path.join(out, "_zoom_tmp")
    images = []
    for (sa, sb) in pairs:
        for p in planes:
            h, v, n, rows = PLANES[p]
            w_px, h_px = max(16, int(round(scale * extent[h]))), max(16, int(round(scale * extent[v])))
            t = [w_px / 2.0, h_px / 2.0, 0.0]
            T = []
            for r in range(3):                                   # screen = scale * rows * (global - centre) + (W/2, H/2, 0)
                T += [scale * x for x in rows[r]] + [t[r] - scale * sum(rows[r][c] * centre[c] for c in range(3))]
            shutil.rmtree(tmp, ignore_errors=True)
            os.makedirs(tmp)
            with open(os.path.join(tmp, "transform.json"), "w") as f:
                json.dump([T], f)
            cmd = [shot, "-x", xml, "-o", tmp, "-vi", f"{a.timepoint},{sa}", "-vi", f"{a.timepoint},{sb}", "--transform", os.path.join(tmp, "transform.json"),
                   "--palette", "fixed", "--width", str(w_px), "--height", str(h_px), "--json"]
            cmd += ["--render", "mip", "--depth", f"{a.depth:g}"] if a.depth > 0 else ["--render", "slice"]
            cmd += extra
            name = f"zoom_s{sa}_s{sb}_{p}.png"
            src = os.path.join(tmp, "transform0.png")

            def render(c):
                if os.path.exists(src):
                    os.remove(src)
                r = subprocess.run(c, capture_output=True, text=True, env=env)
                log = r.stdout + r.stderr
                if r.returncode != 0 or "\nERROR" in "\n" + log or not os.path.isfile(src):
                    with open(os.path.join(out, name + ".log"), "w") as f:
                        f.write(" ".join(c) + "\n" + log)
                    print(f"  {name}: FAILED (see {os.path.join(out, name)}.log)", file=sys.stderr)
                    return None
                try:
                    return json.load(open(os.path.join(tmp, "screenshots.json")))["images"][0].get("ranges", {})
                except (OSError, ValueError, KeyError, IndexError):
                    return {}

            fixed = given.get(((sa, sb), p))
            if fixed and not explicit:
                cmd += [x for k, v in fixed.items() for x in ("--range", f"{k}={v[0]:g}:{v[1]:g}")]
            ranges = render(cmd)
            if ranges is None:
                continue
            if Image is not None and ranges and not (explicit or fixed or a.view_ranges):
                better = ranges_in_picture(src, ranges, sa, sb)
                cmd += [x for k, v in better.items() for x in ("--range", f"{k}={v[0]:g}:{v[1]:g}")]
                ranges = render(cmd)
                if ranges is None:
                    continue
            shutil.move(src, os.path.join(out, name))
            images.append({"file": name, "setups": [sa, sb], "plane": p, "width": w_px, "height": h_px, "ranges": ranges, "command": " ".join(cmd)})
            print(f"  {name:<28} {w_px}x{h_px}  " + ("slice" if a.depth <= 0 else f"mip over {a.depth:g} px")
                  + f" at {'xyz'[n]} = {centre[n]:.0f}  ranges " + ", ".join(f"s{k} {v[0]:.0f}..{v[1]:.0f}" for k, v in ranges.items()))
    shutil.rmtree(tmp, ignore_errors=True)
    json.dump({"xml": xml, "box": box, "centre": centre, "scale": scale, "depth": a.depth, "colors": "first setup of a pair magenta, second green",
               "images": images}, open(os.path.join(out, "zoom.json"), "w"), indent=1)
    print(f"{len(images)} image(s) in {out}: box {a.box}, 1 global px = {scale:.2f} image px (a shift of N px is a double {scale:.2f} x N image px apart)")
    if len(images) < len(pairs) * len(planes):
        sys.exit(1)


if __name__ == "__main__":
    main()
