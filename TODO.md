# TODO

Open items for these skills. Each entry says what is missing, what the skills do in the meantime, and what would
change when it is done.

## Cross-correlation of view pairs as a BigStitcher-Spark command

Stephan, 2026-12-01, when the check was added to the judge skill: "ultimately, we should add that to BigStitcher-Spark".

**Now.** `skills/bigstitcher-judge-alignment/scripts/crosscorrelate_pairs.sh` builds the check from existing commands:

1. a working copy of the XML gets a `<BoundingBoxDefinition>` in global coordinates,
2. `create-fusion-container` and one `fusion -vi` per view write each view alone into a channel of one container,
3. `crosscorrelation.py measure` reads the Zarr chunks in Python, band-passes the volumes and measures the 3-D shift
   per pair (masked normalised cross-correlation).

**What the detour costs.**

- The fused volumes are float32 at full resolution (4 bytes per voxel of the box and view), although the measurement
  runs on a 2 px grid: `fusion` has no parameter to fuse at a reduced resolution only. The automatic box is therefore
  cut to 3e8 voxels.
- A working copy of the project is made only to hold the bounding box.
- `crosscorrelation.py` carries its own reader for Zarr v2 chunks (raw and gzip).
- `create-fusion-container` and `fusion` report errors with exit code 0, so the wrapper reads their logs.

**The command.** Not designed yet. The outline below is a proposal (Claude), to be settled with Stephan:

- input: the XML, the view pairs (default: every overlapping pair), a box (a named bounding box of the XML or
  coordinates; default: the overlap of the pair), a downsampling, a search radius;
- per pair: render both views into the box under their registrations at that downsampling, restrict to where each
  view has data, band-pass, correlate over all shifts within the radius, refine the peak;
- output per pair, also as JSON: the shift, its part along and across the optical axis of the more coarsely sliced
  view, the correlation at the peak, at zero shift and elsewhere, the common volume;
- it reports and does not change the registration (see "It is a check, not a registration" in
  `skills/bigstitcher-judge-alignment/references/quality-metrics.md`, section 4).

**When it exists.** `crosscorrelate_pairs.sh` becomes a call of that command (or goes), `crosscorrelation.py` is
needed at most for the pictures, and section 4 of `quality-metrics.md` keeps its reading rules. The present scripts
are the reference to test it against: the same pair in the same box must give the same shift.

## Cross-correlation: choose the box from the interest points

Without `--box` every pair is measured in the centre of its overlap. When the sample does not fill the overlap, that
box holds background and out-of-focus light and the reading is wrong by several px (`quality-metrics.md`, section 4,
"The box decides what is measured"). The box has to be given by hand today.

To do: `crosscorrelation.py plan` places the box where the interest points (or, when there are any, the
correspondences) of the two views are dense inside the overlap, and prints which box it chose and why.
