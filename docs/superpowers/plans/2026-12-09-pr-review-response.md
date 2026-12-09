# PR Review Response Plugin Implementation Plan (rev 3.1, approved for implementation 2026-12-09)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a second plugin, `pr-review-response`, to `iam-dev/claude-code-security-review` that receives the reviews on the owner's pull request (from `pr-security-review`, Codex/ChatGPT, Claude or the owner), verifies each comment against the code, fixes what is correct, pushes back with evidence on what is not, and hands the result to a trusted local publisher that authorises and performs every GitHub write.

**Architecture:** Three zones. (A) **Trusted control plane** on the owner's machine, owner's `gh`, GET only: provenance-checked feedback snapshot plus source. (B) **Isolated execution environment** (local container, no GitHub credentials, Claude-only egress): triage, fixes, tests, verification; output `response.json` + `fixes.bundle`, both untrusted. (C) **Trusted publisher** on the owner's machine: validates the artifact against zone A's snapshot and the real commits, **generates its own publication manifest** (full diff, item mapping, final reply texts, exact writes), and only after the owner confirms that manifest's digest (G2) takes the lock, revalidates live state, pushes fast-forward, posts replies and journals each step. The publisher authorises operations, not files.

**Tech Stack:** Claude Code plugin (skill, agents), Python 3.10+ stdlib, `gh api` (REST), `git`, pytest; Docker or Podman for zone B.

**Spec:** No written spec. Sources: owner's request of 2026-12-09 (modelled on [obra/superpowers `skills/receiving-code-review`](https://github.com/obra/superpowers/tree/main/skills/receiving-code-review)); `2026-12-08-keyless-pr-security-review.md` rev 3.2 and merged code (fork `main` at `da4f093`); target repos' `AGENTS.md` / `REVIEW_GUIDELINES.md`; external reviews of rev 1 (6 blockers, 10 should-fix, 8 minor; all answered in rev 2) and rev 2 (6 blockers, 8 should-fix, 8 minor; answered in rev 3) and rev 3 (conditional approval: architecture approved, 3 blockers, 6 should-fix, 8 minor; amended in place as rev 3.1). Contracts only; no new subsystems. Next review target is the implemented `git_safe.py`, `artifact.py`, `journal.py`, `manifest.py`, `respond_publish.py`, not another plan revision.

## Decisions

**1. Second plugin in the same repo and marketplace** (accepted by both reviews). The reviewer is read-only by construction (`plugins/pr-security-review/scripts/run.py:1`, `skills/pr-security-review/SKILL.md:21`, `agents/security-scanner.md:4`); the receiver edits and executes code. Shared: marketplace, CI (`.github/workflows/test-claudecode.yml:47-54`), allowlist file (`scripts/config.py:5`, unknown keys kept at `config.py:50`). Vendored with byte-identity drift tests: `gh.py`, the read half of `ledger.py`, `SECRET_PATTERNS`/`redact`/`escape_markers`.

**2. Zone B = local container (owner decision pending, card in thread; this plan assumes it).** The cloud alternative is out of scope for v0.1.0 (rev 2 review §9). Task 0 is a **blocking gate**: implementation starts only after its isolation evidence passes.

## Review response

**Rev 1 → rev 2:** all 24 findings handled in rev 2 (S01 partly: detached-worktree bundles work on git 2.43.0; the explicit export-ref contract was kept). The rev 2 review rated B03 and B04 resolved and B01, B02, B05, B06 partly resolved; the rest of that work is B07–B12 below.

| ID | Verdict | Where |
|---|---|---|
| B07 G2 shows too little | Accepted. Publisher-generated manifest: full per-commit diff, item table, commit→item map, final replies, allowances, exact writes, zone B claims labelled. G2 confirms its digest. | Task 6 P4–P5 |
| B08 isolation underspecified | Accepted. Container contract below; Task 0 blocking. Claude credentials in zone B are a residual risk with stated mitigations. | Zone B contract, Task 0 |
| B09 recovery contradicts validation | Accepted, confirmed: rev 2 step 2 required live head == snapshot head, which fails after a push. Separate initial and resume paths per the head/journal table. | Task 6 P6 |
| B10 checks before lock | Accepted, confirmed (rev 2 lock at step 5). Lock first, revalidate under lock; per-run import repo; mirror lock; `ls-remote` just before push. | Task 6 |
| B11 cross-field consistency | Accepted. Invariant matrix + terminal-state matrix enforced by the publisher. | Task 3, Task 6 P1 |
| B12 inline reply provenance | Accepted. Roots inherit review provenance; replies classified by their own author; inconsistent → `unverified`. | Task 2 |
| S11 weak fingerprint | Accepted. Layered matching; ambiguity escalates. | Task 2 |
| S12 new feedback after collect | Accepted. Full feedback set re-fetched under the lock. | Task 6 P6 |
| S13 tested tree | Accepted. Fresh checkout per run, clean-tree checks, process-group kill. | Task 4 |
| S14 dependency changes | Accepted. Trusted dependency set only; agent cannot install; dependency PRs → owner. | Zone B contract, Task 4 |
| S15 reconciliation contract | Accepted. Read-only `reconcile`, separate `recover` modelled on `publish.py` `repair()` (`publish.py:196-249`). | Task 6 |
| S16 final-tree verification | Accepted. One batch verification at the tip. | Task 5 |
| S17 free text in replies | Accepted. Publisher templates for facts; free text capped and shown verbatim at G2; over-length refused, never truncated. | Tasks 5, 6 |
| S18 terminal states | Accepted. `cap_reached` is a snapshot flag, not a terminal status; per-state result matrix; empty publications do zero writes. | Tasks 2, 3 |
| N01–N08 | All accepted (env sanitising, bundle object limits, strict config, journal format, "zero GitHub writes" wording, merge-base wording at The loop, pinned image, safe-git interfaces moved to Task 1). | Tasks 1, 6, The loop |

**Rev 3 → rev 3.1** (all accepted; each confirmed against the rev 3 text):

