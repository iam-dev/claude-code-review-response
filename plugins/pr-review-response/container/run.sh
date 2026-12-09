#!/bin/bash
# Owner-side launcher for zone B. Builds the pinned image and runs one
# disposable container with only the transfer directory mounted.
#
#   run.sh build [REQUIREMENTS_FILE]   # trusted deps from the PR merge base
#   run.sh run TRANSFER_DIR [CMD...]   # default: interactive shell
#   run.sh gate TRANSFER_DIR           # Task 0 Step 3a gate (+3b report)
#
# The Claude login is passed only as CLAUDE_CODE_OAUTH_TOKEN, read from the
# file named by PRR_CLAUDE_TOKEN_FILE (mode 0600, made with `claude setup-token`).
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
IMAGE=${PRR_IMAGE:-pr-review-response-zone-b:0.1.0}
RUNTIME=${PRR_RUNTIME:-docker}

build() {
  rm -f "$HERE/deps/requirements.txt"
  [ -n "${1:-}" ] && cp -- "$1" "$HERE/deps/requirements.txt"
  "$RUNTIME" build --pull=false --build-arg WORKLOAD_UID="$(id -u)" -t "$IMAGE" "$HERE"
}

run_container() {
  local transfer=$1; shift
  [ -d "$transfer" ] || { echo "no transfer dir: $transfer" >&2; exit 2; }
  transfer=$(cd "$transfer" && pwd -P)
  case "$transfer" in "$HOME"|"$HOME/.claude"*|"$HOME/.config"*|"$HOME/.ssh"*) echo "refusing transfer dir $transfer" >&2; exit 2;; esac
  local envargs=()
  if [ -n "${PRR_CLAUDE_TOKEN_FILE:-}" ]; then
    [ "$(stat -c %a "$PRR_CLAUDE_TOKEN_FILE")" = 600 ] || { echo "token file must be 0600" >&2; exit 2; }
    envargs=(--env "CLAUDE_CODE_OAUTH_TOKEN=$(cat "$PRR_CLAUDE_TOKEN_FILE")")
  fi
  local tty=(); [ -t 0 ] && tty=(-it)
  exec "$RUNTIME" run --rm "${tty[@]}" \
    --network bridge --dns "${PRR_DNS_UPSTREAM:-1.1.1.1}" \
    --cap-drop ALL --cap-add NET_ADMIN --cap-add NET_RAW --cap-add SETUID --cap-add SETGID --cap-add NET_BIND_SERVICE --cap-add SETPCAP \
    --security-opt no-new-privileges \
    --pids-limit 512 --cpus "${PRR_CPUS:-2}" --memory "${PRR_MEMORY:-4g}" \
    --mount "type=bind,src=$transfer,dst=/transfer" \
    "${envargs[@]}" "$IMAGE" "$@"
}

case "${1:-}" in
  build) shift; build "$@" ;;
  run) shift; run_container "$@" ;;
  gate) shift; t=$1; shift
        run_container "$t" bash -c '/usr/local/lib/pr-review-response/gate.sh; g=$?; /usr/local/lib/pr-review-response/sandbox_check.sh; exit $g' ;;
  *) sed -n '2,12p' "$0"; exit 2 ;;
esac
