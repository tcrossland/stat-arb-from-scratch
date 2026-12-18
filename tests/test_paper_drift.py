"""Phase 6 weekly drift report: its measures, comparisons, revision checks and report, on synthetic data."""

from __future__ import annotations

import dataclasses
import json

import numpy as np
import pandas as pd
import pytest

from helpers import MARKET_CAL, em_dash_breaches
from runner_helpers import market_long, market_settings
from statarb.config import OVERLAY_ENV, repo_root
from statarb.data import cache
from statarb.io import write_parquet
from statarb.paper import drift, ledger, report
from statarb.paper.config import TRAILING
from statarb.paper.day import (
    backtest_path,
    backtest_result,
    ledger_day,
    session_inputs,
    strategy_of,
    strategy_panels,
)
from statarb.paper.frozen import FrozenConfigError
from statarb.paper.report import write_drift_report
from test_paper_day import META, first_session

DAYS = 12


@pytest.fixture(scope="module")
def run(tmp_path_factory):
    """The no-trade zone run for DAYS sessions through the job's own functions, read back from the ledger on disk."""
    settings, long = market_settings(), market_long()
    strategy = strategy_of(settings, "baseline", "no-trade zone", TRAILING, 500_000)
    first = first_session(settings, long, strategy)
    root = tmp_path_factory.mktemp("ledger")
    carry = ledger.Carry.flat(())
    for date in MARKET_CAL[first : first + DAYS]:
        frame, _ = ledger_day(session_inputs(long, date, MARKET_CAL[first], strategy), carry, META)
        ledger.write_day(root, frame)
        carry = ledger.carry_of(frame)
    return long, strategy, MARKET_CAL[first], MARKET_CAL[first + DAYS - 1], drift.read_ledger(root)


# Daily measures ------------------------------------------------------------------------------------


def test_book_measures_from_the_ledger_equal_the_backtest(run) -> None:
    """Turnover, exposure and net return per dollar of capital, as the backtest's path reports them."""
    long, strategy, first, last, frame = run
    path = backtest_path(strategy_panels(long, last, first, strategy), strategy).daily
    got = drift.book_measures(frame)
    assert list(got.index) == list(path.index)
    cols = ["turnover", "exposure", "net"]
    np.testing.assert_allclose(got[cols], path[cols], rtol=1e-12, atol=1e-15)
    assert got["turnover"].iloc[0] == 0 and got["exposure"].iloc[0] == 0      # the first decision fills at the next open
    assert (got["turnover"] > 0).sum() > 2


def test_signal_measures_pair_the_signal_on_d_with_the_residual_on_d_plus_1() -> None:
    rng = np.random.default_rng(0)
    T, N = 6, 30
    residual = rng.normal(size=(T, N))
    signal = np.vstack([residual[1:], rng.normal(size=(1, N))])          # tomorrow's residual: IC of 1
    members = np.ones((T, N), dtype=bool)
    members[:, :5] = False                                                 # non-members never count
    signal[:, :5] = -signal[:, :5] * 1e6
    dates = pd.bdate_range("2026-11-16", periods=T)
    m = drift.signal_measures(dates, signal, signal * 0.01, np.linspace(-1, 1, T), residual, members)
    np.testing.assert_allclose(m["ic"].iloc[:-1], 1.0)
    assert np.isnan(m["ic"].iloc[-1])
    np.testing.assert_allclose(m["signal_sd"], np.std(signal[:, 5:], axis=1, ddof=1))
    np.testing.assert_allclose(m["forecast_sd"], np.std(signal[:, 5:] * 0.01, axis=1, ddof=1))
    no_members = drift.signal_measures(dates, signal, signal, np.zeros(T), residual, np.zeros((T, N), dtype=bool))
    assert no_members[["signal_sd", "ic"]].isna().all().all()


# Comparison with the reference ---------------------------------------------------------------------


def _measure(stat="mean", band=drift.WINDOW, ramp_up=False):
    return drift.Measure("x", "x", "book", stat, band, ramp_up, "turnover")


