#!/usr/bin/env bash
# Cross-correlation check of a registration on the image data: fuses every view of a pair ALONE into the same box of
# the global frame (BigStitcher-Spark create-fusion-container + fusion, one view per channel) and measures the 3-D
# shift between the two volumes (crosscorrelation.py). A perfect registration gives 0. A check, not a registration:
# do not apply the shift it reports. The project is never written: everything happens in OUTDIR.
#
#   crosscorrelate_pairs.sh XML OUTDIR [plan options] [-- measure options]
#     crosscorrelate_pairs.sh /abs/solved.xml /abs/results/cc                       # every overlapping pair, each in its overlap box
#     crosscorrelate_pairs.sh solved.xml cc --pairs '34,35;38,39'                   # the pairs pick_pairs.py named
#     crosscorrelate_pairs.sh solved.xml cc --box 900,0,880,2047,699,1131           # one box (global px) where the sample is
#     crosscorrelate_pairs.sh solved.xml cc --setups 0-2 -- --search 130 --downsample 4   # a start that may be 100 px off
#   plan options     --setups 0-5  --timepoint T  --pairs 'A,B;C,D'  --box x0,y0,z0,x1,y1,z1  --max-voxels 3e8  --max-pairs 12
#   measure options  --downsample 2  --search 40  --sigmas 1.5,8  --min-overlap 0.3  --keep-zeros  --no-pictures
#                    (crosscorrelation.py measure -h)
#   env  PY     a python with numpy (default python3); scipy speeds the FFTs up, Pillow writes the pictures
#        BSS    the directory of the BigStitcher-Spark launchers (0.2.0 or later); else the xml skill's finder, else the
#               newest $HOME/bigstitcher-spark*/
#        SPARK  extra flag for the Spark commands (default --localSparkBindAddress; SPARK="" for none)
#   OUTDIR holds: project/ (a working copy of the XML with the boxes, links to the images), fused_cc_<i>.zarr (float32,
#   uncompressed: 4 bytes per voxel of the box and view -- delete them afterwards), plan.json, crosscorrelation.json,
#   cc_s<A>_s<B>_xy.png / _xz.png and the logs. A second run with the same boxes reuses the fused volumes (only the
#   measurement is repeated, e.g. with another --search); a changed box is fused again.
#   exit 3: no BigStitcher-Spark launchers; exit 4: no python with numpy.
#   Note: create-fusion-container and fusion report errors with exit 0; this wrapper reads their logs instead.
set -u
HERE=$(cd "$(dirname "$0")" && pwd)
XML=$(readlink -f "${1:?XML}") || exit 1
[ -f "$XML" ] || { echo "no such XML: $XML" >&2; exit 1; }
mkdir -p "${2:?OUTDIR}"; OUT=$(cd "$2" && pwd); shift 2
plan_args=(); measure_args=(); to=plan
for a in "$@"; do
  if [ "$a" = "--" ]; then to=measure; elif [ $to = plan ]; then plan_args+=("$a"); else measure_args+=("$a"); fi
done

PY=${PY:-python3}
"$PY" -c "import numpy" 2>/dev/null || { echo "'$PY' has no numpy: set PY=/path/to/python (numpy; scipy and Pillow optional)" >&2; exit 4; }
find_bss() {
  [ -n "${BSS:-}" ] && [ -x "$BSS/fusion" ] && { echo "$BSS"; return; }
  local f="$HERE/../../bigstitcher-xml/scripts/find_bigstitcher_spark.sh" d
  [ -x "$f" ] && d=$("$f" 2>/dev/null) && [ -x "$d/fusion" ] && { echo "$d"; return; }
  ls -1d "$HOME"/bigstitcher-spark*/fusion 2>/dev/null | sort -V | tail -1 | xargs -r dirname
}
BSSDIR=$(find_bss)
if [ -z "$BSSDIR" ] || [ ! -x "$BSSDIR/create-fusion-container" ]; then
  echo "no BigStitcher-Spark launchers (create-fusion-container, fusion) found: set BSS=/path/to/launchers (0.2.0 or later)" >&2; exit 3
fi
SPARK=${SPARK-"--localSparkBindAddress"}
export JAVA_TOOL_OPTIONS="${JAVA_TOOL_OPTIONS:-} -Duser.language=en -Duser.country=US"
failed() { grep -qE "Exception|^Error|^ERROR" "$1"; }

# 1. a working copy of the project (XML + links to the images, no interest points): the boxes are written into it
WXML=$OUT/project/$(basename "$XML")
if [ ! -f "$WXML" ]; then
  python3 "$HERE/../../bigstitcher-tune-alignment/scripts/make_working_copy.py" "$XML" "$OUT/project" --points none > "$OUT/working_copy.log" 2>&1 \
    || { echo "working copy failed, see $OUT/working_copy.log" >&2; tail -3 "$OUT/working_copy.log" >&2; exit 1; }
elif [ "$XML" -nt "$WXML.orig" ]; then
  echo "note: $XML is newer than the working copy in $OUT/project; use a new OUTDIR to check the new registration" >&2
fi

# 2. the boxes and what to fuse into them
"$PY" "$HERE/crosscorrelation.py" plan "$WXML" "$OUT" ${plan_args[@]+"${plan_args[@]}"} || exit 1

# 3. one container per box, one single-view fusion per channel
t0=$SECONDS
while IFS=$'\t' read -r kind name c3 c4 c5; do
  if [ "$kind" = BOX ]; then
    container=$OUT/$c3
    if [ ! -f "$container.box" ] || [ "$(cat "$container.box")" != "$c5" ]; then
      rm -rf "$container" "$container".view_*.done "$container.box"
      # shellcheck disable=SC2086
      "$BSSDIR/create-fusion-container" -x "$WXML" -o "$container" -b "$name" -s ZARR2 -c Raw -d FLOAT32 -ch "$c4" -tp 1 $SPARK > "$OUT/container_$name.log" 2>&1
      if failed "$OUT/container_$name.log" || [ ! -f "$container/0/.zarray" ]; then
        echo "create-fusion-container failed for box $name, see $OUT/container_$name.log" >&2; grep -vE "INFO|WARN" "$OUT/container_$name.log" | tail -4 >&2; exit 1
      fi
      echo "$c5" > "$container.box"
    fi
  elif [ "$kind" = VIEW ]; then
    container=$OUT/fused_$name.zarr
    if [ ! -f "$container.view_$c3.done" ]; then
      # shellcheck disable=SC2086
      "$BSSDIR/fusion" -o "$container" -s ZARR2 -t 0 -c "$c3" -vi "$c4,$c5" -f AVG $SPARK > "$OUT/fusion_${name}_s$c5.log" 2>&1 < /dev/null
      if failed "$OUT/fusion_${name}_s$c5.log" || [ -z "$(ls -A "$container/0/0/$c3" 2>/dev/null)" ]; then
        echo "fusion of view $c4,$c5 into box $name failed, see $OUT/fusion_${name}_s$c5.log" >&2; grep -vE "INFO|WARN" "$OUT/fusion_${name}_s$c5.log" | tail -4 >&2; exit 1
      fi
      touch "$container.view_$c3.done"
    fi
  fi
done < "$OUT/plan.tsv"
echo "fusion: $((SECONDS - t0)) s"

# 4. the shifts
"$PY" "$HERE/crosscorrelation.py" measure "$OUT" ${measure_args[@]+"${measure_args[@]}"}
