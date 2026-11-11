#!/usr/bin/env python3
"""pair_search.py -- per-PAIR search of the DoG sigma and threshold of each view, maximising RANSAC inliers.

For views that need different detection parameters (different objectives / resolution / brightness). Run it on a WORKING COPY
whose current registration is already roughly right (after a first rigid or affine round): the inliers are counted on that
registration with single-consensus RANSAC (affine regularised with rigid, --rme px, min 12 inliers, search radius --radius).

  pair_search.py XML OUTDIR --view S:I0:I1:ANISO ... --pair A,B:SIGMA:TA,TB[:RME] ...

  --view  setup id, intensity range (-i0 / -i1) and --anisotropy of that view, once per view
  --pair  the two setup ids, the start sigma (both views), the start thresholds of A and B, optionally the RANSAC tolerance

Search per pair: hill climbing over the two thresholds (factor --thr-step, 3 x 3 neighbourhood) at every sigma; common sigma
walked down and up in --sigma-step until the count drops; then one view's sigma at a time in half steps. A move must gain
more than --gain (RANSAC noise). Detections are made once per (sigma, view) at start threshold / 8 into `ps_s<sigma>`; every
evaluation filters both views into ONE common label `ps_<pair>_...` and matches it.

Parallel: up to --npar single-threaded Spark JVMs. Each job has its own XML (zz_ps_*.xml next to XML, deleted afterwards) and
its own label; the interest-point store is shared. One label is written by one job at a time (a write stores all views of a
label). Needs BSS = the BigStitcher-Spark launcher directory. Output: OUTDIR/evals.json (cache, reused on reruns),
result_<A>-<B>.json, logs, and one RESULT line per pair on stdout."""
import argparse, json, os, re, subprocess, sys, threading, time
from concurrent.futures import ThreadPoolExecutor

ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
ap.add_argument('xml'); ap.add_argument('out')
ap.add_argument('--view', action='append', required=True); ap.add_argument('--pair', action='append', required=True)
ap.add_argument('--dsxy', default='4'); ap.add_argument('--dsz', default='1'); ap.add_argument('--tp', default='0')
ap.add_argument('--rme', type=float, default=10.0); ap.add_argument('--radius', default='150')
ap.add_argument('--sigma-step', type=float, default=0.1, help='fraction of the start sigma (default 0.1)')
ap.add_argument('--sigma-range', type=float, default=2.0, help='sigma stays within start / R .. start x R (default 2)')
ap.add_argument('--fixed-sigma', action='store_true', help='thresholds only')
ap.add_argument('--thr-step', type=float, default=1.25); ap.add_argument('--gain', type=float, default=1.02)
ap.add_argument('--npar', type=int, default=max(1, (os.cpu_count() or 2) - 1))
ap.add_argument('--heap-detect', default='5g'); ap.add_argument('--heap-match', default='2g')
a = ap.parse_args()

BSS = os.environ.get('BSS') or sys.exit('BSS (launcher directory) is required')
MIX = os.path.abspath(a.xml); W = os.path.dirname(MIX); OUT = os.path.abspath(a.out); os.makedirs(OUT, exist_ok=True)
VIEW = {int(s): (i0, i1, an) for s, i0, i1, an in (v.split(':') for v in a.view)}
PAIRS = []
for p in a.pair:
    f = p.split(':'); X, Y = (int(v) for v in f[0].split(',')); tx, ty = (float(v) for v in f[2].split(','))
    PAIRS.append(dict(pair=(X, Y), s0=float(f[1]), t0=(tx, ty), rme=float(f[3]) if len(f) > 3 else a.rme))
LOW = {}                                                    # lowest threshold a base detection has to cover, per view
for p in PAIRS:
    for s, t in zip(p['pair'], p['t0']): LOW[s] = min(LOW.get(s, 1e9), t / 8)
CACHE = OUT + '/evals.json'
cache = json.load(open(CACHE)) if os.path.exists(CACHE) else {}
lock, slots, label_locks = threading.Lock(), threading.Semaphore(a.npar), {}
pool = ThreadPoolExecutor(64)                               # threads only wait; the semaphore limits the JVMs
fmt = lambda x: f'{x:.3g}'
vi = lambda s: f'{a.tp},{s}'

