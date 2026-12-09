# Issue #231 verification evidence

Scope: regenerate `sync/workflows-delivery` on [PR #226](https://github.com/stranske/Manager-Mosaic/pull/226) from Workflows source `844b30b16469` (or later green main), then capture Gate `summary` success and the next sync-core classification for that head. Non-goal: redo PR #228 snake_case code/tests in this repo.

## Round 1 — read-only (2026-12-09)

### Task 1 — Maint 68 regen (`sync/workflows-delivery`)

**Not done with the required source range.** Latest promote for this consumer was [Maint 68 run 48279404286](https://github.com/stranske/Workflows/actions/runs/48279404286) (`2026-12-09T10:16:22Z`). PR #226 delivery metadata still records:

- `source_commit` / `source_sha`: `a6ba22107f981e9531d41c71fbf39ae9530e3279`
- `head_observed_sha` / sealed head: `b070adf7fffdfaedb2891d5dbb902f91e3c4835b`

Issue #231 requires regeneration from `844b30b16469a6df4d0cbde1223a19913eba5f5b` or later. That dispatch was **not** observed on the live PR head.

Dispatched agents cannot start `Maint 68 Sync Consumer Repos` on `stranske/Workflows` (orchestrator gh guard). **Owner / sync-core** must run:

```bash
gh workflow run "Maint 68 Sync Consumer Repos" \
  --repo stranske/Workflows \
  -f repos='stranske/Manager-Mosaic' \
  -f phase='promote' \
  -f delivery_scope='full' \
  -f scope_head_sha='844b30b16469a6df4d0cbde1223a19913eba5f5b' \
  -f dry_run=false
```

(Use current green `stranske/Workflows` `main` SHA instead of `844b30b1…` when it is newer and green.)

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

This directory records verification evidence only; it does not claim PR #226 passes Gate.