def test_a_live_statistic_is_compared_with_windows_of_as_many_days() -> None:
    reference = pd.Series(np.arange(100, dtype="float64"))
    w = drift.windows(reference, 10, "mean")
    assert len(w) == 91 and w[0] == 4.5 and w[-1] == 94.5
    assert drift.windows(reference, 10, "sum")[0] == 45.0
    assert len(drift.windows(reference, 101, "mean")) == 0
    for live, verdict in ((50.0, "within"), (4.0, "below"), (99.0, "above")):
        c = drift.compare(_measure(), pd.Series([live] * 10), reference)
        assert c.verdict == verdict and c.days == 10 and c.windows == 91
    c = drift.compare(_measure(), pd.Series([50.0, np.nan]), reference)       # days without a value are not days
    assert c.days == 1 and c.windows == 100
    assert drift.compare(_measure(), pd.Series([], dtype="float64"), reference).verdict == "no data"


def test_the_pnl_band_is_wider_and_sums_the_days() -> None:
    rng = np.random.default_rng(1)
    reference = pd.Series(rng.normal(0, 0.01, 2000))
    live = pd.Series([0.004] * 20)
    wide = drift.compare(_measure("sum", drift.BAND), live, reference)
    narrow = drift.compare(_measure("sum", drift.WINDOW), live, reference)
    assert wide.live == pytest.approx(0.08)
    assert wide.low < narrow.low < narrow.high < wide.high
    assert narrow.verdict == "above" and wide.verdict == "within"
    band = drift.band_by_day(reference, 20, drift.BAND)
    assert list(band.index) == list(range(1, 21)) and (band["high"].diff().dropna() > 0).mean() > 0.8


def test_turnover_and_exposure_leave_out_the_ramp_up() -> None:
    days = pd.bdate_range("2026-11-16", periods=12)
    live_book = pd.DataFrame({"turnover": [5.0] * 2 + [0.2] * 10, "exposure": 0.6, "net": 0.0}, index=days)
    live_signal = pd.DataFrame({"signal_sd": 0.02, "forecast_sd": 0.001, "slope": 0.03, "ic": 0.01}, index=days)
    ref_days = pd.bdate_range("2016-07-11", periods=500)
    rng = np.random.default_rng(2)
    ref_book = pd.DataFrame(
        {"turnover": rng.normal(0.2, 0.01, 500), "exposure": rng.normal(0.6, 0.01, 500), "net": rng.normal(0, 0.001, 500)}, index=ref_days
    )
    ref_signal = pd.DataFrame(
        {
            "signal_sd": rng.normal(0.02, 0.001, 500),
            "forecast_sd": rng.normal(0.001, 1e-4, 500),
            "slope": rng.normal(0.03, 0.01, 500),
            "ic": rng.normal(0.01, 0.01, 500),
        },
        index=ref_days,
    )
    out = {c.measure.key: c for c in drift.comparisons(live_book, live_signal, ref_book, ref_signal, ramp_up=2)}
    assert out["turnover"].days == 10 and out["turnover"].verdict == "within"
    assert out["net"].days == 12 and out["slope"].days == 12
    assert out["negative"].live == 0.0
    with_ramp = {c.measure.key: c for c in drift.comparisons(live_book, live_signal, ref_book, ref_signal, ramp_up=0)}
    assert with_ramp["turnover"].verdict == "above"


# Market and sector exposure ------------------------------------------------------------------------

DAY2 = pd.bdate_range("2026-11-16", periods=2)
BETA_MARKET = np.array([[1.2, 0.8, 1.0, 0.5]] * 2)
BETA_SECTOR = np.array([[0.5, 1.0, 2.0, np.nan]] * 2)
ETF_INDEX = np.array([[0, 0, 1, -1]] * 2)                  # two names in the first sector ETF, one in the second, one in none


def _two_days(held_day: np.ndarray, etf_returns=((0.0, 0.0), (0.03, -0.02)), market=(0.0, 0.01), held_return=(0.0, 0.002),
              gross=None) -> pd.DataFrame:
    """A flat first day, then `held_day`."""
    held = np.vstack([np.zeros(4), held_day])
    return drift.exposure_measures(DAY2, held, BETA_MARKET, BETA_SECTOR, ETF_INDEX, np.array(etf_returns), np.array(market),
                                   np.array(held_return), gross)