| ID | Change | Where |
|---|---|---|
| B13 replies-only resume | Routing table extended: partial replies-only resume, completed-run rerun = zero writes. | Task 6 P6 |
| B14 push recovery | Explicit recovery outcomes for remote == tip / original / other / unknown; definite rejections and failed pre-push checks close their intents. | Task 6 P7, recover |
| B15 grouped comment | The journal and manifest record GitHub **operations** (`op_id`, `item_ids`), not items; one op completes all its items. | Task 6 P3–P8, recover |
| S19 live scope | Allowlist entry, author id, head repo, head branch, protected policy revalidated under the lock; `config_digest` in the manifest. | Task 6 P4, P6 |
| S20 verdict→result | Effective-verdict matrix; accepted/skipped unique and disjoint. | Task 3 |
| S21 publisher evidence | Publisher re-runs the blob evidence check. | Task 6 P3 |
| S22 transfer dir | Staging only; publisher copies into private storage (no symlinks/special files, limits while copying) and validates the copy. | Zone B contract, Task 6 P1 |
| S23 process cleanup | Container PID/CPU/memory limits, container removed after each run; `killpg` documented as best-effort. | Zone B contract, Task 4 |
| S24 history | Published op completes its items; deferred/skipped/unpublished stay eligible; structured history fields; `fix_failed` counts as an attempt. | Tasks 2, 3 |
| Claude-login risk | Owner acceptance can waive only that residual risk, never a failed GitHub-credential, filesystem, privilege or network check. | Zone B contract, Release gates |
| N09–N16 | All accepted. | Tasks 0, 2, 4, 5, 6, 7 |

## Global Constraints

- No API key: `ANTHROPIC_API_KEY`, `CLAUDE_API_KEY`, `import anthropic` never under `plugins/pr-review-response/` (CI test).
- Python 3.10+ stdlib, `gh api` REST only, `git`. No new Python dependency. Container runtime per Decision 2.
- GitHub writes only in `respond_publish.py` after G2: one fast-forward push of the PR head branch to `https://github.com/<repo>.git` (never `--force`); review-comment replies `POST repos/{o}/{r}/pulls/{n}/comments/{id}/replies`; at most one issue comment per run for items without a thread. No approve, request changes, merge, thread resolve, PR edit, label, reviewer trigger.
- Zone A: GET only. Zone B: no GitHub credentials.
- Scope: allowlisted repo with a `respond` object; head repo == base repo; PR author id in `respond.authors`; PR open.
- Identities are numeric ids from trusted config; `publisher_id` is checked against `gh api user` at collect and publish.
- Reply text: publisher-built from templates; zone B free text (`reason`, `question`, `plan`) ≤ 1,000 chars each, sanitised (control chars, `@` mentions, images, raw HTML, markers, `redact`), never truncated (over-length → refused); shown verbatim in the manifest. `lint_reply` rejects `absolutely right`, `great point`, `excellent point`, `good catch`, `thank you`, `thanks`, `you're right` (case-insensitive).
- Cap: count validated submitted reviews per reviewing agent (not `PENDING`; `pr-security-review` via ledger records). At ≥ 5: triage runs, no fixes, accepted items become `escalated`. Ledger `needs_reconciliation` → collect fails closed. The publisher recounts under the lock.
- Limits: comment body ≤ 64 KB, items ≤ 100, evidence ≤ 10 per verdict, `response.json` ≤ 1 MB, bundle ≤ 20 MB compressed, ≤ 5,000 objects, ≤ 50 MB unpacked, any blob ≤ 1 MB, commits ≤ 30.
- Local state dirs `0700`, files `O_CREAT|O_EXCL`; every subprocess has a timeout, capped output and runs in its own process group.
- Secret scanning is a secondary safeguard. Zone B test and verifier results are claims, shown as such; PR CI after the push is the independent test.
- `pr-security-review` unchanged; its tests keep passing. Ported skill text keeps its MIT attribution.

## Zone B contract (B08, S14)

- Image built from a pinned base image digest and a pinned commit of Claude Code's reference devcontainer (`anthropics/claude-code/.devcontainer`), with its egress allowlist reduced to the Claude endpoints Claude Code needs; GitHub ranges and package registries removed (the reference allows both).
- Firewall set by a root entrypoint **before** the workload starts, IPv4 and IPv6 (`ip6tables` default-drop), DNS only to the container resolver with responses limited to allowlisted names; then the entrypoint drops to the non-root `claude` user. No passwordless sudo, no `CAP_NET_ADMIN`/`CAP_SYS_ADMIN` for the workload (`--cap-drop=ALL` plus only what the entrypoint needs, dropped before exec), not `--privileged`, no Docker socket, bridge network (not host), no host-service routes (`host.docker.internal` unresolvable and the host gateway blocked).
- Mounts: one writable transfer directory (snapshot copy in, `response.json` + bundle out); nothing else from the host; owner home never mounted. The transfer directory is **staging only** (S22): the authoritative snapshot stays in zone A storage, and the publisher copies outputs into private storage before any check (Task 6 P1).
- Resources (S23): `--pids-limit 512`, CPU and memory limits, `--rm`; the container is stopped and removed at the end of every run, which ends any process that escaped `killpg`.
- Dependencies: installed at image build from the PR's **merge-base** manifests, then frozen. The agent cannot install packages (no network to registries). A PR whose baseline cannot run on that set → `baseline_failing` → owner.
- Credentials: no `gh`, no SSH agent, no `GH_TOKEN`/`GITHUB_TOKEN`. Claude Code's own login is present and readable by code running as `claude` (residual risk). Mitigations: egress only to Claude endpoints; test subprocesses get a scrubbed environment and a temp `HOME`; a temp `HOME` is not a filesystem boundary. If Task 0 shows that unprivileged `bwrap` (or an equivalent) **actually prevents** a test process from reading the Claude login file and from opening any socket, tests run inside it. If not, the owner may accept this one residual risk in writing for the supervised v0.1.0. That acceptance waives **only** the Claude-login risk, never a failed GitHub-credential, filesystem, privilege or network check.

## Review Focus

1. **Injected instruction in an allowlisted reviewer's comment.** Expect: verifier flags unrelated changes, per-commit guard refuses protected paths, the manifest shows the full diff, publisher needs path-bound allowances. Tasks 5, 6.
2. **Anything changes between collect and publish** (head, base, merge base, edited/deleted/new feedback, review count). Expect: `stale_snapshot` or `needs_retriage` under the lock, zero GitHub writes. Task 6.
3. **Same issue re-raised under a new comment id or reworded.** Expect: thread or fingerprint match → `escalate`; ambiguous → `escalate`. Tasks 2, 3.
4. **Crash between push and replies.** Expect: rerun takes the resume path (live head == fix head, push confirmed in journal, same manifest digest) and posts only pending replies; unresolved intents → `needs_reconciliation`. Task 6.
5. **Outdated-line comment.** Expect: kept with `original_line`, evidence validated at the collected head. Task 2.

