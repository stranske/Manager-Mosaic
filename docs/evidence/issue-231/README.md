# Issue #231 verification evidence

Scope: regenerate `sync/workflows-delivery` on [PR #226](https://github.com/stranske/Manager-Mosaic/pull/226) from Workflows source `844b30b16469` (or later green main), then capture Gate `summary` success and the next sync-core classification for that head. Non-goal: redo PR #228 snake_case code/tests in this repo.

## Round 1 — read-only (2026-12-09)

### Task 1 — Maint 68 regen (`sync/workflows-delivery`)

**Not done with the required source range.** Latest promote for this consumer was [Maint 68 run 48279404286](https://github.com/stranske/Workflows/actions/runs/48279404286) (`2026-12-09T10:16:22Z`). PR #226 delivery metadata still records:

- `source_commit` / `source_sha`: `a6ba22107f981e9531d41c71fbf39ae9530e3279`
- `head_observed_sha` / sealed head: `b070adf7fffdfaedb2891d5dbb902f91e3c4835b`

Issue #231 requires regeneration from `844b30b16469a6df4d0cbde1223a19913eba5f5b` or later. That dispatch was **not** observed on the live PR head.

Dispatched agents cannot start `Maint 68 Sync Consumer Repos` on `stranske/Workflows` (orchestrator gh guard). **Owner / sync-core** must run promotion with Maint 71 canary evidence (omitting it fails immediately with `Promotion requires canary evidence`).

For `phase=promote`, Maint 68 takes the compiled **source commit from `canary_evidence_json`**, not from `scope_head_sha` (Workflows `maint-68-sync-consumer-repos.yml` scope resolution). Issue #231 needs a plan whose evidence rows carry `source_commit` at `844b30b16469a6df4d0cbde1223a19913eba5f5b` or a later green `main` SHA that includes the snake_case template fix—not the older `a6ba221…` plan still on PR #226 ([promote run 48279404286](https://github.com/stranske/Workflows/actions/runs/48279404286) bound dispatch ref `844b30b1…` but promoted `a6ba221…` from stale evidence).

**Obtain evidence** (see [CONSUMER_REPO_MAINTENANCE.md](https://github.com/stranske/Workflows/blob/main/docs/ops/CONSUMER_REPO_MAINTENANCE.md) Maint 68 phase chain):

1. After a successful Maint 68 `phase=canary` at the intended Workflows source (`scope_head_sha` = target `main` commit, or wait for the daily `05:00` canary on green `main`), wait for Maint 71 `active_sync_hash=candidate` to finish with green required checks on every configured canary.
2. Download artifact `sync-canary-evidence-premerge` from that Maint 71 run, e.g. `gh run download <maint71-run-id> -R stranske/Workflows -n sync-canary-evidence-premerge -D /tmp/maint71-evidence` and use `sync-canary-evidence.json` at the extract root.
3. Confirm every evidence row shares one `plan_id`, `plan_scope: full`, and the same `source_commit` (the Workflows revision you intend to ship).

**Subset promote** for this consumer only (still requires the full-plan evidence artifact for that `plan_id`):

```bash
EVIDENCE="$(jq -c . /tmp/maint71-evidence/sync-canary-evidence.json)"
gh workflow run "Maint 68 Sync Consumer Repos" \
  --repo stranske/Workflows \
  --ref main \
  -f phase='promote' \
  -f delivery_scope='full' \
  -f repos='stranske/Manager-Mosaic' \
  -f canary_evidence_json="$EVIDENCE" \
  -f dry_run=false
```

Maint 71 normally dispatches the same `canary_evidence_json` after exact-head Gate authorizes the candidate fleet; manual recovery uses the same inputs.

After the run updates PR #226, re-capture the artifacts below for the **new** head SHA.

### Task 2 — Gate checks on live head `b070adf7…`

Commands named in the issue (artifact captures in this directory):

- [`pr-checks-226.txt`](pr-checks-226.txt) — output of `gh pr checks 226 -R stranske/Manager-Mosaic`
- [`gate-run-48279646273.txt`](gate-run-48279646273.txt) — output of `gh run view 48279646273 -R stranske/Manager-Mosaic` (Gate run for head `b070adf7…`)

**Result:** `summary` **failure** (job `148221465389`). `python ci / lint-ruff` failure (N816 on eight synced automation files). Acceptance criteria 1–2 are **not** met on this head.

[`pr-226-head-metadata.txt`](pr-226-head-metadata.txt) records PR head JSON and sync delivery markers.

### Task 3 — sync-core classification for this head

No completed sync-core round comment was found on PR #226 for head `b070adf7…`.

The latest sync-core handoff on [#227](https://github.com/stranske/Manager-Mosaic/issues/227#issuecomment) (parked into #231) still references older head `44cbe48364c4` and run [48235553483](https://github.com/stranske/Manager-Mosaic/actions/runs/48235553483). That output is **stale** relative to the current PR #226 head; see [`sync-core-classification-stale.txt`](sync-core-classification-stale.txt).

After Maint 68 regen at `844b30b1…`, capture the **next** completed sync-core classification here and confirm it does not reopen the `summary` / N816 finding for #226.

## Round 2 — keepalive 2026-12-09 (local closer, branch `cursor/issue-231`)

### Task 1 — Maint 68 regen

**Not done.** PR #226 head is unchanged at `b070adf7fffdfaedb2891d5dbb902f91e3c4835b`; delivery metadata still pins Workflows source `a6ba22107f981e9531d41c71fbf39ae9530e3279`. No Maint 68 promote run lists `stranske/Manager-Mosaic` with source `844b30b16469…` or newer (see [`maint68-recent-runs-round2.txt`](maint68-recent-runs-round2.txt); latest Mosaic promote remains [48279404286](https://github.com/stranske/Workflows/actions/runs/48279404286) at `a6ba221…`).

`gh workflow run "Maint 68 Sync Consumer Repos" … scope_head_sha=844b30b1…` was **refused** by the orchestrator gh guard in this dispatched agent ([`maint68-dispatch-refused-round2.txt`](maint68-dispatch-refused-round2.txt)). **sync-core / owner** must dispatch the promote; agents cannot start production Maint 68 here.

### Task 2 — Gate checks (head still `b070adf7…`, not regenerated)

Re-ran issue-named commands; head has **not** updated since Round 1:

- [`pr-checks-226-round2.txt`](pr-checks-226-round2.txt) — `summary` **fail** (Gate run [48279646273](https://github.com/stranske/Manager-Mosaic/actions/runs/48279646273))
- [`gate-run-48279646273-round2.txt`](gate-run-48279646273-round2.txt) — `summary` job **failure**
- [`pr-226-head-metadata-round2.json`](pr-226-head-metadata-round2.json) — head unchanged

Acceptance criteria A1–A2 require a **regenerated** head; they remain **not met**.

### Task 3 — sync-core classification

No new sync-core comment on PR #226 for head `b070adf7…`. sync-core repair issue [#230](https://github.com/stranske/Manager-Mosaic/issues/230) (OPEN) files a **pre-existing** `python ci / python 3.14` finding on this head — distinct from the required post-`844b30b1…` classification that must confirm N816/`summary` is not reopened. Captured in [`sync-core-handoff-issue-230-b070adf7.txt`](sync-core-handoff-issue-230-b070adf7.txt). Stale #227 handoff remains in [`sync-core-classification-stale.txt`](sync-core-classification-stale.txt).

Acceptance criterion A3 is **not met** (no classification for a regenerated head; current handoffs do not satisfy the issue scope).

## Status

Acceptance criteria: **NOT MET** (blocked on external Maint 68 promote from `844b30b1…`, then re-verify Gate `summary` and sync-core on the new head).

## Round 3 — keepalive 2026-12-09 (local closer, branch `cursor/issue-231`)

### Task 1 — Maint 68 regen

**Not done.** PR #226 head is still `b070adf7fffdfaedb2891d5dbb902f91e3c4835b` ([`pr-226-head-metadata-round3.json`](pr-226-head-metadata-round3.json)). No new `stranske/Manager-Mosaic` promote with Workflows source `844b30b16469…` or newer in [`maint68-recent-runs-round3.txt`](maint68-recent-runs-round3.txt) (latest Mosaic promote remains [48279404286](https://github.com/stranske/Workflows/actions/runs/48279404286) at `a6ba221…`).

`gh workflow run "Maint 68 Sync Consumer Repos" … scope_head_sha=844b30b1…` was **refused** again by the orchestrator gh guard ([`maint68-dispatch-refused-round3.txt`](maint68-dispatch-refused-round3.txt)). **sync-core / owner** must dispatch the promote.

### Task 2 — Gate checks (head still not regenerated)

Re-ran issue-named commands on live head `b070adf7…`:

- [`pr-checks-226-round3.txt`](pr-checks-226-round3.txt) — `summary` **fail** (Gate run [48279646273](https://github.com/stranske/Manager-Mosaic/actions/runs/48279646273))
- [`gate-run-48279646273-round3.txt`](gate-run-48279646273-round3.txt) — `summary` job **failure** (job `148221465389`)

Commands were executed and captured; acceptance criteria A1–A2 require a **regenerated** head and remain **not met**.

### Task 3 — sync-core classification

No new sync-core round comment on PR #226 for head `b070adf7…` (latest PR comment is still CodeRabbit / gate-summary bot traffic). Repair issue [#230](https://github.com/stranske/Manager-Mosaic/issues/230) remains OPEN with handoff fp `7bac15d2a7e5b403` on this head (`python ci / python 3.14` pre-existing), not the post-`844b30b1…` classification scoped in #231. Stale #227 handoff (`44cbe483…`) unchanged.

Acceptance criterion A3 is **not met**.

## Status

Acceptance criteria: **NOT MET** (blocked on external Maint 68 promote from `844b30b1…`, then re-verify Gate `summary` and sync-core on the new head).

## Round 4 — keepalive 2026-12-09 (local closer, branch `cursor/issue-231`)

### Task 1 — Maint 68 regen

**Not done.** PR #226 head remains `b070adf7fffdfaedb2891d5dbb902f91e3c4835b` ([`pr-226-head-metadata-round4.json`](pr-226-head-metadata-round4.json)). [`maint68-recent-runs-round4.txt`](maint68-recent-runs-round4.txt) shows no new `stranske/Manager-Mosaic` promote with evidence-bound `source_commit` at `844b30b1…` or newer (latest Mosaic promote remains [48279404286](https://github.com/stranske/Workflows/actions/runs/48279404286) at `a6ba221…`).

`gh workflow run … phase=promote` was **refused** by the orchestrator gh guard ([`maint68-dispatch-refused-round4.txt`](maint68-dispatch-refused-round4.txt)). **sync-core / owner** must promote with `canary_evidence_json` per the command block above.

### Task 2 — Gate checks (head still not regenerated)

Re-ran issue-named commands on live head `b070adf7…`:

- [`pr-checks-226-round4.txt`](pr-checks-226-round4.txt) — `summary` **fail** (Gate run [48279646273](https://github.com/stranske/Manager-Mosaic/actions/runs/48279646273))
- [`gate-run-48279646273-round4.txt`](gate-run-48279646273-round4.txt) — `summary` job **failure** (job `148221465389`)

Acceptance criteria A1–A2 require a **regenerated** head and remain **not met**.

### Task 3 — sync-core classification

No completed sync-core classification comment on PR #226 for head `b070adf7…` (latest PR comment traffic is CodeRabbit / gate-summary bot only). Repair issue [#230](https://github.com/stranske/Manager-Mosaic/issues/230) remains OPEN on this head; stale #227 handoff unchanged.

Acceptance criterion A3 is **not met**.

## Status (round 4)

Acceptance criteria: **NOT MET** (blocked on external Maint 68 promote with Maint 71 canary evidence for Workflows `source_commit` ≥ `844b30b1…`, then re-verify Gate `summary` and sync-core on the new head).

## Round 5 — keepalive 2026-12-09 (local closer, branch `cursor/issue-231`)

### Task 1 — Maint 68 regen

**Not done.** PR #226 head remains `b070adf7fffdfaedb2891d5dbb902f91e3c4835b` ([`pr-226-head-metadata-round5.json`](pr-226-head-metadata-round5.json)). [`maint68-recent-runs-round5.txt`](maint68-recent-runs-round5.txt) still shows no `stranske/Manager-Mosaic` promote with evidence-bound `source_commit` at `844b30b1…` or newer (latest Mosaic promote remains [48279404286](https://github.com/stranske/Workflows/actions/runs/48279404286) at `a6ba221…`). No Maint 68 `canary` run in the last 30 dispatches lists `source=844b30b…` (next daily canary on green `main` must include that revision before Maint 71 evidence can authorize promote).

`gh workflow run … phase=promote` with `scope_head_sha=844b30b1…` was **refused** again by the orchestrator gh guard ([`maint68-dispatch-refused-round5.txt`](maint68-dispatch-refused-round5.txt)). **sync-core / owner** must promote with `canary_evidence_json` per the command block above.

### Task 2 — Gate checks (head still not regenerated)

Re-ran issue-named commands on live head `b070adf7…`:

- [`pr-checks-226-round5.txt`](pr-checks-226-round5.txt) — `summary` **fail** (Gate run [48279646273](https://github.com/stranske/Manager-Mosaic/actions/runs/48279646273))
- [`gate-run-48279646273-round5.txt`](gate-run-48279646273-round5.txt) — `summary` job **failure** (job `148221465389`)

Acceptance criteria A1–A2 require a **regenerated** head and remain **not met**.

### Task 3 — sync-core classification

No completed sync-core classification comment on PR #226 for head `b070adf7…`. Latest sync-core handoff on [#227](https://github.com/stranske/Manager-Mosaic/issues/227) still references older head `44cbe483…` (round `20261209T063134Z`). Repair issue [#230](https://github.com/stranske/Manager-Mosaic/issues/230) remains OPEN on this head (`python ci / python 3.14` pre-existing); unchanged from round 4.

Acceptance criterion A3 is **not met**.

## Status (round 5)

Acceptance criteria: **NOT MET** (blocked on external Maint 68 promote with Maint 71 canary evidence for Workflows `source_commit` ≥ `844b30b1…`, then re-verify Gate `summary` and sync-core on the new head).

## Round 6 — keepalive 2026-12-09 (local closer, branch `cursor/issue-231`)

### Task 1 — Maint 68 regen

**Not done.** PR #226 head remains `b070adf7fffdfaedb2891d5dbb902f91e3c4835b` ([`pr-226-head-metadata-round6.json`](pr-226-head-metadata-round6.json)). [`maint68-recent-runs-round6.txt`](maint68-recent-runs-round6.txt) shows no new `stranske/Manager-Mosaic` promote after [48279404286](https://github.com/stranske/Workflows/actions/runs/48279404286) (still `a6ba221…` from stale canary evidence). Workflows `main` is `3f2c27d…`; `844b30b1…` is six commits ahead of `a6ba221…`, but the latest successful Maint 68 **canary** in this window still lists `source=a6ba221…` ([48232789242](https://github.com/stranske/Workflows/actions/runs/48232789242) auto, [48258076923](https://github.com/stranske/Workflows/actions/runs/48258076923) full) — no canary/promote evidence bound to `source_commit` ≥ `844b30b1…` for Manager-Mosaic yet.

`gh workflow run … phase=promote` was **refused** again by the orchestrator gh guard ([`maint68-dispatch-refused-round6.txt`](maint68-dispatch-refused-round6.txt)). **sync-core / owner** must run promote with `canary_evidence_json` whose rows carry `source_commit` ≥ `844b30b1…` (see command block in Task 1 above).

### Task 2 — Gate checks (head still not regenerated)

Re-ran issue-named commands on live head `b070adf7…`:

- [`pr-checks-226-round6.txt`](pr-checks-226-round6.txt) — `summary` **fail** (Gate run [48279646273](https://github.com/stranske/Manager-Mosaic/actions/runs/48279646273))
- [`gate-run-48279646273-round6.txt`](gate-run-48279646273-round6.txt) — `summary` job **failure** (job `148221465389`, step “Enforce Gate success”)

Acceptance criteria A1–A2 require a **regenerated** head and remain **not met**.

### Task 3 — sync-core classification

No completed sync-core classification comment on PR #226 for head `b070adf7…` (latest issue comments are CodeRabbit, keepalive fingerprints, and gate-summary bot on this head). Repair issue [#230](https://github.com/stranske/Manager-Mosaic/issues/230) remains OPEN; stale #227 handoff unchanged.

Acceptance criterion A3 is **not met**.

## Status (round 6)

Acceptance criteria: **NOT MET** (blocked on sync-core Maint 68 promote once Maint 68 canary evidence includes Workflows `source_commit` ≥ `844b30b1…`, then re-verify Gate `summary` and sync-core on the new head).

This directory records verification evidence only; it does not claim PR #226 passes Gate.

## Round 7 — keepalive 2026-12-09 (local closer, branch `cursor/issue-231`)

### Doc fix — Maint 71 evidence paths (CodeRabbit #4857995082)

Corrected recovery instructions: `gh run download … -n sync-canary-evidence-premerge` extracts `sync-canary-evidence.json` at the download root (Maint 71 does not retain an `artifacts/` prefix in the archive).

### Task 1 — Maint 68 regen

**Not done** at the required Workflows source (`844b30b1…` or later green `main` with matching Maint 71 canary evidence).

**Head at round-7 capture** (`2026-12-09T14:32:43Z`, when [`maint68-recent-runs-round7.txt`](maint68-recent-runs-round7.txt) was taken): PR #226 was still `b070adf7fffdfaedb2891d5dbb902f91e3c4835b` ([`pr-226-head-metadata-round7.json`](pr-226-head-metadata-round7.json)). Delivery metadata still pinned `a6ba22107f981e9531d41c71fbf39ae9530e3279`.

**Maint 68 run 48324992023 in that snapshot:** `in_progress` (42s elapsed) — not a completed-run outcome. sync-core had started [that promote](https://github.com/stranske/Workflows/actions/runs/48324992023) (`repos=stranske/Manager-Mosaic`, stale `a6ba221…` plan).

**After run completion** ([`maint68-run-48324992023-timeline.txt`](maint68-run-48324992023-timeline.txt); head advance recorded in round 8): job `Sync stranske/Manager-Mosaic` **succeeded** (`2026-12-09T14:33:39Z`); overall workflow **failure** on `Report sealed plans awaiting promotion` (`2026-12-09T14:34:00Z`). PR #226 later read `bfa23e44…` at `2026-12-09T14:41:34Z` — do not treat the round-7 mid-run head `b070adf7…` as the final effect of this run.

Agent `gh workflow run … scope_head_sha=844b30b1…` was **refused** by the orchestrator gh guard ([`maint68-dispatch-refused-round7.txt`](maint68-dispatch-refused-round7.txt)). **sync-core / owner** must promote with `canary_evidence_json` whose rows carry `source_commit` ≥ `844b30b1…`.

### Task 2 — Gate checks (head still not regenerated)

Re-ran issue-named commands on live head `b070adf7…`:

- [`pr-checks-226-round7.txt`](pr-checks-226-round7.txt) — `summary` **fail** (Gate run [48279646273](https://github.com/stranske/Manager-Mosaic/actions/runs/48279646273))
- [`gate-run-48279646273-round7.txt`](gate-run-48279646273-round7.txt) — `summary` job **failure** (job `148221465389`)

Acceptance criteria A1–A2 require a **regenerated** head at `844b30b1…` and remain **not met**.

### Task 3 — sync-core classification

No completed sync-core classification comment on PR #226 for head `b070adf7…`. Repair issue [#230](https://github.com/stranske/Manager-Mosaic/issues/230) remains OPEN; stale #227 handoff unchanged.

Acceptance criterion A3 is **not met**.

## Status (round 7)

Acceptance criteria: **NOT MET** (blocked on sync-core Maint 68 promote with Maint 71 canary evidence for Workflows `source_commit` ≥ `844b30b1…`, then re-verify Gate `summary` and sync-core on the new head).

## Round 8 — keepalive 2026-12-09 (local closer, branch `cursor/issue-231`)

### Task 1 — Maint 68 regen

**Not done (wrong source).** PR #226 head advanced to `bfa23e4492e116891810a4aa398843044a8dba49` ([`pr-226-head-metadata-round8.json`](pr-226-head-metadata-round8.json)) via sync-core promote [48324992023](https://github.com/stranske/Workflows/actions/runs/48324992023) (`Sync stranske/Manager-Mosaic` succeeded; overall run **failure** on rate-limited `Report sealed plans awaiting promotion`). Commit metadata still records Workflows **source** `a6ba22107f981e9531d41c71fbf39ae9530e3279`, not `844b30b16469…` — see [`pr-226-source-commit-round8.txt`](pr-226-source-commit-round8.txt). [`maint68-recent-runs-round8.txt`](maint68-recent-runs-round8.txt) shows no Manager-Mosaic promote or canary bound to `source_commit` ≥ `844b30b1…` (latest canaries at 14:37Z and 14:55Z still `source=a6ba221…`).

Required agent dispatch at `844b30b1…` was **refused** by the orchestrator gh guard ([`maint68-dispatch-refused-round8.txt`](maint68-dispatch-refused-round8.txt)). **sync-core / owner** must promote with Maint 71 `canary_evidence_json` whose rows carry `source_commit` ≥ `844b30b1…` (command block in Task 1 above).

### Task 2 — Gate checks (head `bfa23e44…`, not regenerated at required source)

Re-ran issue-named commands on live head `bfa23e44…`:

- [`pr-checks-226-round8.txt`](pr-checks-226-round8.txt) — `summary` **fail** (Gate run [48325319097](https://github.com/stranske/Manager-Mosaic/actions/runs/48325319097))
- [`gate-run-48325319097-round8.txt`](gate-run-48325319097-round8.txt) — `summary` job **failure** (job `148383460722`, step “Enforce Gate success”; underlying `lint-ruff` N816 on synced automation files)

Commands executed and captured. Acceptance criteria A1–A2 require green `summary` on a head regenerated from `844b30b1…` and remain **not met**.

### Task 3 — sync-core classification

No completed sync-core classification comment or round output for head `bfa23e44…`. Stale #227 handoff (`44cbe483…`) unchanged; [#230](https://github.com/stranske/Manager-Mosaic/issues/230) is closed without a replacement handoff for this head. Captured in [`sync-core-classification-round8-bfa23e44.txt`](sync-core-classification-round8-bfa23e44.txt). N816/`summary` **still present** on this head — does not satisfy “does not reopen” intent of A3.

Acceptance criterion A3 is **not met**.

## Status (round 8)

Acceptance criteria: **NOT MET**. PR #226 moved to `bfa23e44…` but still snapshots Workflows `a6ba221…`. Blocked on sync-core Maint 68 promote with evidence for `source_commit` ≥ `844b30b1…`, then green Gate `summary` and sync-core classification on that head.

## Round 9 — keepalive 2026-12-09 (local closer, branch `cursor/issue-231`)

### Review fix — round-7 run 48324992023 time scope (CodeRabbit #4859137343)

Split mid-run head reads from post-completion outcomes; added [`maint68-run-48324992023-timeline.txt`](maint68-run-48324992023-timeline.txt) and revised round 7 Task 1 above.

### Task 1 — Maint 68 regen

**Not done.** PR #226 head unchanged at `bfa23e4492e116891810a4aa398843044a8dba49` ([`pr-226-head-metadata-round9.json`](pr-226-head-metadata-round9.json), captured `2026-12-09T15:47:21Z`). Commit metadata still records Workflows **source** `a6ba22107f981e9531d41c71fbf39ae9530e3279` ([`pr-226-source-commit-round9.txt`](pr-226-source-commit-round9.txt)). Workflows `main` is `3f2c27d143a6…` (`2026-12-09T12:03:20Z`) — at or past the issue floor `844b30b16469…`, but no Maintainer-68 promote for Manager-Mosaic binds canary evidence with `source_commit` ≥ `844b30b1…` ([`maint68-recent-runs-round9.txt`](maint68-recent-runs-round9.txt); latest Mosaic promote remains failed [48324992023](https://github.com/stranske/Workflows/actions/runs/48324992023) at `a6ba221…`).

Agent promote dispatch at `844b30b1…` **refused** ([`maint68-dispatch-refused-round9.txt`](maint68-dispatch-refused-round9.txt)). **sync-core / owner** must run the promote block in Task 1 (Round 1) with Maint 71 evidence whose rows share `source_commit` ≥ `844b30b16469…`.

### Task 2 — Gate checks (head `bfa23e44…`, not regenerated at required source)

Re-ran issue-named commands on live head `bfa23e44…`:

- [`pr-checks-226-round9.txt`](pr-checks-226-round9.txt) — `summary` **fail** (Gate run [48325319097](https://github.com/stranske/Manager-Mosaic/actions/runs/48325319097))
- [`gate-run-48325319097-round9.txt`](gate-run-48325319097-round9.txt) — `summary` job **failure** (job `148383460722`)

Acceptance criteria A1–A2 remain **not met**.

### Task 3 — sync-core classification

No completed sync-core classification for the required regenerated head. Captured search for current head in [`sync-core-classification-round9-bfa23e44.txt`](sync-core-classification-round9-bfa23e44.txt). N816/`summary` **still present** on `bfa23e44…`.

Acceptance criterion A3 is **not met**.

## Status (round 9)

Acceptance criteria: **NOT MET**. Blocked on sync-core Maint 68 promote with Maint 71 canary evidence for `source_commit` ≥ `844b30b16469…` (or later green `main`), then green Gate `summary` and sync-core classification on that head.

## Round 10 — keepalive 2026-12-09 (local closer, branch `cursor/issue-231`)

### Task 1 — Maint 68 regen

**Not done.** PR #226 head unchanged at `bfa23e4492e116891810a4aa398843044a8dba49` ([`pr-226-head-metadata-round10.json`](pr-226-head-metadata-round10.json)). Commit metadata still records Workflows **source** `a6ba22107f981e9531d41c71fbf39ae9530e3279` ([`pr-226-source-commit-round10.txt`](pr-226-source-commit-round10.txt)). Workflows `main` advanced to `1d5bbd84dfeb…` (past issue floor `844b30b16469…`), but all Maint 68 **canary** runs in the last 12 dispatches still bind `source=a6ba221…` ([`maint68-recent-runs-round10.txt`](maint68-recent-runs-round10.txt); latest canary [48329734215](https://github.com/stranske/Workflows/actions/runs/48329734215) at `2026-12-09T14:55:03Z`). No Manager-Mosaic promote with `source_commit` ≥ `844b30b1…` exists.

Agent promote dispatch at `844b30b1…` **refused** ([`maint68-dispatch-refused-round10.txt`](maint68-dispatch-refused-round10.txt)). **sync-core / owner** must run the promote block in Task 1 (Round 1) after Maint 68 canary + Maint 71 produce evidence rows with `source_commit` ≥ `844b30b16469…`.

### Task 2 — Gate checks (head `bfa23e44…`, not regenerated at required source)

Re-ran issue-named commands on live head `bfa23e44…`:

- [`pr-checks-226-round10.txt`](pr-checks-226-round10.txt) — `summary` **fail** (Gate run [48325319097](https://github.com/stranske/Manager-Mosaic/actions/runs/48325319097))
- [`gate-run-48325319097-round10.txt`](gate-run-48325319097-round10.txt) — run view; `summary` job **failure** (job `148383460722`, step “Enforce Gate success”; N816 lint-ruff on synced scripts)
- [`gate-run-48325319097-summary-job-round10.txt`](gate-run-48325319097-summary-job-round10.txt) — summary job detail

Acceptance criteria A1–A2 remain **not met** (require green `summary` on a head from `844b30b1…`).

### Task 3 — sync-core classification

No completed sync-core classification for the required regenerated head. Captured search in [`sync-core-classification-round10-bfa23e44.txt`](sync-core-classification-round10-bfa23e44.txt). N816/`summary` **still present** on `bfa23e44…`.

Acceptance criterion A3 is **not met**.

## Status (round 10)

Acceptance criteria: **NOT MET**. Blocked on sync-core Maint 68 **canary at Workflows `main` ≥ `844b30b1…`**, then Maint 71 evidence-backed **promote** for `stranske/Manager-Mosaic`, then green Gate `summary` and sync-core classification on that head.

**Fleet note:** SYSTEM FAILURE — Dropbox has not uploaded from this Mac for ~72h (see fleet status); unrelated to #231 but blocks cross-device visibility of this evidence until Dropbox restarts.

## Round 11 — keepalive 2026-12-09 (local closer, branch `cursor/issue-231`)

### Task 1 — Maint 68 regen

**Not done.** PR #226 head unchanged at `bfa23e4492e116891810a4aa398843044a8dba49` ([`pr-226-head-metadata-round11.json`](pr-226-head-metadata-round11.json)). Commit metadata still records Workflows **source** `a6ba22107f981e9531d41c71fbf39ae9530e3279` ([`pr-226-source-commit-round11.txt`](pr-226-source-commit-round11.txt)). Workflows `main` is `1d5bbd84dfeb…` (past issue floor `844b30b16469…`). Maint 68 canary runs since round 10 still bind `source=a6ba221…` only ([`maint68-recent-runs-round11.txt`](maint68-recent-runs-round11.txt); latest canary [48329734215](https://github.com/stranske/Workflows/actions/runs/48329734215)). No Manager-Mosaic promote with `source_commit` ≥ `844b30b1…`.

Agent promote dispatch at `844b30b1…` **refused** ([`maint68-dispatch-refused-round11.txt`](maint68-dispatch-refused-round11.txt)). **sync-core / owner** must run the promote block in Task 1 (Round 1) after Maint 68 canary + Maint 71 produce evidence rows with `source_commit` ≥ `844b30b16469…`.

### Task 2 — Gate checks (head `bfa23e44…`, not regenerated at required source)

Re-ran issue-named commands on live head `bfa23e44…` (`2026-12-09T16:17:28Z`):

- [`pr-checks-226-round11.txt`](pr-checks-226-round11.txt) — `summary` **fail** (Gate run [48325319097](https://github.com/stranske/Manager-Mosaic/actions/runs/48325319097))
- [`gate-run-48325319097-round11.txt`](gate-run-48325319097-round11.txt) — run view; `summary` job **failure** (job `148383460722`, step “Enforce Gate success”; N816 lint-ruff on synced scripts)
- [`gate-run-48325319097-summary-job-round11.txt`](gate-run-48325319097-summary-job-round11.txt) — summary job detail

Commands executed and captured. Acceptance criteria A1–A2 require green `summary` on a head from `844b30b1…` and remain **not met**.

### Task 3 — sync-core classification

Sync-core posted a **reopen** handoff on [#227](https://github.com/stranske/Manager-Mosaic/issues/227#issuecomment-7556798750) for head `bfa23e44…` (round `20261209T154649Z`), citing failing `summary` job [148383460722](https://github.com/stranske/Manager-Mosaic/actions/runs/48325319097/job/148383460722). Captured in [`sync-core-classification-round11-bfa23e44.txt`](sync-core-classification-round11-bfa23e44.txt). This documents N816/`summary` **still present** — not the post-`844b30b1…` classification that confirms the finding is cleared.

Acceptance criterion A3 is **not met**.

## Status (round 11)

Acceptance criteria: **NOT MET**. Blocked on sync-core Maint 68 **canary at Workflows `main` ≥ `844b30b1…`**, then Maint 71 evidence-backed **promote** for `stranske/Manager-Mosaic`, then green Gate `summary` and a sync-core classification on **that** head that does not reopen N816/`summary`.

## Round 12 — keepalive 2026-12-09 (local closer, branch `cursor/issue-231`)

### Task 1 — Maint 68 regen

**Not done.** PR #226 head unchanged at `bfa23e4492e116891810a4aa398843044a8dba49` ([`pr-226-head-metadata-round12.json`](pr-226-head-metadata-round12.json)). Commit metadata still records Workflows **source** `a6ba22107f981e9531d41c71fbf39ae9530e3279` ([`pr-226-source-commit-round12.txt`](pr-226-source-commit-round12.txt)). Workflows `main` is `ff420d410daa…` (captured `2026-12-09T16:32:15Z`; past issue floor `844b30b16469…`). Maint 68 canary runs in [`maint68-recent-runs-round12.txt`](maint68-recent-runs-round12.txt) still bind `source=a6ba221…` only (latest canary [48329734215](https://github.com/stranske/Workflows/actions/runs/48329734215)). No Manager-Mosaic promote with `source_commit` ≥ `844b30b1…`.

Agent promote dispatch at `844b30b1…` **refused** ([`maint68-dispatch-refused-round12.txt`](maint68-dispatch-refused-round12.txt)). **sync-core / owner** must run the promote block in Task 1 (Round 1) after Maint 68 canary + Maint 71 produce evidence rows with `source_commit` ≥ `844b30b16469…`.

### Task 2 — Gate checks (head `bfa23e44…`, not regenerated at required source)

Re-ran issue-named commands on live head `bfa23e44…` (`2026-12-09T16:32:15Z`):

- [`pr-checks-226-round12.txt`](pr-checks-226-round12.txt) — `summary` **fail** (Gate run [48325319097](https://github.com/stranske/Manager-Mosaic/actions/runs/48325319097))
- [`gate-run-48325319097-round12.txt`](gate-run-48325319097-round12.txt) — run view; `summary` job **failure** (job `148383460722`, step “Enforce Gate success”; N816 lint-ruff on synced scripts)
- [`gate-run-48325319097-summary-job-round12.txt`](gate-run-48325319097-summary-job-round12.txt) — summary job detail

Commands executed and captured. Acceptance criteria A1–A2 require green `summary` on a head from `844b30b1…` and remain **not met**.

### Task 3 — sync-core classification

Latest sync-core handoff on [#227](https://github.com/stranske/Manager-Mosaic/issues/227#issuecomment-7556798750) for head `bfa23e44…` (round `20261209T154649Z`) is **unchanged** since round 11; still cites failing `summary` job [148383460722](https://github.com/stranske/Manager-Mosaic/actions/runs/48325319097/job/148383460722). Captured in [`sync-core-classification-round12-bfa23e44.txt`](sync-core-classification-round12-bfa23e44.txt). N816/`summary` **still present** — does not satisfy A3 for the post-`844b30b1…` head.

Acceptance criterion A3 is **not met**.

## Status (round 12)

Acceptance criteria: **NOT MET**. Blocked on sync-core Maint 68 **canary at Workflows `main` ≥ `844b30b1…`**, then Maint 71 evidence-backed **promote** for `stranske/Manager-Mosaic`, then green Gate `summary` and a sync-core classification on **that** head that does not reopen N816/`summary`.

## Round 13 — Cursor closer takeover (branch `cursor/issue-231`, 2026-12-09)

### Task 1 — Maint 68 regen

**Not done.** `gh pr view 226 -R stranske/Manager-Mosaic --json headRefOid,commits` (captured `2026-12-09T21:10Z`) shows head unchanged at `bfa23e4492e116891810a4aa398843044a8dba49` with Workflows **source** `a6ba22107f981e9531d41c71fbf39ae9530e3279` ([`pr-226-head-metadata-round13.json`](pr-226-head-metadata-round13.json)). Agents still cannot dispatch Maint 68 promote (orchestrator gh guard). **sync-core / owner** must run promote after Maint 71 `canary_evidence_json` carries `source_commit` ≥ `844b30b16469…`.

### Task 2 — Gate checks (head `bfa23e44…`, not regenerated)

- [`pr-checks-226-round13.txt`](pr-checks-226-round13.txt) — `summary` **fail** (Gate run [48325319097](https://github.com/stranske/Manager-Mosaic/actions/runs/48325319097))
- [`gate-run-48325319097-round13.txt`](gate-run-48325319097-round13.txt) — `summary` job **failure** (job `148383460722`, step “Enforce Gate success”; N816 lint-ruff)

Acceptance criteria A1–A2 remain **not met**.

### Task 3 — sync-core classification

Latest [#227](https://github.com/stranske/Manager-Mosaic/issues/227#issuecomment-7556798750) handoff for `bfa23e44…` still **reopens** N816/`summary` (unchanged since round 11). Round-10 capture corrected in [`sync-core-classification-round10-bfa23e44.txt`](sync-core-classification-round10-bfa23e44.txt) line 5. Acceptance criterion A3 is **not met**.

### Code (PR #233)

- `_parse_sync_delivery_canary_evidence` rejects decoded JSON that is not a `dict` (`tests/test_sync_exception_tuple_naming.py`).

## Status (round 13)

Acceptance criteria: **NOT MET**. Blocked on external sync-core Maint 68 canary at Workflows `main` ≥ `844b30b1…`, Maint 71 evidence-backed promote for `stranske/Manager-Mosaic`, then green Gate `summary` on the regenerated PR #226 head.