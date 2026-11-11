# Views that need different detection parameters: one label per pair

For a few views from different objectives (resolution, PSF, brightness differ), e.g. a three-objective diSPIM: views
pre-aligned from the geometry, one view fixed, every pair overlapping. Worked out on the Shroff Optic-lobe dataset
(2026-11-10; A / B tilted arms, C fixed): the single-label grid of `sweep.sh` gave one pair thousands of links and the
other two about twenty.

## What was found

- **A pair only matches when both views use (nearly) the same sigma.** The blurrier view dictates the size (its points
  matched at one sigma only); a small sigma in the sharp view against a large one in the blurry view gives nothing.
- **Each pair has its own optimum**, and per view the threshold matters as much as the sigma. In a threshold x threshold
  grid of a pair the best cells lie on a diagonal: both views thresholded to the same strength. Off it the count collapses.
- **Plain DoG beat scale-space DoG** for the blurry view (scale space: no links at any sigma range).
- **Search radius:** `-sr` much smaller than the point spacing loses candidates (the ratio test needs neighbours):
  300 px before the first solve, 150 px afterwards worked; 40 px on sparse points found almost nothing.
- **RANSAC tolerance per pair** = the pair's localisation scatter (here 5 px for the sharp pair, 10 px for the others).
- **Multi-consensus sets were not sub-populations:** their distance from the main set followed the tolerance (just outside
  it), i.e. slices through one broad scatter. Check this (rerun at 2 or 3 tolerances) before reading meaning into sets.
- **Affine without regularisation, once.** With every view overlapping the fixed one, repeating a regularised affine only
  converges to the plain affine. But the final matching needs views that are already close: rigid first, then
  intermediate affine rounds to collect the final correspondences (skipping them moved the weak view 3.5 px).
- **Point sets of different structure size disagree** by a few px on where a view belongs (8 px for the weak view), so a
  held-out point set is not a neutral judge, and more inliers is not proof of a more accurate alignment. Look at the data.

## Procedure

1. First alignment with one label for all views (the usual grid; the largest sigma that links every pair), rigid then
   affine, saved in the working copy. It only has to be good enough to count inliers on.
2. `pair_search.py` on that working copy, start values from step 1:
   ```bash
   BSS=... python3 SKILL_DIR/scripts/pair_search.py /scratch/run_tune/dataset.xml /scratch/run_tune_results/pairs \
       --view 0:120:1050:8.2 --view 1:250:1930:12.5 --view 2:90:830:7.5 \
       --pair 0,1:5:0.052,0.03 --pair 1,2:5:0.03,0.045 --pair 0,2:2.5:0.015,0.022:5
   ```
   (`--view setup:i0:i1:anisotropy`, `--pair A,B:sigma:thrA,thrB[:rme]`.) It reports sigma and threshold per view and
   pair; here 372 matches in 43 min with 7 parallel jobs.
3. Apply on a fresh copy of the pre-aligned project, one label per pair (template below; a complete script:
   the Optic-lobe `align.sh`). Then judge as usual, with the pictures.

```bash
# per pair one label; each view its own -s / -t / -i0 / -i1 / --anisotropy
detect-interestpoints -x $XML -l pab -vi 0,0 --method DOG -s 4    -t 0.065  -dsxy 4 -dsz 1 -i0 120 -i1 1050 --anisotropy 8.2
detect-interestpoints -x $XML -l pab -vi 0,1 --method DOG -s 3.75 -t 0.0469 -dsxy 4 -dsz 1 -i0 250 -i1 1930 --anisotropy 12.5
# ... pbc on views 1, 2 and pac on views 0, 2 likewise
# the solver needs every label on every view: the third view gets an entry with zero points
filter-interestpoints -x $XML -l pbc -vi 0,2 --response 10 --newLabel pab --copy
# match each label between its two views only; solve all labels together
match-interestpoints -x $XML -l pab -vi 0,0 -vi 0,1 -m PRECISE_TRANSLATION -tm RIGID -rm NONE -rme 10 -sr 300 -rmni 25 -rmir 0 --clearCorrespondences
solver -x $XML -s IP -l pab -l pbc -l pac -fv 0,2 -tm RIGID -rm NONE
# 2 x: rematch (-sr 150, the pair's tolerance), solver -tm AFFINE -rm NONE          (intermediate)
# final: rematch, clear-registrations --remove 3, solver -tm AFFINE -rm NONE        (one affine on the pre-alignment)
```

## Not done yet

- **Descriptor parameters** (`-n 3 -r 1 -s 3`, the defaults) were never varied: the lever to try for pairs with few links.
- **Label weights** (`solver -lw`): the pair with thousands of links outweighs the others by count.
- **One parameter set per view** (needed for tiled acquisitions, where parameters go per group of views): score a
  setting by each pair's inliers divided by that pair's own best, combined by the geometric mean (no pair may
  collapse; a floor of ~50 inliers), at a fixed tolerance per pair. Tune on one 2 x 2 island, confirm on others.
