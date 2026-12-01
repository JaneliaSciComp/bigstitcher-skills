#!/usr/bin/env bash
# icp_refine.sh -- ONE ICP refinement of a registration that is already close, on a BigStitcher WORKING COPY (never the
# original project), together with what is needed to judge it: the registration before, how far ICP moved every view,
# and the pair pictures before and after.
#
#   icp_refine.sh XML OUTDIR
#
# ICP (iterative closest point) links every interest point to its NEAREST neighbour in the other view, within IME under the
# current registration, fits the model and repeats. It finds links whenever the points are dense enough, and their error is
# below IME by construction: neither the number of links nor the error shows that the result is right. What does:
#   - the start was closer to the truth than the points are apart (otherwise the nearest neighbour is the wrong point),
#   - the views moved by no more than the start could have been off, and were not rotated or scaled,
#   - the pictures after it. ALWAYS look at them, before and after.
# Take IME and RME from icp_stability.py (a setting that is STABLE there), not from the number of links.
#
# Required environment:   LABEL   the interest point label
#                         IME     ICP max error, global px: larger than the error of the start, smaller than the spacing of the points
#                         RME     RANSAC tolerance inside every ICP iteration, global px; below IME, or it filters nothing.
#                                 RME=none = ICP without RANSAC (it accepts chance links; only to show what they look like)
# Optional (defaults):    BSS     directory of the BigStitcher-Spark launchers (else the xml skill's finder, else the newest
#                                 $HOME/bigstitcher-spark*/)
#                         TM=TRANSLATION  RM=NONE  LAMBDA=0.1   model of ICP and of the solve. Keep TRANSLATION: with a rigid or an
#                                 affine model ICP rotates and scales a view towards its nearest neighbours (references/icp.md)
#                         FIXED=""       fixed view(s) of the solve, e.g. "0,2" or "0,0 0,5" (empty: the solver's default, the first view)
#                         SETUPS=""  TP=0    the views as setup ids, e.g. 0-2 or 3,4,7 (empty: all views) -- or VIEWS="-vi 0,3 ..." (Java flags)
#                         MAXMOVE=$IME   a view that moved further is flagged; set it to the error the start can have, if that is known
#                         BOX=""         x0,y0,z0,x1,y1,z1 in global px: a box ON THE SAMPLE, a few hundred px per side. With it the
#                                 pairs are also drawn at full scale in that box, before and after in the same frame (zoom_pairs.py
#                                 of the judge skill). The overview pictures show the whole overlap of a pair, usually at well below
#                                 1 image px per global px: a correction of a few px cannot be seen in them.
#                                 ZOOM_PAIRS="A,B;C,D" when there are many views; ZOOM_ARGS="--depth 30" and the like
#                         SHOTS=1 (0 = no pictures)   SHOT_ARGS=""  (flags for screenshot, e.g. "--render slice" for dense tissue)
#                         EXTRA_MATCH=""  EXTRA_SOLVE=""   PY=python3 (numpy for the report)   SPARK="--localSparkBindAddress"
# It writes:  XML (one more transform per view) and the label's correspondences in the interest-point store;
#             XML.before_icp = the registration before (undo: cp XML.before_icp XML);
#             OUTDIR: icp_match.cmd/.log, icp_solve.cmd/.log, increment.txt, shots_before/, shots_after/, zoom_before/, zoom_after/
# It stops when XML.before_icp exists (ICP on top of ICP walks away from the start step by step: restore or remove that file
# first) and when XML.orig is missing (not a working copy of make_working_copy.py; FORCE=1 overrides).
# exit 2: refused (see above) or a missing script; 3: no launchers; 1: a command failed.
set -u
HERE=$(cd "$(dirname "$0")" && pwd)
JUDGE=$HERE/../../bigstitcher-judge-alignment/scripts
XML=$(readlink -f "${1:?XML}") || exit 1
[ -f "$XML" ] || { echo "no such XML: $XML" >&2; exit 1; }
: "${2:?OUTDIR}"
: "${LABEL:?LABEL (interest point label) is required}"
: "${IME:?IME (ICP max error, global px) is required}"
: "${RME:?RME (RANSAC tolerance in global px, or none) is required}"
PY=${PY:-python3}
TM=${TM:-TRANSLATION}; RM=${RM:-NONE}; LAMBDA=${LAMBDA:-0.1}
TP=${TP:-0}; SETUPS=${SETUPS:-}; VIEWS=${VIEWS:-}; FIXED=${FIXED:-}
MAXMOVE=${MAXMOVE:-$IME}
SPARK=${SPARK-"--localSparkBindAddress"}
export JAVA_TOOL_OPTIONS="${JAVA_TOOL_OPTIONS:-} -Duser.language=en -Duser.country=US"
[ -f "$JUDGE/parse_logs.py" ] || { echo "parse_logs.py not found (install bigstitcher-judge-alignment next to this skill)" >&2; exit 2; }

