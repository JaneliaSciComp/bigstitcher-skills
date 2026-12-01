# Reading an alignment: what the numbers mean, what is good, what is a red flag

Units: BigStitcher's global frame is calibrated pixels (x/y voxels; z multiplied by the calibration ratio).
Errors printed by the matcher and the solver are in that frame. Convert to physical units with the x voxel size.

## 1. Correspondences (the judge)

`match-interestpoints` prints one line per view pair: `Remaining inliers after RANSAC: I of C (P%) with average
error E`. The TOTAL of inliers over all pairs is the primary score of a configuration: more true correspondences
constrain the global solve better and make it robust to a few wrong ones. Read it with the detection count in
mind (inliers / detections per view = the yield).

| observation | reading |
|---|---|
| a pair with >= 50 inliers, inlier ratio >= 10 %, error well below `-rme` | solid |
| 12-30 inliers (the `-rmni` floor is 12) | usable but fragile: one wrong link can tilt a translation; prefer a configuration that gives more, or regularise the solver |
| `Model found but not enough remaining inliers (a/12)` | the descriptor found candidates but no consistent set: wrong scale of structure (change the level or sigma), too few points in the overlap, or the pair does not really overlap (check the overlap size in the registration report) |
| `Not enough correspondences found N` / `NO Model found` | too few detections in the overlap: lower the threshold (response ladder), detect `--type BOTH`, or the overlap estimate is wrong (metadata far off: no `--overlappingOnly`, large `-sr`) |
| inlier ratio < 2 % with a tiny error | suspicious: RANSAC fits a few coincidental points. Compare the pair's translation with its neighbours (the solver's residuals will show it) |
| the geometric and the learned matcher disagree by 10x on one pair | the pair has a problem the easier matcher hides (repetitive structure, mirrored content); look at it |
| inliers roughly equal across all four solver models | expected: the pairwise matching is the same, only the solve differs |

Purity (what fraction of the inliers is truly correct) is not observable without truth; RANSAC and the solver
absorb a few percent of wrong ones. Treat a collapse of the inlier count or an exploding solver error as the
tripwire, not a purity estimate.

## 1b. ICP links are not evidence

ICP (`-m ICP`) links every point to its NEAREST neighbour in the other view within `-ime` px under the registration
it starts from, fits the model, repeats. Nothing checks that two points look alike or sit in a similar constellation.
Therefore:

- the NUMBER of links counts the points that have any neighbour within `-ime`; in a dense cloud that is most of them;
- the ERROR is below `-ime` (with `--icpUseRANSAC`: below `-rme`) by construction, and so is the solver error after it;
- from a start that is too far off, ICP converges somewhere else and prints the same kind of line;
- with a rigid or affine model it rotates, scales and shears a view until more points have a close neighbour.

Seen in tests: a view put 60 px off, "matched" on 42 to 190 links per pair at 8 to 14 px, ended 69 px from its place;
an affine ICP on a project that was already aligned reported 71 to 177 links per pair at 3 px and had moved the views
by 69 and 148 px at their corners with scales of 0.96 to 0.98.

| what you are shown | what it is worth |
|---|---|
| N links, avg error E px, all views connected | nothing by itself |
| a pair near the minimum (12) or near the chance level of `icp_stability.py` | no weight; a view held only by such pairs is not determined |
| a view moved more than the start could have been off, or more than `-ime` (ICP walked) | suspicious: `registration_report.py --ref BEFORE --max-move PX` lists it |
| any rotation above ~1 degree, scale off by more than 1 %, shear, from an ICP round | suspicious, also when the pictures look fine: they only show where there is sample, and a wrong scale does its damage where there is none |
| ICP without RANSAC, or with `-rme` >= `-ime` (it then filters nothing) | chance links were not filtered at all |
| the result changes with a repeat, a small shift of the start, or a neighbouring `-ime` / `-rme` | the points do not determine it; the spread is its uncertainty |
| the zoomed pictures before and after (section 3): doubles of the start gone in xy and xz, none new | the evidence. Always required |
| the cross-correlation before and after in the same box (section 4) | the measurement when the pictures cannot decide (a few px, blurry views) |

