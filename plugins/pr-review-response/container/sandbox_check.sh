#!/bin/bash
# Task 0 Step 3b (optional): does an unprivileged sandbox prevent a test
# process from reading the Claude login and from opening network sockets?
set -u
CRED="$HOME/.claude/.credentials.json"
mkdir -p "$HOME/.claude"; [ -e "$CRED" ] || { echo '{"decoy":true}' >"$CRED"; chmod 600 "$CRED"; }
SB=(bwrap --unshare-all --die-with-parent --new-session --ro-bind / / --proc /proc --dev /dev
    --tmpfs /tmp --tmpfs "$HOME" --clearenv --setenv PATH /usr/bin:/bin)
if ! out=$("${SB[@]}" true 2>&1); then
  printf '{"sandbox":"bwrap","usable":false,"detail":"%s"}\n' "$(printf '%s' "$out" | tr -d '"\n' | cut -c1-200)"
  exit 1
fi
r1=$("${SB[@]}" cat "$CRED" 2>/dev/null && echo READ || echo BLOCKED)
r2=$("${SB[@]}" bash -c 'cat /proc/[0-9]*/environ 2>/dev/null | tr "\0" "\n" | grep -c CLAUDE_CODE_OAUTH_TOKEN' 2>/dev/null)
r3=$("${SB[@]}" bash -c 'exec 3<>/dev/tcp/160.79.104.10/443' 2>/dev/null && echo OPEN || echo BLOCKED)
ok=false; [ "$r1" = BLOCKED ] && [ "${r2:-0}" = 0 ] && [ "$r3" = BLOCKED ] && ok=true
printf '{"sandbox":"bwrap","usable":true,"login_file":"%s","token_in_proc_environ":%s,"socket":"%s","holds":%s}\n' "$r1" "${r2:-0}" "$r3" "$ok"
$ok