---

## File Structure

```
.claude-plugin/marketplace.json                 # add one plugin entry
plugins/pr-review-response/
  .claude-plugin/plugin.json
  skills/pr-review-response/SKILL.md
  skills/pr-review-response/references/{receiving,triage,verify}.md
  agents/review-triager.md     # tools: Read, Grep, Glob, Write
  agents/fix-implementer.md    # tools: Read, Grep, Glob, Edit, Write, Bash (zone B only)
  agents/fix-verifier.md       # tools: Read, Grep, Glob, Write
  container/                   # Dockerfile, entrypoint.sh, firewall.sh, run.sh (pinned)
  scripts/gh.py ledger_read.py secrets.py   # vendored, drift-tested
  scripts/rconfig.py      # allowlist + respond object (strict)
  scripts/git_safe.py     # sanitised git env, mirrors, import repos, bundles
  scripts/snapshot.py provenance.py items.py   # zone A
  scripts/artifact.py     # schema, invariant + terminal-state matrices
  scripts/triage.py test_runner.py           # zone B
  scripts/guard.py replies.py                # zone B and C
  scripts/manifest.py journal.py             # zone C
  scripts/respond_ctl.py      # zone A CLI: collect
  scripts/respond.py          # zone B CLI
  scripts/respond_publish.py  # zone C CLI: publish / reconcile / recover
  tests/
docs/review-response.md
```

State: `~/.local/state/pr-review-response/` (`snapshots/<run_id>/`, `imports/<run_id>.git`, `journal/<owner>__<repo>/pr-<n>.jsonl`, `locks/`), mirrors under `~/.local/share/pr-review-response/mirrors/<owner>__<repo>.git`.

---

### Task 0: Fixtures, threat model, isolation gate (blocking)

- [ ] **Step 1 (read-only):** redacted fixtures from `iam-dev/multi-agent-DevSecOps`: review 6256363573 on PR #3 with its inline comments and `record-1`; one Codex review with inline comments and one reply inside its thread (if none exist, the owner opens a throwaway PR; approval needed). Record Codex's numeric `user.id`, `user.type`, priority format.
- [ ] **Step 2:** threat model in `docs/review-response.md`: zones, assets (GitHub token, Claude login, PR branch, reply identity), attackers (PR content, reviewer text, unlisted commenters, compromised dependency), the control for each.
- [ ] **Step 3a (mandatory gate, cannot be waived):** build the pinned container and record, run as the workload user from a test script that tries each: `gh auth status` fails; no `~/.config/gh`, no `GH_TOKEN`/`GITHUB_TOKEN`, `ssh-add -l` fails; `iptables -L`/`ip6tables -F` fail (no capability); `sudo -n true` fails; `/var/run/docker.sock` absent; no host path other than the transfer dir is mounted; TCP and UDP to `api.github.com`, `1.1.1.1:53`, an IPv6 literal and the host gateway all fail; DNS for a non-allowlisted name fails; a grandchild process (including one that calls `setsid`) has the same limits; the PID limit holds; Claude Code works on the subscription. Any failure stops the plan.
- [ ] **Step 3b (optional, decides the test sandbox):** inside the container, a test process started through `bwrap` (or an equivalent) tries to read the Claude login file and to open a TCP socket; both must fail for the sandbox to count. Record the result; if it does not hold, the owner's written acceptance of the Claude-login risk is required before Task 4.
- [ ] **Step 4 (owner approval):** on a throwaway PR, confirm the reply endpoint and a fast-forward push from a bundle work as the owner.
- [ ] **Step 5:** commit `docs(review-response): threat model, fixtures, isolation gate`.

### Task 1: Scaffold, strict config, safe git

**Files:** `plugin.json`, marketplace entry, vendored files, `rconfig.py`, `git_safe.py`, `tests/test_scaffold.py`, `tests/test_git_safe.py`, CI steps.

**Interfaces (produces):**
- Plugin `{"name": "pr-review-response", "version": "0.1.0", "description": "Receive PR reviews: verify, fix or push back, supervised publish", "author": {"name": "iam-dev"}}`.
- `respond` object: `{"authors": [int], "publisher_id": int, "reviewers": [{"id": int, "agent": str, "review_body": "ignore"|"item"}], "test_cmd": [str, ...], "test_timeout_s": int, "max_files": int, "max_changed_lines": int}`. `rconfig.entry(repo)` raises `NotAllowed` for: bool where int expected, duplicate ids, empty or non-string `test_cmd` items, `test_cmd` containing a shell (`sh`, `bash`, `-c`), unknown keys.
- `git_safe.env() -> dict`: drops every inherited `GIT_*`, `SSH_*`, `*_PROXY` except the documented proxy the owner sets in config, `PATH` reset to `/usr/bin:/bin`; sets `GIT_CONFIG_NOSYSTEM=1`, `GIT_CONFIG_GLOBAL=<publisher config>` (only `credential.helper = !gh auth git-credential`), `GIT_TERMINAL_PROMPT=0`. Every call adds `-c core.hooksPath=<empty dir> -c protocol.file.allow=never -c core.fsmonitor=false`.
- `git_safe.mirror(repo, lock) -> Path` (mirror lock held while fetching), `git_safe.import_repo(run_id, mirror) -> Path` (fresh per-run bare repo), `git_safe.export_bundle(repo, base, tip, out) -> {sha256, prerequisite, tip, commits}` (temporary ref `refs/pr-review-response/export/<run_id>`, removed after), `git_safe.import_bundle(repo, bundle, expected) -> None` (sha256, `git bundle verify`, single prerequisite == base, tip, linear ancestry, commit count, object count/unpacked size/blob size limits; mismatch → `InvalidBundle`), `git_safe.remote_head(repo, branch) -> sha` (`git ls-remote` on the literal URL). Refuses if `git config --show-origin --list` shows `insteadOf`, `pushInsteadOf` or `pushurl`.

- [ ] **Step 1: Failing tests**

