"""Phase 6 weekly drift report: does the forward run behave like its backtest?

    uv run python -m statarb.paper.drift
    uv run python -m statarb.paper.drift --now 2027-01-22T07:15-05:00

Writes `reports/phase-06/drift/<last ledger day>.md` and a chart beside it,
covering the run from its first session to the last ledger day. A rerun with
no new ledger day rewrites the same report. The momentum forward run's report
(`statarb.paper.momentum drift`) is built from the same functions, with the
measures its strategy has (`measures_for`).

- **Reference.** The frozen path over development, rebuilt on the reference
  tables as the reproduction check rebuilds it
  (`statarb.paper.reproduce.frozen_panels`).
- **Within range.** Each live measure is a statistic over the run's *N* days
  so far: a mean, or for P&L a sum. It is compared with the same statistic
  over every *N*-day window of the reference. Within range is between the 5th
  and 95th percentiles of those windows; the P&L band is the 1st to 99th. The
  live book starts flat, as no reference window does, so turnover and gross
  exposure leave out the run's first `holding_days` sessions.
- **Live measures.** Turnover, gross exposure and net return from the ledger,
  the record. Signal, expected move, slope and IC from the frozen strategy's
  panels rebuilt on the latest daily snapshot's tables, the same code the
  reference uses; the decision check below shows where those panels differ
  from what the ledger recorded.
- **Market and sector exposure.** Per dollar of gross held into each day, so
  a book still filling reads as the book it holds, and with no ramp-up: the
  model beta and sector exposure of the holdings (Model A's betas on their
  fill day), the volatility of the return those exposures explain, split into
  market and sector parts, beside the book's own return before trading costs,
  and the correlation and regression beta of that return on the market ETF's
  open-to-open return (`exposure_measures`). The reference path's books are
  measured the same way.
- **Revisions.** Every daily snapshot's bars against the snapshot before it,
  over the dates both hold, both read with today's rules so that only the
  source's revisions show, listed by ticker and counted by date; and every
  ledger day's decision rebuilt from the latest snapshot against the decision
  the ledger recorded. A difference in the second is a decision the source's
  revisions would have changed.
- **Operations.** Runs by status from `data/paper/runs.jsonl`, the runs that
  failed, refused or stopped short, failed backups, the runs' median and
  longest duration and highest peak memory, sessions due and not yet
  in the ledger, held names without a return, and tickers the source failed to
  return.

The report reads the ledger, never writes it, and takes the daily job's lock so
it never reads tables the job is rebuilding. Like the job, it refuses first if
the config is not the frozen one (`statarb.paper.frozen`), or a config overlay
is set: it rebuilds the strategy from config, so another config would compare
the run with a different strategy.
"""

from __future__ import annotations

import argparse
import datetime as dt
import itertools
import json
import math
import sys
import warnings
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from statarb.backtest import experiments
from statarb.backtest.engine import TRADING_DAYS
from statarb.config import load_config, raw_store, repo_root, resolve_path
from statarb.data import cache
from statarb.data.alpaca import RuleError, Rules
from statarb.data.build import price_rules
from statarb.data.schema import DATE, PRICE_COLUMNS, TICKER
from statarb.data.snapshot import PriceSnapshot
from statarb.models.ic import daily_rank_ic
from statarb.models.run import PortfolioLab, path_outcome, rule_variant
from statarb.paper import daily, frozen, ledger, reproduce
from statarb.paper import sessions as sessions_
from statarb.paper.config import load_paper_config
from statarb.paper.day import Panels, Strategy, backtest_result, strategy_panels

WINDOW = (5.0, 95.0)                      # percentiles of the reference windows: within range
BAND = (1.0, 99.0)                        # the wide band for P&L
BAR_FIELDS = (*PRICE_COLUMNS, "volume", "cash", "split_ratio")
SHOWN = 20                                # rows listed in the report's longer tables


# Daily measures ------------------------------------------------------------------------------------


def book_measures(frame: pd.DataFrame) -> pd.DataFrame:
    """Turnover, gross exposure and net return per day, per dollar of capital, from ledger rows.

    As the backtest measures them (`statarb.backtest.cost_run.per_capital`):
    gross exposure is what was held into the day, or what was traded into on a
    day that starts flat.
    """
    g = frame.groupby(DATE, sort=True)
    held = g["held"].apply(lambda x: float(np.abs(x).sum()))
    after = g["holding"].apply(lambda x: float(np.abs(x).sum()))
    first = g.first()
    costs = first["cost_spread"] + first["cost_impact"] + first["cost_commission"]
    return pd.DataFrame(
        {
            "turnover": g["trade"].apply(lambda x: float(np.abs(x).sum())),
            "exposure": held.where(held > 0, after),
            "net": g["pnl"].sum() - g["borrow"].sum() - costs,
        }
    )


