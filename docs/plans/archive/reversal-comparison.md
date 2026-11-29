# Chen and Zimmermann's portfolio returns: comparison and description

Status: done, 2026-11-29. Steps 1 to 5 built; step 6, the first run on real data, logged from `8ef2f85` on a clean tree. Taken up from the backlog item "An independent short-term reversal series", whose trigger — the acceptance of [decision record 0012](../../decisions/0012-chen-zimmermann-portfolio-returns.md) — lands with this plan's base.

## Purpose

Every check on the engine so far runs on this project's own data and code. Record 0012 names an outside series to check it against, Chen and Zimmermann's short-term reversal portfolio, and eight of their series to describe how reversal and momentum behaved before 2016. This work downloads them, runs the two raw-return controls the record names, and writes one report with the comparison and the description.

## Constraints

- **Record 0012 sets the scope.** One series for the comparison, eight for the description, the statistics of its items 3 and 5, and nothing else. The code refuses a series the record does not name.
- **The forward runs are untouched.** The settings go in a new `config/osap.toml`, which no frozen record hashes. No file of `FILES` in `statarb.paper.frozen`, no engine code and no logged path's entry changes.
- **No trials.** The two control runs are logged to `reports/phase-08/reversal_comparison.jsonl`. `repository_trials` reads only each phase's `experiments.jsonl`, so they add nothing to the bar; a test says so. Nothing in a signal, rule, universe or setting reads the series.
- **No new dependency and no keys.** The release is public on Hugging Face, downloaded with `urllib` as `statarb.data.marketparquet` does, and read with pandas.
- **Synthetic tests only,** with the network blocked. The first run on real data is the owner's, from a clean tree, and is the logged one.
- **What is published.** Their returns and the statistics, with the citation, a link to CC BY 4.0, the release and its commit, and a note that the statistics are computed here (record 0012 item 8). No price, volume or stock-level value from any source.

## Design

**The download,** `statarb.data.osap --download`. It fetches three files at the commit the release's branch points to, named in `config/osap.toml`, from `https://huggingface.co/datasets/OpenSourceAP/CrossSection/resolve/<commit>/<path>`. A release is a branch, which can take new commits, so the commit pins the bytes:

- `Portfolios/Full Sets Alt/PredictorAltPorts_LiqScreen_ME_gt_NYSE20pct.parquet`, the screened construction;
- `Portfolios/Full Sets OP/PredictorPortsFull.parquet`, the original papers' construction;
- `SignalDoc.csv`, each paper's sample years and publication year.

They go through `cache.SnapshotWriter` into `osap/<download date>/` under the raw store, with the release, its commit, the citation, the licence and each file's SHA-256 in the manifest. `config/osap.toml` pins the snapshot and its digest, read with `cache.select_snapshot`. About 40 MB.

**The description,** pure functions of the portfolio tables and `SignalDoc.csv`:

- the `LS` rows of `STreversal`, `Mom12m`, `ResidualMomentum` and `IndMom` in each construction, and no others;
- for each series, the mean monthly return and its t-statistic by calendar decade; the same, with the skewness, over the original paper's sample, after it up to and including its publication year, after that year, and over 2016 to 2025; and its five worst months.

The t-statistic is the mean over its standard error, with months taken as independent, as the record says.

**The comparison:**

- The two controls of record 0012 item 2 — raw reversal at *n* = 1, *k* = 1 filled at `open_t1` and at *n* = 21, *k* = 21 filled at `close_t` — are built with the phase 2 sweep's own functions (`signal_of`, `rule_of`, `targets`, `fill` and `daily` in `statarb.backtest.sweep`) on the tables `statarb.backtest.run` loads, under `config/backtest.toml`'s period, fills and costs. Nothing in the sweep changes; the controls are named in `config/osap.toml`.
- Each control's daily gross return is doubled, to put it on one long and one short dollar as the series is, and compounded by calendar month. The series' month runs from the last close of one month to the last close of the next; a book filled at the open is offset from that by about a session at each month's end, which the report states.
- The statistics: the correlation of monthly returns over the months both cover (2017-01 to 2025-12, 108 months, since phase 2's signals start on 2017-01-03), and each year's compounded return for both controls and the series, side by side.

**The report,** `reports/phase-08/reversal_comparison/<release>.md` and one chart of the yearly returns beside it, named for the release so a later release writes a new report:

- opens with the source, the release, the snapshot's digest, the citation and the licence;
- then the comparison, then the description's tables, then what the statistics cannot say (the horizon, universe, weighting and rebalancing gaps of record 0012's table).

The runner, `statarb.backtest.reversal_comparison`, writes it and appends the two controls' entries to the log, unless `--no-log`. A rerun with the same snapshot writes the same bytes.

## Steps

1. **The download and its config.** `statarb.data.osap`, `config/osap.toml`, and tests through a stand-in getter: the three paths and the commit in the URL, the manifest's fields and hashes, a refusal when a file's hash differs from the pin. Done when the tests pass.
2. **The description.** Its functions and tests on synthetic portfolio tables and a synthetic `SignalDoc.csv`: the decade and period splits on known dates, the t-statistic and skewness against hand-computed values, the worst months, and the refusal of a series the record does not name.
3. **The comparison.** The controls through the sweep's functions, the monthly compounding and the alignment to the series' month ends, with tests on the synthetic market. A test that `repository_trials` and `logs` ignore `reversal_comparison.jsonl`, and one end to end on synthetic tables, marked `slow`.
4. **The report.** Its writer and tests: the citation, licence link, release, commit and digest are present; a rerun rewrites the same bytes; the chart is saved with its metadata cleared.
5. **The reference docs,** in the same change as steps 1 to 4:
   - `docs/architecture.md`: the module, the runner and the config file, which its test checks against the code.
   - `docs/data-model.md`: the raw snapshot.
   - `docs/time-discipline.md`: the month-end alignment and the session's offset.
   - `docs/glossary.md`: the liquidity screen and the original papers' construction.
   - `docs/reproduce.md`: the download and the run.
   - `docs/requirements.md`: a row, not yet measured.

   Done when `uv run ruff check`, `uv run pytest -m "not slow"` and the full `uv run pytest` pass, and the branch is committed, not pushed.
6. **The first run,** the owner's: `statarb.data.osap --download`, the digest pinned in `config/osap.toml`, then `statarb.backtest.reversal_comparison` from a clean tree. Record its time and memory in `docs/requirements.md`. In the same commit as the report, the README's "Reuse it" paragraph says the series is found and links the report, and its Results section gains a line. Done when the report and the log are committed.

## Out of scope

- A page reading the description, with explanations of each decline stated as hypotheses and the papers read before they are cited (record 0012 item 9). It follows the report.
- Their daily portfolio files: daily returns of the same monthly portfolios.
- Any other signal, screen or release. A later release is a new snapshot and a new report under the same record.
- A monthly rebalance in the decile rule. The *n* = 21, *k* = 21 control is the nearest the existing rule comes.