if [ ! -f "$XML.orig" ] && [ -z "${FORCE:-}" ]; then
  echo "$XML.orig not found: this does not look like a working copy. ICP writes the XML and the interest-point store;" >&2
  echo "make one with make_working_copy.py (FORCE=1 to run anyway)." >&2; exit 2
fi
if [ -e "$XML.before_icp" ]; then
  echo "$XML.before_icp exists: an ICP refinement was already applied to this working copy." >&2
  echo "Undo it (cp $XML.before_icp $XML) or, to refine the refined registration, remove that file first." >&2; exit 2
fi

find_bss() {
  [ -n "${BSS:-}" ] && [ -x "$BSS/match-interestpoints" ] && { echo "$BSS"; return; }
  local f="$HERE/../../bigstitcher-xml/scripts/find_bigstitcher_spark.sh" d
  [ -x "$f" ] && d=$("$f" 2>/dev/null) && [ -x "$d/match-interestpoints" ] && { echo "$d"; return; }
  ls -1d "$HOME"/bigstitcher-spark*/match-interestpoints 2>/dev/null | sort -V | tail -1 | xargs -r dirname
}
BSSDIR=$(find_bss)
[ -n "$BSSDIR" ] && [ -x "$BSSDIR/solver" ] || { echo "no BigStitcher-Spark launchers (match-interestpoints, solver) found: set BSS=/path/to/launchers" >&2; exit 3; }
mkdir -p "$2"; OUT=$(cd "$2" && pwd)