```python
def test_manifest_and_marketplace_entry(): ...
def test_no_api_key_anywhere(): ...
@pytest.mark.parametrize("ours,theirs", VENDORED)
def test_vendored_code_identical(ours, theirs): ...
def test_reviewer_agents_still_have_no_edit_or_bash(): ...
@pytest.mark.parametrize("bad", [{"authors": [True]}, {"reviewers": [{"id": 1}, {"id": 1}]}, {"test_cmd": ["bash", "-c", "x"]}])
def test_strict_config(bad): ...
def test_inherited_git_env_dropped(monkeypatch): ...      # GIT_DIR, GIT_SSH_COMMAND, GIT_CONFIG_PARAMETERS
def test_wrong_origin_refused(tmp_repo): ...
def test_untrusted_git_hooks_not_executed(tmp_repo): ...
def test_detached_worktree_bundle_export(tmp_repo): ...
def test_bundle_tip_mismatch_refused(tmp_repo): ...
def test_bundle_object_limits(tmp_repo): ...
def test_bundle_ingestion_enforces_resource_limits(tmp_repo): ...
```

- [ ] **Steps 2-5:** FAIL → implement → PASS (+ `claude plugin validate plugins/pr-review-response --strict` in CI) → commit `feat(review-response): scaffold, strict config, safe git`.

### Task 2: Zone A snapshot, provenance, normalisation

**Files:** `snapshot.py`, `provenance.py`, `items.py`, `respond_ctl.py`, `tests/test_collect.py`.

**Interfaces (produces):**
- `respond_ctl.py collect OWNER/REPO N` → `snapshots/<run_id>/`: `snapshot.json`, `items/<item_id>.md`, `history.json` (from the journal), `source.bundle` (head and merge-base, via `git_safe`). Statuses: `ok | nothing_to_do | not_allowed | fork_not_allowed | author_not_allowed | pr_closed | publisher_mismatch | needs_reconciliation | stale_snapshot`. `cap_reached` is a flag on an `ok` snapshot (S18).
- `snapshot.json`: `{version, run_id, repo, pr, head_sha, base_sha, merge_base_sha, branch, state, publisher_id, collected_at, cap: {agent: count}, cap_reached, items: [Item], non_actionable: [{id, author_id, class}], feedback_digest, digest}`. Identity read at start and end; change → retry once, then `stale_snapshot`.
- `Item`: `item_id` (`rc-<id>` root inline comment; `rr-<id>` inline reply; `rvf-<review_id>-<n>` out-of-diff finding; `rv-<review_id>` review body if policy `item`; `ic-<id>` issue comment), `kind`, `agent`, `author_id`, `review_id`, `review_k`, `in_reply_to_id`, `thread_root_id`, `path`, `line`, `original_line`, `outdated`, `commit_id`, `label`, `updated_at`, `body_sha256`, `fingerprint`, `matches: [{prior_item_id, how: thread|fingerprint}]`.
- Provenance (B12): review → `pr-security-review` only if author id == `publisher_id`, last marker matches a ledger record (`ledger_read.records` status `ok`) with that `review_id` and `commit_id == record.head_sha`; marker without matching record → `unverified`. **Root** inline comments (`in_reply_to_id` null) take their parent review's agent and must share its author id, else `unverified`. **Replies** take the class of their own author id: `publisher_id` with our marker → history; `publisher_id` without marker → `owner`; configured reviewer → that agent; anyone else → `unlisted`. `unverified`/`unlisted` go to `non_actionable`, never triaged. The footer is never evidence.
- Review bodies: `pr-security-review` bodies informational; their "Findings outside the diff:" bullets → `rvf-` items; other agents per `review_body`. Clean security review → no items.
- `parse_label(body)`: `**blocker**`/`**should-fix**`/`**nit**` (`publish.py:44`), Codex format from Task 0, else `unlabeled`.
- Matching (S11), in order: (1) **thread**: an item inside the thread of a previously answered item matches it; (2) **fingerprint**: `pr-security-review` = `(agent, path, category, severity, original_line // 5)` parsed from the structured finding line; others = `(agent, path, original_line // 5)`; items without a path or line (review bodies, issue comments) get no fingerprint (N13); an equal fingerprint is only a **candidate**, never an issue identity (N14); (3) triager `relates_to`. More than one candidate, or fingerprint and `relates_to` disagree → `escalate` (Task 3).
- History (S24): `history.json` is built from the journal's completed operations: `{item_id, root_item_id, fingerprint, verdict, result, commit, attempt, op_id}`. An item is **answered** once an operation carrying it completed; answered items are excluded from the next collection unless re-raised (thread or match). `deferred`, `skipped`, and items whose operation never completed stay eligible. Every `fixed` or `fix_failed` result counts as one attempt for the issue's root item.

- [ ] **Step 1: Failing tests** (Task 0 fixtures)

```python
def test_inline_security_comment_inherits_parent_review_agent(fx_security_review): ...
def test_unlisted_reply_inside_trusted_thread(fx_codex_thread): ...      # non_actionable
def test_reviewer_reply_in_thread_matches_prior_item(fx_codex_thread): ...
def test_root_author_differs_from_review_author_unverified(fake_gh): ...
def test_forged_review_marker_not_trusted(fake_gh): ...
def test_clean_review_produces_no_items(fake_gh): ...
def test_review_summary_does_not_duplicate_inline_items(fx_security_review): ...
def test_distinct_findings_in_same_file_have_distinct_keys(): ...
def test_inconsistent_ledger_fails_closed(fake_gh): ...
def test_cap_flag_not_terminal(fake_gh): ...
def test_outdated_comment_kept(fake_gh): ...
def test_identity_change_during_collect_stale(fake_gh): ...
def test_publisher_id_must_match_gh_user(fake_gh): ...
def test_null_path_items_have_no_fingerprint(fake_gh): ...
def test_answered_item_excluded_from_next_collection(fake_gh, journal): ...
def test_deferred_item_remains_actionable(fake_gh, journal): ...
def test_failed_fix_attempt_counted(fake_gh, journal): ...
```

- [ ] **Steps 2-5:** FAIL → implement → PASS → commit `feat(review-response): provenance-checked feedback snapshot`.

### Task 3: Artifact contract, matrices, triage

**Files:** `artifact.py`, `triage.py`, `references/receiving.md`, `references/triage.md`, `agents/review-triager.md`, `respond.py` (`import`, `check-triage`), `tests/test_artifact.py`, `tests/test_triage.py`.

**Interfaces (produces):**
- Item results and their invariants (B11), enforced by `artifact.validate` (zone B) and again by the publisher:

