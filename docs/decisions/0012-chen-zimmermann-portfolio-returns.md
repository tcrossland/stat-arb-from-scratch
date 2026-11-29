# 0012: Chen and Zimmermann's portfolio returns, for comparison and description

**Date:** 2026-11-29
**Status:** accepted

## Context

Every check on the engine so far runs on this project's own data and code. The backlog item "An independent short-term reversal series" asks for a published reversal series, built by others from other data, to compare with the decile book by year, and for a decision record before it is downloaded, since it is a new data source. The README asks readers for one.

Chen and Zimmermann's Open Source Asset Pricing replications publish monthly long-short returns for 212 predictors, built from CRSP's US stock files. Among them are short-term reversal (`STreversal`, after Jegadeesh, 1990) and the published forms of the momentum signals phase 8 runs. Their terms, each read on its own page on 2026-11-29:

- **Data:** CC BY 4.0, from the Hugging Face dataset card of `OpenSourceAP/CrossSection`. Reuse and redistribution are allowed with attribution, a link to the licence and a note of any changes. They ask that the paper be cited: Chen, A. Y. and Zimmermann, T. (2022), "Open Source Cross-Sectional Asset Pricing", *Critical Finance Review* 11(2): 207–264.
- **Code:** GPL-2.0, from the repository's LICENSE. This project uses none of it.
- **Releases** are branches of the dataset (the latest is `Data-Release-2026.10`, with returns to 2025-12), and earlier releases stay available. A branch can take new commits, so a download is pinned by the commit its release's branch points to.
- The portfolio returns are aggregates. The stock-level `STreversal` signal is withheld from the free files and needs a WRDS account; this record needs only the portfolios.

Their construction differs from the decile book's in ways no setting removes:

| | Their `STreversal` | The decile book |
|---|---|---|
| Signal | last month's total return | the last *n* days' residuals, or total returns in the raw control |
| Rebalancing | monthly, at the month's last close | daily, 1/*k* of the book |
| Universe | CRSP common stocks, about 430 a leg | the 300 most traded S&P 500 candidates, 30 a leg |
| Weights | equal, long 1 and short 1 | equal, half the gross on each side |
| Years | 1926 to 2025 | 2016 on |

Their alternative sets publish the same portfolios under liquidity screens. The screen to stocks above the NYSE's 20th size percentile (`PredictorAltPorts_LiqScreen_ME_gt_NYSE20pct.parquet`, about 275 a leg for `STreversal` from 2016) is the nearest to a large-company universe.

Beyond the comparison, their returns show something the project's own data cannot: how these effects behaved before 2016. The project's headline result is that reversal earns nothing after costs from 2016; whether that is the state of the effect for decades, or a recent change, needs the longer history.

An exploration on 2026-11-29, outside the repository, read these files before this record was written:

- three `STreversal` series (unscreened, NYSE only, and above the NYSE's 20th percentile) against the phase 2 headline's published yearly gross returns: the yearly correlations over 2017 to 2025 were 0.43 to 0.64, nine points each;
- the mean monthly returns and t-statistics of `STreversal`, `Mom12m`, `ResidualMomentum` and `IndMom` by decade, in both constructions named below.

The choices below rest on construction and on what phase 8 runs, not on those figures.

## Decision

1. **The comparison uses one series:** the `LS` portfolio of `STreversal` in `PredictorAltPorts_LiqScreen_ME_gt_NYSE20pct.parquet`, chosen because its screen is the nearest to the S&P 500. No other signal, screen or release is compared, so there is nothing to choose between afterwards.
2. **Two books are compared with it,** both gross, on the universe phase 2 ran on (`existing`, Alpaca's prices):
   - the raw-return control at the headline's settings (*n* = 1, *k* = 1, fill `open_t1`), the configuration the backlog item names;
   - the raw-return control at a month's horizon (*n* = 21, *k* = 21, fill `close_t`), the nearest the decile rule comes to a monthly rebalance.
3. **The comparison's statistics:** the correlation of monthly returns over the months both cover (each book's daily gross return doubled, to put it on one long and one short dollar as the series is, then compounded by calendar month), and the yearly compounded returns of each book and the series side by side. No regression, fit or threshold is drawn from them.
4. **The description uses eight series,** named here and no others: the `LS` portfolios of four signals in two constructions.
   - Signals: `STreversal`, the project's strategy in its published form; `Mom12m` and `ResidualMomentum`, the published forms of the total-return and residual momentum phase 8 runs; and `IndMom`, the industry momentum candidate in "Other strategies on free daily data".
   - Constructions: the screen above the NYSE's 20th size percentile, as in item 1, and the original papers' construction (`Portfolios/Full Sets OP/PredictorPortsFull.parquet`), microcaps included.
5. **The description's statistics,** fixed now, for each series:
   - the mean monthly return and its t-statistic by calendar decade;
   - the same over the original paper's sample, after its sample up to and including its publication year, after its publication year, and over 2016 to 2025, with each paper's sample years and publication year read from `SignalDoc.csv` of the same release. The file gives years, not dates, so the publication year counts before publication: every month counted after publication comes after the paper appeared;
   - the skewness of monthly returns over the same periods, and the five worst months of each series.
6. **One raw snapshot,** `osap/<download date>/` under the raw store, as for every other source: the two portfolio files and `SignalDoc.csv`, downloaded at the commit `config/osap.toml` names for the release, with the release, the commit, the citation and each file's SHA-256 in its manifest, never committed. `config/osap.toml` pins it by digest. A later release is a new snapshot and a new report, named for its release, never a replacement.
7. **Comparison and description only.** No signal, filter, calibration, portfolio rule, universe or forward-run setting reads these files, and no configuration of a logged run is chosen from them. The two comparison runs keep their configurations and are logged to `reports/phase-08/reversal_comparison.jsonl`, which `repository_trials` in `statarb.backtest.trials` does not read, so they add no trial. The description runs no backtest. Where the choice of a next strategy cites the description, it cites it as published evidence, as it would a paper.
8. **Publication:** reports may show the series' returns and the statistics above, since the licence allows it, with the citation, a link to CC BY 4.0, the release and its commit, and a note that the statistics are computed by this project. No price, volume or stock-level value from any source is published, as before.
9. **Explanations are hypotheses.** Where a page explains why an effect declined, each explanation is stated as a hypothesis with the test that would settle it, the papers it rests on are read before they are cited, and a test the project's data cannot run is said to be out of reach.
10. **The frozen files are not touched.** The comparison's and the description's settings go in a config file of their own, and no file the forward runs' frozen records hash changes.

## Consequences

- The comparison tests whether the engine and the data move with an independent build in direction, not whether they match in level. The horizon, universe and rebalancing gaps above mean a weak correlation alone is not evidence of a fault; a sign that disagrees in most years would be.
- The description puts the project's result in a longer record, built from other data, and gives phase 8's momentum result a published series to stand beside. It does not test anything the project built.
- The series end in 2025-12, so the forward run's sessions are never compared. A new release, so far about yearly in October, extends the overlap as a new snapshot.
- Their daily portfolio files are not used: they hold daily returns of the same monthly portfolios, not a daily signal.
- The backlog item is taken up by the plan for the runner. The README's open question is answered with the first report: its "Reuse it" paragraph changes in the same commit.