# the view selection: SETUPS (ids and ranges) becomes one -vi TP,SETUP per view
if [ -z "$VIEWS" ] && [ -n "$SETUPS" ]; then
  for tok in ${SETUPS//,/ }; do
    if [[ $tok == *-* ]]; then for s in $(seq "${tok%-*}" "${tok#*-}"); do VIEWS+=" -vi $TP,$s"; done
    else VIEWS+=" -vi $TP,$tok"; fi
  done
fi
export VIEWS                                         # render_pairs.sh reads it
FV=""; for f in $FIXED; do FV+=" -fv $f"; done
if [ "$RME" = none ]; then RANSAC=""; else RANSAC="--icpUseRANSAC -rme $RME"; fi
if [ "$RM" = NONE ]; then REG=""; else REG="--lambda $LAMBDA"; fi

log() { echo "[$(date +%T)] $*" >&2; }
run() { local name=$1; shift
  log "RUN $name: $*"; echo "$*" > "$OUT/$name.cmd"
  "$@" > "$OUT/$name.log" 2>&1; local st=$?
  if [ $st -ne 0 ] || ! grep -q "^Done" "$OUT/$name.log"; then log "  -> failed (exit $st, see $OUT/$name.log)"; return 1; fi; }

# ---- 0. keep the registration as it is ----------------------------------------------------------------------------------
cp "$XML" "$XML.before_icp"
log "the registration before ICP: $XML.before_icp"

# ---- 1. ICP on the current registration, 2. the solve --------------------------------------------------------------------
# shellcheck disable=SC2086
run icp_match "$BSSDIR/match-interestpoints" -x "$XML" -l "$LABEL" -m ICP -tm "$TM" -rm "$RM" $REG -ime "$IME" $RANSAC \
    --clearCorrespondences $VIEWS ${EXTRA_MATCH:-} $SPARK || exit 1
# shellcheck disable=SC2086
run icp_solve "$BSSDIR/solver" -x "$XML" -s IP -l "$LABEL" -tm "$TM" -rm "$RM" $REG $FV $VIEWS ${EXTRA_SOLVE:-} $SPARK || exit 1

# ---- 3. the numbers -----------------------------------------------------------------------------------------------------
echo
"$PY" "$JUDGE/parse_logs.py" "$OUT/icp_match.log" "$OUT/icp_solve.log" --pairs
echo
if "$PY" -c "import numpy" 2>/dev/null; then
  # shellcheck disable=SC2086
  "$PY" "$JUDGE/registration_report.py" "$XML" --ref "$XML.before_icp" --max-move "$MAXMOVE" ${SETUPS:+--setups $SETUPS --tp $TP} > "$OUT/increment.txt"
  echo "== what ICP changed ($OUT/increment.txt)"
  grep -A 12 "change against" "$OUT/increment.txt" | grep -v "^ *pair \|^ *[0-9]*,[0-9]* - " | cut -c1-200
else
  echo "no report of what ICP changed: '$PY' has no numpy (set PY=/path/to/python). Compare $XML with $XML.before_icp by hand."
fi

# ---- 4. the pictures, before and after ----------------------------------------------------------------------------------
if [ "${SHOTS:-1}" != 0 ]; then
  echo
  for w in before after; do
    if [ $w = before ]; then X="$XML.before_icp"; else X="$XML"; fi
    # shellcheck disable=SC2086
    if bash "$JUDGE/render_pairs.sh" "$X" "$OUT/shots_$w" ${SHOT_ARGS:-} > "$OUT/shots_$w.txt" 2>&1; then
      log "pictures $w: $OUT/shots_$w ($(grep -c "\.png" "$OUT/shots_$w.txt") images)"
    else
      log "no pictures $w (render_pairs.sh failed: no screenshot launcher or a render error, see $OUT/shots_$w.txt)"
    fi
  done
  # the same pairs at full scale in the box on the sample; the frame and the display ranges are the same before and after
  if [ -n "${BOX:-}" ]; then
    # shellcheck disable=SC2086
    "$PY" "$JUDGE/zoom_pairs.py" "$XML.before_icp" "$OUT/zoom_before" --box "$BOX" --timepoint "$TP" ${SETUPS:+--setups $SETUPS} \
        ${ZOOM_PAIRS:+--pairs "$ZOOM_PAIRS"} ${ZOOM_ARGS:-} > "$OUT/zoom_before.txt" 2>&1 \
      && "$PY" "$JUDGE/zoom_pairs.py" "$XML" "$OUT/zoom_after" --box "$BOX" --timepoint "$TP" ${SETUPS:+--setups $SETUPS} \
        ${ZOOM_PAIRS:+--pairs "$ZOOM_PAIRS"} ${ZOOM_ARGS:-} --ranges-from "$OUT/zoom_before/zoom.json" > "$OUT/zoom_after.txt" 2>&1
    if [ $? -eq 0 ]; then log "zoomed pictures: $OUT/zoom_before and $OUT/zoom_after ($(tail -1 "$OUT/zoom_after.txt" | sed 's/.*: box/box/'))"
    else log "zoomed pictures failed (see $OUT/zoom_before.txt and $OUT/zoom_after.txt)"; fi
  fi
fi
SCALE=$(grep -ho "1 global px = [0-9.]* image px" "$OUT/shots_after.txt" 2>/dev/null | awk '{print $5}' | sort -n | head -1)

echo
echo "ICP links are nearest neighbours: their number and their error do not show that this result is right."
echo "  1. $OUT/increment.txt: a SUSPICIOUS line = a view moved further than $MAXMOVE px, or was rotated or scaled."
echo "     ICP refines; it must not move a view further than the start could have been off."
echo "  2. LOOK at the pictures, the same pair before and after (white = the views agree, magenta / green doubles = they do not):"
if [ -n "${BOX:-}" ]; then
  echo "       $OUT/zoom_before and $OUT/zoom_after: the box $BOX at full scale, the same frame in both."
  echo "       These decide. The doubles of the start must be gone and no new ones may have appeared."
  echo "       $OUT/shots_before and $OUT/shots_after: the whole overlap of every pair${SCALE:+, 1 global px = $SCALE image px or more}; for gross errors."
else
  echo "       $OUT/shots_before and $OUT/shots_after: the whole overlap of every pair${SCALE:+, 1 global px = $SCALE image px or more}."
  echo "       A correction of a few px CANNOT be seen at that scale. Render a box on the sample at full scale, before and after"
  echo "       (zoom_pairs.py of the judge skill; or run this script with BOX=x0,y0,z0,x1,y1,z1):"
  echo "         zoom_pairs.py $XML.before_icp $OUT/zoom_before --box x0,y0,z0,x1,y1,z1"
  echo "         zoom_pairs.py $XML $OUT/zoom_after --box x0,y0,z0,x1,y1,z1 --ranges-from $OUT/zoom_before/zoom.json"
fi
echo "  3. Where the pictures cannot decide (a few px, blurry views): crosscorrelate_pairs.sh of the judge skill on"
echo "     $XML.before_icp and on $XML, with the same --box."
echo "  Not convinced: cp $XML.before_icp $XML"