def test_a_book_with_known_betas_gives_its_model_beta_and_sector_exposure_per_dollar_of_gross() -> None:
    book = np.array([0.3, -0.2, 0.1, -0.4])                # gross 1: beta 0.36 - 0.16 + 0.1 - 0.2; sectors -0.05 and 0.2
    one, two = _two_days(book), _two_days(2 * book)
    assert one.iloc[0, 1:-1].isna().all() and one["gross"].iloc[0] == 0      # a day held flat has no exposure
    day = one.iloc[1]
    assert day["model_beta"] == pytest.approx(0.10) and day["sector_abs"] == pytest.approx(0.25) and day["sector_max"] == pytest.approx(0.2)
    pd.testing.assert_frame_equal(two.drop(columns=["gross", "held_return"]), one.drop(columns=["gross", "held_return"]))  # per dollar of gross
    assert two["gross"].iloc[1] == 2.0 and two["held_return"].iloc[1] == pytest.approx(0.001)
    wider = _two_days(book, gross=np.array([0.0, 2.0])).iloc[1]                # a gross that counts a name with no beta
    assert wider["model_beta"] == pytest.approx(0.05) and wider["sector_abs"] == pytest.approx(0.125)


def test_the_fitted_return_splits_into_its_market_and_sector_parts() -> None:
    day = _two_days(np.array([0.3, -0.2, 0.1, -0.4])).iloc[1]
    assert day["fitted_market"] == pytest.approx(0.10 * 0.01)                 # model beta times the market
    assert day["fitted_sector"] == pytest.approx(-0.05 * 0.02 + 0.2 * -0.03)   # each exposure times its ETF less the market
    assert day["fitted"] == pytest.approx(day["fitted_market"] + day["fitted_sector"])
    rng = np.random.default_rng(4)                                             # and name by name, as Model A fits each return
    held, etf, mkt = rng.normal(0, 0.1, (30, 4)), rng.normal(0, 0.01, (30, 2)), rng.normal(0, 0.01, 30)
    bm, bs, k = np.tile(BETA_MARKET[0], (30, 1)), np.tile(BETA_SECTOR[0], (30, 1)), np.tile(ETF_INDEX[0], (30, 1))
    got = drift.exposure_measures(pd.bdate_range("2026-01-01", periods=30), held, bm, bs, k, etf, mkt, np.zeros(30))
    factor = np.where(k >= 0, etf[np.arange(30)[:, None], np.maximum(k, 0)], 0.0) - np.where(k >= 0, mkt[:, None], 0.0)
    fitted = (held * (bm * mkt[:, None] + np.nan_to_num(bs) * factor)).sum(axis=1) / np.abs(held).sum(axis=1)
    np.testing.assert_allclose(got["fitted"], fitted, rtol=1e-12)


def test_a_net_return_proportional_to_the_market_gives_that_beta_per_dollar_of_gross() -> None:
    rng = np.random.default_rng(5)
    days = pd.bdate_range("2026-01-01", periods=40)
    market, gross = rng.normal(0, 0.01, 40), np.linspace(0.05, 1.0, 40)       # a book filling from almost flat
    held = np.zeros((40, 4))
    held[:, 0] = gross
    frame = drift.exposure_measures(days, held, np.tile(BETA_MARKET[0], (40, 1)), np.tile(BETA_SECTOR[0], (40, 1)),
                                    np.tile(ETF_INDEX[0], (40, 1)), np.zeros((40, 2)), market, 0.3 * market * gross)
    pair = frame[["held_return", "market"]]
    assert drift.statistic(pair, "beta") == pytest.approx(0.3) and drift.statistic(pair, "correlation") == pytest.approx(1.0)
    assert drift.beta_error(pair) == pytest.approx(0.0, abs=1e-12)
    per_capital = pd.DataFrame({"net": 0.3 * market * gross, "market": market})
    assert drift.statistic(per_capital, "beta") < 0.25                         # per dollar of capital, the filling book reads smaller
    np.testing.assert_allclose(drift.windows(pair, 10, "beta"), 0.3)
    np.testing.assert_allclose(drift.windows(pair, 10, "correlation"), 1.0)