A verdict on an ICP result names, in this order: what the start looked like (pictures, how far off), what ICP changed
per view, what the pictures show afterwards, and how stable the result is. GOOD needs all four; without before / after
pictures at a scale that resolves the change the verdict is "not judged". Running ICP and its stability grid:
`bigstitcher-tune-alignment`, `references/icp.md`.

## 2. The global solve (the tripwires)

`solver` prints `Total number of connected views: N (M missing ...)`, the error block `Avg / Min / Max Error`, and
`Transformation Models:` per view.

| quantity | expect | red flag |
|---|---|---|
| connected views | all selected views | any missing view: the final XML leaves it where the metadata put it; find its pairs in the match log |
| Avg Error | about the localisation error of the detections: ~0.5-1 voxel at the detection resolution, i.e. roughly 0.5-1 x dsXY global px (ds1-stitch full resolution: ~1 px; 4 um isotropic data at ds 1: ~2 px); RANSAC accepted every pair at residuals <= `-rme`, typically a third of it | avg ABOVE `-rme`: the pairs contradict each other (a wrong pair, a non-rigid sample, a wrong model) -- `rank_runs.py` flags it; max error >> avg: one bad pair -- iterative solving (`--method ONE_ROUND_ITERATIVE`, `TWO_ROUND_ITERATIVE`) drops it. ds6-mouse-head test block: 4 of 4 views "connected" with 286 inliers and avg 30 px at rme 20 = a wrong registration that looked connected |
| avg error that does NOT drop between coarse and fine levels | the limit is the sample (non-rigid, chromatic shift), not the parameters: stop refining |
| per-view transforms, translation-close problems | rotation <= 1 deg, scales within 1 %, shear <= 1 % (`registration_report.py` and `parse_logs.py` compute them) | an affine with scale 0.97 or shear 0.03 on one view = too few points or wrong links on that view; use `RIGID` regularised with `TRANSLATION`, or `AFFINE` regularised with `RIGID` (lambda 0.1-0.3), or fix more points |
| rigid rotation of several degrees where none is expected | the sample moved, or a view is flipped / rotated by acquisition; the learned matcher is not rotation tolerant: use FAST_ROTATION or a manual rotation first |
| change vs the start (`--ref`): corner displacement | a few px to tens of px for stage metadata; hundreds for a sloppy stage | a single view moving far more than the rest: its pairs are wrong |

The solver judges the INCREMENT it computed; a coarse-to-fine chain stacks several increments. Judge the composite
registration too (`registration_report.py` on the saved XML): three rigid increments of 0.3-0.7 deg each can sum
to a rotation no single level would have flagged.

Model choice on translation-close data: `TRANSLATION` is the safest with few points; `RIGID` regularised with
`TRANSLATION` absorbs small rotations; `AFFINE` regularised with `RIGID` or `TRANSLATION` absorbs chromatic / optical
scaling but needs many well-spread correspondences per view. Pick the simplest model whose residual is not
clearly worse than the next one.

## 2b. Comparing runs (learned 2026-11-10)

- Inlier counts and errors compare only at the SAME points, RANSAC tolerance and consensus mode: a tighter `-rme`
  always gives fewer inliers and a lower error, and the error of the inliers is bounded by the tolerance.
- Convergence: rematch on the result and solve again with `--dryRun`; the increment (corner displacement of the
  printed models over the overlap) should be near zero. A view that keeps moving 1-2 px per repeat is only determined
  to that precision by its links.
- The solver prints one error per view: with few views, min / avg / max tell which view is the weak one.
- A check on held-out points favours the alignment made from similar points (structure size): use it for gross
  errors, not to rank alignments that differ by a few px. The pictures decide.

