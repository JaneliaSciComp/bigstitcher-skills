---
name: bigstitcher-judge-alignment
description: Judge whether a BigStitcher / BigStitcher-Spark / multiview-reconstruction registration is good, from the numbers in the detect / match / solver logs and the XML itself -- inliers per view pair, failed pairs, connected views, solver residual error, and the plausibility of the solved transforms (rotation, scale, shear on data that should only translate) -- and say what to change next. Use it whenever someone asks "is this alignment good", "did the registration work", "why are there so few correspondences", "which of these two runs is better", wants a verdict on a solver log or an XML, or after any alignment run (also those driven by bigstitcher-tune-alignment). Renders headless BigDataViewer pictures of the view pairs with BigStitcher-Spark's `screenshot` command (0.1.4+) and reads them, and can measure how far apart two registered views really are by cross-correlating the image data (each view fused alone into the same box) -- the check for pairs with few or no correspondences and for comparing candidate registrations. Knows that ICP (iterative closest point) results cannot be judged by their correspondences, which are nearest neighbours and look good whether or not they are right: there the verdict comes from pictures of a box on the sample at full scale, before and after, and from how far ICP moved, rotated or scaled the views.
---

# BigStitcher: judge an alignment

An alignment is a chain of claims: the detector found real structure, the matcher linked the right points across
each overlapping pair, the solver found transforms consistent with all links, and the result looks right on the
data. Each claim has numbers, the last one has pictures and, where the correspondences cannot tell, a measurement on
the image data itself; this skill reads them in that order and ends with a verdict and ONE concrete next step. The scripts in `scripts/` do the parsing and the rendering;
`references/quality-metrics.md` holds the thresholds, the red flags, how to read the pictures and the verdict
template -- read it the first time.

## Inputs to collect