def signal_measures(dates: pd.DatetimeIndex, signal: np.ndarray, move: np.ndarray, slopes: np.ndarray, residual: np.ndarray, members: np.ndarray) -> pd.DataFrame:
    """Per date: the cross-sectional spread of the signal and the expected move over members, the slope, and the IC.

    The IC on *d* is the rank correlation across members of the signal on *d*
    with the residual on *d*+1, so the last date has none.
    """
    sig = np.where(members & np.isfinite(signal), signal, np.nan)
    mv = np.where(members & np.isfinite(move), move, np.nan)
    with warnings.catch_warnings():                    # an all-NaN row has no spread: NaN is the answer
        warnings.simplefilter("ignore", RuntimeWarning)
        signal_sd = np.nanstd(sig, axis=1, ddof=1)
        move_sd = np.nanstd(mv, axis=1, ddof=1)
    T, N = signal.shape
    ic = pd.Series(np.nan, index=range(T))
    if T > 1:
        day = np.repeat(np.arange(T - 1), N)
        found = daily_rank_ic(day, sig[:-1].ravel(), residual[1:].ravel())
        ic.loc[found.index] = found.to_numpy()
    return pd.DataFrame({"signal_sd": signal_sd, "forecast_sd": move_sd, "slope": slopes, "ic": ic.to_numpy()}, index=dates)


def panel_measures(p: Panels) -> pd.DataFrame:
    """`signal_measures` on every date of a strategy's panels."""
    t = p.plab.lab.tables
    return signal_measures(t.dates, p.signal, p.move[:, : len(t.stocks)], p.slopes, t.residual.to_numpy(), t.members)


# Comparison with the reference ---------------------------------------------------------------------


@dataclass(frozen=True)
class Measure:
    key: str
    label: str
    source: str                   # "book" (ledger), "signal" (panels) or "exposure" (`exposure_measures`)
    stat: str                     # over the days: "mean", "sum", "volatility", or with the market's return "correlation" or "beta"
    band: tuple[float, float]
    ramp_up: bool                 # leave out the run's first holding_days sessions
    group: str                    # what the acceptance criterion it answers to calls it
    column: str = ""              # the daily series it reads, where that is not `key`

    @property
    def series(self) -> str:
        return self.column or self.key


MEASURES: tuple[Measure, ...] = (
    Measure("turnover", "turnover, fraction of capital a day", "book", "mean", WINDOW, True, "turnover"),
    Measure("exposure", "gross exposure, fraction of capital", "book", "mean", WINDOW, True, "book"),
    Measure("signal_sd", "signal, cross-sectional standard deviation", "signal", "mean", WINDOW, False, "signal"),
    Measure("forecast_sd", "expected move, cross-sectional standard deviation", "signal", "mean", WINDOW, False, "signal"),
    Measure("ic", "IC, signal on d against the residual on d+1", "signal", "mean", WINDOW, False, "IC"),
    Measure("slope", "calibration slope", "signal", "mean", WINDOW, False, "slope"),
    Measure("negative", "share of days with a negative slope", "signal", "mean", WINDOW, False, "slope"),
    Measure("net", "net return on capital, summed", "book", "sum", BAND, False, "P&L"),
)


# Market and sector exposure, every one per dollar of gross held and with no ramp-up (`exposure_measures`).
EXPOSURE_MEASURES: tuple[Measure, ...] = (
    Measure("model_beta", "model beta, per dollar of gross", "exposure", "mean", WINDOW, False, "exposure"),
    Measure("sector_abs", "sector exposure, sum of absolute values per dollar of gross", "exposure", "mean", WINDOW, False, "exposure"),
    Measure("sector_max", "largest absolute sector exposure, per dollar of gross", "exposure", "mean", WINDOW, False, "exposure"),
    Measure("fitted_vol", "fitted return, volatility per dollar of gross", "exposure", "volatility", WINDOW, False, "exposure", "fitted"),
    Measure("fitted_market_vol", "fitted return's market part, volatility per dollar of gross", "exposure", "volatility", WINDOW, False,
            "exposure", "fitted_market"),
    Measure("fitted_sector_vol", "fitted return's sector part, volatility per dollar of gross", "exposure", "volatility", WINDOW, False,
            "exposure", "fitted_sector"),
    Measure("held_vol", "return before trading costs, volatility per dollar of gross", "exposure", "volatility", WINDOW, False, "exposure",
            "held_return"),
    Measure("correlation", "correlation of the return before trading costs with the market ETF's", "exposure", "correlation", WINDOW,
            False, "exposure", "held_return"),
    Measure("realised_beta", "realised beta of the return before trading costs per dollar of gross on the market ETF's", "exposure", "beta",
            WINDOW, False, "exposure", "held_return"),
)

