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

## A reader for the interest points: the box on the sample, the spacing of the points

No script of these skills reads the interest-point store (`interestpoints.n5` / `interestpoints.zarr`); they only see
what the logs and the XML say. Two things are therefore left to the user:

- **The box on the sample.** The cross-correlation (`crosscorrelate_pairs.sh`) and the zoomed pictures (`zoom_pairs.py`)
  need a box where both views show the sample. Without `--box` the cross-correlation measures the centre of each
  pair's overlap; when the sample does not fill the overlap, that box holds background and out-of-focus light and
  the reading is wrong by several px (`quality-metrics.md`, section 4). `zoom_pairs.py` has no default at all.
- **The spacing of the points, for ICP.** The ICP error must stay below the typical distance between neighbouring
  points (`skills/bigstitcher-tune-alignment/references/icp.md`). Today that is found out indirectly: `icp_stability.py`
  shows by its wrong starts that a setting accepts chance links.

To do: a small reader for both store formats (points per view in global coordinates, correspondences per pair), and on
top of it (1) `crosscorrelation.py plan` and `zoom_pairs.py` place the box where the points, or the correspondences
when there are any, of the two views are dense inside the overlap, and print which box they chose and why; (2)
`icp_stability.py` prints the nearest-neighbour distance of the points per view inside the overlap next to the ICP
errors it is asked to try.

## ICP: the stability grid copies the interest points once per run

`icp_stability.py` gives every run its own working copy, including the whole interest-point store, and deletes it
when the run is read (ICP writes the correspondences of a label, so runs cannot share a store). The whole store is
copied, with every label and every view, also when `--setups` selects a few views: fine while the store is small
(megabytes), slow and disk-hungry for a large project with many labels.

To do: copy only the label and the views of the run, or let the runs share the points and keep their correspondences
apart.
