#!/usr/bin/env bash
# Every test runs in a container. Building an image needs a network. Output goes to test/e2e/results.
#
#   run.sh all       everything below except qc, in one image
#   run.sh dev       unit tests on the working tree, offline
#   run.sh test      end-to-end test, offline, against stub servers
#   run.sh features  every command, option and tool, offline, against stub servers
#   run.sh systems   the other memory systems, offline, against test doubles of their servers
#   run.sh selftest  the qc run, offline, against a tiny fake server
#   run.sh qc        end-to-end test against a real Hindsight server, in test banks that it deletes afterwards;
#                    needs HINDSIGHT_URL and HINDSIGHT_KEY_FILE
#   run.sh clean     remove the images and the results of all of these
#
# Environment: HERMES="1.1.1 latest" (what to test: releases, latest for the newest release, main for what comes next),
# MODES="true false standalone" (see e2e.py), JOBS (containers at once), IMAGE (name of the image, to test two checkouts
# at once), BANK_PREFIX and KEEP_BANKS=1 (qc).
set -euo pipefail
cd "$(dirname "$0")/../.."
kind=${1:-test}
image=${IMAGE:-kanban-oikos-e2e}
stage=hindsight
case $kind in all | systems) image=$image-systems stage=systems ;; esac
results=$PWD/test/e2e/results

if [ "$kind" = clean ]; then
  tags=$(docker images --format '{{.Repository}}:{{.Tag}}' --filter "reference=$image" --filter "reference=$image-systems")
  [ -z "$tags" ] || docker rmi $tags
  rm -rf "$results"
  exit
fi

repository=https://github.com/NousResearch/hermes-agent

latest_release() {
  local page
  page=$(curl -fsSL -o /dev/null -w '%{url_effective}' "$repository/releases/latest")
  echo "${page##*/v}"
}

commit_of() {
  local ref=refs/tags/v$1 commit
  if [ "$1" = main ]; then ref=refs/heads/main; fi
  commit=$(git ls-remote "$repository" "$ref" "$ref^{}" | tail -1 | cut -f1)  # an annotated tag lists its commit last
  [ -n "$commit" ] || { echo "Hermes has no release $1" >&2; return 1; }
  echo "$commit"
}

modes_of() {
  case $1 in
    dev) echo unit ;;
    features) echo true ;;
    test | systems) echo "${MODES:-true false standalone}" ;;
    selftest) echo "${MODES:-true}" ;;
    qc) echo "${MODES:-true standalone}" ;;
  esac
}

kinds=$kind
case $kind in
  all) kinds="dev features test systems selftest" ;;
  dev | features | test | systems | selftest) ;;
  qc) HERMES=${HERMES:-latest}; JOBS=${JOBS:-1}
      : "${HINDSIGHT_URL:?set the address of the Hindsight server}"
      [ -s "${HINDSIGHT_KEY_FILE:?set the file that holds the key}" ] || { echo "no key in $HINDSIGHT_KEY_FILE" >&2; exit 2; } ;;
  *) sed -n '2,17s/^# \{0,1\}//p' "$0"; exit 2 ;;
esac

one() {
  local kind=$1 hermes=$2 mode=$3 log="$results/$1-$2-$3.txt" args=(--rm)
  case $kind in
    dev) args+=(--network none -v "$PWD:/repo:ro" "$image:$hermes" bash /e2e/unit.sh) ;;
    test) args+=(--network none "$image:$hermes" python3 /e2e/e2e.py "$mode") ;;
    features) args+=(--network none "$image:$hermes" python3 /e2e/features_e2e.py) ;;
    systems) args+=(--network none "$image:$hermes" python3 /e2e/systems_e2e.py "$mode") ;;
    selftest) args+=(--network none -e HINDSIGHT_URL=http://127.0.0.1:8888 "$image:$hermes" bash -c
      'mkdir -p /run/secrets && echo fake-key > /run/secrets/hindsight_key
       python3 /e2e/fake_hindsight.py fake-key & sleep 1; exec python3 /e2e/live.py "$0"' "$mode") ;;
    qc) args+=(-e HINDSIGHT_URL -e BANK_PREFIX -e KEEP_BANKS -v "$HINDSIGHT_KEY_FILE:/run/secrets/hindsight_key:ro"
      "$image:$hermes" python3 /e2e/live.py "$mode") ;;
  esac
  local status=passed
  docker run "${args[@]}" > "$log" 2>&1 || status=FAILED
  echo "$status  $kind, Hermes $hermes, $mode: $(grep -c '^PASS' "$log" || true) checks passed, $(grep -c '^FAIL' "$log" || true) failed ($log)"
  if [ "$status" = FAILED ]; then grep '^FAIL' "$log" || tail -20 "$log"; return 1; fi
}
export -f one
export image results HINDSIGHT_URL="${HINDSIGHT_URL:-}" HINDSIGHT_KEY_FILE="${HINDSIGHT_KEY_FILE:-}" \
  BANK_PREFIX="${BANK_PREFIX:-}" KEEP_BANKS="${KEEP_BANKS:-}"

mkdir -p "$results"
versions=
for hermes in ${HERMES:-1.1.1 latest}; do
  if [ "$hermes" = latest ]; then hermes=$(latest_release); fi
  case " $versions " in *" $hermes "*) ;; *) versions="$versions $hermes" ;; esac
done
for hermes in $versions; do
  commit=$(commit_of "$hermes")
  docker build -q --target "$stage" -t "$image:$hermes" --build-arg "HERMES_COMMIT=$commit" -f test/e2e/Dockerfile . > "$results/build-$hermes.txt" 2>&1 \
    || { tail -30 "$results/build-$hermes.txt"; exit 1; }
done
for hermes in $versions; do for k in $kinds; do for mode in $(modes_of "$k"); do echo "$k $hermes $mode"; done; done; done \
  | xargs -P "${JOBS:-3}" -n 3 bash -c 'one "$0" "$1" "$2"'