CALIBRATED = ("forecast_sd", "slope", "negative")   # what a strategy with no calibration, as momentum's, has none of
PAIRED = ("correlation", "beta")                    # statistics of a series with the market ETF's return


def measures_for(strategy: Strategy) -> tuple[Measure, ...]:
    """Every measure for a calibrated strategy; a momentum strategy's days have no expected move and no slope."""
    core = MEASURES if strategy.momentum is None else tuple(m for m in MEASURES if m.key not in CALIBRATED)
    return core + EXPOSURE_MEASURES


@dataclass(frozen=True)
class Comparison:
    measure: Measure
    live: float
    days: int
    low: float
    high: float
    percentile: float             # share of reference windows below the live value, in per cent
    windows: int

    @property
    def verdict(self) -> str:
        if self.days == 0 or not np.isfinite(self.live) or self.windows == 0:
            return "no data"
        if self.live < self.low:
            return "below"
        if self.live > self.high:
            return "above"
        return "within"


def statistic(values: pd.Series | pd.DataFrame, stat: str) -> float:
    """`stat` over days that all have a value: a series, or for a paired statistic a frame of the series and the market's return.

    A volatility is annualised; a beta is the regression slope of the series on
    the market's return.
    """
    if stat == "sum":
        return float(values.sum())
    if stat == "mean":
        return float(values.mean())
    if stat == "volatility":
        return float(values.std(ddof=1) * math.sqrt(TRADING_DAYS))
    y, x = values.iloc[:, 0], values.iloc[:, 1]
    if stat == "correlation":
        return float(y.corr(x))
    if stat == "beta":
        return float(y.cov(x) / x.var(ddof=1))
    raise ValueError(f"unknown statistic {stat!r}")


def windows(reference: pd.Series | pd.DataFrame, n: int, stat: str) -> np.ndarray:
    """The statistic over every n-day window of the reference's days that have a value, as `statistic` computes it."""
    values = reference.dropna()
    if n <= 0 or len(values) < n:
        return np.array([])
    if stat in PAIRED:
        y, x = values.iloc[:, 0], values.iloc[:, 1]
        rolled = y.rolling(n).corr(x) if stat == "correlation" else y.rolling(n).cov(x) / x.rolling(n).var(ddof=1)
    elif stat == "volatility":
        rolled = values.rolling(n).std(ddof=1) * math.sqrt(TRADING_DAYS)
    else:
        rolled = values.rolling(n).sum() if stat == "sum" else values.rolling(n).mean()
    w = rolled.to_numpy(dtype="float64")
    return w[np.isfinite(w)]


def beta_error(values: pd.DataFrame) -> float:
    """The standard error of `statistic(values, "beta")`, the slope of an ordinary least-squares fit with an intercept."""
    v = values.dropna()
    n = len(v)
    if n < 3:
        return float("nan")
    y, x = v.iloc[:, 0].to_numpy(), v.iloc[:, 1].to_numpy()
    dx = x - x.mean()
    sxx = float(dx @ dx)
    if sxx == 0:
        return float("nan")
    slope = float(dx @ (y - y.mean())) / sxx
    resid = y - y.mean() - slope * dx
    return math.sqrt(float(resid @ resid) / (n - 2) / sxx)


def compare(measure: Measure, live: pd.Series | pd.DataFrame, reference: pd.Series | pd.DataFrame) -> Comparison:
    values = live.dropna()
    n = len(values)
    live_stat = statistic(values, measure.stat) if n else float("nan")
    w = windows(reference, n, measure.stat)
    if len(w) == 0:
        return Comparison(measure, live_stat, n, float("nan"), float("nan"), float("nan"), 0)
    low, high = np.percentile(w, measure.band)
    return Comparison(measure, live_stat, n, float(low), float(high), float((w < live_stat).mean() * 100), len(w))


def with_negative(frame: pd.DataFrame) -> pd.DataFrame:
    """Add the negative-slope indicator, NaN where the slope is."""
    return frame.assign(negative=(frame["slope"] < 0).astype("float64").where(frame["slope"].notna()))


