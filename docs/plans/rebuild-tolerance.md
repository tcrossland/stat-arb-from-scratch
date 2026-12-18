# The rebuild tolerance, and three changes to the forward runs' checks

Status: in progress. Planned 2026-12-09 and revised 2026-12-18; steps 1 and 2 built in pull requests 56 and 57, step 3 in pull request 58, step 4's pull made on 2026-12-18 and the step done once the reports of 2026-12-20 hold the new sections, step 5 built, steps 6 and 7 not started. Taken up from the backlog items "Tolerance for a rebuild from another snapshot", whose trigger, a daily-job snapshot four weeks past the pinned one of 2026-11-16, arrived with the snapshot of 2026-12-15 (the job downloads none on Sundays and Mondays, so there is no snapshot of 2026-12-14), and "Revisions by date in the drift report", which that measurement triggers. It also takes the first action of "Market exposure in the drift report", whose second stays in the [backlog](../backlog.md#market-exposure-in-the-drift-report) for the forward run's review, and adds a lock that was never a backlog item.

## Purpose

The published results reproduce exactly only from the snapshot behind them, which is not redistributed. A reader who downloads their own gets Alpaca's later revisions, and [reproducing the results](../reproduce.md#checking-your-results) cannot yet say how far their numbers may differ. [Decision record 0003](../decisions/0003-data-sources-alpaca-and-wikipedia.md#amendment-2026-11-26-the-rebuild-tolerance-after-publication) asks for that tolerance once a snapshot four weeks later exists. This plan measures it.

Three smaller changes come first, because each waits for the next pull request that changes `statarb.paper` and the measurement uses two of them:

- **The reproduction checks run by hand take no lock.** The reference tables of each forward run (`reference/<snapshot>/` under `data/paper/` and `data/paper-momentum/`) are rebuilt by the run's reproduction check and, when no `COMPLETE` marker is there, by its drift report, both under the run's lock. The same check run on its own, `statarb.paper.reproduce` or `statarb.paper.momentum reproduce`, rebuilds them with no lock, and `daily.build_tables` writes to a fixed `<snapshot>.tmp`, deleting any found there. On 2026-11-30 two checks run at once left the reversal run's reference folder marked complete with one table in it. A check run by hand during a job could fail the job's own check, and the documented pull runs these checks by hand.
- **The drift report lists revisions by ticker.** Each of the three revisions Alpaca made between 2026-11-16 and 2026-12-06 rewrote one or two whole past dates across most of the universe: 2019-08-12 and 2021-04-19 in the snapshot of 2026-11-28, and 2022-03-08 in two steps on 2026-12-03 and 2026-12-05. Every changed row changed its volume and most changed the high and low; one changed its close. The report counts tickers per snapshot and lists the 20 largest changes, so one rewritten date reads as hundreds of separate revisions. The decisions rebuilt from the latest snapshot have all matched, but the cost model reads the open, high, low and dollar volume (`statarb.backtest.costs.build_cost_inputs`), and a rebuild from a later snapshot inherits every such date. The tolerance should separate these rewrites from scattered revisions.
- **The drift report compares nothing about market exposure,** though the reversal book's realised correlation with the market over its first 14 ledger days was higher than its model beta implies. The backlog item has the figures. A one-off measurement on 2026-12-18 found the momentum books' exposure to Model A's sector factors much larger than their market beta, so a market measure alone would miss most of their factor risk.

## Constraints

- **The forward runs are untouched.** No file that a frozen record hashes changes (`FILES` in `statarb.paper.frozen`, and `config/momentum_forward.toml`). No logged result moves: every frozen path reproduces its log entry before and after each step.
- **Code the jobs run reaches their clone only at a deliberate pull.** Steps 1 to 3 change `statarb.paper`. They merge to `main` as usual and reach the jobs' clone once, in step 4, by the steps of `docs/daily-job.md`, after which the frozen and reproduction checks pass as before.
- **Report text only.** Steps 2 and 3 add sections to the drift reports. They change no table, ledger column, metric or log entry. Reports already written stay as they are.
- **No forward day is read by the measurement.** Every runner in step 6 stops at its own last date (2026-11-15 for phases 2 to 4, and 2025-11-13, its development end, for the phase 5 development run), whatever the snapshot holds after it.
- **The pinned snapshot stays pinned.** The later snapshot is named in a config overlay (`STATARB_CONFIG_OVERLAY`), never in `[source]` of `config/data.toml`.
- **The published reports and logs are not overwritten.** The overlay also moves `[paths]` `processed`, `models` and `reports`, so the rebuild writes beside the published results and appends nothing to a committed experiment log.
- **No data values.** The new report sections and the tolerance hold counts, dates, correlations, betas, exposures, volatilities and differences in metrics: no prices, volumes or per-ticker returns, the market ETF's included.
- **Synthetic tests only.** The first run of each new piece on real data is the logged or scheduled one, from a clean tree.

