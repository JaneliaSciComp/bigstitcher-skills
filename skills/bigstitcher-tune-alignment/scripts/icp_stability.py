#!/usr/bin/env python3
"""icp_stability.py -- how far can an ICP result be trusted? Repeats, parameter neighbours, shifted starts, wrong starts.

ICP (iterative closest point) links every interest point to its NEAREST neighbour in the other view, within the ICP max
error (-ime) under the current registration, fits the model and repeats. It always finds links when the points are
dense enough, and their error is below -ime by construction: neither the number of links nor the error shows that the
links are right. This script asks the question the links cannot answer: does the result survive when something that
should not matter is changed?

  icp_stability.py XML OUTDIR --label L --ime 10,20,30 --rme none,5,8 [--setups 0-2] [--fixed 0,2]

XML holds the registration to refine and the label. It is never written: every run works on its own copy
(make_working_copy.py; the interest-point store is copied per run and removed again when the run is read).

Per setting (ICP max error x RANSAC tolerance; `none` = ICP without RANSAC), translation model unless --tm says otherwise:
  repeat  --repeats runs from the registration as it is. RANSAC is randomised: a result that changes between repeats is
          not determined by the links.
  near    every view of --perturb shifted by --near x the ICP error along +-x, +-y, +-z before ICP (six runs per view).
          The true partners are still within reach, so a sound result comes BACK to the same place.
  far     the same views shifted by --far x the ICP error. No true partner is within reach: ICP should REFUSE (pair not
          matched) or find back. A view that ends somewhere else was "matched" on chance links -- their number is the
          number of links that proves nothing in this data with this setting.

Printed per setting: the links per pair, how far every view moved (centre and largest corner displacement, rotation and
scale of the change), the spread of the repeats, the near and far outcomes and a verdict. Then the settings that are
stable are compared with each other: when they do not agree, the answer depends on the parameters.

STABLE is necessary, not sufficient: a result can be reproducibly wrong (a repetitive structure one period off). The
pictures decide, before and after, in a box on the sample at full scale (zoom_pairs.py of the judge skill), and where
they cannot, the cross-correlation check (crosscorrelate_pairs.sh). A view that ICP moves further than the registration could have been off, or any
rotation / scaling it introduces, is suspicious whatever this table says.

Needs numpy and the bigstitcher-judge-alignment skill next to this one (registration_report.py, parse_logs.py), and the
BigStitcher-Spark launchers: BSS=/dir, else the xml skill's finder. Not more than 16 Spark commands run at the same
time on one machine (each takes a SparkUI port), so --jobs is capped at 12.
Output: OUTDIR/runs/<run>/ (XML, logs, result.json), OUTDIR/stability.json, OUTDIR/stability.txt. A rerun reuses
finished runs. Exit 3: no launchers.
"""
import argparse
import glob
import json
import os
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "bigstitcher-judge-alignment", "scripts"))
try:
    import numpy as np
except ImportError:
    sys.exit("icp_stability.py needs numpy (run it with a python that has it)")
try:
    from registration_report import load, corners, parse_ids, decompose   # noqa: E402
    from parse_logs import parse_log                                       # noqa: E402
except ImportError:
    sys.exit("icp_stability.py needs registration_report.py and parse_logs.py of the bigstitcher-judge-alignment skill next to this skill")

AXES = "xyz"


def find_launchers():
    b = os.environ.get("BSS")
    if b and os.access(os.path.join(b, "match-interestpoints"), os.X_OK):
        return os.path.abspath(b)
    finder = os.path.join(HERE, "..", "..", "bigstitcher-xml", "scripts", "find_bigstitcher_spark.sh")
    if os.path.isfile(finder):
        r = subprocess.run(["bash", finder], capture_output=True, text=True)
        d = r.stdout.strip()
        if r.returncode == 0 and os.access(os.path.join(d, "match-interestpoints"), os.X_OK):
            return d
    for d in sorted(glob.glob(os.path.expanduser("~/bigstitcher-spark*")), reverse=True):
        if os.access(os.path.join(d, "match-interestpoints"), os.X_OK):
            return d
    print("no BigStitcher-Spark launchers (match-interestpoints, solver, apply-transformation) found: set BSS=/path/to/launchers", file=sys.stderr)
    sys.exit(3)