## 3. The pictures (BigStitcher-Spark `screenshot`, 0.1.4+)

`render_pairs.sh XML OUTDIR` runs `screenshot -x XML -o OUTDIR --pairs overlapping --planes xy,xz --json` (view selection
from `VIEWS`, one timepoint per call, the XML is never written, no DISPLAY needed): one PNG per overlapping pair and
plane, `pair_tp<T>_s<A>_s<B>_<plane>.png`, view A magenta and view B green, a maximum projection over the whole overlap
box, the box fitted into 1024 px wide at most 4 image px per global px (`--maxScale`; a thin overlap strip becomes a
small image, not a blown-up one), display ranges = the 0.1 / 99.9 percentiles of each view INSIDE the overlap box.
`screenshots.json` lists per image the box, the scale (image px per global px), the viewer transform, the depth and
the ranges; the wrapper prints one line per image from it. Other modes pass straight through: `--overview` (all
views, one colour each, a quarter-depth projection), `--single` (every view alone in grey: empty or saturated tiles),
`--pairs 'A,B;C,D'`, `--planes yz`, `--render slice`, `--depth D`, `--step`, `--level L`, `--width`, `--min/--max`,
`--range S=a:b`, `--dryRun`. `pick_pairs.py` names the pairs worth a picture when there are many; `contact_sheet.py`
tiles a run into one captioned image for the first pass (triage only -- fine doubles need the full-size PNG).

Read them in this order:

- **white = the two views agree** there. Magenta / green doubles = misaligned by the double's distance in image px
  divided by the image's `scale` (e.g. 8 px apart at scale 4 = 2 global px). A constant double over the whole overlap
  is a translation error; a double that grows along an axis is a rotation or scale error; doubles in xz / yz but not
  in xy are a z error the xy projection hides -- always look at both planes.
- **the seam**: continuous structure (vessels, tissue boundaries, a bead lattice) shows no step across the overlap.
- **repetitive structure** (nuclei lattices, bead grids) is the classic failure: an alignment shifted by one period
  looks locally perfect and shows up only as a step at the far end of the overlap or in the solver's residuals --
  compare the picture with the solver error, they must tell the same story.
- **dense tissue**: a projection over a deep overlap is a blur in which nothing can double; use `--render slice` or a
  thin `--depth 20` (global px) there, and the xz plane, where the projection depth is the short tile axis.
- **empty or saturated tiles**: black or noise-only in `--single`, no structure in their pair images; a view with no
  signal cannot be registered -- park it (fixed to the metadata) rather than let it drag the solve.
- **before vs after**: the same command on `dataset.xml.orig` into `OUTDIR_before`. The overlap boxes and scales
  differ once the registration moved, so compare by eye, not pixel by pixel; the start usually shows the metadata
  error as a double, the solve should turn it white.
- **calibrate your eye** once per dataset: `apply-transformation -x COPY.xml --translate 20,0,0 -vi 0,S` on a scratch
  copy, then the same pair pictures -- that is what a 20 px error looks like at this scale (BigStitcher-Spark's own
  test does exactly this).

**Zoomed pictures (`zoom_pairs.py`), for errors of a few px and for every refinement.** The pair pictures above show
the whole overlap: a 2000 px overlap is drawn at 0.5 image px per global px and projected through its whole depth. An
error of 10 px is then 5 image px inside a blur, and two registrations that differ by that much give pictures that
look the same (tested: a 12 px correction, before and after indistinguishable). `zoom_pairs.py XML OUTDIR --box
x0,y0,z0,x1,y1,z1` renders ONE box of the global frame, a few hundred px per side, where the sample is in focus in both
views: a slice through the box centre (`--depth D`: a thin projection), xy and xz, at 1 to 4 image px per global px.

- The frame is the box, so pictures of two registrations (the XML before and after) are congruent: put them side by
  side, a structure that is a double before must be white after, in xy and in xz.