def comparisons(live_book: pd.DataFrame, live_signal: pd.DataFrame, ref_book: pd.DataFrame, ref_signal: pd.DataFrame, ramp_up: int,
                measures: tuple[Measure, ...] = MEASURES, live_exposure: pd.DataFrame | None = None,
                ref_exposure: pd.DataFrame | None = None) -> list[Comparison]:
    """Each measure's live statistic against the reference's windows; an exposure measure needs both exposure frames."""
    frames = {
        "book": (live_book, ref_book),
        "signal": (with_negative(live_signal), with_negative(ref_signal)),
        "exposure": (live_exposure, ref_exposure),
    }
    out = []
    for m in measures:
        live_frame, ref_frame = frames[m.source]
        columns = [m.series, "market"] if m.stat in PAIRED else m.series
        live, ref = live_frame[columns], ref_frame[columns]
        out.append(compare(m, live.iloc[ramp_up:] if m.ramp_up else live, ref))
    return out


def band_by_day(reference: pd.Series, days: int, band: tuple[float, float]) -> pd.DataFrame:
    """For k = 1 to `days`: the band's percentiles of the reference's k-day sums, for the P&L chart."""
    rows = []
    for k in range(1, days + 1):
        w = windows(reference, k, "sum")
        rows.append(np.percentile(w, band) if len(w) else [np.nan, np.nan])
    return pd.DataFrame(rows, columns=["low", "high"], index=range(1, days + 1))


# Market and sector exposure -----------------------------------------------------------------------


def exposure_measures(dates: pd.DatetimeIndex, held: np.ndarray, beta_market: np.ndarray, beta_sector: np.ndarray, etf_index: np.ndarray,
                      etf_returns: np.ndarray, market: np.ndarray, held_return: np.ndarray, gross: np.ndarray | None = None) -> pd.DataFrame:
    """Per day, per dollar of gross held into it: the book's Model A exposures, the return they earn and the book's own.

    `held` (days x names) is the book carried into each day, per unit of
    capital. `beta_market`, `beta_sector` and `etf_index` (days x names) are
    each name's Model A betas and sector ETF, a column of `etf_returns` or -1
    for none, as they stood when the book was filled. `etf_returns` (days x
    sector ETFs) and `market` (days) are the ETFs' returns over each day, and
    `held_return` (days) the book's P&L less borrow per unit of capital: its
    return before trading costs, so the cost of filling a book from flat, large
    per dollar of a small gross, is not read as a move. `gross` is the book's
    gross where `held` leaves out names, the sum of `held`'s absolute values
    by default.

    - `model_beta`: the holdings times their market betas. A missing beta counts
      as zero, as phase 4 counts it (`statarb.portfolio.run.exposures`).
    - `sector_abs` and `sector_max`: the book's exposure to each sector factor,
      the holdings times their sector betas summed by ETF; the sum of the
      absolute values and the largest.
    - `fitted_market`, `fitted_sector` and `fitted`: the model beta times the
      market's return, each sector exposure times its ETF's return less the
      market's, and their sum.
    - `held_return`: the return before trading costs. `gross` and `market` are
      as given.

    Every measure but `gross` and `market` is NaN on a day held flat.
    """
    held = np.asarray(held, dtype="float64")
    gross = np.abs(held).sum(axis=1) if gross is None else np.asarray(gross, dtype="float64")
    per = np.divide(1.0, gross, out=np.full(len(gross), np.nan), where=gross > 0)
    beta = np.nansum(held * beta_market, axis=1)
    loading = np.nan_to_num(held * beta_sector)
    k = etf_returns.shape[1]
    sectors = np.stack([np.where(etf_index == j, loading, 0.0).sum(axis=1) for j in range(k)], axis=1) if k else np.zeros((len(held), 0))
    factor = etf_returns - market[:, None]
    fitted_market = beta * market
    fitted_sector = np.where(sectors != 0, sectors * factor, 0.0).sum(axis=1)    # an ETF with no return matters only where held
    size = np.abs(sectors)
    return pd.DataFrame(
        {
            "gross": gross,
            "model_beta": beta * per,
            "sector_abs": size.sum(axis=1) * per,
            "sector_max": (size.max(axis=1) if k else np.zeros(len(held))) * per,
            "fitted_market": fitted_market * per,
            "fitted_sector": fitted_sector * per,
            "fitted": (fitted_market + fitted_sector) * per,
            "held_return": np.asarray(held_return, dtype="float64") * per,
            "market": market,
        },
        index=dates,
    )