def log(*m): print(time.strftime('[%H:%M:%S]'), *m, flush=True)

def run(name, cmd, heap, timeout=1800):
    env = dict(os.environ, JAVA_TOOL_OPTIONS='-Duser.language=en -Duser.country=US', JAVA_OPTS=f'-Xmx{heap} -Dspark.master=local[1]')
    with slots:
        t0, st = time.time(), 0
        try:
            with open(f'{OUT}/{name}.log', 'w') as f: subprocess.run(cmd, stdout=f, stderr=subprocess.STDOUT, env=env, timeout=timeout)
        except subprocess.TimeoutExpired: st = 124
        dt = time.time() - t0
    with lock, open(OUT + '/timings.tsv', 'a') as f: f.write(f'{name}\t{dt:.1f}\t{st}\n')
    return open(f'{OUT}/{name}.log', errors='ignore').read()

def entries(text, label):
    return re.findall(r'[ \t]*<ViewInterestPointsFile [^>]*label="%s"[^>]*>[^<]*</ViewInterestPointsFile>\n' % re.escape(label), text)

def has(label, s):
    with lock: return f'setup="{s}" label="{label}"' in open(MIX).read()

def cleanup(prefix):
    for f in os.listdir(W):
        if f.startswith(prefix): os.remove(f'{W}/{f}')

def detect(sigma, s):
    lab = f'ps_s{fmt(sigma)}'
    with lock: ll = label_locks.setdefault(lab, threading.Lock())
    with ll:
        if has(lab, s): return lab
        priv = f'{W}/zz_ps_det_{lab}.xml'
        with lock: open(priv, 'w').write(open(MIX).read())
        i0, i1, an = VIEW[s]
        log(f'detect sigma {fmt(sigma)} view {s}')
        run(f'detect_{lab}_s{s}', [BSS + '/detect-interestpoints', '-x', priv, '-l', lab, '-vi', vi(s), '-dsxy', a.dsxy, '-dsz', a.dsz, '-i0', i0, '-i1', i1,
            '--method', 'DOG', '-s', fmt(sigma), '--anisotropy', an, '-t', fmt(LOW[s]), '--localSparkBindAddress'], a.heap_detect)
        new = entries(open(priv).read(), lab)
        with lock:                                          # merge the label's lines into the master XML
            t = open(MIX).read()
            for e in entries(t, lab): t = t.replace(e, '')
            t = t.replace('<ViewInterestPoints />', '<ViewInterestPoints>\n  </ViewInterestPoints>')
            open(MIX, 'w').write(t.replace('</ViewInterestPoints>', ''.join(new) + '  </ViewInterestPoints>', 1))
        cleanup(f'zz_ps_det_{lab}.xml')
    return lab

def evaluate(p, sx, sy, tx, ty):
    X, Y = p['pair']
    key = f'{X}-{Y}|{fmt(sx)}|{fmt(sy)}|{fmt(tx)}|{fmt(ty)}|rme{fmt(p["rme"])}'
    with lock:
        if key in cache: return cache[key]
    if tx < LOW[X] or ty < LOW[Y]: return dict(inl=0, cand=0, err=None, pts=[None, None])   # below the base detection
    lx, ly = detect(sx, X), detect(sy, Y)
    lab = 'ps_' + re.sub(r'\|rme.*', '', key).replace('|', '_'); priv = f'{W}/zz_{lab}.xml'
    with lock: open(priv, 'w').write(open(MIX).read())
    npts = []
    for s, base, t in ((X, lx, tx), (Y, ly, ty)):
        o = run(f'filter_{lab}_s{s}', [BSS + '/filter-interestpoints', '-x', priv, '-l', base, '-vi', vi(s), '--response', fmt(t), '--newLabel', lab, '--copy', '--localSparkBindAddress'], a.heap_match)
        m = re.search(r"': (\d+) points in", o); npts.append(int(m.group(1)) if m else None)
    out = run(f'match_{lab}', [BSS + '/match-interestpoints', '-x', priv, '-l', lab, '-vi', vi(X), '-vi', vi(Y), '-m', 'PRECISE_TRANSLATION', '-tm', 'AFFINE', '-rm', 'RIGID',
        '--lambda', '0.1', '-rme', fmt(p['rme']), '-rmni', '12', '-rmir', '0', '-sr', a.radius, '--clearCorrespondences', '--localSparkBindAddress'], a.heap_match, timeout=900)
    cleanup(f'zz_{lab}.xml')
    m = re.search(r'Remaining inliers after RANSAC: (\d+) of (\d+) \((\d+)%\) with average error ([\d.]+)', out)
    res = dict(inl=int(m.group(1)), cand=int(m.group(2)), err=float(m.group(4)), pts=npts) if m else dict(inl=0, cand=0, err=None, pts=npts)
    ok = bool(m) or 'Done' in out
    with lock:
        if ok: cache[key] = res; json.dump(cache, open(CACHE, 'w'))
    log(f'  eval {key}: {res["inl"]}/{res["cand"]} err {res["err"]} pts {npts}' + ('' if ok else '  (JOB FAILED)'))
    return res

