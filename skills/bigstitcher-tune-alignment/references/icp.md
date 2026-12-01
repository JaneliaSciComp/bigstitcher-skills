# ICP: refining a registration that is already close

ICP (iterative closest point, `match-interestpoints -m ICP`) links every interest point of a view to its NEAREST
neighbour in the other view, within `-ime` px under the current registration, fits the model to those links, moves the
view and repeats until the links stop changing. It needs no descriptors, so it also works where the descriptor matching
finds nothing: few points, points without neighbours, views that see the sample differently.

## Why its numbers cannot be trusted

That strength is the danger. ICP never asks whether two points look alike or lie in a similar constellation; being
close is enough.

- **It finds links whenever the points are dense enough**, right or wrong. Their number says how many points have a
  neighbour within `-ime`, not how many are true pairs.
- **The error is small by construction**: every link is shorter than `-ime` (with RANSAC: than `-rme`), and the solver's
  error is the mean of those lengths. A low error is not evidence.
- **It converges to the nearest optimum.** From a start that is off by more than the points are apart, the nearest
  neighbour is the wrong point and ICP settles on another alignment, with the usual links.
- **A model with more freedom uses it.** With a rigid or an affine model ICP rotates, scales and shears a view until
  more points have a close neighbour.

Measured (two three-view projects, a few thousand points per view; `icp_stability.py`):

| what was done | what ICP reported | what really happened |
|---|---|---|
| one view put 60 px off, ICP error 20 px, no RANSAC | all three pairs matched, 42 to 190 links, error 8 to 14 px | the view ended 69 px from its place; every one of 12 such starts was "matched", on up to 60 links per pair |
| the same with RANSAC 3 to 8 px inside ICP | pairs of that view not matched | correct: all 12 refused |
| affine ICP on a project that was already aligned | 71 to 177 links per pair, error 3 px | views moved by 69 and 148 px at their corners, scaled to 0.96; the pictures ON the (thin) sample looked unchanged |
| affine ICP on a sparse project (12 to 55 links per pair) | all pairs matched | a view scaled to 0.65 and rotated by 11 degrees |
| rigid ICP on the aligned project | 66 to 270 links per pair | corners moved 2 to 6 px, and by 1.5 to 8 px differently from another start |
| translation ICP on the aligned project | 24 to 270 links per pair | views moved 0.2 to 2 px: the size of an honest refinement |
| three settings, each reproducible, on the sparse project | 12 to 63 links per pair | three answers for one view, 3 to 6 px apart |

So: **never judge an ICP result by its links or its error.** Three things judge it, and all three are needed:

1. **The pictures, always, before and after**, at a scale that resolves the correction (`zoom_pairs.py`, below).
2. **How far the views moved.** ICP refines. A view that moves further than the start could have been off, and any
   rotation, scaling or shear, is suspicious, whatever the pictures show: they only show where there is sample.
3. **Stability** (`icp_stability.py`): the same result from repeats, from shifted starts, from neighbouring parameters,
   and no result from a start that is wrong.

## When to use it

- A registration exists and is close: closer to the truth than the typical distance between neighbouring points
  (metadata that are good to a few px, an alignment transferred from other data of the same instrument, a previous
  descriptor-based round that left a pair without links).
- The descriptor matching (`PRECISE_TRANSLATION`, `EMBEDDINGS`) was tried and does not link the pair. Where it works,
  use it: its links carry evidence, ICP's do not.
- Not as a routine last polish of a good alignment: it moves views by a px or two with nothing to show that it helped.
- Not to find an alignment: from far off it returns one anyway.

## Parameters

| flag | meaning | choose |
|---|---|---|
| `-ime E` | ICP max error: a point and its neighbour may be at most E global px apart | larger than the error of the start (otherwise the true partners are out of reach: "Not enough corresponding points found (only n/12)"), smaller than the spacing of the points. If the two overlap, ICP is the wrong tool |
| `--icpUseRANSAC -rme T` | in every iteration keep only the links that agree on one model to within T px | always on. T BELOW E (with T >= E it removes nothing), about the localisation scatter of the blurrier view |
| `-tm TRANSLATION -rm NONE` | the model fitted to the links (and the same in `solver`) | TRANSLATION. RIGID only with hundreds of links spread over the volume and a reason to expect a rotation; AFFINE not at all |
| `-iit N` | max iterations (200) | leave |
| `-rmni N` | fewest links for a pair to count (12) | leave or raise; a pair near the minimum proves nothing |
| `--clearCorrespondences` | drop the label's previous links | always |
| `-ipfr OVERLAPPING_ONLY` | use only the points inside the overlap | where much of a view lies outside the overlap |