def fmt(x):
    return f"{x:g}"


def positions(xml, keys=None):
    """Global position of the centre and the 8 corners of every view's image under the XML's registration."""
    setups, views, missing = load(xml)
    out = {}
    for k in sorted(views):
        if k in missing or not setups.get(k[1], {}).get("size") or (keys is not None and k not in keys):
            continue
        size = setups[k[1]]["size"]
        pts = np.vstack([[[size[0] / 2.0, size[1] / 2.0, size[2] / 2.0, 1.0]], corners(size)])
        out[k] = {"p": (views[k]["M"] @ pts.T).T[:, :3], "M": views[k]["M"]}
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("xml", help="the project (or working copy) with the registration to refine; never written")
    ap.add_argument("out", help="output directory")
    ap.add_argument("--label", required=True, help="interest point label")
    ap.add_argument("--ime", required=True, help="ICP max errors to try, global px, comma-separated (e.g. 10,20,30)")
    ap.add_argument("--rme", required=True, help="RANSAC tolerances to try, global px, comma-separated; 'none' = ICP without RANSAC (e.g. none,5,8)")
    ap.add_argument("--setups", help="view setup ids, e.g. 0-2 (default: all views)")
    ap.add_argument("--timepoint", type=int, default=0)
    ap.add_argument("--fixed", action="append", default=[], metavar="TP,SETUP", help="fixed view of the solve, repeatable (default: the solver's, the first view)")
    ap.add_argument("--tm", default="TRANSLATION", help="model of ICP and of the solve: TRANSLATION (default), RIGID, AFFINE")
    ap.add_argument("--rm", default="NONE", help="regularisation model (default NONE)")
    ap.add_argument("--lambda", dest="lam", default="0.1", help="regularisation weight when --rm is set (default 0.1)")
    ap.add_argument("--repeats", type=int, default=3, help="runs from the given registration per setting (default 3)")
    ap.add_argument("--perturb", action="append", default=[], metavar="TP,SETUP",
                    help="view to shift for the near / far starts, repeatable (default: every view that is not fixed, when there are at most 3)")
    ap.add_argument("--near", type=float, default=0.5, help="near starts: shift = this x the ICP error (default 0.5; 0 = none)")
    ap.add_argument("--far", type=float, default=3.0, help="far (wrong) starts: shift = this x the ICP error (default 3; 0 = none)")
    ap.add_argument("--tol", type=float, default=1.0, help="results closer than this (global px, anywhere in the view) count as the same (default 1)")
    ap.add_argument("--rot-tol", type=float, default=1.0, help="a change with a larger rotation is suspicious, degrees (default 1)")
    ap.add_argument("--scale-tol", type=float, default=0.01, help="a change with a larger |scale - 1| is suspicious (default 0.01)")
    ap.add_argument("--jobs", type=int, default=max(1, min(8, (os.cpu_count() or 2) // 2)), help="runs in parallel (default 8 at most; capped at 12)")
    ap.add_argument("--heap", default="4g", help="Java heap per command (default 4g)")
    ap.add_argument("--match-args", default="", help="extra arguments for match-interestpoints (quoted, e.g. '-ipfr OVERLAPPING_ONLY -rmni 20')")
    ap.add_argument("--solver-args", default="", help="extra arguments for solver")
    ap.add_argument("--keep", action="store_true", help="keep the interest-point copy of every run")
    a = ap.parse_args()

    bss = find_launchers()
    xml = os.path.abspath(a.xml)
    if not os.path.isfile(xml):
        sys.exit(f"no such XML: {xml}")
    out = os.path.abspath(a.out)
    os.makedirs(os.path.join(out, "runs"), exist_ok=True)
    make_copy = os.path.join(HERE, "make_working_copy.py")
    a.jobs = max(1, min(a.jobs, 12))

    tp = a.timepoint
    base = positions(xml)
    sel = parse_ids(a.setups) if a.setups else None
    keys = [k for k in base if k[0] == tp and (sel is None or k[1] in sel)]
    if len(keys) < 2:
        sys.exit("fewer than two views selected")
    base = {k: base[k] for k in keys}
    vi = [x for k in keys for x in ("-vi", f"{k[0]},{k[1]}")] if sel is not None else []
    fixed = [tuple(int(x) for x in f.split(",")) for f in a.fixed]
    for f in fixed:
        if f not in base:
            sys.exit(f"--fixed {f[0]},{f[1]} is not among the selected views")
    fixed_or_first = fixed or [keys[0]]                       # the solver fixes the first view when none is given
    if a.perturb:
        perturb = [tuple(int(x) for x in p.split(",")) for p in a.perturb]
        for p in perturb:
            if p not in base or p in fixed_or_first:
                sys.exit(f"--perturb {p[0]},{p[1]} must be a selected view that is not fixed")
    else:
        perturb = [k for k in keys if k not in fixed_or_first]
        if len(perturb) > 3 and (a.near > 0 or a.far > 0):
            sys.exit(f"{len(perturb)} views are not fixed: name the views to shift with --perturb TP,SETUP (the views in doubt), or --near 0 --far 0")
    imes = [float(x) for x in a.ime.split(",")]
    rmes = [x.strip().lower() for x in a.rme.split(",")]
    for r in rmes:
        if r != "none":
            float(r)

    runs = []
    for ime in imes:
        for rme in rmes:
            sname = f"ime{fmt(ime)}_rme{rme}"
            for i in range(a.repeats):
                runs.append({"setting": sname, "ime": ime, "rme": rme, "kind": "repeat", "name": f"{sname}_repeat{i + 1}", "view": None, "shift": None})
            for kind, factor in (("near", a.near), ("far", a.far)):
                if factor <= 0:
                    continue
                for v in perturb:
                    for ax in range(3):
                        for sign in (1, -1):
                            shift = [0.0, 0.0, 0.0]
                            shift[ax] = sign * factor * ime
                            runs.append({"setting": sname, "ime": ime, "rme": rme, "kind": kind, "view": list(v), "shift": shift,
                                         "name": f"{sname}_{kind}_s{v[1]}_{'p' if sign > 0 else 'm'}{AXES[ax]}"})

    env = dict(os.environ, JAVA_OPTS=f"-Xmx{a.heap} -Dspark.master=local[1]",
               JAVA_TOOL_OPTIONS=(os.environ.get("JAVA_TOOL_OPTIONS", "") + " -Duser.language=en -Duser.country=US").strip())

    def launch(cmd, log):
        with open(log, "w") as f:
            f.write(" ".join(cmd) + "\n")
            f.flush()
            try:
                return subprocess.run(cmd, stdout=f, stderr=subprocess.STDOUT, env=env, timeout=3600).returncode
            except subprocess.TimeoutExpired:
                return 124

    def one(r):
        d = os.path.join(out, "runs", r["name"])
        res_file = os.path.join(d, "result.json")
        if os.path.isfile(res_file):
            return json.load(open(res_file))
        if os.path.exists(d):
            shutil.rmtree(d)
        t0 = time.time()
        res = dict(r, ok=False)
        cp = subprocess.run([sys.executable, make_copy, xml, d], capture_output=True, text=True)
        if cp.returncode != 0:
            res["error"] = "working copy failed: " + (cp.stderr.strip().splitlines() or ["?"])[-1]
            return res
        x = os.path.join(d, os.path.basename(xml))
        if r["shift"]:
            launch([os.path.join(bss, "apply-transformation"), "-x", x, "--translate", ",".join(fmt(s) for s in r["shift"]),
                    "-vi", f"{r['view'][0]},{r['view'][1]}", "--name", "icp_stability.py: test shift"], os.path.join(d, "shift.log"))
        start = positions(x, keys)
        ransac = [] if r["rme"] == "none" else ["--icpUseRANSAC", "-rme", r["rme"]]
        reg = [] if a.rm.upper() == "NONE" else ["--lambda", a.lam]
        launch([os.path.join(bss, "match-interestpoints"), "-x", x, "-l", a.label, "-m", "ICP", "-tm", a.tm, "-rm", a.rm] + reg
               + ["-ime", fmt(r["ime"])] + ransac + ["--clearCorrespondences"] + vi + a.match_args.split() + ["--localSparkBindAddress"],
               os.path.join(d, "match.log"))
        launch([os.path.join(bss, "solver"), "-x", x, "-s", "IP", "-l", a.label, "-tm", a.tm, "-rm", a.rm] + reg
               + [y for f in fixed for y in ("-fv", f"{f[0]},{f[1]}")] + vi + a.solver_args.split() + ["--localSparkBindAddress"],
               os.path.join(d, "solver.log"))
        m, s = parse_log(os.path.join(d, "match.log")), parse_log(os.path.join(d, "solver.log"))
        end = positions(x, keys)
        res.update({"ok": bool(m.get("done")) and m.get("kind") == "match" and not m.get("exceptions"),
                    "solved": bool(s.get("done")) and s.get("kind") == "solver",
                    "pairs": {k: {"n": p.get("inliers", 0), "ok": p["status"] == "ok", "err": p.get("avg_error"), "it": p.get("iterations")}
                              for k, p in m.get("pairs", {}).items()},
                    "connected": s.get("totals", {}).get("views_connected", 0) if s.get("kind") == "solver" else 0,
                    "start": {f"{k[0]},{k[1]}": start[k]["p"].tolist() for k in keys},
                    "end": {f"{k[0]},{k[1]}": end[k]["p"].tolist() for k in keys},
                    "M": {f"{k[0]},{k[1]}": end[k]["M"].tolist() for k in keys},
                    "seconds": round(time.time() - t0, 1)})
        if not res["ok"]:
            res["error"] = "match-interestpoints did not finish (see match.log)"
        if not a.keep:
            for store in ("interestpoints.n5", "interestpoints.zarr"):
                shutil.rmtree(os.path.join(d, store), ignore_errors=True)
        json.dump(res, open(res_file, "w"))
        return res

    t0 = time.time()
    print(f"{len(runs)} runs ({len(imes)} ICP errors x {len(rmes)} RANSAC settings; per setting {a.repeats} repeats"
          + (f", {6 * len(perturb)} near and {6 * len(perturb)} far starts" if perturb and (a.near > 0 or a.far > 0) else "")
          + f"), {a.jobs} at a time, launchers in {bss}", flush=True)
    done = [0]

    def tracked(r):
        res = one(r)
        done[0] += 1
        if done[0] % 20 == 0 or done[0] == len(runs):
            print(f"  [{time.strftime('%H:%M:%S')}] {done[0]} of {len(runs)} runs", flush=True)
        return res

    with ThreadPoolExecutor(a.jobs) as pool:
        results = list(pool.map(tracked, runs))
    failed = [r for r in results if not r.get("ok")]

    # ------------------------------------------------------------------ analysis
    K = [f"{k[0]},{k[1]}" for k in keys]
    free = [k for k in K if tuple(int(x) for x in k.split(",")) not in fixed_or_first]
    P = lambda r, which, k: np.array(r[which][k])                                      # noqa: E731
    dist = lambda A, B: float(np.linalg.norm(A - B, axis=1).max())                      # noqa: E731  largest distance anywhere in the view
    lines, table = [], {}
    w = lines.append
    w(f"ICP stability: {xml}")
    w(f"label {a.label}, model {a.tm}" + (f" regularised with {a.rm} (lambda {a.lam})" if a.rm.upper() != "NONE" else "")
      + f", views {', '.join(K)}, fixed {', '.join(f'{f[0]},{f[1]}' for f in fixed_or_first)}"
      + (f", shifted for the near / far starts: {', '.join(f'{p[0]},{p[1]}' for p in perturb)}" if perturb else ""))
    w(f"same result = within {a.tol:g} px anywhere in the view; near start = {a.near:g} x the ICP error, far start = {a.far:g} x the ICP error")
    if failed:
        w(f"WARNING: {len(failed)} run(s) did not finish, e.g. {failed[0]['name']}: {failed[0].get('error', '?')}")
    chance = {}                                                                         # setting -> most links of a pair behind a false result
    for ime in imes:
        for rme in rmes:
            sname = f"ime{fmt(ime)}_rme{rme}"
            rs = [r for r in results if r["setting"] == sname and r.get("ok")]
            reps = [r for r in rs if r["kind"] == "repeat"]
            row = {"ime": ime, "rme": rme, "verdict": "no result", "why": []}
            table[sname] = row
            w("")
            w(f"== ICP error {fmt(ime)} px, " + ("no RANSAC" if rme == "none" else f"RANSAC {rme} px"))
            if not reps:
                w("   no finished run")
                continue
            pair_keys = sorted({k for r in reps for k in r["pairs"]})
            row["pairs"] = {k: [r["pairs"].get(k, {"n": 0, "ok": False})["n"] if r["pairs"].get(k, {"ok": False})["ok"] else 0 for r in reps] for k in pair_keys}
            matched = [k for k in pair_keys if min(row["pairs"][k]) > 0]
            if len(pair_keys) <= 8:
                w("   links per pair (repeats; 0 = not matched): " + "   ".join(f"{k.replace('>', '-')}: {'/'.join(str(n) for n in row['pairs'][k])}" for k in pair_keys))
            else:
                ns = [n for k in pair_keys for n in row["pairs"][k] if n > 0]
                w(f"   pairs matched in every repeat: {len(matched)} of {len(pair_keys)}; links per matched pair {min(ns) if ns else 0} .. {max(ns) if ns else 0}")
            row["connected"] = [r["connected"] for r in reps]
            ref = {k: np.mean([P(r, "end", k) for r in reps], axis=0) for k in K}       # the result of this setting
            row["spread"] = max(dist(P(r, "end", k), ref[k]) for r in reps for k in K)
            row["views"] = {}
            for k in free:
                kk = tuple(int(x) for x in k.split(","))
                d = ref[k] - base[kk]["p"]
                Mend = np.mean([np.array(r["M"][k]) for r in reps], axis=0)
                dec = decompose(Mend @ np.linalg.inv(base[kk]["M"]))
                v = {"centre_shift": d[0].tolist(), "moved_centre": float(np.linalg.norm(d[0])), "moved_max": float(np.linalg.norm(d, axis=1).max()),
                     "rotation_deg": dec["rotation_deg"], "scales": dec["scales"], "moved": float(np.linalg.norm(d, axis=1).max()) > 1e-6}
                row["views"][k] = v
                sus = []
                if v["moved_max"] > ime:
                    sus.append("moved further than the ICP error")
                if v["rotation_deg"] > a.rot_tol:
                    sus.append(f"rotated {v['rotation_deg']:.2f} deg")
                if max(abs(s - 1) for s in v["scales"]) > a.scale_tol:
                    sus.append(f"scaled {min(v['scales']):.3f}..{max(v['scales']):.3f}")
                v["suspicious"] = sus
                w(f"   view {k}: " + (f"moved by ({d[0][0]:+.1f}, {d[0][1]:+.1f}, {d[0][2]:+.1f}) = {v['moved_centre']:.1f} px at its centre, {v['moved_max']:.1f} px at most"
                                      + (f", rotation {v['rotation_deg']:.3f} deg, scales {min(v['scales']):.4f}..{max(v['scales']):.4f}" if a.tm.upper() != "TRANSLATION" else "")
                                      if v["moved"] else "NOT MOVED (no pair of it matched)")
                  + ("   SUSPICIOUS: " + ", ".join(sus) if sus else ""))
            w(f"   repeats: {len(reps)}, largest difference from their mean {row['spread']:.2f} px; connected views {'/'.join(str(c) for c in row['connected'])} of {len(K)}")
            matched_views = [k for k in free if row["views"][k]["moved"]]
            scatter = row["spread"]                                                     # how far apart the results of this setting lie
            for kind in ("near", "far"):
                kr = [r for r in rs if r["kind"] == kind and f"{r['view'][0]},{r['view'][1]}" in matched_views]
                if not kr:
                    continue
                cnt = {"back": 0, "refused": 0, "elsewhere": 0}
                back_d, worst, links, without = 0.0, 0.0, 0, 0.0
                for r in kr:
                    v = f"{r['view'][0]},{r['view'][1]}"
                    d_others = max([dist(P(r, "end", k), ref[k]) for k in K if k != v] or [0.0])
                    d = max(dist(P(r, "end", v), ref[v]), d_others)
                    if dist(P(r, "end", v), P(r, "start", v)) < 1e-3:               # the shifted view was left where it was put: none of its pairs matched
                        r["outcome"] = "refused"
                        without = max(without, d_others)                             # the other views were solved without it
                    elif d <= ime:                                                   # the result is within reach of where this run ended: the same answer, to d px
                        r["outcome"] = "back"
                        back_d = max(back_d, d)
                    else:                                                            # another place altogether
                        r["outcome"] = "elsewhere"
                        worst = max(worst, d)
                        links = max([links] + [p["n"] for pk, p in r["pairs"].items() if p["ok"] and v in pk.split(">")])
                    r["distance"] = d
                    cnt[r["outcome"]] += 1
                scatter = max(scatter, back_d)
                row[kind] = dict(cnt, runs=len(kr), back_within=back_d, worst=worst, links=links, others_without_view=without)
                back = f"{cnt['back']} came back" + (f" (to within {back_d:.1f} px)" if cnt["back"] else "")
                if kind == "near":
                    w(f"   near starts ({len(kr)}): {back}, {cnt['refused']} not matched, {cnt['elsewhere']} ended elsewhere"
                      + (f" (up to {worst:.1f} px from the result)" if cnt["elsewhere"] else ""))
                else:
                    w(f"   far starts ({len(kr)}): {cnt['refused']} refused, {back}, {cnt['elsewhere']} FALSE RESULTS"
                      + (f" (up to {worst:.1f} px from the result, on up to {links} links per pair)" if cnt["elsewhere"] else ""))
                    if cnt["elsewhere"]:
                        chance[sname] = links
                    if without > a.tol:
                        w(f"      while a shifted view was refused, the other views ended up to {without:.1f} px from the result: they are held to")
                        w("      that extent by their links to it, i.e. the pairs do not fully agree with each other")
            row["scatter"] = scatter
            why = row["why"]
            lost = "near" in row and row["near"]["back"] < row["near"]["runs"]
            false = "far" in row and row["far"]["elsewhere"] > 0
            incomplete = min(row["connected"]) < len(K) or len(matched_views) < len(free)
            if incomplete:
                why.append(f"not every view matched ({min(row['connected'])} of {len(K)} connected"
                           + (f"; not moved: {', '.join(k for k in free if k not in matched_views)}" if len(matched_views) < len(free) else "") + ")")
            if lost:
                why.append(f"{row['near']['runs'] - row['near']['back']} of {row['near']['runs']} near starts did not come back")
            if false:
                why.append(f"{row['far']['elsewhere']} of {row['far']['runs']} wrong starts gave a result")
            if scatter > a.tol:
                why.append(f"the result depends on the repeat or the start by up to {scatter:.1f} px")
            sus = sorted({x for k in free for x in row["views"][k]["suspicious"]})
            row["suspicious"] = sus
            row["ref"] = {k: ref[k].tolist() for k in K}
            row["verdict"] = "UNSTABLE" if (lost or false) else "INCOMPLETE" if incomplete else "LOOSE" if scatter > a.tol else "STABLE"
            w(f"   -> {row['verdict']}" + (": " + "; ".join(why) if why else "") + ("   SUSPICIOUS: " + ", ".join(sus) if sus else ""))

    # ------------------------------------------------------------------ do the stable settings agree?
    stable = [s for s, row in table.items() if row["verdict"] == "STABLE"]
    groups = []
    for s in stable:
        for g in groups:
            if max(dist(np.array(table[s]["ref"][k]), np.array(table[g[0]]["ref"][k])) for k in K) <= 2 * a.tol:
                g.append(s)
                break
        else:
            groups.append([s])
    name = lambda s: f"{fmt(table[s]['ime'])}/{table[s]['rme']}"                        # noqa: E731
    w("")
    w("== summary")
    med = lambda v: int(np.median(v))                                                   # noqa: E731
    w(f"   {'ICP err':>7} {'RANSAC':>6}  {'links per pair':<24} {'moved px, per view':<22} {'scatter':>7}  {'wrong starts':<30} verdict")
    for sname, row in table.items():
        if "pairs" not in row:
            w(f"   {fmt(row['ime']):>7} {row['rme']:>6}  no finished run")
            continue
        pk = sorted(row["pairs"])
        ns = [med(row["pairs"][k]) for k in pk]
        links = " / ".join(str(n) for n in ns) if len(pk) <= 4 else f"{min(ns)}..{max(ns)} in {len(pk)} pairs, {sum(n == 0 for n in ns)} failed"
        mv = [row["views"][k]["moved_max"] for k in free]
        moved = "  ".join(f"{m:.1f}" for m in mv) if len(mv) <= 4 else f"median {np.median(mv):.1f}, max {max(mv):.1f}"
        far = row.get("far")
        wrong = f"{far['refused']} refused, {far['back']} back, {far['elsewhere']} false" if far else "-"
        w(f"   {fmt(row['ime']):>7} {row['rme']:>6}  {links:<24} {moved:<22} {row['scatter']:7.1f}  {wrong:<30} {row['verdict']}"
          + ("  SUSPICIOUS" if row["suspicious"] else ""))
    if len(pk_all := sorted({k for row in table.values() for k in row.get("pairs", {})})) <= 4:
        w(f"   pairs: {' / '.join(k.replace('>', '-') for k in pk_all)}; views that can move: {', '.join(free)}")
    w("   links: the median of the repeats; 0 = pair not matched. A pair at or near the minimum number of links carries no weight.")
    w("   scatter = how far the results of one setting lie apart (repeats, near starts, wrong starts that came back), px")
    w("   STABLE: scatter within the tolerance, no wrong start accepted. LOOSE: the same answer, but only to the scatter.")
    w("   UNSTABLE: a near start was lost or a wrong start gave another result. INCOMPLETE: a view was not matched.")
    if len(groups) == 1:
        w(f"   the {len(stable)} stable setting(s) give the same result (within {2 * a.tol:g} px)")
    elif len(groups) > 1:
        w(f"   the stable settings give {len(groups)} DIFFERENT results: the answer depends on the parameters. Do not pick by the number of links.")
        for i, g in enumerate(groups):
            mv = "; ".join(f"view {k} ({table[g[0]]['views'][k]['centre_shift'][0]:+.1f}, {table[g[0]]['views'][k]['centre_shift'][1]:+.1f}, "
                           f"{table[g[0]]['views'][k]['centre_shift'][2]:+.1f})" for k in free)
            lk = " / ".join(str(med(table[g[0]]["pairs"][k])) for k in sorted(table[g[0]]["pairs"])) if len(table[g[0]]["pairs"]) <= 4 else ""
            w(f"     result {i + 1}: {', '.join(name(s) for s in g)}   {mv}" + (f"   links {lk}" if lk else ""))
        for i in range(len(groups)):
            for j in range(i + 1, len(groups)):
                d = {k: dist(np.array(table[groups[i][0]]["ref"][k]), np.array(table[groups[j][0]]["ref"][k])) for k in free}
                w(f"     result {i + 1} and result {j + 1} differ by " + ", ".join(f"{d[k]:.1f} px (view {k})" for k in free))
    else:
        w("   no stable setting: do not apply any of these results")
    if chance:
        w(f"   chance level: a view put where no true partner was within reach was still matched, on up to {max(chance.values())} links per pair"
          f" ({', '.join(name(s) for s in chance)}). A pair with about that many links proves nothing.")
    w("   STABLE is necessary, not sufficient. Look at the pictures before and after, a box on the sample at full scale")
    w("   (zoom_pairs.py; icp_refine.sh with BOX=... makes both); where they cannot decide, measure the image data")
    w("   (crosscorrelate_pairs.sh). A view that moved further than the registration could have been off, or that was")
    w("   rotated or scaled, is suspicious whatever this table says.")
    text = "\n".join(lines)
    print(text)
    with open(os.path.join(out, "stability.txt"), "w") as f:
        f.write(text + "\n")
    for row in table.values():
        row.pop("ref", None)
    json.dump({"xml": xml, "label": a.label, "tm": a.tm, "rm": a.rm, "tol": a.tol, "near": a.near, "far": a.far, "views": K,
               "fixed": [f"{f[0]},{f[1]}" for f in fixed_or_first], "perturb": [f"{p[0]},{p[1]}" for p in perturb],
               "settings": table, "groups": [[name(s) for s in g] for g in groups], "chance_links": chance,
               "runs": [{k: v for k, v in r.items() if k not in ("start", "end", "M")} for r in results]},
              open(os.path.join(out, "stability.json"), "w"), indent=1)
    print(f"\n{len(runs)} runs in {time.time() - t0:.0f} s; {out}/stability.txt, stability.json, runs/")


if __name__ == "__main__":
    main()