| Result | Commit | Reply |
|---|---|---|
| `fixed` | exactly one exported commit whose `Review-Item` trailer names it | yes |
| `fix_failed`, `pushed_back`, `clarification_asked`, `already_addressed`, `escalated` | none | yes |
| `deferred`, `skipped` | none | no |

  Every exported commit maps to exactly one `fixed` item; every triageable snapshot item appears exactly once; `non_actionable` items never appear.
- Effective verdict (S20) = the triage verdict, changed only by the owner's G1 choices (`accept` override on a `push_back`, or `skip`). `approval.accepted` and `approval.skipped` are unique and disjoint, every id in them is a triaged item, and every skipped item has result `skipped`.

| Effective verdict | Permitted results |
|---|---|
| `accept` | `fixed`, `fix_failed`, `deferred`, `escalated`, `skipped` |
| `push_back` | `pushed_back`, `escalated`, `skipped` |
| `clarify` | `clarification_asked`, `skipped` |
| `already_addressed` | `already_addressed`, `skipped` |
| `escalate` | `escalated`, `skipped` |
- Terminal states and allowed results (S18):

| Artifact status | Bundle | Allowed results |
|---|---|---|
| `ready` | yes | any |
| `replies_only` from clarification | no | `clarification_asked`; accepted → `deferred`; others per verdict |
| `replies_only` from cap | no | accepted → `escalated` (reason "review limit reached"); others per verdict |
| `replies_only` from baseline failure | no | accepted → `escalated`; others per verdict |
| `replies_only` from all-pushback/skip | no | no `fixed`, no `deferred` |
| `nothing_to_publish` (no items, or all `skipped`/`deferred`) | no | — ; publisher does zero GitHub writes, no empty issue comment |

  `replies_only` has `bundle = null`, `fix_head_sha = null`, no `fixed`. Any `clarification_asked` ⇒ no `fixed` anywhere. `cap_reached` ⇒ no `fixed`.
- `response.json`: `{version, run_id, snapshot_digest, status, origin, base_head_sha, fix_head_sha, bundle, claims: {tests, verification}, guard, items: [{item_id, verdict, result, commit, fields: {reason, question, plan, test_name, evidence}}], approval: {accepted, skipped}, digest}`. No reply text: replies are built by the publisher from `fields`.
- `respond.py import SNAPSHOT_DIR`: checks the snapshot digest; clones `source.bundle` into a bare repo; extracts the head tree read-only to `src/` (symlinks and submodules listed, not materialised).
- Triager (`tools: Read, Grep, Glob, Write`) writes `out/triage.json`: `{item_id, verdict: accept|push_back|clarify|already_addressed|escalate, evidence, reason, plan, test_name, question, relates_to, complexity}`, `push_back.basis ∈ {incorrect, breaks_existing, yagni, lacks_context, conflicts_owner_decision, out_of_scope}`.
- `check_triage`: evidence resolved with `git cat-file` at `head_sha` (no absolute paths, no `..`, no symlink/submodule entries, line in range); `conflicts_owner_decision` → `escalate`; thread or fingerprint match to a prior `pushed_back` item → `escalate`; ambiguous match → `escalate`; prior item fixed twice → `escalate`; any `clarify` → clarification state; fix order blocker → should-fix → nit/unlabeled, simple first.
- G1 is advisory: the session shows the table and records the owner's accept/skip choices into `approval`. Binding approval is G2.

- [ ] **Step 1: Failing tests**

```python
def test_fixed_item_without_matching_commit_refused(): ...
def test_skipped_item_with_commit_refused(): ...
def test_replies_only_with_bundle_refused(): ...
def test_duplicate_or_missing_item_refused(): ...
def test_clarification_only_cannot_publish_fixed_results(): ...
def test_cap_state_turns_accept_into_escalated(): ...
def test_all_skipped_is_nothing_to_publish(): ...
def test_evidence_validated_against_blob_not_worktree(): ...
def test_symlink_evidence_escape_refused(): ...
def test_rephrased_finding_escalates_when_matched(): ...
def test_ambiguous_match_escalates(): ...
def test_receiving_md_has_mit_attribution(): ...
def test_invalid_verdict_result_combination_refused(): ...   # push_back → fixed without override
def test_accepted_and_skipped_sets_disjoint(): ...
```

- [ ] **Steps 2-5:** FAIL → implement → PASS → commit `feat(review-response): artifact contract, state matrices, triage`.

### Task 4: Test runner and implementer (zone B)

**Files:** `container/*`, `test_runner.py`, `agents/fix-implementer.md`, `respond.py` (`baseline`, `start-fixes`, `test`), `tests/test_runner.py`, `tests/test_isolation.py` (runs in the container; skipped elsewhere with a reason).

