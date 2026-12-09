# Zone B image for pr-review-response.
# Derived from Claude Code's reference devcontainer, anthropics/claude-code
# .devcontainer @ d945a61bc6346abce607252d5667df8a3bf0461a, with:
#   - a pinned base image digest and a pinned Claude Code version;
#   - no sudo, no gh, no ssh client, no GitHub ranges, no package registries;
#   - a root entrypoint that sets the firewall (IPv4 + IPv6, DNS via a local
#     filtering resolver) and then drops to the non-root `claude` user with no
#     capabilities and no_new_privs.
FROM node:22-bookworm-slim@sha256:be979e5523c76fa4d5ca4ebd3099078f220aa47ec39c48ad5b5df9314debd6eb

ARG CLAUDE_CODE_VERSION=2.1.340
ARG WORKLOAD_UID=1000

RUN apt-get update && apt-get install -y --no-install-recommends \
      ca-certificates git python3 python3-venv iptables ipset iproute2 \
      dnsutils dnsmasq-base bubblewrap procps util-linux curl jq \
    && rm -rf /var/lib/apt/lists/*
RUN ! command -v sudo && ! command -v ssh-add && ! command -v gh

RUN npm install -g @anthropic-ai/claude-code@${CLAUDE_CODE_VERSION} && npm cache clean --force

# The workload user takes the host uid so the transfer directory is writable;
# the base image's `node` user is removed.
RUN userdel -r node 2>/dev/null || true \
    && useradd -m -u ${WORKLOAD_UID} -s /bin/bash claude \
    && useradd -r -s /usr/sbin/nologin -M dnsresolv \
    && install -d -o claude -g claude -m 0700 /home/claude/.claude

# Trusted dependency set, installed at build time from the PR's merge-base
# manifests (copied into deps/ by run.sh), then frozen: the workload cannot
# reach any package registry.
COPY deps/ /opt/deps/
RUN python3 -m venv /opt/venv \
    && /opt/venv/bin/pip install --no-cache-dir pytest \
    && if [ -f /opt/deps/requirements.txt ]; then /opt/venv/bin/pip install --no-cache-dir -r /opt/deps/requirements.txt; fi \
    && chmod -R a-w /opt/venv

COPY firewall.sh entrypoint.sh /usr/local/sbin/
COPY gate.sh sandbox_check.sh /usr/local/lib/pr-review-response/
RUN chmod 0755 /usr/local/sbin/firewall.sh /usr/local/sbin/entrypoint.sh \
    && chmod 0755 /usr/local/lib/pr-review-response/*.sh

WORKDIR /transfer
ENTRYPOINT ["/usr/local/sbin/entrypoint.sh"]
CMD ["/bin/bash"]
