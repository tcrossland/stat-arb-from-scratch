# A drift report for the momentum forward run

Status: done, 2026-11-29. Steps 1 to 4 merged in pull request 41. Step 5 on 2026-11-29: the first run by hand, timed in `docs/requirements.md` (pull request 43), and the Sunday agent loaded; its first scheduled run wrote both paths' reports, which reached `main` in pull request 44. Taken up from the backlog item "A drift report for the momentum forward run", whose trigger, the first weekly pull request that carries the momentum run's daily notes, had arrived.

## Purpose

The reversal run's weekly drift report (`statarb.paper.drift`) checks the run against the frozen path over development, rebuilds every ledger day's decision from the latest snapshot, and lists the run's failures. The momentum forward run of [decision record 0010](../../decisions/0010-momentum-forward-run.md) has no such check, so a mismatch between its ledgers and its backtest would show only at the phase 8 review. This work gives each momentum path the same report, written on Sundays after the reversal run's.

## Constraints

- **The forward runs are untouched.** No file that a frozen record hashes changes: the files of `FILES` in `statarb.paper.frozen`, `config/data.toml` among them, and `config/momentum_forward.toml`. Nothing moves the reversal path's log entry or either momentum path's. The report reads the ledgers and run logs and never writes them.
- **The reversal run's report does not change.** The generalisation is additive. The reversal report rendered from the synthetic fixture is byte-identical before and after, checked in the build, and its tests pass unchanged.
- **Who reads the forward days.** Record 0010 item 8 lets the reversal run's daily job, its drift report and the momentum job read days from 2026-11-16 on, and nothing else, and `docs/time-discipline.md` says the momentum run's days are read only by its job. A momentum drift report is a new reader, so record 0010 gains an amendment before it lands (step 1).
- **The same bars.** The report downloads nothing and needs no keys. It reads the snapshots the momentum job built tables from.
- **Synthetic tests only.** Every test runs on the synthetic market and synthetic ledgers. The first run on real data is the owner's, from a clean tree in the job's clone, after the clone is pulled the deliberate way.
- **Schedule.** The jobs download at 13:15 and 13:45 CET on a shared Alpaca key; the reversal report runs on Sundays at 14:15. This report downloads nothing, so it adds no load on the key, and runs at 14:45 on Sundays so the two reports do not hold about 2 GB each at once.

## Design

**One report per path,** `reports/phase-08/forward/drift/<path>/<last ledger day>.md` and its chart, beside the momentum notes in `reports/phase-08/forward/daily/<path>/`. A rerun with no new ledger day rewrites the same files. The folder joins `JOB_OUTPUTS` in `statarb.paper.daily`, so neither job's dirty flag counts an uncommitted report.

**Generalise, as the paper package was for the momentum job.** The momentum job reuses `daily.run_job` through a `Job` built in `statarb.paper.momentum`. The report does the same:

- `statarb.paper.drift` keeps the measures, comparisons, decision rebuild and run summary, which are already functions of explicit inputs. It gains `measures_for(strategy)`: the full set for a calibrated strategy, and for a momentum strategy the set without the expected move, the slope and the share of negative slopes, which are NaN on every momentum day. The reversal run's `drift()` keeps its body and output.
- `Drift` gains fields with defaults that leave the reversal report as it is: the run's name and command for the heading, and the parts a momentum report leaves out (the snapshot-to-snapshot comparison, the source's failed tickers, the slope band) may be absent. One field is new, the snapshot check below.
- `statarb.paper.report.write_drift_report` writes the absent parts as a line, not a section, and drops the slope panel and the expected-move columns when the strategy has no calibration.
- `statarb.paper.momentum` gains the subcommand `drift`, which loads each path's inputs and calls the same functions.

**Each path's report holds:**