def test_the_paired_and_volatility_statistics_match_their_windows_and_the_beta_has_its_error() -> None:
    rng = np.random.default_rng(6)
    x = rng.normal(0, 0.01, 200)
    frame = pd.DataFrame({"y": 0.5 * x + rng.normal(0, 0.01, 200), "x": x})
    for stat in ("beta", "correlation", "volatility"):
        values = frame if stat in drift.PAIRED else frame["y"]
        w = drift.windows(values, 30, stat)
        assert len(w) == 171 and w[0] == pytest.approx(drift.statistic(values.iloc[:30], stat))
    assert drift.statistic(frame["y"], "volatility") == pytest.approx(frame["y"].std() * np.sqrt(252))
    design = np.column_stack([np.ones(200), x])
    coef, rss, *_ = np.linalg.lstsq(design, frame["y"].to_numpy(), rcond=None)
    se = np.sqrt(rss[0] / 198 * np.linalg.inv(design.T @ design)[1, 1])
    assert drift.statistic(frame, "beta") == pytest.approx(coef[1]) and drift.beta_error(frame) == pytest.approx(se)
    gappy = frame.copy()
    gappy.loc[5, "x"] = np.nan                                                # a day without the market's return is not a day
    assert len(drift.windows(gappy, 30, "beta")) == 170


def test_the_ledgers_exposures_equal_the_backtests_and_an_etf_counts_as_model_a_defines_it(run) -> None:
    long, strategy, first, last, frame = run
    panels = strategy_panels(long, last, first, strategy)
    live = drift.live_exposures(frame, panels)
    result = backtest_result(panels, strategy)
    at = panels.dates.get_indexer(live.index)
    held = np.vstack([np.zeros((1, result.holdings.shape[1])), result.holdings[:-1]])[at]
    path = drift.held_exposures(panels.plab, at, held, result.pnl.sum(axis=1)[at] - result.borrow[at])
    pd.testing.assert_frame_equal(live.drop(columns="unmatched"), path, rtol=1e-12, atol=1e-15)
    assert (live["unmatched"] == 0).all()
    assert (live["model_beta"].notna() == (live["gross"] > 0)).all() and (live["gross"] > 0).sum() > DAYS // 2   # every day with a book
    book = drift.book_measures(frame)
    costs = frame.groupby("date")[["cost_spread", "cost_impact", "cost_commission"]].first().sum(axis=1)
    booked = live["gross"] > 0
    np.testing.assert_allclose((live["held_return"] * live["gross"])[booked], (book["net"] + costs)[booked], rtol=1e-12)   # before costs
    day = live.index[booked][2]
    extra = frame.loc[frame["date"] == day].iloc[[0]].assign(ticker="NOTINTABLES", held=0.25, pnl=0.0, borrow=0.0)
    gone = drift.live_exposures(pd.concat([frame, extra], ignore_index=True), panels)
    assert gone.loc[day, "unmatched"] == 1 and gone.loc[day, "gross"] == pytest.approx(live.loc[day, "gross"] + 0.25)
    assert gone.loc[day, "model_beta"] * gone.loc[day, "gross"] == pytest.approx(live.loc[day, "model_beta"] * live.loc[day, "gross"])
    tables, grid = panels.plab.lab.tables, panels.plab.lab.grids.open
    col = {t: j for j, t in enumerate(grid.tickers)}
    etf = tables.hedges[0]
    only = np.zeros((len(at), len(grid.tickers)))
    only[:, col[tables.market]], only[:, col[etf]] = 1.0, -1.0           # long the market ETF, short a sector ETF
    e = drift.held_exposures(panels.plab, at, only, np.zeros(len(at)))
    assert (e["model_beta"] == 0).all() and np.allclose(e["sector_abs"], 0.5) and np.allclose(e["sector_max"], 0.5)
    np.testing.assert_allclose(e["fitted"], (grid.returns[at, col[tables.market]] - grid.returns[at, col[etf]]) / 2, rtol=1e-12)


# Revisions -----------------------------------------------------------------------------------------


def _snapshot(raw, name, bars: dict[str, pd.DataFrame], end: str) -> None:
    path = raw / "synthetic" / name
    path.mkdir(parents=True)
    for ticker, frame in bars.items():
        write_parquet(frame, path / f"{ticker}.parquet", ["date"])
    (path / cache.MANIFEST).write_text(json.dumps({"end_exclusive": end, "failed": {"ZZZ": "no data"}}))


def _bars(dates, close, split=1.0) -> pd.DataFrame:
    n = len(dates)
    return pd.DataFrame(
        {
            "date": dates, "open": close, "high": close, "low": close, "close": close,
            "volume": 1e6, "cash": 0.0, "split_ratio": [1.0] * (n - 1) + [split],
        }
    )