Then `solver -s IP -l LABEL -tm TRANSLATION -rm NONE -fv TP,SETUP`: one more transform per view, the fixed one included.
Log lines: `Found N matches, avg error [px] E after I iterations (minNumMatches=12)` or `Not enough corresponding points
found (only n/12)` per pair; `parse_logs.py` reads both.

## Procedure

1. **Working copy** (`make_working_copy.py`), as for everything in this skill. The label must exist; ICP detects nothing.
2. **Pictures of the start**, and know its error: `zoom_pairs.py XML.orig OUT/zoom_start --box ...` (judge skill) on a box
   where the sample is; the doubles there are the error ICP has to remove. No visible structure in both views: stop.
3. **Stability grid.** It never writes the project:
   ```bash
   BSS=... python3 SKILL_DIR/scripts/icp_stability.py /scratch/run_tune/dataset.xml /scratch/run_tune_results/icp_grid \
       --label LABEL --ime 10,20,30 --rme none,5,8 --setups 0-2 --fixed 0,2
   ```
   Per setting: three repeats; every view that can move shifted by half the ICP error along +-x, +-y, +-z (it must come
   back); the same by three times the ICP error (it must be refused). Verdicts: STABLE, LOOSE (the same answer, but
   only to the printed scatter), UNSTABLE (a shifted start was lost, or a wrong start gave another result), INCOMPLETE (a
   view was not matched). It also prints the chance level, the number of links behind a false result, and whether the
   stable settings agree. `none` is in the grid on purpose: it shows what chance links look like in this data.
   Many views: `--perturb TP,SETUP` names the views in doubt. Other models: `--tm RIGID`. 100 to 300 runs take one to
   two minutes for a few thousand points per view.
4. **Pick** a STABLE setting from a group of neighbouring settings that agree; never the setting with the most links.
   Stable settings that disagree (the script lists the results and their distance) mean the points do not determine
   the answer to better than that distance: say so in the report, and let step 6 choose.
5. **Apply it once:**
   ```bash
   LABEL=... IME=20 RME=8 FIXED=0,2 SETUPS=0-2 BOX=x0,y0,z0,x1,y1,z1 bash SKILL_DIR/scripts/icp_refine.sh \
       /scratch/run_tune/dataset.xml /scratch/run_tune_results/icp
   ```
   It keeps the registration before in `XML.before_icp`, runs ICP and the solve, prints the links, what moved
   (`increment.txt`, SUSPICIOUS lines) and renders the pairs before and after: the whole overlap, and with `BOX` the box
   at full scale in the same frame. It refuses a second run on the same copy.
6. **Judge** (judge skill): the zoomed pictures before against after; the increment; where the pictures cannot decide
   (a few px, a blurry view), `crosscorrelate_pairs.sh` on `XML.before_icp` and on `XML` with the same box.
   Not convinced: `cp XML.before_icp XML`.

## Reading the result

- **Pictures.** The whole-overlap pictures of `render_pairs.sh` are too coarse for this: at 0.4 image px per global px a
  correction of 12 px is 5 image px, and before and after look the same. Use `zoom_pairs.py` with a box on the sample
  (1 to 4 image px per global px, one slice or a thin projection). The doubles of the start must be gone, in xy AND
  xz, and no new ones may have appeared. A false result (the 69 px case above) is an obvious double there.
- **Movement.** `registration_report.py XML --ref XML.before_icp --max-move E` (run by `icp_refine.sh`): corner
  displacement, rotation and scales of the CHANGE per view. Expect a translation of the size of the doubles seen in
  step 2. More than the ICP error (it walked, iteration by iteration), a rotation above about 1 degree or a scale off by
  more than 1 %: undo, whatever the links say. The pictures cannot replace this check: an affine that fits the sample
  can be far off where the views have no sample to show it.
- **Links.** Compare with the chance level of the grid, not with the minimum. Pairs whose links barely exceed it carry
  no weight; a view held only by such pairs is not determined.
- **Views of different resolution.** A view with coarse z sampling or a long point spread function locates its points
  poorly along its optical axis: ICP answers that differ by several px along that axis are common, and neither the
  pictures nor the cross-correlation separate them well. Report the result as uncertain by that amount.
- **Several rounds.** Do not stack ICP on ICP to "converge": each round can walk further. A second round that moves
  the views by less than a px confirms the first; one that keeps moving them does not.

## What to write in the report

The start and its error, the grid table (`stability.txt`), the setting and why, the links per pair against the chance
level, the movement per view, the pictures before and after with what they show, the cross-correlation where it was
run, and how uncertain the result is. Never "N links, error E px" alone.
