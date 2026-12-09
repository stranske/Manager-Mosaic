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

## Status

Acceptance criteria: **NOT MET** (blocked on external Maint 68 promote from `844b30b1…`, then re-verify Gate `summary` and sync-core on the new head).

This directory records verification evidence only; it does not claim PR #226 passes Gate.