- **Reference:** the path's development backtest, rebuilt on the momentum run's reference tables from the pinned snapshot (`data/paper-momentum/reference/<snapshot>/`, built if absent), from the entry its frozen record names (`momentum.frozen_entry`), with `reproduce.frozen_panels` as the reversal report uses it.
- **Live against the backtest:** turnover, gross exposure and net return from the ledger; the signal's cross-sectional spread and the IC (signal on *d* against the residual on *d* + 1) from the path's panels rebuilt on the latest tables in `data/paper-momentum/processed/`. Each is a statistic over the run's *N* days, against every *N*-day window of the reference, with the reversal report's bands. Turnover and exposure leave out the first `holding_days` + 1 sessions, 22, while the book fills from flat: each slice is decided at a close and filled at the next open, so the whole book is held only from the day after the last slice fills. So those two read "not yet measurable" until the session of 2026-12-17, the 23rd; the rest are measurable from the first week.
- **Decisions rebuilt:** each ledger day's target rebuilt from the latest snapshot against the one recorded, as `decision_changes` does now. The expected move is NaN on both sides, so only targets count.
- **Same bars as the reversal run:** each ledger day's `snapshot` against the one the reversal ledger records for the same session, and any day the reversal ledger lacks. This is record 0010 item 6, as amended, checked after the fact.
- **Operations:** the path's run log by status, failed backups, run times and peak memory, sessions due and not yet in its ledger, held names without a return, frozen config hashes and dirty days.
- **Left out, with a line pointing at the reversal report:** each daily snapshot against the one before, and the tickers the source failed to return. Both are facts about the raw store, which the two runs share, and the reversal report already lists them.

**Refusals and locking,** as the reversal report: it checks every path's frozen record (`momentum.require`, which also refuses a config overlay) before anything else is read, and takes the momentum job's lock (`data/paper-momentum/daily.lock`) so it never reads tables the job is rebuilding. It reads the reversal ledger without the reversal lock, as the momentum job does. A path whose ledger has no day yet prints "nothing to report" and writes nothing.

**On the host,** the owner adds a case `momentum-drift` to `~/bin/stat-arb-job`, running `statarb.paper.momentum drift`, and a launchd agent `local.stat-arb-forward.momentum-drift` for Sundays at 14:45. `docs/daily-job.md` gives both, and the weekly pull request's copy and the "pulling `main`" command take the new folder.

## Steps

1. **The amendment** (docs only). Record 0010 gains an amendment of 2026-11-28 to item 8: the momentum run's drift report also reads the forward days. The decisions index, `docs/time-discipline.md` and the phase 8 brief's sample section say so. Done when committed, before any code.
2. **The generalised report,** in `statarb.paper.drift` and `statarb.paper.report`. Done when the reversal report rendered from the synthetic fixture is byte-identical to today's, its tests pass unchanged, and new tests cover the momentum measure set.
3. **The momentum subcommand** and its tests on a synthetic momentum ledger run through the job's own functions: book measures equal the backtest path's; rebuilt decisions match on the same tables and show a revision from its date; the snapshot check finds a day read from another snapshot and a day the reversal ledger lacks; the report has no slope panel and no expected-move columns, points at the reversal report, has no em-dash, and rewrites the same bytes; it refuses an unfrozen config and an overlay before reading any config. `JOB_OUTPUTS` takes the new folder, with a test that the dirty flag ignores it.
4. **The reference docs** in the same change as step 3: `docs/architecture.md`, `docs/data-model.md` (the report, and the dirty flag's note), `docs/daily-job.md` (sections 4 to 7: the script, the schedule, the weekly copy and the pull), `docs/requirements.md` (a row, not yet measured), `docs/overview.md` if its stage paragraph names the reports, and the `daily-check` skill. Done when `uv run ruff check`, `uv run pytest -m "not slow"` and the full `uv run pytest` pass, and the branch is committed, not pushed.
   - Built 2026-11-28. The reversal report rendered from the synthetic fixture was byte-identical, report and chart, before and after the change. The momentum book is held whole only from the day after its last slice fills, so its ramp-up is `holding_days` + 1 sessions; with `holding_days` alone the synthetic report put exposure below its range on the one day still filling. `drift.ramp_up` keeps the reversal report's own rule.
5. **The first run,** the owner's: once merged, pull the job's clone the deliberate way, check the reversal run's frozen and reproduction checks and the momentum ones, run `~/bin/stat-arb-job momentum-drift` by hand on a Sunday after the reversal report, record its time and memory in `docs/requirements.md`, then load the agent. Done when both paths' reports are in the next weekly pull request.

## Out of scope

- Reporting the run both ways of record 0010 item 5, from 2026-11-16 and from the first session processed on time, and the daily correlation with the reversal run: the phase 8 review's.
- An IC at the 21-day holding horizon. The forward run has about 40 sessions, so a 21-day IC would have about one independent observation; the report keeps the reversal report's one-day IC, on the same definition in the reference and the live run.
- Any change to how the reversal report measures, including dropping the reference path's own ramp-up from its windows.