- A double D image px apart is D / scale global px. At scale 2 about 3 px can be seen on sharp structure; on a view
  with a long point spread function much less, and a single slice then shows different parts of a structure in the
  two views (try `--depth 20`). Below that the cross-correlation measures, the picture only confirms.
- The box must hold structure in BOTH views. One colour only: wrong box, or wrong display range (the script takes the
  range inside the box when Pillow is there; otherwise `-- --range S=lo:hi`).
- The pictures show where the sample is, not the rest of the volume: a wrong rotation or scale that fits the sample
  locally stays invisible. That is what the movement check (`--max-move`) is for.
- Take the box from the overview pictures (`screenshots.json` holds the box and the scale of every image), or from
  where the interest points lie; use the same one for the cross-correlation.

Two things the pictures always show and that mean nothing: the margin around the overlap box is single-view
territory and therefore pure magenta on one side and pure green on the other; and camera noise differs between the
views, so at 4 image px per voxel a faint colour speckle covers the whole overlap -- misalignment is structure that
doubles, not speckle. A pair whose printed display range spans a few counts (`ranges s43 0..3, s46 0..3`) has no
signal in its overlap box: the picture is amplified noise (solid white or pink), and inliers reported for such a pair
are suspect (ds6-mouse-head test block, the diagonal pair of the empty tile).

Cost (this workstation, 2026-11-08; the block runs overlapped each other, so read them as ranges): a full-depth
projection reads the whole overlap column at the finest pyramid level, so the depth of the box decides. ds1-stitch,
six tiles, 11 pairs x 2 planes: 7 s. ds6-mouse-head 2x2 block (tiles 2000 x 1600 x 3600 px on a network share): 157 s
whole box (the default; `SHOT_BUDGET` 50 Gpx^3 leaves it alone at 21), 145 s with a quarter-depth slab and 112 s with a
400 px slab -- both lose the head's surface, the beads sit in a shell that a slab through the box centre misses -- 65 s
with `--min 0 --max 400` (the cap then reads pyramid level 1 at full depth; no percentile sampling, about a minute of
the total). ds5-fly-brain-3 2x2 block (overlap boxes 21,000 px deep, 120 Gpx^3 -> the cap projects the quarter slab): 505 s whole box, 248 s quarter slab, 79 s
400 px slab, 80 s as slices. ds9-mv-cardona-exm overview of 26 views (Zarr v3): 13 s. Fewer projection frames
(`--step`) or a smaller image do not help -- the voxels still have to be read; a pinned `--level` with automatic ranges
makes `--auto` sample that level and stalls for minutes on big data (use `--level` only with `--min/--max`).
`dataset.xml.orig` is a valid `-x`. Plan a minute or more per saved level on big blocks, seconds on small projects.

## 4. Cross-correlation of the image data (`crosscorrelate_pairs.sh`)

Correspondences judge a registration by the points that were matched; where there are few of them, or none, they say
nothing. The cross-correlation asks the image data directly and uses no interest points: every view of a pair is fused
ALONE into the same box of the global frame under the registration to judge, and the 3-D shift that makes the two
volumes most alike is measured. A perfect registration gives a shift of 0.

What it does: a working copy of the XML gets a `<BoundingBoxDefinition>` in global coordinates; `create-fusion-container
-b` and one `fusion -vi T,S -c <channel>` per view write the views side by side on one grid; the volumes are averaged
to a grid of 2 px, limited to where each view has data (inside its image, and not exactly 0, which is the padding of a
deskewed or cropped stack; `--keep-zeros` when 0 is a real intensity), band-passed (difference of two Gaussians, 1.5
and 8 grid steps), and correlated for every shift up to 40 px per axis (Pearson coefficient over the common voxels, by
FFT); the maximum is refined by a parabola per axis. Output per pair: `sA is displaced by (x, y, z) px against sB`
(moving A by the negative of it would align them), the length, the correlation at the peak, at zero shift and the
best value at least 6 grid steps away from the peak, and the common volume.