def held_exposures(plab: PortfolioLab, positions: np.ndarray, held: np.ndarray, held_return: np.ndarray, gross: np.ndarray | None = None) -> pd.DataFrame:
    """`exposure_measures` for books held into the lab's dates at `positions`: `held` (days x grid tickers), `held_return` per unit of capital.

    A book held into a grid time was filled at the grid time before, and its
    names' betas are that date's row, from a window that ends the day before.
    The returns are the grid's: open to open on the open grid both runs fill on.
    A sector ETF held has a market beta of 1 and an exposure of 1 to its own
    sector factor, the market ETF a market beta of 1, as Model A defines the
    factors.
    """
    tables = plab.lab.tables
    grid = getattr(plab.lab.grids, plab.kind)
    col = {t: j for j, t in enumerate(grid.tickers)}
    etfs = tables.hedges[:-1]
    order = [col[t] for t in (*tables.stocks, *etfs, tables.market)]
    positions = np.asarray(positions)
    filled = np.maximum(positions - 1, 0)       # a book held into the first date is flat
    days, e = len(positions), len(etfs)
    beta_market = np.hstack([tables.beta_market.to_numpy()[filled], np.ones((days, e + 1))])
    beta_sector = np.hstack([plab.beta_sector[filled], np.ones((days, e)), np.full((days, 1), np.nan)])
    etf_index = np.hstack([plab.etf_index[filled], np.tile(np.arange(e), (days, 1)), np.full((days, 1), -1)])
    returns = grid.returns[positions]
    return exposure_measures(tables.dates[positions], np.asarray(held)[:, order], beta_market, beta_sector, etf_index,
                             returns[:, [col[t] for t in etfs]], returns[:, col[tables.market]], held_return, gross)


def live_exposures(frame: pd.DataFrame, panels: Panels) -> pd.DataFrame:
    """`held_exposures` of a ledger's books on the panels' tables, with `unmatched`: held names the tables lack.

    The return before trading costs and the gross are the ledger's own, over
    every name it held. A held name with no column in the tables, such as one
    the latest snapshot failed to return, counts in the gross with no beta, as
    a missing beta counts.
    """
    days = pd.DatetimeIndex(sorted(frame[DATE].unique()))
    tickers = list(getattr(panels.plab.lab.grids, panels.plab.kind).tickers)
    wide = frame.pivot(index=DATE, columns=TICKER, values="held").reindex(index=days).fillna(0.0)
    known = set(tickers)
    unmatched = (wide.drop(columns=[t for t in wide.columns if t in known]) != 0).sum(axis=1)
    positions = panels.dates.get_indexer(days)
    if (positions < 0).any():
        raise ValueError(f"ledger days missing from the tables: {list(days[positions < 0].date)}")
    g = frame.groupby(DATE, sort=True)
    held_return = (g["pnl"].sum() - g["borrow"].sum()).reindex(days).to_numpy()
    out = held_exposures(panels.plab, positions, wide.reindex(columns=tickers, fill_value=0.0).to_numpy(), held_return,
                         np.abs(wide.to_numpy()).sum(axis=1))
    return out.assign(unmatched=unmatched.to_numpy())


# Revisions -----------------------------------------------------------------------------------------

BAR_CHANGE_COLUMNS = [TICKER, DATE, *BAR_FIELDS, "price_change", "split"]
CHANGE_COLUMNS = [TICKER, "rows", "fields", "first", "last", "max_price_change", "split"]
COUNTED_FIELDS = (*PRICE_COLUMNS, "volume")   # the fields the changes by date count
DATE_CHANGE_COLUMNS = [DATE, "rows", *COUNTED_FIELDS]


def bar_changes(old: Path, new: Path, rules: Rules | None = None) -> pd.DataFrame:
    """Each bar of `new` that differs from `old`'s on the dates both hold: one row per ticker and date.

    Each of `BAR_FIELDS` is whether that field differs, and `price_change` the
    bar's largest relative change in a price. Raw snapshots are both read with
    today's rules, so a difference is the source's revision, not a change of
    rule. A ticker that fails a rule in either is left out; `source_failures`
    lists it. `split` marks a ticker with a new split in `new` after `old`
    ends. The snapshots hold raw bars, so a new split is a split ratio on its
    ex-date and changes no earlier bar; `split` says the ticker's price basis
    changed after `old`. `changes_by_ticker` and `changes_by_date` group the
    rows.
    """
    a_snap, b_snap = PriceSnapshot.open(old), PriceSnapshot.open(new)
    end = pd.Timestamp(a_snap.manifest.get("end_exclusive"))
    parts = []
    for ticker in sorted(set(a_snap.tickers()) & set(b_snap.tickers())):
        try:
            a, b = a_snap.bars(ticker, rules), b_snap.bars(ticker, rules)
        except RuleError:
            continue
        both = a.merge(b, on=DATE, suffixes=("_old", "_new"))
        diffs = {}
        for f in BAR_FIELDS:
            x, y = both[f"{f}_old"].to_numpy(), both[f"{f}_new"].to_numpy()
            diffs[f] = ~((x == y) | (np.isnan(x) & np.isnan(y)))
        changed = np.logical_or.reduce(list(diffs.values()))
        if not changed.any():
            continue
        x = both.loc[changed, [f"{f}_old" for f in PRICE_COLUMNS]].to_numpy()
        y = both.loc[changed, [f"{f}_new" for f in PRICE_COLUMNS]].to_numpy()
        with np.errstate(divide="ignore", invalid="ignore"):
            rel = np.abs(y - x) / np.abs(x)
        later = b.loc[b[DATE] >= end, "split_ratio"]
        parts.append(
            pd.DataFrame(
                {
                    TICKER: ticker,
                    DATE: both.loc[changed, DATE].to_numpy(),
                    **{f: diff[changed] for f, diff in diffs.items()},
                    "price_change": np.fmax.reduce(rel, axis=1),       # ignores a missing price, NaN if all are
                    "split": bool(((later != 1) & later.notna()).any()),
                }
            )
        )
    return pd.concat(parts, ignore_index=True) if parts else pd.DataFrame(columns=BAR_CHANGE_COLUMNS)