## Design

### The lock

`statarb.paper.reproduce` and `statarb.paper.momentum reproduce` take their run's lock (`daily.locked`, on `data/paper/daily.lock` and `data/paper-momentum/daily.lock`), as the jobs and the drift reports do. A check that overlaps a job or another check exits at once with the lock's one-line message and exit code 1, having changed nothing.

`daily.build_tables` writes to a temporary folder of its own beside the destination (`tempfile.mkdtemp`) in place of the fixed `<snapshot>.tmp`, so an interrupted or overlapping build can never leave a folder marked `COMPLETE` with tables missing.

### Revisions by date

`drift.bar_changes` gives one row per changed bar, and `drift.changes_by_ticker` groups them for the ticker list. A second pure function, `drift.changes_by_date`, groups them by date and field: for each snapshot pair, the rows changed on each date, and how many of them change the open, high, low, close and volume. `report._revision_lines` writes that table per snapshot beside the ticker list, so a whole-date rewrite is one line and a revision that reaches the close stands out.

Two small fixes to the same reports go in the same change: the drift chart's x-axis labels half-days, and the daily note can show a borrow of `-0`.

### Market and sector exposure

For each run, these series join the drift measures. Every one is per dollar of gross, so a book still filling from flat reads as the book it holds. The momentum books fill over their first 22 sessions (`drift.ramp_up`); per dollar of capital, their early days would look small because little was held, which cuts a realised beta to about a third. None of these measures sets `ramp_up`, so every ledger day with a book counts.

- **Model beta:** the book's market beta per dollar of gross, from the holdings and each stock's trailing `beta_market` on the fill day's row, the analogue of the `beta_mean` that `statarb.portfolio.run` computes on the ledger day's row over stocks only. A held ETF counts as Model A defines the factors.
- **Sector exposure:** the book's exposure to each of Model A's sector factors per dollar of gross, from the holdings and each stock's trailing `beta_sector`, summed by sector ETF. The measures are the sum of the absolute exposures across sectors and the largest one. The sector factor is the ETF's return less the market ETF's, so a sector exposure carries market risk too wherever the sector ETF's own beta to the market is not 1.
- **Fitted volatility:** the annualised volatility of the fitted part of the book's daily return, against the book's own, and split into its market part and its sector part. The fitted part applies each held stock's betas from its fill day's row, whose window ends the day before, to the market and sector ETFs' open-to-open returns on the ledger day. It is the analogue of the `fitted_vol` phase 4 logs beside `ann_vol`, which uses the stocks' close-to-close fitted returns per dollar of capital; the reference windows are measured as the live ones are. The book's own return beside it is before trading costs, as below. A share of each day's P&L would divide by days whose P&L is near zero.
- **Realised dependence:** the correlation and the regression beta of the daily return before trading costs (the P&L less borrow) per dollar of gross on the market ETF's open-to-open return, each a statistic over the run's *N* days, with the beta's standard error.

Each is compared with the same statistic over every *N*-day window of the reference path, with the report's existing bands (`drift.compare`). They enter through `measures_for(strategy)`, so the momentum reports gain them too; a momentum path is dollar-neutral, not beta-neutral, and its reference windows carry that. The market and sector ETFs are already in every run's tables, so nothing is downloaded.

### The tolerance measurement

- **The overlay.** A committed overlay directory, `config/tolerance/`, holding one `data.toml`: `[source]` `snapshot` and `digest` of a daily-job snapshot at least four weeks after 2026-11-16 (2026-12-15 or later), and `[paths]` `processed`, `models` and `reports` under a folder of its own in `data/derived/`. It names the snapshot of 2026-12-15 and `data/derived/tolerance-2026-12-15/`. It is committed so a reader can reuse it with their own snapshot's date and digest.
- **The runs.** Every runner that accepts another snapshot, with the same code and in order: the phase 0 build, the factor build, the phase 2 sweep, the phase 3 cost run, the phase 4 portfolio run and the phase 5 development run. The holdout and choice runners stop by design and are not run. Times and memory are those of `docs/requirements.md`; the phase 5 run retrains every block.
- **The comparison.** It lives in a module of its own, `statarb.backtest.tolerance`, and a pure function there takes two experiment logs and returns, per metric, the differences between entries with the same `config_id`: the largest absolute difference, the entry it falls on and the count of entries that differ at all. A runner writes one report, `reports/tolerance/<later snapshot>.md`, with a table per phase. Entries are the same on both sides by construction, since a `config_id` comes from the configuration alone, with one exception: phase 5's entries also record their first and last dates and the walk-forward's development end, taken from the market ETF's sessions, so they match only while the later snapshot holds the same sessions. An entry on one side only is an error and stops the report; when the recorded dates differ, the error names them. A published log holds every run of its phase, so the report takes each side's last run (`last_run`), without the phase 5 holdout's entries, which the rebuild does not run.
- **Attribution.** `drift.bar_changes` between the pinned and the later snapshot, grouped by date as above, gives the dates rewritten whole and the scattered rows. The report states both counts, and checks them against the sum of the drift report's revision sections over the same span.
- **The statement.** "Checking your results" in `docs/reproduce.md` replaces "not yet measured" with the largest difference per metric and a link to the report, which is the number's one home. It says the tolerance is one measurement over four weeks and will widen with time.