def test_bar_changes_find_revisions_and_new_splits(tmp_path) -> None:
    raw = tmp_path / "raw"
    old_days, new_days = pd.bdate_range("2026-11-02", periods=5), pd.bdate_range("2026-11-02", periods=6)
    base = np.array([10.0, 11.0, 12.0, 13.0, 14.0])
    _snapshot(raw, "2026-11-09", {"AAA": _bars(old_days, base), "BBB": _bars(old_days, base), "CCC": _bars(old_days, base)}, "2026-11-09")
    revised = np.append(base, 15.0)
    revised[2] = 12.5                                                      # the source revised one close
    _snapshot(
        raw, "2026-11-10",
        {"AAA": _bars(new_days, np.append(base, 15.0)), "BBB": _bars(new_days, revised), "CCC": _bars(new_days, np.append(base / 2, 7.5), split=2.0)},
        "2026-11-10",
    )
    pairs = drift.snapshot_pairs(raw, "synthetic", "2026-11-09")
    assert [(a.name, b.name) for a, b in pairs] == [("2026-11-09", "2026-11-10")]
    assert drift.snapshot_pairs(raw, "synthetic", "2026-11-10") == []    # nothing before the pinned snapshot counts
    bars = drift.bar_changes(*pairs[0])
    assert list(bars["ticker"]) == ["BBB"] + ["CCC"] * 5                   # one row per changed bar
    ch = drift.changes_by_ticker(bars).set_index("ticker")
    assert sorted(ch.index) == ["BBB", "CCC"]                              # AAA only gained a day
    assert ch.loc["BBB", "rows"] == 1 and ch.loc["BBB", "first"] == old_days[2] and not ch.loc["BBB", "split"]
    assert ch.loc["BBB", "max_price_change"] == pytest.approx(0.5 / 12)
    assert ch.loc["CCC", "rows"] == 5 and ch.loc["CCC", "split"]
    assert drift.source_failures(["2026-11-10", "2026-11-11"], raw, "synthetic") == {"2026-11-10": ["ZZZ"]}


REVISED_DAYS = pd.bdate_range("2026-11-02", periods=5)


def _revised(tmp_path) -> pd.DataFrame:
    """The changed bars between two snapshots: every volume revised on one date, then a close, a high and a cash amount
    on a date each."""
    raw, base = tmp_path / "raw", np.array([10.0, 11.0, 12.0, 13.0, 14.0])
    old = {t: _bars(REVISED_DAYS, base) for t in ("AAA", "BBB", "CCC")}
    new = {t: frame.copy() for t, frame in old.items()}
    for frame in new.values():
        frame.loc[1, "volume"] = 2e6
    new["AAA"].loc[2, "close"] = 12.5
    new["BBB"].loc[3, "high"] = 13.5
    new["CCC"].loc[4, "cash"] = 0.1
    _snapshot(raw, "2026-11-09", old, "2026-11-09")
    _snapshot(raw, "2026-11-10", new, "2026-11-10")
    return drift.bar_changes(*drift.snapshot_pairs(raw, "synthetic", "2026-11-09")[0])


def test_changes_by_date_count_the_rows_and_fields_of_each_date(tmp_path) -> None:
    by_date = drift.changes_by_date(_revised(tmp_path))
    assert list(by_date.columns) == ["date", "rows", "open", "high", "low", "close", "volume"]
    assert list(by_date["date"]) == list(REVISED_DAYS[1:])                  # one row per date, scattered revisions included
    counts = by_date.drop(columns="date").to_numpy().tolist()
    assert counts == [
        [3, 0, 0, 0, 0, 3],                                                 # a whole date rewritten: one row
        [1, 0, 0, 0, 1, 0],                                                 # a changed close
        [1, 0, 1, 0, 0, 0],
        [1, 0, 0, 0, 0, 0],                                                 # cash alone is in none of the counts
    ]
    assert drift.changes_by_date(pd.DataFrame(columns=drift.BAR_CHANGE_COLUMNS)).empty