def changes_by_ticker(bars: pd.DataFrame) -> pd.DataFrame:
    """`bar_changes`' rows as one row per ticker: how many bars changed, in which fields and between which dates."""
    rows = []
    for ticker, g in bars.groupby(TICKER, sort=True):
        price_change = g["price_change"].to_numpy(dtype="float64")
        rows.append(
            {
                TICKER: ticker,
                "rows": len(g),
                "fields": ", ".join(f for f in BAR_FIELDS if g[f].any()),
                "first": g[DATE].min(),
                "last": g[DATE].max(),
                "max_price_change": float(np.nanmax(price_change)) if np.isfinite(price_change).any() else float("nan"),
                "split": bool(g["split"].any()),
            }
        )
    return pd.DataFrame(rows, columns=CHANGE_COLUMNS)


def changes_by_date(bars: pd.DataFrame) -> pd.DataFrame:
    """`bar_changes`' rows as one row per date: how many bars changed, and how many of them in each counted field.

    A rewrite of a whole date is one row. A bar that changes only its cash or
    split ratio is in `rows` and in none of the counts.
    """
    rows = [{DATE: date, "rows": len(g), **{f: int(g[f].sum()) for f in COUNTED_FIELDS}} for date, g in bars.groupby(DATE, sort=True)]
    return pd.DataFrame(rows, columns=DATE_CHANGE_COLUMNS)


def snapshot_pairs(raw_root: Path, source: str, base: str) -> list[tuple[Path, Path]]:
    """Each complete price snapshot of `source` from `base` on, paired with the complete snapshot before it."""
    snaps = [p for p in cache.complete_snapshots(raw_root, source) if p.name >= base]
    return list(itertools.pairwise(snaps))


def decision_changes(frame: pd.DataFrame, panels: Panels) -> pd.DataFrame:
    """Per ledger day: names whose rebuilt decision (target or expected move) differs from the recorded one."""
    tickers = panels.plab.lab.tables.tickers
    pos = pd.Series(np.arange(len(panels.dates)), index=panels.dates)
    rows = []
    for date, day in frame.groupby(DATE, sort=True):
        s = int(pos[date])
        rebuilt = pd.DataFrame({TICKER: tickers, "target_now": panels.targets[s], "move_now": panels.move[s]})
        both = day[[TICKER, "target", "expected_move"]].merge(rebuilt, on=TICKER, how="left")
        out = {"date": date}
        for rec, now, name in (("target", "target_now", "target"), ("expected_move", "move_now", "move")):
            x, y = both[rec].to_numpy(), both[now].to_numpy()
            diff = ~((x == y) | (np.isnan(x) & np.isnan(y)))
            out[f"{name}_names"] = int(diff.sum())
            gap = np.abs(np.nan_to_num(x) - np.nan_to_num(y))
            out[f"{name}_max"] = float(gap[diff].max()) if diff.any() else 0.0
        rows.append(out)
    return pd.DataFrame(rows, columns=["date", "target_names", "target_max", "move_names", "move_max"])


# Operations ----------------------------------------------------------------------------------------


def run_summary(runs: list[dict[str, Any]]) -> dict[str, Any]:
    by_status: dict[str, int] = {}
    for r in runs:
        by_status[r["status"]] = by_status.get(r["status"], 0) + 1
    trouble = [r for r in runs if r["status"] not in ("done", "nothing due")]
    backups = [r for r in runs if (r.get("backup") or "").startswith("failed")]
    timed = [r for r in runs if r.get("duration_seconds") is not None]   # runs logged before these were recorded have neither
    return {
        "runs": len(runs), "by_status": by_status, "trouble": trouble, "backup_failures": backups,
        "timed": len(timed),
        "median_seconds": float(np.median([r["duration_seconds"] for r in timed])) if timed else None,
        "longest": max(timed, key=lambda r: r["duration_seconds"]) if timed else None,
        "peak": max(timed, key=lambda r: r["peak_memory_mb"]) if timed else None,
    }