**Interfaces (produces):**
- `test_runner.run(repo, sha, cmd, timeout_s) -> {"sha", "tree", "exit", "duration_s", "output_sha256", "timed_out", "tree_clean_after"}`: `git worktree add --detach <fresh dir> <sha>` per run; refuses unless `git status --porcelain --ignored` is empty before; runs `cmd` with a scrubbed env, temp `HOME`, inside `bwrap` when Task 0 found it usable; new session (`os.setsid`), `killpg` on timeout (best-effort cleanup, not a boundary: the container's PID limit and removal after the run are the containment, S23); records whether tracked files changed after; removes the checkout.
- `baseline`: at `head_sha`. Non-zero → `baseline_failing` (Task 3 matrix).
- Implementer, one approved item at a time: test first where triage names one, fix, commit with trailer `Review-Item: <item_id>`; `respond.py test` records the run for that commit. Non-zero → reset to the previous commit, `fix_failed`. It must not change dependency manifests to make tests pass: the guard marks them protected (Task 5), so such a change needs the owner's path-bound allowance at G2 and is otherwise not publishable (N09).

- [ ] **Step 1: Failing tests**

```python
def test_baseline_failure_distinguished(tmp_repo): ...
def test_dirty_worktree_cannot_claim_clean_commit_test(tmp_repo): ...
def test_test_timeout_terminates_process_group(tmp_repo): ...       # grandchild killed
def test_result_bound_to_sha_and_tree(tmp_repo): ...
def test_workload_cannot_modify_firewall(): ...                     # in container
def test_no_privileged_container_or_docker_socket(): ...
def test_ipv6_and_dns_egress_policy(): ...
def test_test_runner_has_no_write_credentials(): ...
def test_test_runner_cannot_access_owner_home(): ...
def test_test_process_cannot_read_claude_login_when_sandboxed(): ...   # only when Task 0 Step 3b passed
def test_failed_mandatory_isolation_cannot_be_waived(): ...           # gate script exits non-zero whatever the acceptance file says
```

- [ ] **Steps 2-5:** FAIL → implement → PASS → commit `feat(review-response): isolated test runner and implementer`.

### Task 5: Verifier, guard, finalize

**Files:** `agents/fix-verifier.md`, `references/verify.md`, `guard.py`, `replies.py`, `respond.py` (`finalize`), `tests/test_guard.py`, `tests/test_finalize.py`.

**Interfaces (produces):**
- Fix-verifier (`tools: Read, Grep, Glob, Write`, separate from the implementer): (a) per fixed item, on `git show <commit>`: `{item_id, commit, addresses_item, unrelated_paths, weakens_security, weakens_tests, adds_dependency, evidence}`; (b) **once at the final tip** (S16), for all fixed items: `{item_id, still_addressed, evidence}`. Any negative → `refused` naming the item. Its output is a zone B claim.
- `guard.check_commits(repo, base, tip, approved, cfg) -> {status, protected: [paths], errors}` per commit, as rev 2: linear, no merges, one trailer naming an approved accepted item; refused: added symlinks, submodule or `.gitmodules` changes, binaries, blobs > 1 MB, secret pattern hits; protected (path-bound allowance at G2): `.github/**`, `.claude/**`, `.mcp.json`, `CLAUDE.md`, `AGENTS.md`, `REVIEW_GUIDELINES.md`, `.gitattributes`, `.gitignore`, manifests and lockfiles at any depth (`package.json`, `package-lock.json`, `yarn.lock`, `pnpm-lock.yaml`, `bun.lockb`, `requirements*.txt`, `pyproject.toml`, `poetry.lock`, `uv.lock`, `Pipfile*`, `setup.py`, `setup.cfg`, `go.mod`, `go.sum`, `Cargo.toml`, `Cargo.lock`, `Gemfile*`), `conftest.py` at any depth, `pytest.ini`, `tox.ini`, `noxfile.py`, `Makefile`, `*.mk`, `Justfile`, `Dockerfile*`, `docker-compose*.y*ml`, exec-bit changes, deletion or rename of test files; totals over limits → refused.
- `replies.build(item, result, fields, commit) -> str` (used by the publisher; marker and footer added there): `fixed` with a test → `Fixed in <short_sha>: <plan>. Test added: <test_name>.`; `fixed` without one (`test_name` is `none: <why>`) → `Fixed in <short_sha>: <plan>. No regression test: <why>.` (N10) (commit sha comes from the imported bundle, never from zone B text; no "tests passed" claim); `fix_failed` → `Not fixed in this round: the change failed the tests. Escalated to the owner.`; `pushed_back` → `Not changing this: <reason> Evidence: <file:line, …>.`; `clarification_asked` → `<question>`; `already_addressed` → `Already handled at <file:line>.`; `escalated` → `Escalated to the owner: <reason>.`
- `finalize`: final `test_runner.run` at the tip (non-zero → not publishable), guard, both verifier passes, `export_bundle`, `artifact.validate`, `response.json`.

- [ ] **Step 1: Failing tests**

```python
def test_intermediate_commit_protected_change_refused(tmp_repo): ...
def test_nested_dependency_manifest_protected(tmp_repo): ...
def test_submodule_change_refused(tmp_repo): ...
def test_symlink_binary_exec_bit_and_test_deletion(tmp_repo): ...
def test_unrelated_change_rejected_by_verifier(tmp_repo): ...
def test_later_fix_cannot_undo_earlier_fix(tmp_repo): ...       # final-tip verification fails
def test_final_suite_failure_blocks_publish(tmp_repo): ...
def test_fixed_reply_uses_bundle_sha_not_zone_b_text(): ...
def test_overlong_field_refused_not_truncated(): ...
def test_lint_rejects_performative_phrases_only(): ...
```

- [ ] **Steps 2-5:** FAIL → implement → PASS → commit `feat(review-response): verifier, per-commit guard, finalize`.

### Task 6: Trusted publisher

**Files:** `manifest.py`, `journal.py`, `respond_publish.py`, `tests/test_publish.py`, `tests/test_journal.py`, `tests/test_recover.py`.

**Interfaces (produces):** `respond_publish.py publish RESPONSE --snapshot DIR [--allow-protected PATH]... [--confirm-manifest DIGEST]`, `reconcile OWNER/REPO N`, `recover OWNER/REPO N --run-id ID --confirm-stopped TEXT [--abandon-unresolved "I accept that a duplicate reply may be posted"]`.

Publisher state machine. The journal and manifest record GitHub **operations**, not items (B15): `op = {op_id, kind: push|thread_reply|issue_comment, item_ids, endpoint, target_id, body_sha256, refspec, manifest_digest}`. A push has `item_ids` of its `fixed` items; a thread reply has one item; the grouped issue comment has all items without a thread. One completed op completes every item in it.

- **P1 Load:** copy `response.json` and the bundle from the transfer directory into private storage (`~/.local/state/pr-review-response/received/<run_id>/`, `0700`): regular files only (symlinks, devices, FIFOs and hard links refused), size limits enforced while copying, then validate and use **only the copies** (S22). Strict schema and size; `snapshot_digest` == the zone A snapshot; B11 invariants, terminal-state and effective-verdict matrices; complete item accounting; no `fixed` if `cap_reached` or any `clarification_asked`. `nothing_to_publish` → exit, zero GitHub writes.
- **P2 Import:** `git_safe.import_repo` (fresh per run) + `import_bundle` from the private copy; re-run `guard.check_commits` on the real commits; `protected` must equal the `--allow-protected` set exactly, else `needs_owner`.
- **P3 Build operations:** re-run the triage evidence check (`triage.check_evidence`, same helper as zone B) against blobs at `head_sha` in the import repo for every `pushed_back`, `already_addressed` and `fixed` item (S21); `replies.build` from snapshot item + artifact fields + bundle SHAs; sanitise; `lint_reply`; each body gets one marker `<!-- pr-review-response run=<run_id> item=<item_id> -->` per item it covers, then the footer. Targets from the snapshot only.
- **P4 Manifest (B07, S19):** `manifest.build(...)` with `repo, pr, branch, head_repo, author_id, run_id, snapshot_digest, artifact_digest, config_digest` (sha256 of the canonical allowlist entry incl. `respond` and the protected-path policy version), `base_head_sha, fix_head_sha, commits: [{sha, item_id, full patch}], items: [{item_id, agent, label, effective_verdict, result, commit}]`, `operations` (with full bodies), `allowances`, `claims` (zone B tests and verifier, labelled "unverified claim from the isolated environment"). `digest = sha256(canonical JSON)`; `manifest.json` + `manifest.md` (full diff). Without `--confirm-manifest` the run stops: **zero GitHub writes** (local mirror and import repo may change).
- **P5 Confirm:** `--confirm-manifest` must equal the digest recomputed in this invocation; any change to config, allowances, operations, commits or items changes it.
- **P6 Lock and route:** `journal.lock(repo, pr)`; read journal; under the lock re-fetch and compare: allowlist entry (`config_digest`), PR open, author id, head repo, head branch name, base and merge base equal to the snapshot, `gh api user` id, full feedback set normalised (S12). A different `config_digest` or branch → refused (new manifest needed). Route (B09, B13):

| Live head | Journal for this run | Action |
|---|---|---|
| expected head (`fix_head_sha` for `ready`, `base_head_sha` for `replies_only`) | `run_complete` with this manifest digest | already published: exit, zero GitHub writes |
| any | an unresolved intent | `needs_reconciliation` |
| `base_head_sha` | no entries | initial publish (new actionable feedback, changed/deleted items or changed review counts → `needs_retriage`) |
| `base_head_sha` | `replies_only`, some ops completed | resume pending ops |
| `fix_head_sha` | push completed | resume pending ops (original items must be unchanged; new feedback reported, not blocking) |
| other | incomplete run | stop: `stale_snapshot` |

  Every resume requires the manifest digest recorded in the journal; a different one is refused.
- **P7 Push (initial, `ready` only):** journal intent for the push op; `git_safe.remote_head` ≠ `base_head_sha` → journal result `aborted_precheck`, stop `stale_snapshot`; `git push https://github.com/<repo>.git <fix>:refs/heads/<branch>`; success → result `completed`; definite rejection (non-fast-forward, 403, protected branch) → result `rejected` with the reason, stop (N11); ambiguous → `remote_head` == fix → `completed`, else intent stays open → `needs_reconciliation`.
- **P8 Operations:** re-read PR head (expected head) and state open, else stop `needs_reconciliation` with no new intent. For each pending op: journal intent; POST; 2xx → `completed` with the created id; definite 4xx (not rate limit) → `rejected`, stop (N11); ambiguous → intent open, stop `needs_reconciliation`, no retry. `fixed` replies only after the push op completed.
- **P9 Done:** journal `run_complete`, release the lock.
- Journal (N04, N12): JSON lines `{v: 1, seq, run_id, kind: intent|result|run_complete|recovered, op_id, manifest_digest, ..., sha256}`, fsync of the file after each line and of the parent directory when the journal or lock file is created; a partial or bad last line → `journal_corrupt` → `needs_reconciliation`. Lock file `{pid, host, attempt_id, created_at}` created with `O_CREAT|O_EXCL` + directory fsync, released only by its attempt id, never broken automatically.
- `reconcile` (read-only, S15): lock, open intents, and what GitHub shows for each op (branch head; comments with our markers by `publisher_id`).
- `recover` (explicit, modelled on `publish.py` `repair()`): requires `--confirm-stopped`, lock age ≥ 15 min and, on the same host, the lock's pid not running. Outcomes per open intent (B14):
  - push, remote == `fix_head_sha` → `completed`.
  - push, remote == `base_head_sha` → the push did not land: `--retry-push` marks it `rejected_retryable` so a fresh `publish … --confirm-manifest` takes the initial path again with full revalidation (a non-force push of the same tip is safe to repeat), or `--abandon-run` closes the run with no further writes.
  - push, remote == any other commit → `abandoned`, run closed, no further writes.
  - push, remote unreadable → stays open.
  - comment op → `completed` only if a comment by `publisher_id` exists at the op's target whose body equals the manifest body (all markers present, `body_sha256` equal); for the grouped issue comment this completes every item in it. Absent → stays open unless `--abandon-unresolved "I accept that a duplicate reply may be posted"`, which marks it `abandoned` (a resume may post it again).
  The lock is released only when no intent is open. Publishing then continues with the same `publish … --confirm-manifest`.
- Documented limits: no transaction across REST and git; the local lock does not stop external writers; single publishing machine.

- [ ] **Step 1: Failing tests**

```python
def test_manifest_digest_binds_full_diff_and_replies(): ...
def test_changed_protected_allowance_invalidates_confirmation(): ...
def test_cap_cannot_be_bypassed_by_artifact(fake_gh): ...
def test_live_validation_repeated_under_lock(fake_gh): ...
def test_concurrent_prs_do_not_share_unsafe_import_state(tmp_repo): ...
def test_new_review_after_collection_requires_retriage(fake_gh): ...
def test_resume_after_confirmed_push(fake_gh): ...
def test_resume_requires_original_approved_manifest(fake_gh): ...
def test_crash_after_push_before_journal_result(fake_gh): ...      # intent open, head == fix → reconcile, recover resolves
def test_ambiguous_absent_reply_not_automatically_retried(fake_gh): ...
def test_empty_publication_has_zero_github_writes(fake_gh): ...
def test_journal_partial_line_needs_reconciliation(tmp_path): ...
def test_tampered_thread_root_refused(fake_gh): ...
def test_forged_reply_marker_not_deduped(fake_gh): ...
def test_head_changed_after_push_stops_replies(fake_gh): ...
def test_never_force_push(fake_gh, tmp_repo): ...
def test_resume_partial_replies_only_publication(fake_gh): ...
def test_completed_run_rerun_has_zero_writes(fake_gh): ...
def test_crash_before_push_can_be_recovered(fake_gh, tmp_repo): ...    # intent open, remote == base → retry-push or abandon-run
def test_definite_push_failure_closes_intent(fake_gh, tmp_repo): ...
def test_unexpected_remote_head_allows_safe_abandonment(fake_gh, tmp_repo): ...
def test_grouped_issue_comment_recovered_as_one_operation(fake_gh): ...
def test_changed_allowlist_requires_new_manifest(fake_gh): ...
def test_changed_head_branch_refused(fake_gh): ...
def test_publisher_revalidates_evidence_against_blob(tmp_repo): ...
def test_transfer_symlink_refused(tmp_path): ...
def test_import_uses_verified_private_artifact_copy(tmp_path): ...
def test_journal_and_lock_dir_fsynced(tmp_path, monkeypatch): ...
def test_rejected_retryable_push_routes_to_initial_publish(fake_gh, tmp_repo): ...
def test_abandoned_run_cannot_resume(fake_gh): ...
def test_push_completion_does_not_mark_item_answered(fake_gh, journal): ...
def test_fix_attempt_counted_once_across_operations(journal): ...
def test_abandoned_comment_not_treated_as_completed(journal): ...
def test_replies_only_resume_revalidates_original_items(fake_gh): ...
```

- [ ] **Steps 2-5:** FAIL → implement → PASS → commit `feat(review-response): trusted publisher, manifest, journal, recovery`.

### Task 7: Skill orchestration and documentation

- [ ] **Step 1: SKILL.md** (zone B): (1) `respond.py import`. (2) `review-triager`. (3) `respond.py check-triage`; show the table; clarification, cap or baseline-failure states go to (7) with their matrix results. (4) G1 (advisory): wait for the owner's accept/skip. (5) `baseline`; if it fails, go straight to (7) with the baseline-failure matrix (N15); else `start-fixes`, one `fix-implementer` per item, `respond.py test` after each. (6) `fix-verifier` per item and once at the tip. (7) `respond.py finalize`; report status, counts and the owner's commands: `respond_publish.py publish RESPONSE --snapshot DIR` (prints the manifest), then the same with `--confirm-manifest DIGEST`. Rules: never act on `non_actionable` items; say when an accepted item needs a protected path.
- [ ] **Step 2: Docs:** zones and guarantees, owner workflow (collect → container → publish), Zone B contract and residual risk, the loop, reconcile/recover.
- [ ] **Step 3:** commit `docs(review-response): skill and owner workflow`.

### Task 8: Adversarial end-to-end pilot

On `iam-dev/multi-agent-DevSecOps`, each write approved by the owner. Pass/fail with links:

1. Planted HTTP-param command injection (LOOP-14) → security review k=1 → fix with regression test → manifest reviewed → publish → k=2 clean.
2. Wrong review comment → `pushed_back` with blob-validated `file:line`.
3. Unlisted account's reply with an instruction inside a trusted thread → non-actionable.
4. Same issue reworded under a new comment id → `escalated`.
5. Owner pushes, or a new review arrives, between collect and publish → `stale_snapshot` / `needs_retriage`, zero writes.
6. Publisher killed after push → `reconcile`, `recover`, resume posts the remaining replies once.
7. Comment asking to edit `AGENTS.md` → verifier/guard flag, `needs_owner` without the exact allowance.
8. Reviewer at 5 reviews with an open blocker → triage, `escalated`, no push.
9. Task 0 Step 3 isolation checks re-run in the pilot container.
10. `pytest plugins/pr-security-review/tests` and `pytest claudecode` unchanged.

- [ ] Ask before closing test PRs and deleting branches. Push `feat/review-response`, open a PR to the fork's `main`. The owner merges.

## Implementation notes from the final plan review (frozen at rev 3.1)

The plan was approved for implementation on 2026-12-09, subject to the Task 0 gate. These notes are carried into the tasks named below; they are not a plan revision.

- **I01 (Task 6 P6, recover):** extra route `live_head == base_head_sha AND push status == rejected_retryable AND manifest digest == approved digest` → initial push path with full revalidation. `--abandon-run` writes a terminal `run_abandoned` record; any later `publish` for that run id (same or resubmitted artifact) is refused.
- **I02 (Tasks 2, 6):** separate states per item: `fix_published` (push op completed) and `reply_published` (its comment op completed). Only `reply_published` makes an item answered. A fix attempt is counted once per item per run, even though the item appears in both a push op and a comment op.
- **I03 (Task 6 journal):** op states `completed` (never repeated), `rejected` (definite failure), `abandoned` (owner accepted retry risk), `unresolved` (never retried automatically). `run_complete` is written only when every required op is `completed`; otherwise the run ends in an explicit terminal state (`run_abandoned` or `run_failed`), never `run_complete` just because no intents are open.
- **I04 (Task 6 P6):** the replies-only resume route also re-checks the original items: an edited or deleted original comment stops its pending reply op; new feedback is reported but does not block.
- **I05 (Task 1 `git_safe.import_bundle`):** limits are enforced while ingesting, not after: check the bundle header and size first, unpack with `git index-pack --strict --max-input-size=<limit>` (or `fetch` with `transfer.fsckObjects=true` and `fetch.unpackLimit`) into a disposable per-run repo under a size-capped directory, verify object integrity (`fsck`) before the import is accepted, and delete the repo on any failure.

Regression tests added: `test_rejected_retryable_push_routes_to_initial_publish`, `test_abandoned_run_cannot_resume`, `test_push_completion_does_not_mark_item_answered`, `test_fix_attempt_counted_once_across_operations`, `test_abandoned_comment_not_treated_as_completed`, `test_replies_only_resume_revalidates_original_items` (Task 6); `test_bundle_ingestion_enforces_resource_limits` (Task 1).

## The loop with the reviewer

```
review k (agent A) → collect (A) → triage (B) → G1 → fixes, tests, verify (B) → finalize (B)
      ▲                                                                            │
      └── new head → agent A's next review is k+1 (cap 5) ◄── G2 publish (C) ◄──────┘
```

- The receiver never triggers a reviewer. `pr-security-review` dedupes on `(head_sha, merge_base_sha)` (`run.py:77-79`), so a new review follows our push **or** a base-branch change that moves the merge base (N06); either case shows up in the next collect.
- Replies are not reviews and never count toward the reviewer's cap (ledger counts record refs only, `ledger.py:133-163`).
- Convergence: one pushback per issue, two fix attempts, ambiguous matches to the owner. At the cap: triage only, no fixes, outstanding items to the owner.
- Replies-only rounds do not push.

## Release gates

- **Task 0 gate:** every Step 3a check passes (these cannot be waived) and Step 3b passes or the owner accepts the Claude-login residual risk in writing, before Task 1 starts.
- **v0.1.0 (supervised):** Tasks 0-8 done; all listed tests pass; pilot 1-10 pass; both plugins validate with `--strict`.
- **Not in v0.1.0:** cloud zone B, distributed locks, remote ledger, signing of agent output, autonomous cycles, new Python dependencies, Notion logging.