- the XML after the solve (and, if it exists, the start: `dataset.xml.orig` or the XML before the solve)
- the logs: `detect-interestpoints`, `match-interestpoints`, `solver` -- or, when the run
  was in the GUI, the numbers the user can read off (points per view, inliers per pair, the solver's errors)
- what the data should do: tiles that only translate? a known rotation? one or several objectives?
- a BigStitcher-Spark release install, 0.2.0 or later (`install-release` into `~/bigstitcher-spark`); its `screenshot`
  makes the pictures and `render_pairs.sh` finds it (`SCREENSHOT=`,
  `BSS=`, the xml skill's finder, `~/bigstitcher-spark*/`) and exits 3 when there is none
- a python with numpy for `registration_report.py` and the cross-correlation (`PY=/path/python`; scipy and Pillow are
  used when present)

Without the logs the XML alone still gives the transform plausibility and the overlap geometry; say which parts
of the verdict are missing.

## Procedure

1. **Detections.** `python3 SKILL_DIR/scripts/parse_logs.py detect.log --pairs`: points per view, the noise floor
   and the threshold. A view with far fewer points than its neighbours is empty, dark or saturated (check the
   intensity range); hundreds to tens of thousands per view is the usual band.
2. **Pairwise matching.** `parse_logs.py match.log --pairs`: inliers / candidates / error per pair, the failed
   pairs with their reason. The TOTAL of inliers is the score of a configuration; the failed pairs are the first
   place to look (`Not enough correspondences` = too few detections in the overlap; `not enough remaining
   inliers (a/12)` = candidates without a consistent set: wrong scale of structure, a pair that barely overlaps,
   or a rotation the matcher cannot absorb). **ICP is different** (`Found N matches, avg error ... after I
   iterations`; the summary prints a NOTE): its links are nearest neighbours under the registration it started from.
   It finds them whenever the points are dense enough and their error is below `-ime` by construction, so neither the
   count nor the error counts as evidence, here or in the solve that follows. An ICP result is judged by steps 4 to 6
   only: quality-metrics.md section 1b.
3. **Global solve.** `parse_logs.py solve.log --pairs`: connected views (all? which are missing?), the last
   `Avg / Min / Max Error` block, removed links, and the per-view models with their rotation / scales / shear.
   Expect the average error near the localisation precision of the detections (about 0.5-1 voxel at the
   detection resolution, in global px); a max error far above the average points at one bad pair.
4. **Transforms.** `python3 SKILL_DIR/scripts/registration_report.py solved.xml --ref start.xml`: the registration
   part of every view decomposed (rotation deg, scales, shear; translation-close rule: rotation <= 1 deg,
   |scale - 1| <= 1 %, shear <= 1 %), the overlapping pairs with their relative rotation and scale, and the change
   against the start (corner displacement per view, relative change per pair). A view that moved far more than
   the others, or an affine that drifted into scale / shear, means wrong or too few links on that view. For a
   REFINEMENT (ICP, a last round on a registration that was already close) add `--max-move PX` with the registration
   before as `--ref`: every view that moved more than PX, or whose change has a rotation, scale or shear beyond the
   tolerances, is listed as SUSPICIOUS. PX = what the start could have been off, at most the ICP error. A refinement
   that moves a view further, or rotates or scales it, followed wrong links, however good its numbers look.
5. **Pictures.** `bash SKILL_DIR/scripts/render_pairs.sh /abs/solved.xml OUT/shots` renders every overlapping pair
   of the selected views (env `VIEWS="-vi 0,0 -vi 0,1"` or `VIEWS="--channelId 0"`; one timepoint per call) under the
   current registration: view A magenta, view B green, a maximum projection over the pair's overlap box in the xy
   and xz planes, display ranges from the percentiles inside the overlap; `OUT/shots/screenshots.json` records the
   camera of every image, the summary prints the scale (image px per global px). Which pairs: all of them up to
   about a dozen; beyond that `python3 SKILL_DIR/scripts/pick_pairs.py match.log --solve solve.log --report
   report.json` names the failed pairs, the fewest inliers, the largest error and change, and one good pair as the
   reference, as the `--pairs 'A,B;C,D'` argument for `render_pairs.sh`. Then LOOK at them (the Read tool shows
   PNGs): `contact_sheet.py OUT/shots --plane xy --captions captions.json` tiles them for a first pass, the suspicious
   pairs at full size afterwards. White = the views agree; magenta / green doubles = misaligned by the double's
   distance divided by the scale; a double only in xz is a z error the xy projection hides; a tile that stays black
   in `--single` is empty. The same command on `dataset.xml.orig` into `OUT/shots_before` shows what the solve
   changed. The reading rules, the caveats (dense tissue wants `--render slice`) and the cost are in
   quality-metrics.md section 3. No `screenshot` launcher (exit 3): say so and name the pairs to look at in
   BigDataViewer -- the failed ones, the fewest inliers, the view with the largest change.
   **Errors of a few px, and every ICP result:** the whole-overlap pictures are too coarse (the summary prints the
   scale; at 0.4 image px per global px a 12 px correction is invisible). `python3 SKILL_DIR/scripts/zoom_pairs.py
   /abs/solved.xml OUT/zoom --box x0,y0,z0,x1,y1,z1` draws the pairs in ONE box on the sample at 1 to 4 image px per
   global px (a slice through the box centre, xy and xz; `--depth D` for a thin projection). The frame is the box, not
   the registration: the same call on the XML before (`--ranges-from OUT/zoom/zoom.json`) gives a congruent picture to
   compare with. An ICP result without these two pictures has not been judged.
6. **Cross-correlation, when the correspondences cannot tell.** A pair with few or no inliers, a view that was placed
   without links of its own (an average, a manual transform), pictures that are inconclusive, or two candidate
   registrations of the same data: `bash SKILL_DIR/scripts/crosscorrelate_pairs.sh /abs/solved.xml OUT/cc --box
   x0,y0,z0,x1,y1,z1` fuses every view ALONE into that box of the global frame (BigStitcher-Spark `fusion`, one view
   per channel; the project is not written) and reports per pair the 3-D shift that maximises the correlation of the
   two band-passed volumes: `sA is displaced by (x, y, z) px against sB`, its length, its part along and across the
   optical axis of the more coarsely sliced view, and how distinct the peak is. 0 = the views agree. Put the box
   where the sample is in focus and where the registration was determined; without `--box` each pair gets the centre
   of its overlap, which may hold little sample. Read every number against a pair that is known to be good in the
   same dataset (the method has its own scatter, largest along the optical axis of a coarsely sliced view), and for
   three views in one box check that the three shifts close (A-C minus B-C = A-B). It is a check, never a
   registration: do not apply the shift. Rules and caveats: quality-metrics.md section 4.
7. **Verdict.** Use the template below; rank GOOD / USABLE-CHECK / BAD by the tripwires, not by taste. When two
   runs are compared, same numbers side by side, the configuration with more inliers wins unless a tripwire
   (unconnected view, error far above the detection precision, implausible transform) fires.

## Verdict template

```
## Alignment verdict: <xml>  (label <l>, <tm>/<rm> lambda)
Connected: N of M views (missing: ...)           Pairs: P with >= rmni inliers, Q failed (worst 5 with reason)
Inliers: total T (per pair min/median/max)       Solver error: avg / min / max px (global frame)
Transforms vs expectation (translation-close): max rotation deg, scale range, max shear -- OK / FLAG <views>
Change vs start: median / max corner displacement px per view
Pictures: N pairs in OUT/shots (xy, xz) -- clean | doubles on sA-sB (~D px) | z offset on ... | not rendered (<why>)
Zoom (refinements, ICP): box ..., S image px per global px, before vs after -- doubles gone | unchanged | new doubles on sA-sB
ICP only: moved / rotated / scaled per view vs what the start could have been off; links vs the chance level; stable?
Cross-correlation: box ..., sA-sB D px (along / across the z axis of sX), a known-good pair reads D0 px -- agrees | off | not run
Verdict: GOOD | USABLE, CHECK pairs ... | BAD because ...      Next: <one concrete change>
```

## Scripts

- `scripts/parse_logs.py LOG... [--pairs] [--json OUT]` -- stdlib; recognises detect / match (incl. EMBEDDINGS,
  multi-consensus, ICP with its `too_few_matches` failures and a NOTE that ICP links are not evidence) / solver logs;
  sums the pairs, keeps the last error block, derives rotation, scales and shear from the printed models. Numbers must use '.' as decimal separator (`JAVA_TOOL_OPTIONS=
  "-Duser.language=en -Duser.country=US"`).
- `scripts/registration_report.py XML [--ref XML] [--max-move PX] [--setups 0-5] [--json OUT]` -- numpy; per-view
  transform decomposition and translation-close flags, overlapping pairs, change vs a reference XML (corner
  displacement, rotation and scales of the change); with `--max-move` the views a refinement moved too far, rotated or
  scaled are listed as SUSPICIOUS.
- `scripts/zoom_pairs.py XML OUTDIR --box x0,y0,z0,x1,y1,z1 [--pairs 'A,B;C,D'] [--setups 0-2] [--planes xy,xz] [--depth D]
  [--scale S] [--ranges-from OTHER/zoom.json] [-- screenshot flags]` -- stdlib (Pillow optional); the pairs in one box of
  the global frame at 1 to 4 image px per global px through `screenshot --transform`, A magenta / B green, files
  `zoom_s<A>_s<B>_<plane>.png` and `zoom.json`. With Pillow every image is rendered twice so that the display ranges come
  from inside the box (a dim box otherwise shows one colour). About a second per image. The same `--box` grammar as
  the cross-correlation: use one box for both.
- `scripts/render_pairs.sh XML OUTDIR [screenshot flags]` -- BigStitcher-Spark `screenshot` with the judge's defaults
  (`--pairs overlapping --planes xy,xz --json`), any flag of the command passes through (`--pairs 'A,B'`, `--overview`,
  `--single`, `--render slice`, `--depth`, `--level`, `--width`, `--min/--max`, `--dryRun`); prints one line per image
  with the scale and the display ranges. A dry run first estimates the data volume the projections read (box area
  x depth) and, above `SHOT_BUDGET` (50 Gpx^3, about five minutes), projects a slab of a quarter of the deepest box (at least `SHOT_SLAB`
  = 400 px) around the box centre instead of the whole box -- or, when `--min/--max` are given, the full depth from
  pyramid level 1. A full-depth projection of a 21,000 px deep overlap reads the whole column at full resolution
  (8 min for the ds5-fly-brain-3 block); a slab can miss structure away from the box centre, so rerun doubtful
  pairs with `SHOT_BUDGET=0 ... --pairs 'A,B'`. `--render slice` is the cheap choice for dense tissue. Never pin
  `--level` with automatic ranges on big data: the percentiles are then sampled at that level, for minutes.
- `scripts/pick_pairs.py MATCH_LOG [--solve LOG] [--report JSON] [--captions OUT.json]` -- stdlib; the pairs worth a
  picture and why, as the `--pairs` value; captions (inliers, error) per pair for the sheet.
- `scripts/contact_sheet.py SHOTS_DIR [--plane xy] [--captions JSON]` -- Pillow; one captioned sheet of a run's images.
- `scripts/crosscorrelate_pairs.sh XML OUTDIR [--box x0,y0,z0,x1,y1,z1] [--pairs 'A,B;C,D'] [--setups 0-5] [-- --search 40
  --downsample 2 ...]` -- the cross-correlation check: a working copy of the XML in `OUTDIR/project` (the tune skill's
  `make_working_copy.py`) gets one bounding box per pair (or the one of `--box`) in global coordinates,
  `create-fusion-container` + `fusion -vi` write every view alone into a channel of `OUTDIR/fused_cc_<i>.zarr` (float32,
  uncompressed, 4 bytes per voxel and view: the automatic box is cut to 3e8 voxels, delete the containers afterwards),
  then `crosscorrelation.py measure` prints the shifts and writes `crosscorrelation.json` and magenta / green
  projections of the band-passed pair. A second run on the same boxes only measures again (another `--search`, grid
  or band-pass). A registration that may be far off: `-- --search 130 --downsample 4`. Exit 3: no launchers; 4: no
  numpy.
- `scripts/crosscorrelation.py plan|measure ...` -- numpy (scipy, Pillow optional); the two steps around the fusion: the
  boxes into the XML copy and `plan.json`, then reading the fused volumes (OME-Zarr v2), the masks (where a view has
  data), the band-pass, the masked normalised cross-correlation by FFT and the peak.

Use absolute paths for the XML. All scripts only read the project; `screenshot` never writes the XML, and
`crosscorrelate_pairs.sh` and `zoom_pairs.py` write only into their OUTDIR.