def test_the_date_table_shows_each_snapshots_busiest_dates_and_counts_the_rest() -> None:
    dates = pd.bdate_range("2020-01-01", periods=27)
    rows = np.ones(27, dtype=int)
    rows[[3, 20]] = 300                                                     # two whole-date rewrites among scattered rows
    by_date = pd.DataFrame({"date": dates, "rows": rows, **{f: 0 for f in drift.COUNTED_FIELDS}})
    text = "\n".join(report._date_lines([("2026-12-08", by_date)], 20))
    shown = [line for line in text.splitlines() if line.startswith("| 2026-12-08 |")]
    assert len(shown) == 20 and shown == sorted(shown)                      # in date order
    assert f"| 2026-12-08 | {dates[3]:%Y-%m-%d} | 300 |" in text and f"| 2026-12-08 | {dates[20]:%Y-%m-%d} | 300 |" in text
    assert "2026-12-08: 7 more dates, 7 rows in all" in text
    assert "Not shown" not in "\n".join(report._date_lines([("2026-12-08", by_date)], 27))


def test_the_report_counts_each_snapshots_changes_by_date_beside_the_tickers(run, tmp_path) -> None:
    bars = _revised(tmp_path)
    d = dataclasses.replace(_drift(run), bars=[("2026-11-09", "2026-11-10", bars)])
    text = write_drift_report(d, tmp_path / "drift").read_text()
    assert "| 2026-11-10 | 2026-11-09 | 3 | 0 |" in text                     # tickers changed, as before
    assert "| snapshot | date | rows | open | high | low | close | volume |" in text
    assert "| 2026-11-10 | 2026-11-03 | 3 | 0 | 0 | 0 | 0 | 3 |" in text
    assert "| 2026-11-10 | 2026-11-04 | 1 | 0 | 0 | 0 | 1 | 0 |" in text
    assert em_dash_breaches(text) == []


@pytest.mark.parametrize("sessions", [1, 2, 3, 4, 5, DAYS])
def test_the_charts_dates_are_never_closer_than_a_day(run, monkeypatch, tmp_path, sessions) -> None:
    d = _drift(run)
    d = dataclasses.replace(d, live_book=d.live_book.iloc[:sessions], live_signal=d.live_signal.iloc[:sessions], pnl_band=d.pnl_band.iloc[:sessions])
    labels = []

    def read_labels(figure, path) -> None:
        figure.canvas.draw()
        labels.extend(t.get_text() for t in figure.axes[-1].get_xticklabels())

    monkeypatch.setattr(report, "save_figure", read_labels)
    report.drift_chart(d, tmp_path / "chart.png")
    assert labels and len(set(labels)) == len(labels)
    assert not any(" " in label for label in labels)                       # no hour of day, as in "11-16 12"


def test_decisions_rebuilt_on_the_same_tables_match_the_ledger(run) -> None:
    """Row d of one set of panels is the decision the job made on the tables cut at d."""
    long, strategy, first, last, frame = run
    dc = drift.decision_changes(frame, strategy_panels(long, last, first, strategy))
    assert len(dc) == DAYS
    assert (dc[["target_names", "move_names"]] == 0).all().all()


def test_a_revision_shows_as_changed_decisions_from_its_date(run) -> None:
    long, strategy, first, last, frame = run
    when = sorted(frame["date"].unique())[6]
    revised = {k: v.copy() for k, v in long.items()}
    r = revised["residuals"]
    r.loc[r["date"] == when, "residual"] += 0.05                          # a revised bar changes that day's residuals
    dc = drift.decision_changes(frame, strategy_panels(revised, last, first, strategy)).set_index("date")
    changed = dc.index[(dc["target_names"] > 0) | (dc["move_names"] > 0)]
    assert len(changed) > 0 and changed.min() == when


# Operations and the report -------------------------------------------------------------------------


def test_run_summary_counts_statuses_and_failed_backups() -> None:
    runs = [
        {"status": "done", "backup": "pushed: abc"},
        {"status": "nothing due", "backup": "failed: git push: denied"},
        {"status": "refused", "message": "ledger", "backup": None},
        {"status": "failed", "message": "boom", "as_of": "x"},
    ]
    s = drift.run_summary(runs)
    assert s["runs"] == 4 and s["by_status"] == {"done": 1, "nothing due": 1, "refused": 1, "failed": 1}
    assert [r["status"] for r in s["trouble"]] == ["refused", "failed"] and len(s["backup_failures"]) == 1