## Steps

Steps 1 to 4 have a date to meet. The market and sector measures help the forward run's review only if the Sunday drift reports before it carry them, and the run's 40th session, 2027-01-13, is processed on 2027-01-14. Steps 5 to 7 never touch the jobs' clone and can follow.

The model for each step is a suggestion, from what the step asks for rather than from a measured run.

1. **The lock.** Both commands take their run's lock; `build_tables` builds in a folder of its own. Tests: each command refuses while its run's lock is held, as `test_paper_daily` tests the job; a build interrupted before its marker leaves no destination folder. `docs/daily-job.md` says the checks wait for no job and refuse while one runs. Done when the fast and full suites pass. *Model:* Sonnet 5.5, since the design is settled and the tests define done; Opus 5.5 if the temporary folder's rename raises cases the design does not cover.
2. **Revisions by date,** with the two small fixes. Tests on the synthetic fixture: a whole-date rewrite is one line with its field counts; a scattered revision is one row per date; a changed close is counted as one. Done when the reversal report rendered from the synthetic fixture differs from today's only by the new table and the two fixes. *Model:* Sonnet 5.5: a pure grouping, and the rest of the report must not change.
3. **Market and sector exposure.** Tests: a synthetic book with a known beta gives that model beta, and one with a known sector loading that sector exposure; a fitted return built from known betas splits into its market and sector parts; a net return built as a multiple of the market ETF's open-to-open return times a gross that grows day by day gives that multiple as the realised beta per dollar of gross, with a correlation of 1; both momentum paths' reports hold the measures from their first ledger day with a book. Glossary entries for realised beta, sector exposure and fitted volatility if they are new. `docs/architecture.md` and `docs/data-model.md` where they describe the drift report. Done when the suites pass. *Model:* Opus 5.5, since a wrong choice of basis, ramp-up or window would mislead the review without failing a test.
4. **The pull,** the owner's: pull the jobs' clone the deliberate way after a day's jobs have finished, then run the frozen and reproduction checks one at a time. Aim for Monday 2026-12-28, when the jobs process nothing, so the reports of 2027-01-03 and 2027-01-10 carry the new sections; Monday 2026-12-21 if steps 1 to 3 have merged by then, which adds the report of 2026-12-27. Done when the next Sunday's reports hold the new sections.
5. **The comparison and its overlay.** The pure function, the report runner and the overlay directory, tested on two synthetic logs: identical logs give zero everywhere; one changed metric is found with its entry; an entry on one side only stops the run. A test like `tests/test_forward_holdout.py` shows each runner under the overlay stops at its own last date on tables that run past it. Done when the suites pass and nothing has been run on real data. *Model:* Sonnet 5.5: specified code with synthetic tests.
6. **The run,** from a clean tree, on a snapshot of 2026-12-15 or later once that day's job has finished, away from the jobs' start times on weekdays: the six runners under the overlay, then the comparison. Done when the report is written and each run's log shows its last date. *Model:* Sonnet 5.5: commands run once, in order.
7. **The statement.** `docs/reproduce.md` as above; a row in `docs/requirements.md` for the comparison; the backlog's Now section removed; this plan's status set to done and the file moved to `archive/` with `git mv`. Done when the docs tests pass. *Model:* Sonnet 5.5: prose from one report.

## Out of scope

- The same measurement for MarketParquet's archive, which is corrected more often and carries no version. It waits for a second snapshot of that archive.
- Why Alpaca rewrites whole dates. The report counts them and does not explain them.
- Any change to how the reversal book is hedged. Step 3 measures market and sector exposure; what to do about it is the forward run's review's.
- The review's own statement of each run's realised beta and whether the reversal book's market dependence is in the backtest. The second action of "Market exposure in the drift report" stays with the review.

## Open points

- Whether a later snapshot's phase 0 build passes every data-quality rule unchanged. If a rule fails on revised data, that is a finding for the report, not a reason to change the rule.