def climb(p, sx, sy, tx, ty):
    best = evaluate(p, sx, sy, tx, ty)['inl']
    for _ in range(10):
        nb = [(float(fmt(tx * a.thr_step ** i)), float(fmt(ty * a.thr_step ** j))) for i in (-1, 0, 1) for j in (-1, 0, 1) if (i, j) != (0, 0)]
        top = max(zip(pool.map(lambda t: evaluate(p, sx, sy, *t)['inl'], nb), nb))
        if top[0] > best * a.gain: best, (tx, ty) = top
        else: break
    log(f' climb {p["pair"]} sigma {fmt(sx)}/{fmt(sy)}: best {best} at thresholds {fmt(tx)} / {fmt(ty)}')
    return best, tx, ty

def optimise(p):
    s0 = p['s0']; ds = round(a.sigma_step * s0, 3); lo, hi = s0 / a.sigma_range - 1e-6, s0 * a.sigma_range + 1e-6
    name = '%d-%d' % p['pair']; results = {}
    def at(sx, sy, start):
        k = (round(sx, 3), round(sy, 3))
        if k not in results: results[k] = climb(p, sx, sy, *start)
        return results[k]
    best, bs = at(s0, s0, p['t0']), (s0, s0)
    if not a.fixed_sigma:
        def walk(d):                                        # common sigma in one direction until the count drops
            s, ref, loc, locs = s0, best, best, (s0, s0)
            while lo <= s + d <= hi:
                s = round(s + d, 3); r = at(s, s, ref[1:])
                if r[0] > loc[0] * a.gain: loc, locs = r, (s, s)
                if r[0] < ref[0]: break
                ref = r
            return loc, locs
        for loc, locs in pool.map(walk, (-ds, ds)):
            if loc[0] > best[0] * a.gain: best, bs = loc, locs
        for _ in range(4):                                  # per-view sigma, one view at a time
            mv = [(round(bs[0] + dx, 3), round(bs[1] + dy, 3)) for dx, dy in ((-ds / 2, 0), (ds / 2, 0), (0, -ds / 2), (0, ds / 2))]
            mv = [m for m in mv if lo <= m[0] <= hi and lo <= m[1] <= hi]
            top = max(zip(pool.map(lambda m: at(m[0], m[1], best[1:]), mv), mv), key=lambda z: z[0][0])
            if top[0][0] > best[0] * a.gain: best, bs = top
            else: break
    log(f'RESULT pair {name}: sigma {bs[0]} / {bs[1]}, thresholds {fmt(best[1])} / {fmt(best[2])}: {best[0]} inliers (rme {fmt(p["rme"])})')
    json.dump({f'{k[0]}/{k[1]}': v for k, v in results.items()}, open(f'{OUT}/result_{name}.json', 'w'), indent=1)

t0 = time.time()
list(pool.map(optimise, PAIRS))
log(f'DONE in {time.time() - t0:.0f} s wall, {a.npar} parallel jobs')