def test_run_summary_states_the_run_time_and_peak_memory_of_the_runs_that_recorded_them() -> None:
    runs = [
        {"status": "done", "as_of": "a"},                                                   # logged before either was recorded
        {"status": "done", "as_of": "b", "duration_seconds": 60.0, "peak_memory_mb": 3072.0},
        {"status": "nothing due", "as_of": "c", "duration_seconds": 3.0, "peak_memory_mb": 200.0},
        {"status": "done", "as_of": "d", "duration_seconds": 900.0, "peak_memory_mb": 2048.0},
    ]
    s = drift.run_summary(runs)
    assert s["timed"] == 3 and s["median_seconds"] == 60.0 and s["longest"]["as_of"] == "d" and s["peak"]["as_of"] == "b"
    assert report._cost_line(s) == (
        "- Run time over the 3 runs that recorded it: median 1.0 min, longest 15.0 min (as of d). "
        "Highest peak memory: 3.0 GiB (as of b)."
    )
    assert report._cost_line(drift.run_summary(runs[:1])) == "- Run time and peak memory: not recorded by any run yet."


def _drift(run) -> drift.Drift:
    long, strategy, first, last, frame = run
    panels = strategy_panels(long, last, first, strategy)
    every = drift.panel_measures(panels)
    days = sorted(frame["date"].unique())
    live_signal, ref_signal = every.loc[days], every.loc[every.index < first].dropna(subset=["slope"])
    rng = np.random.default_rng(3)
    ref_book = pd.DataFrame({"turnover": rng.normal(0.2, 0.05, 400), "exposure": rng.normal(0.6, 0.1, 400), "net": rng.normal(0, 0.003, 400)})
    market = rng.normal(0, 0.01, 400)
    ref_exposure = pd.DataFrame(
        {
            "model_beta": rng.normal(0, 0.05, 400), "sector_abs": rng.uniform(0, 0.3, 400), "sector_max": rng.uniform(0, 0.1, 400),
            "fitted_market": rng.normal(0, 0.001, 400), "fitted_sector": rng.normal(0, 0.001, 400), "fitted": rng.normal(0, 0.002, 400),
            "held_return": 0.1 * market + rng.normal(0, 0.005, 400), "market": market,
        }
    )
    live_book = drift.book_measures(frame)
    live_exposure = drift.live_exposures(frame, panels)
    per_day = frame.groupby("date").first()
    return drift.Drift(
        last=last, first=first, entry="f00dfeedf00dfeed", reference_span=(ref_signal.index[0], ref_signal.index[-1]),
        comparisons=drift.comparisons(live_book, live_signal, ref_book, ref_signal, 2, drift.measures_for(strategy), live_exposure, ref_exposure),
        live_book=live_book, live_signal=live_signal, ref_book=ref_book, ref_signal=ref_signal,
        pnl_band=drift.band_by_day(ref_book["net"], len(days), drift.BAND),
        slope_band=tuple(np.nanpercentile(ref_signal["slope"], drift.WINDOW)),
        bars=[("2021-03-01", "2021-03-02", pd.DataFrame(columns=drift.BAR_CHANGE_COLUMNS))],
        decisions=drift.decision_changes(frame, panels),
        runs=drift.run_summary([{"status": "done", "backup": "pushed: abc"}, {"status": "failed", "message": "boom", "as_of": "2021-03-02T11:00:00+00:00"}]),
        lagging=[], missing_returns=per_day["missing_returns"].loc[lambda s: s > 0], source_failed={"2021-03-01": ["ZZZ"]},
        config_hashes=sorted(per_day["config_hash"].unique()), dirty_days=[], snapshot="2021-03-02", ramp_up=2,
        live_exposure=live_exposure, ref_exposure=ref_exposure,
    )


