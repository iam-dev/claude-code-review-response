#!/bin/bash
# Root entrypoint: firewall first, then exec the workload as `claude` with no
# capabilities (bounding, inheritable and ambient sets cleared) and no_new_privs.
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "entrypoint: must start as root" >&2; exit 90; }
/usr/local/sbin/firewall.sh >/run/prr-firewall.log 2>&1 || { cat /run/prr-firewall.log >&2; exit 91; }
envs=(HOME=/home/claude USER=claude PATH=/opt/venv/bin:/usr/local/bin:/usr/bin:/bin
      LANG=C.UTF-8 TERM="${TERM:-dumb}" DISABLE_AUTOUPDATER=1
      CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1)
[ -n "${CLAUDE_CODE_OAUTH_TOKEN:-}" ] && envs+=(CLAUDE_CODE_OAUTH_TOKEN="$CLAUDE_CODE_OAUTH_TOKEN")
cd /transfer 2>/dev/null || cd /home/claude
exec setpriv --reuid=claude --regid=claude --init-groups \
  --inh-caps=-all --ambient-caps=-all --bounding-set=-all --no-new-privs \
  -- env -i "${envs[@]}" "$@"