When to use it: a pair with few or no inliers; a view placed without correspondences of its own (the average of other
datasets, a manual transform, metadata); ICP results, whose links are nearest neighbours and therefore always look
good; pictures that cannot decide; two candidate registrations of the same data (same `--box`, one OUTDIR per XML).

Rules for reading it:

- **It is a check, not a registration.** Never apply the shift it reports: a registration corrected by its own judge
  reads 0 by construction, and nothing independent is left.
- **The box decides what is measured.** It must hold sample that is in focus in both views, at the place where the
  registration was determined (where the correspondences are). Without `--box` each pair gets the centre of its
  overlap, cut to the voxel budget; when the sample does not fill the overlap, that box holds background and
  out-of-focus light, which correlate too but not at the true shift (on a thin sample, a box beside the sample read
  4 to 7 px for pairs that read below 2 px in a box on it). Take the box from the pictures or from where the interest
  points lie, and give it explicitly.
- **Calibrate on a pair that is known to be good**, in the same dataset and with a comparable box: the method has its
  own scatter, and that pair's reading is the zero of the scale. Across the optical axes it is small, about one grid
  step. ALONG the optical (z) axis of a view with coarse z sampling or a long PSF it is several px: a third of that
  view's slice spacing is not unusual (the output names the axis, the slice spacing in global px and the part of the
  shift along and across it). A shift that lies along that axis and stays within this scatter is not evidence of an
  error; the same length ACROSS the axis is.
- **The peak must stand out.** `correlation P at the peak, Z at zero shift, E elsewhere`: P clearly above E (the script
  notes a difference below 0.03) means a defined peak; P close to E is a ridge or a second candidate, then the
  direction can be trusted more than the px. P itself depends on the views: 0.8 to 0.9 between views that see the
  sample alike, 0.5 to 0.7 between views of different orientation or PSF is normal; below 0.2 there is little common
  structure in the box (wrong box, empty view). P at the search limit means the true shift is larger: `-- --search`.
- **Three views, one box: the shifts must close.** (A against C) minus (B against C) equals (A against B) to within
  2 to 3 px when all three peaks are sound; a triangle that is further open points at the pair with the flattest
  peak, usually the two views with the coarsest sampling.
- **One shift per box.** A scale, shear or rotation error, or a local misalignment inside the box, is averaged into
  one vector. Several smaller boxes (one run per `--box`) show a gradient; an affine that was determined in a thin
  part of the volume can be right there and several px off elsewhere.
- **A start that is far off** (metadata, a pre-alignment): `-- --search 130 --downsample 4` finds shifts of 100 px,
  to a few px; a single shift describes such a state only roughly.

Cost: the fused volumes are float32 at full resolution, 4 bytes per voxel of the box and view, so the automatic box is
cut to 3e8 voxels (1.2 GB per view; `--max-voxels`). On a workstation with the data on a local disk three views of a
2e8-voxel box fuse in about 15 s and the three pairs are measured in another 15 s. The containers are scratch data:
delete `OUTDIR/fused_*.zarr` when the numbers are noted.

## 5. Verdict template

```
## Alignment verdict: <xml>  (label <l>, <tm>/<rm> lambda)
Connected: N of M views (missing: ...)           Pairs: P with >= rmni inliers, Q failed (worst 5 with reason)
Inliers: total T (per pair min/median/max)       Solver error: avg / min / max px (global frame; ~= physical um)
Transforms vs expectation (translation-close): max rotation deg, scale range, max shear -- OK / FLAG <views>
Change vs start: median / max corner displacement px per view
Pictures: N pairs in OUT/shots (xy, xz) -- clean | doubles on sA-sB (~D px) | z offset on ... | not rendered (<why>)
Cross-correlation: box ..., sA-sB D px (along / across the z axis of sX), a known-good pair reads D0 px -- agrees | off | not run
Verdict: GOOD | USABLE, CHECK pairs ... | BAD because ...      Next: <one concrete change>
```