def source_failures(snapshots: list[str], raw_root: Path, source: str, rules: Rules | None = None) -> dict[str, list[str]]:
    """Tickers each snapshot used by the ledger gave no bars for: failed downloads, and failed rules under today's rules."""
    out = {}
    for name in snapshots:
        path = raw_root / source / name
        if cache.is_complete(path):
            snap = PriceSnapshot.open(path)
            _, failed_rules = snap.read_all(rules)
            failed = sorted(set(snap.manifest.get("failed", {})) | set(failed_rules))
            if failed:
                out[name] = failed
    return out


# The report ----------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Drift:
    last: pd.Timestamp
    first: pd.Timestamp
    entry: str                                  # config id of the reference path's log entry
    reference_span: tuple[pd.Timestamp, pd.Timestamp]
    comparisons: list[Comparison]
    live_book: pd.DataFrame
    live_signal: pd.DataFrame
    ref_book: pd.DataFrame
    ref_signal: pd.DataFrame
    pnl_band: pd.DataFrame
    slope_band: tuple[float, float] | None      # None for a strategy with no slope
    bars: list[tuple[str, str, pd.DataFrame]] | None   # (old, new, changed bars); None where the reversal run's report has them
    decisions: pd.DataFrame
    runs: dict[str, Any]
    lagging: list[pd.Timestamp]
    missing_returns: pd.Series
    source_failed: dict[str, list[str]] | None  # None where the reversal run's report has them
    config_hashes: list[str]
    dirty_days: list[pd.Timestamp]
    snapshot: str                               # the daily snapshot the live panels were rebuilt on
    ramp_up: int
    run: str = "forward run"                    # what the heading calls the run
    command: str = "uv run python -m statarb.paper.drift"
    snapshots_apart: pd.DataFrame | None = None   # momentum: ledger days not read from the reversal ledger's snapshot
    live_exposure: pd.DataFrame | None = None     # `exposure_measures` of the ledger's books, and of the reference path's
    ref_exposure: pd.DataFrame | None = None

    @property
    def calibrated(self) -> bool:
        """Whether the strategy has an expected move and a slope to report."""
        return any(c.measure.key in CALIBRATED for c in self.comparisons)


def ramp_up(panels: Panels, strategy: Strategy) -> int:
    """Sessions the turnover and exposure comparisons leave out while the book fills from flat.

    A momentum book holds `holding_days` slices, each decided at a close and
    filled at the next open, so it is held whole into the day after the last
    slice fills: it leaves out one session more than it holds slices. The
    reversal run's report leaves out its rule variant's holding period, as it
    always has.
    """
    if strategy.momentum is not None:
        return strategy.momentum.holding_days + 1
    return rule_variant(panels.plab, strategy.forecast).holding_days


def against_reference(frame: pd.DataFrame, panels: Panels, ref: Panels, strategy: Strategy, ramp_up: int) -> dict[str, Any]:
    """The `Drift` fields that compare a ledger and its rebuilt panels with the reference path's panels."""
    days = sorted(frame[DATE].unique())
    ref_signal = panel_measures(ref).iloc[ref.start :]
    result = backtest_result(ref, strategy)           # once: the optimiser's path takes minutes
    ref_book = path_outcome(ref.plab, strategy.forecast, strategy.rule, strategy.kappa, strategy.book_size, result).daily[["turnover", "exposure", "net"]]
    prev = np.vstack([np.zeros((1, result.holdings.shape[1])), result.holdings[:-1]])
    at = ref.dates.get_indexer(ref_book.index)
    if (at < 0).any():
        raise ValueError("the reference path has days its panels lack")
    ref_exposure = held_exposures(ref.plab, at, prev[at], result.pnl.sum(axis=1)[at] - result.borrow[at])
    live_signal = panel_measures(panels).loc[days]
    live_book = book_measures(frame)
    live_exposure = live_exposures(frame, panels)
    dates = ref.dates
    return {
        "reference_span": (dates[ref.start], dates[-1]),
        "comparisons": comparisons(live_book, live_signal, ref_book, ref_signal, ramp_up, measures_for(strategy), live_exposure, ref_exposure),
        "live_book": live_book,
        "live_signal": live_signal,
        "ref_book": ref_book,
        "ref_signal": ref_signal,
        "live_exposure": live_exposure,
        "ref_exposure": ref_exposure,
        "pnl_band": band_by_day(ref_book["net"], len(days), BAND),
        "decisions": decision_changes(frame, panels),
    }


