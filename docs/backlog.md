# Backlog

Deferred work, variants and open questions: anything not being built now.

## Rules

- Every item names a trigger (the event, date or review at which it should be revisited), why it matters, and the action to take then.
- Work being built lives in its phase brief or its plan in `docs/plans/`, not here. A Now section, above Next, names the plan being built and links to it; it is removed when the plan's status says done.
- Next holds the items planned soon, under a heading for the event, date, review or tag they should land by, earliest first, and in the order to take them up within each heading. An item's own target says only what its heading does not. Later holds the rest, untargeted and ungrouped.
- The list is walked at each phase review, and whenever a trigger arrives or the backlog is triaged. An item leaves by being taken up in a brief or a plan, turned into a decision record if it changes scope, data source or methodology, retriggered, or deleted. The review, or the commit that changes the backlog, says which.
- An item's title is fixed once written: reviews and decision records refer to items by title.

## Next

### From about 2026-12-14

#### Tolerance for a rebuild from another snapshot

- **Trigger:** a daily-job snapshot is four weeks past the pinned one of 2026-11-16, from about 2026-12-14. [Decision record 0003](decisions/0003-data-sources-alpaca-and-wikipedia.md) asked for the tolerance before publication; the repository has been public from the start, and the record's [amendment](decisions/0003-data-sources-alpaca-and-wikipedia.md#amendment-2026-11-26-the-rebuild-tolerance-after-publication) moves it to then.
- **Why:** the published results reproduce exactly only from the snapshot behind them, which is not redistributed. A reader who downloads their own gets Alpaca's later revisions to old data, so their numbers match closely, not exactly, and [reproducing the results](reproduce.md#checking-your-results) says the tolerance is not yet measured. The cache holds snapshots taken a day apart, too close to show what revisions do over weeks. Without a measured tolerance, a reader cannot tell a revision from an error in their rebuild. From phase 7 the same holds for MarketParquet's archive, which is corrected more often and carries no version ([phase 7 review](phases/phase-07/review.md#what-carries-forward)).
- **Action:** select a daily-job snapshot at least four weeks after the pinned one in a config overlay (`STATARB_CONFIG_OVERLAY`), not in `[source]` of `config/data.toml`, which the frozen records of both forward runs hold. Run every runner that accepts another snapshot on it with the same code (phase 0 to the phase 5 development run; the holdout and choice runners stop by design), checking that each stops at its own last date and reads no forward day. Then compare each logged metric with the pinned snapshot's by `config_id`. State the largest difference per metric in "Checking your results" in `docs/reproduce.md`, in place of the note that it is not yet measured. Check the drift report's revision count against the same comparison.

#### Revisions by date in the drift report

- **Trigger:** the next pull request that changes `statarb.paper`, or the tolerance measurement above, whichever comes first. Sooner if a revision changes closes on more than a handful of rows, or changes a recorded decision.
- **Why:** every revision Alpaca has made since the forward run began rewrites one or two whole past dates across most of the universe, rather than scattered bars. Counted on 2026-12-06 by comparing each revised pair of daily snapshots row by row with the source's rules, as `statarb.paper.drift.bar_changes` does:

  | Snapshot | Against | Tickers | Rows | Dates rewritten |
  |---|---|---|---|---|
  | 2026-11-28 | 2026-11-26 | 363 | 699 | 2019-08-12, 2021-04-19 |
  | 2026-12-03 | 2026-12-02 | 6 | 6 | 2022-03-08 |
  | 2026-12-05 | 2026-12-04 | 335 | 335 | 2022-03-08 |

  Every changed row changes its volume, and most change the high and low. Some change the open, and one row in the three snapshots changes its close. 2022-03-08 was rewritten in two steps, six tickers first and the rest two days later. Why the source rewrites these dates is not known.

  The drift report's revision section counts tickers per snapshot and lists the 20 largest changes by ticker, so a rewrite of one date reads as hundreds of separate revisions, and the dates show only in each ticker's first and last columns. The decisions rebuilt from the latest snapshot have all matched so far. The fields these rewrites touch still matter outside the close: the cost model estimates spreads from the open, high and low, and takes dollar volume for impact and size groups (`statarb.backtest.costs.build_cost_inputs`), and the open prices the fills. A rebuild from a later snapshot inherits every such date.
- **Action:**
  - In the revision section, add a table per snapshot of rows changed by date and field, beside the ticker list, so a whole-date rewrite shows as one line and one that reaches the close stands out.
  - In the tolerance measurement, attribute the differences between the pinned and later snapshots to these dates where they account for them, so the stated tolerance separates whole-date rewrites from scattered revisions.
- **Constraints:** `statarb.paper` is code the jobs run, so the change reaches the jobs' clone only at a deliberate pull, after which the frozen and reproduction checks pass as before. It changes no table, metric or log entry, only the drift report's text. The new table holds counts and dates, no prices or volumes.

### The forward run's review

#### Market exposure in the drift report

- **Trigger:** the next pull request that changes `statarb.paper`, or the forward run's review, whichever comes first. Sooner if the reversal run's realised correlation with the market stays above 0.5 at 30 sessions.
- **Why:** the reversal optimiser holds the book's model beta near zero. In the frozen path's backtest, the book's market beta per dollar of gross (`beta_mean`, from each stock's trailing `beta_market` and the holdings) averaged 0.001 with a standard deviation of 0.009, and the book's fitted factor return had an annualised volatility of 0.28% against 4.7% for the whole book (`fitted_vol`, `ann_vol`). Measured on 2026-12-09 over the 14 ledger days from the first fill, the reversal book's daily net return had a correlation of 0.68 with the market ETF's open-to-open return and a realised beta of about 0.10, with a standard error near 0.03. Two days of large market moves account for part of it; without them the correlation is 0.48. Fourteen days cannot settle it, but a realised beta that size, against a model beta of about zero, would mean the trailing betas misstate the book's market risk, or that the strategy's returns depend on the market in a way the risk model does not see, as liquidity provision does in a sell-off.

  The momentum paths ([decision record 0010](decisions/0010-momentum-forward-run.md)) are dollar-neutral, not beta-neutral, and their backtests carry market risk: total-return momentum's model beta averaged 0.054 with a standard deviation of 0.17, and residual momentum's −0.036 with 0.11. Their live realised betas over the same days, about 0.20 and 0.05, are within that spread.

  The drift report compares signal, turnover, exposure, IC and P&L with the backtest, but nothing about market exposure.
- **Action:**
  - For each run, add to the drift report the book's model beta per day (holdings times `beta_market`, as `statarb.portfolio.run` computes it), the fitted share of the day's P&L, and the realised correlation and beta of the daily net return with the market ETF's open-to-open return. Compare each with the same statistic over the reference windows, as the report's other measures are compared.
  - In the forward run's review, report the realised beta of each run with its standard error, and say whether the reversal book's market dependence is in the backtest or new.
- **Constraints:** `statarb.paper` is code the jobs run, so the change reaches the jobs' clone only at a deliberate pull, after which the frozen and reproduction checks pass as before. The market ETF is already in every run's tables, so no data is added. The report gains correlations and betas, no prices or returns of the ETF.

#### Cash-out for names whose prices stop

- **Trigger:** the forward run's review, or sooner if a held name loses its prices during either forward run.
- **Why:** the engine keeps a name with no bar at its holding and books a held name with no return at zero (`statarb.backtest.engine`). After an acquisition or a delisting the position therefore stays in the book at its last weight, earns nothing, takes gross exposure and is never cashed out. The daily note and the drift report count such names. On today's survivors the case is rare. Phase 7 built a rule for it, `close_after` on the engine's `run`, off by default, and measured the case on the universe of every listed stock: about ten holdings closed in nine years ([phase 7 review](phases/phase-07/review.md#what-the-numbers-showed)).
- **Action:** decide whether the rule becomes the default for the existing universe: close the position at the last price after a set number of sessions without a bar, in the engine so the backtest and the paper run agree. It moves logged results and the frozen strategy's behaviour, so it is a change after the fact, reported against the current numbers, never made during the run. The momentum forward run ([decision record 0010](decisions/0010-momentum-forward-run.md)) uses the same engine on the same universe, so the review lists any name held at zero during either run, for how long, and the gross it took.

#### Robustness and drawdown duration

- **Trigger:** the cross-phase summary, or the forward run's review, whichever comes first.
- **Why:** `statarb.backtest.metrics.summary` gives a drawdown's depth and the share of winning days, but not whether the net result rests on a few days or how long a drawdown lasts. For a strategy whose edge is small next to costs, a positive net return that a handful of good days carries is a weaker result than its Sharpe ratio says. A drawdown's length is what decides whether a book would have been kept running, and a forward run of a few months is short enough that one drawdown can fill it.
- **Action:** two pure functions in `statarb.backtest.metrics`, on summed daily net returns as `max_drawdown` is, so on the P&L of a book kept at constant gross:
  - `robustness(returns)`: sort the days from best to worst and return the share that must be removed, best first, before the summed return falls to zero or below. 0 when the total is already zero or below.
  - `drawdowns(returns)`: one row per drawdown with its peak, trough and recovery dates, its depth, its length in trading days, the days to the trough and the days to recover, and the last drawdown marked unrecovered. From it, the longest drawdown and the longest time to recover.
  - Tests on synthetic series with known answers: no losing days, a total at or below zero, ties among the best days, a drawdown still open at the end. Glossary entries for both terms.
  - Report both in the cross-phase summary and the forward run's review, by path and by year.
- **Constraints:** keep them out of `summary`, whose dict is what the runners log. The daily jobs' reproduction check compares every key of a frozen path's logged metrics (`mismatches` in `statarb.paper.reproduce`), so a new key there would fail it, and every logged entry's metrics would change on a rerun. They describe a finished path and choose nothing; using either to choose between configurations makes each a trial against the deflated bar.

#### Closes from the listing exchange's closing auctions

- **Trigger:** the forward run's review, or sooner if a drift report shows a close that is not the listing exchange's closing auction price. Moved from the forward run's decision record by [decision record 0007](decisions/0007-forward-run.md): the run tests whether the live pipeline matches its backtest, which needs the closes the backtest used.
- **Why:** the build takes the consolidated daily bar's close, which can differ from the official close set by the listing exchange's closing auction. The same question applies to the open: a market-on-open order fills at the opening auction, and the bar's open need not be that price. The phase 7 cross-check found that Alpaca's close and MarketParquet's differ on up to 1% of stock symbol-days a year before 2022 and on far more of the factor ETFs', with the cause open ([cross-check](../reports/phase-07/cross_check.md)).
- **Action:** the measurement is done, without changing the build ([plan](plans/archive/auction-closes.md), [report](../reports/phase-08/auction_closes.md)). Rerun the headline paths with auction prices under an overlay and report the change. Adopting it is a build change after the fact, reported against the current numbers, with an amendment to decision record 0004. "Why the two sources' closes and volumes differ before 2023" uses the same auction prices.

#### Cross-phase summary

- **Trigger:** the forward run's review, or the documentation site, whichever comes first.
- **Why:** each review reports its own phase, and a reader has no single view of how the headline moved from phase to phase, how much each step lost to costs and how many trials the bar has absorbed.
- **Action:** store each phase's headline path's daily returns in one table, written by the runners that already produce them, so no earlier phase is rerun. From it, one report with the shrinkage of the headline Sharpe from gross to net by phase, drawdown curves, the trial histogram against the deflated bar, and the sample and holdout timeline. Statistics and charts only, no prices.

#### Measured effective spreads

- **Trigger:** the forward run's review, or sooner if a conclusion turns on the spread assumption. Moved from the forward run's decision record by [decision record 0007](decisions/0007-forward-run.md): the run tests whether the live pipeline matches its backtest, which needs the spread assumption the backtest used.
- **Why:** decision record 0005 charges an assumed spread because the daily-price estimators measure the strategy's own reversal. The assumption is the same for every stock and day, so it misprices the smaller names and stressed years.
- **Action:** find a public source of measured effective spreads per stock (for example the execution-quality reports US market centres publish under SEC Rule 605), read its terms, and write a decision record before using it. Compare it with the assumption and the bracket by size group and year.

#### One-line errors in the other runners

- **Trigger:** the forward run's review.
- **Why:** `statarb.data.marketparquet_build` ends an expected failure with one line and exit code 1, while `statarb.data.build` and the other runners raise through `main` with a traceback. `statarb.data.build` runs in the daily job, so it is not changed while the forward runs last.
- **Action:** give each runner the same split: named, expected failures as one line and exit code 1, anything else a traceback.

### `phase-08`

#### Splits and dividends for MarketParquet's symbols from Alpaca

- **Trigger:** the phase 3 cost model, a price floor or total returns on a universe built from MarketParquet's archive.
- **Target:** `phase-08`, before its cost model runs, unless the brief's revision runs momentum gross and at a flat cost per dollar traded and says so.
- **Why:** the archive has no table of splits and no dividends, so no unadjusted price and no total return can be derived from it ([decision record 0009](decisions/0009-rules-for-marketparquets-data.md), rules 5 to 7). A probe of 60 symbols the archive marks delisted found Alpaca's daily bars for all of them and corporate actions for about half. The probe was read once and is not a snapshot, so it supports no result.
- **Action:** take a raw snapshot of Alpaca's actions, and its bars if they are to replace the archive's, keyed by the archive's symbols: some 14,000 requests for the actions alone. Match each symbol to Alpaca's by the dates it traded, since Alpaca reuses symbols (decision record 0004, rule 9), and decide what happens to a ticker that decision record 0004 would fail, since its hand-checked corrections do not scale to that many names. It needs a decision record first: decision record 0008 says no table mixes the two sources' prices, and joining one source's actions to the other's prices is close to that.

#### Why the two sources' closes and volumes differ before 2023

- **Trigger:** a result that leans on MarketParquet's prices before 2022, or on Model A fitted on them, or the decision record that takes up the next strategy on that source.
- **Target:** `phase-08`, with its decision record.
- **Why:** the phase 7 [cross-check](../reports/phase-07/cross_check.md) left two disagreements between Alpaca and MarketParquet unexplained. Closes on one split basis differ on up to 1% of stock symbol-days a year to 2020 and on 6% to 22% of the factor ETFs' through 2021, and hardly at all from 2023. MarketParquet's volumes run about a tenth lower to 2022 and match from 2023. The ETFs' closes are Model A's regressors. The near-exact agreement of recent years fits a shared upstream, in which case agreement proves less than it seems; one of the archive's storage headers carries a name that may point to that upstream, which is unverified.
- **Action:** without changing a build, characterise the differing closes: whether MarketParquet's is the listing exchange's auction close where Alpaca's is the last consolidated print, using the auction prices of "Closes from the listing exchange's closing auctions" if that item has been taken up; and whether the volume gap is uniform across names or follows odd lots or off-exchange trading. Ask MarketParquet what changed in its archive between 2021 and 2023 and who its upstream is, and record the answer. State in the cross-check what is then explained and what stays open.

## Later

### Other strategies on free daily data

- **Trigger:** the forward run's review, when the next chapter is chosen. Each strategy taken up needs a decision record before its first run, since it changes scope.
- **Why:** every phase has studied one strategy, and its edge is small next to costs. Strategies that trade less, or that use the opens and closes already held, test whether the pipeline (universe, factor model, cost model, optimiser, walk-forward, deflated bar) carries over to another idea, and whether that idea survives the same costs.
- **Action:** candidates, roughly in order of how much existing code they reuse:
  - **Overnight and intraday reversal** (Lou, Polk and Skouras, 2019): split each residual into its overnight and intraday parts and build a signal from each. The phase 6 review found most of the baseline's one-day lead in the overnight move, which a book filled at the open never holds; this asks whether the intraday part alone reverses into the next day.
  - **Pairs trading** (Gatev, Goetzmann and Rouwenhorst, 2006): distance-method pairs within a sector, then cointegrated pairs with a rolling hedge ratio, compared with the factor residual at matched turnover.
  - **Lead-lag** (Lo and MacKinlay, 1990; Hou, 2007): stocks that have not yet followed their sector ETF's move, using the same residuals with the sector return as the signal.
  - **Cross-sectional and industry momentum** (Jegadeesh and Titman, 1993; Moskowitz and Grinblatt, 1999): twelve-month return skipping the last month, rebalanced monthly. Its turnover is a fraction of reversal's, so it tests the cost lesson from the other side. Cross-sectional momentum is taken up by phase 8; industry momentum is not.
  - **Low volatility and betting against beta** (Frazzini and Pedersen, 2014): long low-beta, short high-beta, scaled to be beta-neutral, monthly.
  - **Time-series momentum** (Moskowitz, Ooi and Pedersen, 2012) on the sector ETFs and SPY already in the data.
  - **Idiosyncratic volatility** (Ang, Hodrick, Xing and Zhang, 2006): rank on last month's volatility of the factor residual, short the most volatile, monthly. It uses the residuals and fits the `Signal` protocol and the decile rule unchanged.
  - **Lottery-like stocks** (Bali, Cakici and Whitelaw, 2011): rank on last month's largest one-day return, monthly. Close to idiosyncratic volatility, so report how much of each survives controlling for the other, not two separate results.
  - **52-week-high momentum** (George and Hwang, 2004): price relative to its 52-week high, beside phase 8's total-return and residual momentum on the same sessions.
  - **Seasonality across stocks** (Heston and Sadka, 2008): a stock's average return in the same calendar month in earlier years, monthly. A long lookback leaves little test period from 2016, so it waits for the years before 2016 that phase 8 reads.
  - **A study, not a strategy: the index-inclusion effect over time.** Greenwood and Sammon report that the return to joining the S&P 500 has mostly disappeared (paper not yet read). The dated constituent changes may reproduce the decline. Inclusion is announced days before it takes effect, so first check whether the constituent source gives announcement dates or only effective dates.
  - **A regime filter for reversal:** switch the baseline off in states where it has failed, building on the phase 6 slope evidence.
  - Before choosing, read Chen and Zimmermann's Open Source Asset Pricing replications as the list of what has been tried. Lead-lag, cross-sectional and industry momentum, betting against beta, idiosyncratic volatility, lottery-like stocks, 52-week-high momentum and seasonality are among them; overnight and intraday reversal, pairs trading, time-series momentum and the index-inclusion study are not. Expect each published effect to be weaker now than in its paper (McLean and Pontiff, 2016). Their code is GPL-2.0 (the repository's LICENSE, read 2026-11-29), so it is reimplemented from the papers and never copied. Their data are CC BY 4.0 (the Hugging Face dataset card, read 2026-11-29), so a comparison with their portfolio returns needs only a citation.
  - **A second strategy is built in this repository, as phase 7 and on, not in one of its own.**
    - The trial count reads the experiment logs under one reports directory (`repository_trials` in `statarb.backtest.trials`), so every configuration of every strategy counts against the bar with no further work. A second repository would need its logs joined to these by hand.
    - "Combining strategies" builds one book through one optimiser, which needs both forecasts on the same tables and the same engine.
    - The alternatives are a copy of `statarb`, which then drifts, or a shared library extracted before a second strategy shows what it must hold: a seam with one implementation.
    - A repository of its own is right only for a strategy that needs a data source under other terms, another asset class, or dependency versions the frozen run cannot take.
  - **What carries over,** which sets the order of the candidates above:
    - *Any daily strategy, unchanged:* config and overlays, deterministic parquet, the look-ahead checks, the raw snapshots and their cache, the conversion to unadjusted bars, cleaning and returns, `build_universe`, the engine, the cost model and spread estimators, the metrics, the experiment log and trial count, the `Signal` protocol, registry and calibration, the walk-forward splitter, model backend and training, the optimiser and partial adjustment, and the forward run's sessions, ledger, step and backup.
    - *US equities ranked across stocks:* the Alpaca and Wikipedia sources, the dated sectors, both factor models, the risk models, the signal tables and the decile rule.
    - *Residual reversal only:* the reversal and s-score signals, the threshold rule, the fifteen features, the phase 2 sweep and phase 4 paths, every runner and report (each names its `phase-NN` directory), and the forward run's day, frozen record, choice, daily job and drift report.
  - **What a second strategy changes when it lands, not before:**
    - *A named universe.* One `[universe]` in `config/data.toml` gives one `universe.parquet` under one `[paths] processed`, and `Tables.members` is one membership panel. An overlay can point `[paths]` elsewhere, but that is a second copy of the pipeline, not two universes side by side. Another cut of the same candidates needs only a membership table per named universe, chosen in the strategy's config. Phase 7 built the first: `universes` in `config/marketparquet.toml` names three, `candidates`, `survivors` and `listed`. Another market is "Other universes".
    - *Tables that do not assume residuals.* `Tables.stocks` is the stocks with residuals, and `residual`, `beta_market` and `hedges` are required. Momentum, low volatility and lead-lag fit as new signals. Pairs trading holds a position per pair, and time-series momentum trades the hedge instruments themselves, so each needs its own portfolio rule and a change to `Tables`.
    - *Config files of its own.* See the constraints.
    - *Forward-run paths by strategy,* only if it reaches a forward run. Momentum's run keeps its own: `config/momentum_forward.toml`, `data/paper-momentum/` and a frozen record per path in `reports/phase-08/forward/`. The reversal run's `data/paper/`, `reports/phase-06/frozen-config.json` and `[frozen]` of `config/paper.toml` still name no strategy.
  - **The first is momentum:** the [phase 8 brief](phases/phase-08/brief.md) runs it on the `listed` universe phase 7 built, and [decision record 0010](decisions/0010-momentum-forward-run.md) runs it forward on the frozen universe beside the reversal run.
- **Constraints:** the phase 5 holdout is spent, so a strategy is chosen on development data and confirmed only on data that arrives after its configuration is fixed. Every configuration counts as a trial against the bar. Survivorship (phase 0 review) cuts differently by strategy: it flatters a long leg in recent losers and momentum's long leg in past winners, and hides the failures a short leg would have profited from; each review says which way it cuts. Earnings drift is left out: it needs a point-in-time earnings calendar the free sources do not give.
  - **While the forward runs last,** the reversal run's frozen record hashes `data`, `universe`, `factors`, `sector_changes`, `listing_starts`, `alpaca`, `backtest`, `costs`, `portfolio` and `models` (`FILES` in `statarb.paper.frozen`), each momentum path's record hashes the same files and `config/momentum_forward.toml`, and each daily job refuses to run on a change. A new strategy's settings go in new config files and none of these is edited. `uv.lock` pins cvxpy, Clarabel, SciPy and LightGBM exactly for the frozen path's reproduction check, so a strategy that needs another version of any of them waits for the run's review, or reaches the job's clone only with a run that passes that check.
### Combining strategies

- **Trigger:** a second strategy from the item above has been evaluated on its own on development data, under its own decision record.
- **Why:** for *N* strategies with equal Sharpe ratio *S* and pairwise correlation ρ, an equal-risk combination has a Sharpe ratio of *S* × √(*N* / (1 + (*N* − 1)ρ)), a likelier route to the bar than improving reversal alone. A slow signal combined with fast reversal also nets trades: when the two disagree, one book trades less than two, which matters for a strategy whose edge is small next to costs.
- **Action:** blend the strategies' calibrated expected moves into one forecast with fixed equal-risk weights and build one book through the phase 4 optimiser, rather than separate books with a capital split. Compare the blend with each strategy alone at matched turnover, report how much of the cost saving comes from netting, and report the strategies' correlation by year, since it tends to rise in a crisis (Khandani and Lo, 2007).
- **Constraints:** fitted blend weights are more trials and count against the bar; fixed equal-risk weights avoid most of that. Chosen on development data and confirmed only on data that arrives after.

### Intraday data

- **Trigger:** the forward run's review. Intraday data is out of scope ([roadmap](roadmap.md)) and needs a decision record under decision record 0001.
- **Why:** the phase 6 review found most of the baseline's one-day lead in the overnight move, which a book filled at the open never holds; holding it needs a signal computed before the close and a fill at the closing auction. The spread is an assumption (decision record 0005) that quotes would measure.
- **Action:** in order, each step only if the one before justifies it: split the residual into overnight and intraday parts on the daily opens and closes already held (see "Other strategies on free daily data"); then a near-close fill, with intraday bars for the signal and a model of the closing-auction fill, only if the overnight reversal holds in recent years; then a measurement of the spread from quotes. Not an intraday book. Each source's terms are read before a decision record.

### Other universes

- **Trigger:** the forward run's review, when the next chapter is chosen. Another market is out of scope ([roadmap](roadmap.md)) until a decision record says otherwise.
- **Why:** the engine, signals, calibration, optimiser and models work on any table of dates and stocks, so a second market tests whether the pipeline generalises. Against it: several European markets tax share purchases, which for a strategy whose edge is small next to costs may decide the result before any modelling; a large enough universe means combining national index lists, with the same survivorship problem; and a new market needs a new price source.
- **Action:** first, without building anything, compare short-term reversal in Europe with the US from published factor data, for example Jensen, Kelly and Pedersen (2023) (terms of use not yet read). If reversal is not stronger there by more than the transaction taxes, stop. Otherwise, a decision record for the universe source, the sector ETFs, transaction taxes and a percentage-of-value commission in the cost model, and the exchange time zone from config rather than `statarb.data.schema.EXCHANGE_TZ`.

### Model diagnostic charts

- **Trigger:** a later phase returns to the ML model, or the cross-phase summary in Next, whichever comes first.
- **Why:** phase 5's report shows the IC by year and the features' importance, but not how the IC moves through time, how the forecast depends on its strongest feature, or how the walk-forward tuning behaved. The tuning is visible only in the log, which hides whether the chosen grid point flips between blocks on small differences in validation IC, and whether the number of trees collapses in blocks where validation IC is near zero, when the model is close to a constant forecast. Day-level features (`market_vol` and `dispersion`, the same for every stock on a day) cannot reorder stocks on their own, since the target is ranked within each day, so the gain they take is either interaction or fitting each day's mean, which changes no position.
- **Action:** chart the rolling 252-day IC at 1 and 5 days across development and the holdout with the boundary marked; the SHAP dependence of the forecast on the one-day residual sum coloured by the volume ratio; and the walk-forward blocks for each horizon, one column per block, with every grid point's validation IC, the chosen one marked, and the trees chosen on a log scale. Every block's grid is in `reports/phase-05/experiments.jsonl`, so the charts need no retraining. Separately, measure how much of the day-level features' gain is interaction, by comparing validation IC with and without them over every block, on development data only; that comparison adds trials.

### Time-series foundation models

- **Trigger:** a fresh holdout is declared and a phase returns to forecasting.
- **Why:** open-weight models pretrained on market data (for example Kronos, Chronos-2 and TimesFM 2.5) forecast price series without training. Two problems here: a model pretrained on data overlapping the backtest has seen its outcomes, which no walk-forward split removes, and the models forecast one series at a time where the strategy ranks residuals across stocks. Published zero-shot results on equities are weak.
- **Action:** evaluate only on data after the model's publication and inside a fresh holdout, never on the backtest period. Use each model's forecast of a stock's residual series as a feature, or as a forecast through the phase 5 calibration and rules, and compare its IC with the baseline and the phase 5 models on the same days. A model qualifies only if its weights' licence, read from the official model card, is permissive (Kronos is reported MIT, Chronos-2 and TimesFM 2.5 Apache-2.0, none yet read; TimesFM 3's weights are reported non-commercial), its training cut-off is documented, it runs on CPU, and it installs from prebuilt wheels on the pinned Python. Every model and variant is a trial.

### Wider validation and feature set

- **Trigger:** a later phase returns to the ML model.
- **Why:** phase 5 judged each configuration on one walk-forward path, and its features are a short hand-chosen list (`[features]` in `config/models.toml`). Combinatorial purged cross-validation gives a distribution of out-of-sample results instead of one path, and published daily feature sets such as Qlib's Alpha158 show what a wider set looks like.
- **Action:** on development data only, compare the phase 5 walk-forward with combinatorial purged splits using the same purge and embargo, and report the spread of IC and net Sharpe across paths. Add features computable from the stored tables, each passing the row-removal look-ahead test. Read Qlib (licence not yet read) and skfolio (reported BSD-3-Clause, not yet read) as references; adding either as a dependency needs a decision record, with the licences of their dependencies checked too.

### A second model library

- **Trigger:** a later phase asks whether the phase 5 result depends on the boosting library.
- **Why:** LightGBM was fixed before phase 5 and never compared with another library. The interface for a second one exists (`statarb.models.backend`, chosen by `[model] library` in `config/models.toml`), so the comparison needs a backend, not a refactor.
- **Action:** add XGBoost or CatBoost behind the backend interface, its licence read from the package's own metadata first. It qualifies only if a rebuilt model is byte-identical and it installs from a prebuilt wheel on the pinned Python; run the backend contract tests over it. Fix its own grid before any result, since its complexity settings differ from LightGBM's. Its paths are trials, and the comparison uses development data only.

### Point-in-time index membership

- **Trigger:** a result on the S&P 500 candidates is extended or published, or a source of constituent history is found. Moved from the phase 7 review, which found that a result does still turn on it. Phase 8 ranks every listed stock, so the next strategy's decision record does not need it.
- **Why:** the candidates are the S&P 500 of one pinned Wikipedia revision. Phase 7 measures survivorship on a universe ranked from every listed stock, which answers the question for a universe defined by rule, not for the index: a stock that left the index and still trades is in neither measurement. Tickers are the only key, so a reused ticker or a renamed company can make a false entry or exit. Phase 7 found the choice of candidates to be the largest effect it measured: at the phase 2 headline's settings, reversal on today's S&P 500 does better than on every surviving listed stock by several times what survivorship takes or gives ([phase 7 review](phases/phase-07/review.md#what-surprised-us)).
- **Action:** find a constituent history with announcement and effective dates, keyed by an identifier that survives a ticker change, and read its terms; a paid one needs a decision record under decision record 0001. Behind the `ConstituentSource` interface, with membership on a day taken as known that day. Measure how the phase 2 to 5 results change with the removed members restored.

### Documentation site

- **Trigger:** the cross-phase summary lands, since it is the first report that needs navigation across phases.
- **Why:** GitHub renders the current markdown well. A site pays off once reports from several phases need cross-phase comparison and navigation.
- **Action:** write a decision record that evaluates Zensical, its licence read from its own metadata first. It is pre-1.0, so pin it, and build with `zensical build --strict` so a broken link fails CI. It should render committed reports without executing code in CI, since `data/` is git-ignored. Until then, keep `reports/` as GitHub-friendly markdown with relative links.

### exchange-calendars under pandas 4

- **Trigger:** an upgrade of pandas to 4 or of exchange-calendars past 4.13.3, or a calendar that gives other sessions than before.
- **Why:** exchange-calendars 4.13.3 builds a calendar with `.values` on a time-zone-aware Series, which pandas 3.1 deprecates with a `Pandas4Warning`. Under pandas 4 that call returns a `DatetimeArray` instead of a NumPy array, and whether the library's conversion to integer nanoseconds then gives the same values is not checked. Every calendar the project builds goes through `exchange_calendar` in `statarb.data.schema`, the forward runs' sessions included. The pinned pandas 3.1.1 is unaffected, and `uv.lock` means only a deliberate upgrade changes it. Reported upstream as [gerrymanoim/exchange_calendars#652](https://github.com/gerrymanoim/exchange_calendars/issues/652).
- **Action:** before the upgrade, look for an exchange-calendars release that fixes it, read its licence from its own metadata, and check that it installs from wheels on the pinned Python. After any upgrade, check that the forward runs' window gives the same sessions, and drop the filter around `get_calendar` (`CALENDAR_VALUES` in `statarb.data.schema`) once the library no longer warns.
