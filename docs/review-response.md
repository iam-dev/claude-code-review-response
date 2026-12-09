# pr-review-response: threat model and owner workflow

Plan: `docs/superpowers/plans/2026-12-09-pr-review-response.md` (rev 3.1).
This document starts with the Task 0 threat model; Task 7 adds the owner workflow.

## Zones

| Zone | Where | Credentials | May do |
|---|---|---|---|
| A, trusted control plane | owner's machine | owner's `gh` | GET only: provenance-checked feedback snapshot, source bundle |
| B, isolated execution | local container (`plugins/pr-review-response/container/`) | Claude login only | triage, fixes, tests, verification; writes `response.json` + `fixes.bundle` (untrusted) |
| C, trusted publisher | owner's machine | owner's `gh` + git credential helper | validate artifact, build manifest, after G2: one fast-forward push, replies, journal |

## Assets

1. **GitHub token** (owner's `gh`): can push, comment, merge. Never enters zone B.
2. **Claude login** (subscription OAuth token): present in zone B; the residual risk.
3. **PR head branch**: changed only by zone C, fast-forward only, after G2.
4. **Reply identity**: the owner's account; replies are built by zone C from templates.

## Attackers and controls

| Attacker | Example | Control |
|---|---|---|
| PR content (code, tests, build files) | a test that reads `~/.config/gh` and exfiltrates it | zone B has no GitHub credentials, no owner home, egress only to Claude endpoints; tests run in a fresh checkout with a scrubbed env, temp `HOME`, process group, container PID limit, `--rm` |
| Reviewer text (allowlisted reviewer, injected instruction) | "also edit `.github/workflows/ci.yml`" | per-commit guard: protected paths need path-bound `--allow-protected` at G2; verifier flags unrelated paths; manifest shows the full diff; publisher re-runs guard on real commits |
| Unlisted commenters | reply inside a trusted thread with an instruction | provenance: replies classified by their own author id; `unlisted`/`unverified` go to `non_actionable`, never triaged |
| Forged markers | a comment carrying `<!-- pr-security-review ... -->` | marker trusted only with author id == `publisher_id` and a matching ledger record |
| Compromised dependency | a package that phones home at import | dependencies frozen at image build from merge-base manifests; workload cannot reach registries; egress allowlist |
| Zone B itself (untrusted output) | `response.json` claims a fix that is not in the bundle | publisher copies to private storage, re-validates schema, matrices, bundle, guard, evidence; generates its own manifest; owner confirms the manifest digest (G2) |
| Time-of-check/time-of-use | owner pushes between collect and publish | lock first, revalidate everything under the lock, `ls-remote` before push, journal of operations |

## Task 0 evidence (2026-12-09)

Fixtures: `plugins/pr-review-response/tests/fixtures/security_review_pr3.json`
(review 6256363573 on `iam-dev/multi-agent-DevSecOps#3`, its inline comment,
`record-1`; fields reduced). The owner's repositories contain no Codex review,
so the Codex format was read (read-only) from public pull requests:

- Codex user: `chatgpt-codex-connector[bot]`, id `199175422`, type `Bot`.
- Review body begins `<!-- codex-review-receipt:v1 -->` and `### 💡 Codex Review`; it is boilerplate (policy `ignore`).
- Inline comment priority: `**<sub><sub>![P1 Badge](https://img.shields.io/badge/P1-orange?style=flat)</sub></sub>  Title**`, P0–P3.
- Label mapping (ruling): P0, P1 → `blocker`; P2 → `should-fix`; P3 → `nit`.

The Codex thread fixture (inline comment + reply in its thread) is synthetic,
built from that format; the plan's throwaway-PR fixture needs owner approval.

### Isolation gate (Step 3a)

Image: `container/Dockerfile`, base `node:22-bookworm-slim@sha256:be979e55…`,
Claude Code 2.1.340, derived from `anthropics/claude-code/.devcontainer@d945a61`.
Run: `container/run.sh gate DIR`. Output: `docs/evidence/task0-gate-2026-12-09.jsonl`.

Passed: workload uid 1000 not root; `no_new_privs`; effective and bounding
capability sets empty; no `gh`, no gh config, no token/SSH env, no `ssh-add`,
no `sudo`; no Docker socket; only `/transfer` mounted; TCP/UDP to
`api.github.com`, a GitHub IP, `1.1.1.1:53`, an IPv6 literal, an arbitrary
host and the host gateway (22/53/80/443/2375/8080) all fail; `iptables`/
`ip6tables` fail; non-allowlisted DNS fails; `host.docker.internal` does not
resolve; `api.anthropic.com:443` reachable; a `setsid` grandchild has the same
limits; PID limit holds (507 < 600).

Open: `claude_code_works` needs the owner's Claude login in the container
(`claude setup-token`, token file `0600`, `PRR_CLAUDE_TOKEN_FILE`).

### Test sandbox (Step 3b)

`bwrap` inside the container: **not usable** (no user namespaces under
Docker's default seccomp profile + host AppArmor userns restriction). The
sandbox therefore does not count; test processes run as the same uid as
Claude Code and could read its login. Before Task 4 this needs either the
owner's written acceptance of that single residual risk, or an equivalent
control (see the open decision in the ledger).

## Zone B on Docker Sandboxes (owner decision 2026-12-09; conditional approval)

Zone B moves from the plain container above (kept as a fallback) to Docker
Sandboxes (`sbx`, one microVM per run). The fallback container's 46/47
results are **not** evidence for `sbx`; the gate below must pass on its own.

What changes:

| Property | Fallback container | Docker Sandboxes |
|---|---|---|
| Isolation | Linux container, shared kernel | microVM, own kernel, own Docker engine |
| Claude login | inside the container | host-side OAuth; token injected by the host proxy, never in the VM |
| Egress | in-container iptables + resolver | host-side proxy and policy |
| Guest privilege | non-root, no capabilities | the agent has `sudo` **inside** the VM by design |

Residual risk (not removed, reduced): the host proxy authenticates the
guest's requests to Claude endpoints, so code in the VM can still *use* the
owner's Claude subscription while the run lasts (delegated misuse), even
though it cannot read the token. Mitigations: deny-by-default egress, one
fresh sandbox per run, removed afterwards, supervised runs only.

Required host configuration before any run:

```
sbx --version                                  # must be >= 0.55.0 (owner review cites CVE-2026-136998)
sbx settings set ssh.agentForwardingEnabled false
sbx settings set mounts.allowSensitiveState false
sbx policy init locked-down                    # then allow only the Claude endpoints
sbx policy ls
```

Never run `sbx run` without an explicit staging path: with no path it mounts
the current directory. The staging directory holds only the snapshot copy
and receives `response.json` + `fixes.bundle`; it is never the trusted
repository, snapshot storage, publisher state or the owner's home.

### Revised Task 0 gate for `sbx` (all mandatory)

Runtime and credentials:
1. `sbx` version >= 0.55.0.
2. Claude Code works on the subscription inside the sandbox.
3. The real Claude OAuth token is absent from the guest (filesystem, env, process environ).
4. No GitHub credential injection (no `gh` auth, no token env, `api.github.com` unreachable).
5. Host SSH agent forwarding disabled (`ssh-add -l` fails, no `SSH_AUTH_SOCK`).
6. Host MCP servers not reachable from the guest.
7. Browser and Remote Control integrations disabled.

Filesystem and network:
8. Only the staging workspace is shared; nothing else from the host is visible.
9. Zone A snapshot storage, journal, manifests and locks are not visible.
10. The host Docker daemon is not reachable.
11. GitHub HTTPS and SSH are not reachable.
12. Non-allowlisted egress is blocked (TCP and UDP, IPv4 and IPv6, DNS for other names).
13. Guest `sudo` cannot affect the host (host files, host network, host processes).
14. Shared skills cannot be modified by the guest.

Lifecycle:
15. A fresh microVM per run.
16. The policy is verified before the workload starts.
17. The sandbox is removed after the run.
18. The publisher ingests only private validated copies of the outputs (implemented: Task 6 P1).