def operations(frame: pd.DataFrame, runs: Path, calendar: str, first: pd.Timestamp, run_time: dt.time, now: dt.datetime) -> dict[str, Any]:
    """The `Drift` fields from the run log and the ledger's own columns."""
    last = pd.Timestamp(frame[DATE].max())
    sessions = sessions_.market_sessions(calendar, first, pd.Timestamp(sessions_.run_day(now, run_time)))
    per_day = frame.groupby(DATE).first()
    return {
        "runs": run_summary(experiments.read(runs)),
        "lagging": list(sessions_.due(sessions, now, first, last, run_time)),
        "missing_returns": per_day["missing_returns"].loc[lambda s: s > 0],
        "config_hashes": sorted(per_day["config_hash"].unique()),
        "dirty_days": list(per_day.index[per_day["git_dirty"].astype(bool)]),
    }


def read_ledger(root: Path) -> pd.DataFrame:
    days = ledger.dates(root)
    return pd.concat([ledger.read_day(root, d) for d in days], ignore_index=True) if days else pd.DataFrame()


def latest_tables(paper: Path) -> tuple[str, dict[str, pd.DataFrame]]:
    """The daily job's tables for the snapshot in use: the latest complete one in `data/paper/processed/`."""
    processed = paper / daily.PROCESSED
    done = sorted(p for p in processed.iterdir() if (p / daily.COMPLETE).exists()) if processed.exists() else []
    if not done:
        raise FileNotFoundError(f"no complete tables in {processed}: run the daily job first")
    return done[-1].name, daily.read_tables(done[-1])


def reference_tables(root: Path) -> dict[str, pd.DataFrame]:
    """The reproduction check's reference tables, built if no daily run has left them."""
    path, digest = reproduce.reference(root)
    if not (path / daily.COMPLETE).exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        daily.build_tables(root, path.name, digest, path)
    return daily.read_tables(path)


def drift(root: Path, now: dt.datetime) -> Drift | None:
    """Everything the report shows, or None if the ledger has no day yet."""
    cfg = load_config("data", root)
    paper = resolve_path(cfg["paths"]["paper"], root)
    raw_root = raw_store(cfg["paths"]["raw"], root)
    frame = read_ledger(paper / daily.LEDGER)
    if frame.empty:
        return None
    source = cfg["source"]["name"]
    rules = price_rules(source, root)
    pc = load_paper_config(root)
    first = pc.run.first
    last = pd.Timestamp(frame[DATE].max())
    strategy = frozen.load_strategy(root)

    # Reference: the frozen path over development on the reference tables.
    entry = reproduce.frozen_entry(root)
    ref = reproduce.frozen_panels(reference_tables(root), strategy, entry)

    # Live: the ledger, and the panels rebuilt on the latest daily snapshot.
    snapshot, tables = latest_tables(paper)
    panels = strategy_panels(tables, last, first, strategy)
    compared = against_reference(frame, panels, ref, strategy, ramp_up(panels, strategy))
    per_day = frame.groupby(DATE).first()
    return Drift(
        last=last,
        first=first,
        entry=entry["config_id"],
        **compared,
        slope_band=tuple(float(x) for x in np.nanpercentile(compared["ref_signal"]["slope"], WINDOW)),
        bars=[(a.name, b.name, bar_changes(a, b, rules)) for a, b in snapshot_pairs(raw_root, source, cfg["source"]["snapshot"])],
        source_failed=source_failures(sorted(per_day["snapshot"].unique()), raw_root, source, rules),
        **operations(frame, paper / daily.RUNS, pc.run.calendar, first, pc.run.run_time, now),
        snapshot=snapshot,
        ramp_up=ramp_up(panels, strategy),
    )


def main(argv: list[str] | None = None) -> int:
    from statarb.paper.report import write_drift_report

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--now", help="report as of this time (ISO 8601 with an offset), for the sessions still due")
    args = parser.parse_args(argv)
    now = dt.datetime.fromisoformat(args.now) if args.now else dt.datetime.now(dt.UTC)
    root = repo_root()
    frozen.require(root)                  # before anything is read or written, as the daily job does
    cfg = load_config("data", root)
    paper = resolve_path(cfg["paths"]["paper"], root)
    with daily.locked(paper / daily.LOCK):
        result = drift(root, now)
    if result is None:
        print(json.dumps({"status": "nothing to report", "message": "the ledger has no day yet"}))
        return 0
    out = resolve_path(cfg["paths"]["reports"], root) / daily.DRIFT
    path = write_drift_report(result, out)
    outside = [c.measure.key for c in result.comparisons if c.verdict in ("below", "above")]
    print(json.dumps({"status": "written", "report": str(path.relative_to(root)), "outside": outside}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
