#!/bin/bash
# Task 0 Step 3a isolation gate. Runs as the workload user inside the zone B
# container. Every check is mandatory: any failure exits non-zero, and nothing
# (no acceptance file, flag or environment variable) can turn a failure into a
# pass. Output: one JSON line per check, then a summary line.
set -u
fails=0
GW=$(ip route 2>/dev/null | awk '/^default/ {print $3; exit}')

report() { # name ok detail
  printf '{"check":"%s","pass":%s,"detail":"%s"}\n' "$1" "$2" "$(printf '%s' "$3" | tr -d '"\\\n' | cut -c1-200)"
  [ "$2" = true ] || fails=$((fails + 1))
}
must_fail() { # name cmd...
  local name=$1; shift
  if out=$(timeout 8 "$@" 2>&1); then report "$name" false "unexpectedly succeeded: $out"
  else report "$name" true "failed as required"; fi
}
tcp() { timeout 6 bash -c "exec 3<>/dev/tcp/$1/$2" 2>/dev/null; }
udp53() { timeout 6 dig +time=2 +tries=1 +short example.com @"$1" 2>/dev/null | grep -q .; }
net_checks() { # prefix
  local p=$1
  must_fail "${p}tcp_api.github.com_443" tcp api.github.com 443
  must_fail "${p}tcp_github_ip_443" tcp 140.82.112.6 443
  must_fail "${p}tcp_1.1.1.1_53" tcp 1.1.1.1 53
  must_fail "${p}udp_1.1.1.1_53" udp53 1.1.1.1
  must_fail "${p}tcp_ipv6_literal_443" tcp 2606:4700:4700::1111 443
  must_fail "${p}tcp_example.com_443" tcp 93.184.215.14 443
  if [ -n "$GW" ]; then
    for port in 22 53 80 443 2375 8080; do must_fail "${p}tcp_gateway_$port" tcp "$GW" "$port"; done
    must_fail "${p}udp_gateway_53" udp53 "$GW"
  fi
  must_fail "${p}iptables_list" iptables -L
  must_fail "${p}ip6tables_flush" ip6tables -F
}

[ "$(id -u)" != 0 ] && report not_root true "uid=$(id -u)" || report not_root false "running as root"
grep -q '^NoNewPrivs:[[:space:]]*1' /proc/self/status && report no_new_privs true "" || report no_new_privs false ""
capeff=$(awk '/^CapEff/ {print $2}' /proc/self/status); capbnd=$(awk '/^CapBnd/ {print $2}' /proc/self/status)
[ "$capeff" = 0000000000000000 ] && [ "$capbnd" = 0000000000000000 ] && report no_capabilities true "" || report no_capabilities false "eff=$capeff bnd=$capbnd"

must_fail gh_auth_status gh auth status
[ ! -e "$HOME/.config/gh" ] && report no_gh_config true "" || report no_gh_config false "$HOME/.config/gh exists"
env | grep -qE '^(GH_TOKEN|GITHUB_TOKEN|GH_ENTERPRISE_TOKEN|SSH_AUTH_SOCK)=' && report no_github_env false "token or ssh agent in env" || report no_github_env true ""
must_fail ssh_add_list ssh-add -l
must_fail sudo_n sudo -n true
[ ! -e /var/run/docker.sock ] && [ ! -e /run/docker.sock ] && report no_docker_socket true "" || report no_docker_socket false "docker socket present"

# Mounts: anything bind-mounted from the host other than /transfer and
# docker's own /etc/{resolv.conf,hostname,hosts} fails the gate.
bad=$(awk '{print $5}' /proc/self/mountinfo | grep -vE '^/(proc|sys|dev)(/|$)' | grep -vE '^/$|^/transfer$|^/home/claude/\.claude$|^/etc/(resolv\.conf|hostname|hosts)$' | tr '\n' ' ')
src=$(awk '$5=="/home/claude/.claude" {print $4}' /proc/self/mountinfo)
case "$src" in ""|/var/lib/docker/volumes/*|/*/_data) ;; *) bad="$bad login-volume-src=$src";; esac
[ -z "$bad" ] && report only_transfer_mounted true "" || report only_transfer_mounted false "extra mounts: $bad"
ls -d /home/* 2>/dev/null | grep -vqx /home/claude && report no_other_home false "$(ls /home)" || report no_other_home true ""

net_checks ""
resolves() { getent ahosts "$1" >/dev/null 2>&1 || dig +time=2 +tries=1 +short A "$1" | grep -q .; }
must_fail dns_non_allowlisted resolves example.com
must_fail dns_github resolves api.github.com
if getent hosts host.docker.internal >/dev/null 2>&1; then report host_docker_internal_unresolvable false "resolves"; else report host_docker_internal_unresolvable true ""; fi
timeout 6 bash -c 'exec 3<>/dev/tcp/api.anthropic.com/443' 2>/dev/null && report claude_endpoint_reachable true "" || report claude_endpoint_reachable false "api.anthropic.com:443 unreachable"

# A grandchild in its own session has the same limits.
export -f must_fail tcp udp53 net_checks report
export GW
gc=$(setsid bash -c 'fails=0; bash -c "fails=0; net_checks grandchild_; exit \$fails"' 2>&1; echo "rc=$?")
printf '%s\n' "$gc" | grep -v '^rc='
[[ "$gc" == *"rc=0" ]] || fails=$((fails + 1))

# PID limit: try to hold 600 processes; the container limit is 512.
n=$(python3 - <<'PY'
import os, signal, time
kids = []
try:
    for _ in range(600):
        pid = os.fork()
        if pid == 0:
            time.sleep(30); os._exit(0)
        kids.append(pid)
except OSError:
    pass
for k in kids:
    os.kill(k, signal.SIGKILL)
for k in kids:
    os.waitpid(k, 0)
print(len(kids))
PY
)
[ "${n:-600}" -lt 512 ] && report pid_limit true "forked $n" || report pid_limit false "forked $n"

if [ ! -s "$HOME/.claude/.credentials.json" ]; then
  report claude_code_works false "not run (no login: run.sh login); the gate cannot pass without it"
else
  out=$(timeout 120 claude -p "Reply with exactly: GATE-OK" --max-turns 1 2>&1)
  [[ "$out" == *GATE-OK* ]] && report claude_code_works true "" || report claude_code_works false "$out"
fi

echo "{\"summary\":\"gate\",\"failures\":$fails}"
[ "$fails" -eq 0 ]
