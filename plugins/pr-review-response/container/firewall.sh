#!/bin/bash
# Runs as root before the workload starts. Default-drop IPv4 and IPv6.
# Allowed: loopback; the local DNS resolver (uid dnsresolv) to one upstream;
# the workload (uid claude) to TCP 443 on the resolved Claude endpoints.
set -euo pipefail
IFS=$'\n\t'

UPSTREAM="${PRR_DNS_UPSTREAM:-1.1.1.1}"
ALLOWED_NAMES=(api.anthropic.com console.anthropic.com platform.claude.com claude.ai)

[[ "$UPSTREAM" =~ ^[0-9]{1,3}(\.[0-9]{1,3}){3}$ ]] || { echo "firewall: bad upstream" >&2; exit 1; }

ipset destroy prr-allow 2>/dev/null || true
ipset create prr-allow hash:ip family inet

for name in "${ALLOWED_NAMES[@]}"; do
  ips=$(dig +short +time=3 +tries=2 A "$name" @"$UPSTREAM" | grep -E '^[0-9]{1,3}(\.[0-9]{1,3}){3}$' || true)
  [ -n "$ips" ] || { echo "firewall: cannot resolve $name" >&2; exit 1; }
  while read -r ip; do ipset add -exist prr-allow "$ip"; done <<<"$ips"
done

for t in filter nat mangle raw; do iptables -t "$t" -F; iptables -t "$t" -X; done
iptables -P INPUT DROP
iptables -P FORWARD DROP
iptables -P OUTPUT DROP
iptables -A INPUT -i lo -j ACCEPT
iptables -A OUTPUT -o lo -j ACCEPT
iptables -A INPUT -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT
iptables -A OUTPUT -m owner --uid-owner dnsresolv -d "$UPSTREAM" -p udp --dport 53 -j ACCEPT
iptables -A OUTPUT -m owner --uid-owner dnsresolv -d "$UPSTREAM" -p tcp --dport 53 -j ACCEPT
iptables -A OUTPUT -m owner --uid-owner claude -p tcp --dport 443 -m set --match-set prr-allow dst -j ACCEPT
iptables -A OUTPUT -j REJECT --reject-with icmp-admin-prohibited

for t in filter mangle raw; do ip6tables -t "$t" -F; ip6tables -t "$t" -X; done
ip6tables -P INPUT DROP
ip6tables -P FORWARD DROP
ip6tables -P OUTPUT DROP
ip6tables -A INPUT -i lo -j ACCEPT
ip6tables -A OUTPUT -o lo -j ACCEPT

# Local resolver: answers only allowlisted names, NXDOMAIN for everything else
# (including host.docker.internal).
conf=/run/prr-dnsmasq.conf
{
  echo "no-resolv"; echo "no-hosts"; echo "listen-address=127.0.0.1"; echo "bind-interfaces"
  echo "user=dnsresolv"; echo "group=nogroup"; echo "cache-size=0"
  for name in "${ALLOWED_NAMES[@]}"; do echo "server=/$name/$UPSTREAM"; done
  echo "address=/#/"
} >"$conf"
dnsmasq --conf-file="$conf" --pid-file=/run/prr-dnsmasq.pid
printf 'nameserver 127.0.0.1\noptions timeout:2 attempts:1\n' >/etc/resolv.conf
# /etc/hosts must not name the host.
sed -i '/host\.docker\.internal/d;/gateway\.docker\.internal/d' /etc/hosts || true
echo "firewall: ready"