def test_the_report_states_the_verdicts_and_rewrites_the_same_day(run, tmp_path) -> None:
    d = _drift(run)
    name = f"{d.last:%Y-%m-%d}"
    path = write_drift_report(d, tmp_path / "drift")
    assert path.name == f"{name}.md" and (tmp_path / "drift" / f"{name}.png").exists()
    text = path.read_text()
    assert "- Turnover, signal distributions and IC:" in text and "- P&L:" in text
    assert "- Market and sector exposure, for context:" in text and "the realised beta's standard error is" in text
    assert "| model beta, per dollar of gross | mean |" in text and "no column in the latest snapshot's tables" not in text
    assert f"{DAYS} of {DAYS} days are identical" in text and "f00dfeedf00dfeed" in text and "ZZZ" in text and "boom" in text
    assert em_dash_breaches(text) == [] and "(1st to 99th)" in text and "(5th to 95th)" in text
    first = (path.read_bytes(), (tmp_path / "drift" / f"{name}.png").read_bytes())
    write_drift_report(d, tmp_path / "drift")
    assert (path.read_bytes(), (tmp_path / "drift" / f"{name}.png").read_bytes()) == first
    assert sorted(p.name for p in (tmp_path / "drift").iterdir()) == [f"{name}.md", f"{name}.png"]


def _compared(key: str, live: float, days: int = 5) -> drift.Comparison:
    """A comparison against a reference range of 0 to 1; no days means no data."""
    measure = next(m for m in drift.MEASURES if m.key == key)
    return drift.Comparison(measure, live, days, 0.0, 1.0, 50.0, 10 if days else 0)


def test_a_verdict_line_names_what_it_measured_when_part_has_no_data() -> None:
    line = report.verdict_state([_compared("turnover", float("nan"), 0), _compared("signal_sd", 0.5), _compared("ic", 0.2)], "range")
    assert line == (
        "within the backtest's range (signal, cross-sectional standard deviation; IC, signal on d against the residual on d+1); "
        "not yet measurable (turnover, fraction of capital a day)"
    )


def test_a_verdict_line_reports_a_measure_outside_beside_one_with_no_data() -> None:
    line = report.verdict_state([_compared("turnover", float("nan"), 0), _compared("signal_sd", 0.5), _compared("ic", 1.5)], "range")
    assert line == "outside: IC, signal on d against the residual on d+1 above its range; not yet measurable (turnover, fraction of capital a day)"


def test_a_verdict_line_with_every_measure_or_none_keeps_its_short_form() -> None:
    assert report.verdict_state([_compared("signal_sd", 0.5), _compared("ic", 0.2)], "range") == "within the backtest's range"
    assert report.verdict_state([_compared("net", 0.5)], "wide band") == "within the backtest's wide band"
    none = report.verdict_state([_compared("turnover", float("nan"), 0), _compared("exposure", float("nan"), 0)], "range")
    assert none == "not yet measurable (turnover, fraction of capital a day; gross exposure, fraction of capital)"


def test_nothing_to_report_without_a_ledger_day(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(drift, "load_config", lambda name, root=None: {"paths": {"paper": str(tmp_path), "raw": str(tmp_path / "raw")}})
    monkeypatch.delenv("STATARB_RAW", raising=False)
    assert drift.drift(tmp_path, pd.Timestamp("2027-01-22T12:00", tz="UTC").to_pydatetime()) is None


def _no_reads(monkeypatch) -> None:
    def refuse(*args, **kwargs):
        raise AssertionError("the drift report read its config before the frozen check")

    monkeypatch.setattr(drift, "load_config", refuse)


def test_the_report_refuses_with_nothing_frozen(tmp_path, monkeypatch) -> None:
    from test_paper_frozen import _unfrozen

    root = _unfrozen(tmp_path)
    monkeypatch.setattr(drift, "repo_root", lambda: root)
    _no_reads(monkeypatch)
    with pytest.raises(FrozenConfigError, match="waits for the decision record"):
        drift.main([])


def test_the_report_refuses_under_a_config_overlay(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv(OVERLAY_ENV, str(tmp_path))
    _no_reads(monkeypatch)
    with pytest.raises(FrozenConfigError, match=OVERLAY_ENV):
        drift.main([])


def test_the_report_refuses_a_config_that_differs_from_the_frozen_record(tmp_path, monkeypatch) -> None:
    from test_paper_frozen import _edit, _freeze

    root = _freeze(tmp_path, "baseline", "no-trade zone")
    _edit(root, "costs", "headline_half_spread_bps = 1.5", "headline_half_spread_bps = 2.0")
    monkeypatch.setattr(drift, "repo_root", lambda: root)
    _no_reads(monkeypatch)
    with pytest.raises(FrozenConfigError, match="headline_half_spread_bps"):
        drift.main([])
    assert repo_root() != root
