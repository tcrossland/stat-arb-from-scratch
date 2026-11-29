"""The reversal comparison and the description of record 0012, on synthetic series and the synthetic market."""

from __future__ import annotations

import datetime as dt
import math

import numpy as np
import pandas as pd
import pytest

from helpers import MARKET_CAL, MARKET_ETFS, em_dash_breaches, synthetic_market
from osap_helpers import fake_fetch, served, settings_from_config, signal_doc
from statarb.backtest import experiments
from statarb.backtest import reversal_comparison as rc
from statarb.backtest.config import BacktestConfig
from statarb.backtest.run import run_sweep
from statarb.backtest.sweep import build_grids
from statarb.backtest.trials import NOT_TRIALS, logs, repository_trials
from statarb.config import load_config
from statarb.data import cache, osap
from statarb.signals.tables import build_tables

NOW = dt.datetime(2026, 11, 30, tzinfo=dt.UTC)


def _config() -> BacktestConfig:
    raw = load_config("backtest")
    raw["period"]["start"] = MARKET_CAL[40].date()
    raw["signals"] = [{"name": "raw", "lookbacks": [1], "vol_scaled": [False]}]
    raw["headline"] = {"signal": "raw", "lookback_days": 1, "vol_scaled": False, "holding_days": 1}
    raw["sweep"]["holding_days"] = [1]
    return BacktestConfig.from_dict(raw)


def _monthly(values, start="2000-01") -> pd.Series:
    return pd.Series(values, index=pd.period_range(start, periods=len(values), freq="M"), dtype=float)


def _doc() -> pd.DataFrame:
    return signal_doc().set_index("Acronym").loc[list(osap.RECORD_SIGNALS)]


def test_stats_match_hand_computed_values() -> None:
    r = _monthly([1.0, -2.0, 4.0, 0.5, 3.0])
    out = rc.stats(r)
    mean = 6.5 / 5
    sd = math.sqrt(sum((x - mean) ** 2 for x in r) / 4)
    n, m2, m3 = 5, sum((x - mean) ** 2 for x in r) / 5, sum((x - mean) ** 3 for x in r) / 5
    skew = math.sqrt(n * (n - 1)) / (n - 2) * m3 / m2**1.5
    assert out["months"] == 5
    assert out["mean"] == pytest.approx(mean)
    assert out["t"] == pytest.approx(mean / (sd / math.sqrt(5)))
    assert out["skew"] == pytest.approx(skew)
    assert math.isnan(rc.stats(_monthly([1.0]))["t"])


def test_decades_split_on_calendar_years() -> None:
    r = _monthly(np.arange(36.0), start="1928-01")    # 1928-01 to 1930-12
    decades = rc.by_decade(r)
    assert decades["decade"].tolist() == ["1920s", "1930s"]
    assert decades["months"].tolist() == [24, 12]
    assert decades["mean"].tolist() == pytest.approx([11.5, 29.5])


def test_periods_follow_the_paper_its_publication_and_the_recent_years() -> None:
    doc = _doc().loc["STreversal"]          # sample 1934 to 1987, published 1990
    assert rc.periods(doc, (2016, 2025), 2025) == [
        ("paper's sample", 1934, 1987),
        ("after the sample, to publication", 1988, 1990),
        ("after publication", 1991, 2025),
        ("recent", 2016, 2025),
    ]
    r = _monthly(np.ones(12 * 100), start="1926-01")
    table = rc.by_period(r, doc, (2016, 2025))
    assert table["months"].tolist() == [12 * 54, 36, 12 * 35, 120]


def test_worst_months_are_the_lowest_returns_worst_first() -> None:
    r = _monthly([0.5, -3.0, 2.0, -1.0, -3.0, 4.0])
    out = rc.worst(r, 3)
    assert out["month"].tolist() == ["2000-02", "2000-05", "2000-04"]
    assert out["ret"].tolist() == [-3.0, -3.0, -1.0]


def test_monthly_compounds_doubled_daily_returns_and_drops_a_partial_month() -> None:
    days = pd.bdate_range("2021-01-01", "2021-03-10")
    gross = pd.Series(0.001, index=days)
    out = rc.monthly(gross, rc.month_ends(pd.bdate_range("2021-01-01", "2021-03-31")))
    assert [str(p) for p in out.index] == ["2021-01", "2021-02"]
    jan = (days.month == 1).sum()
    assert out.iloc[0] == pytest.approx(((1.002) ** jan - 1) * 100)


def test_monthly_keeps_a_full_month_whose_last_weekday_is_a_holiday() -> None:
    # 2027-05-31 is Memorial Day: May's last session is the 28th, so data ending then cover the whole month.
    sessions = pd.bdate_range("2027-05-03", "2027-05-31")[:-1]
    out = rc.monthly(pd.Series(0.001, index=sessions), rc.month_ends(sessions))
    assert [str(p) for p in out.index] == ["2027-05"]


def test_each_control_is_compared_over_the_months_it_and_the_series_cover() -> None:
    series = _monthly([1.0, 2.0, 3.0, 4.0, 5.0, 6.0], start="2016-11")
    early = _monthly([2.0, 1.0, 4.0, 3.0, 5.0], start="2016-12")
    late = _monthly([2.0, 1.0, 4.0, 3.0], start="2017-01")
    out = rc.compare(series, {"early": early, "late": late})
    assert (out.pairs["early"].months, str(out.pairs["early"].first)) == (5, "2016-12")
    assert out.pairs["early"].correlation == pytest.approx(np.corrcoef([2, 3, 4, 5, 6], [2, 1, 4, 3, 5])[0, 1])
    assert (out.pairs["late"].months, str(out.pairs["late"].first)) == (4, "2017-01")
    assert out.pairs["late"].correlation == pytest.approx(np.corrcoef([3, 4, 5, 6], [2, 1, 4, 3])[0, 1])
    assert len(out.months) == 4 and list(out.yearly.index) == [2017]
    assert out.yearly.loc[2017, "late"] == pytest.approx(((1.02 * 1.01 * 1.04 * 1.03) - 1) * 100)


def test_the_n1_control_is_the_phase_2_path() -> None:
    tables, cfg = build_tables(*synthetic_market(), "SPY", MARKET_ETFS), _config()
    grids = build_grids(tables)
    control = settings_from_config().controls[0]           # raw n=1, k=1, open_t1
    phase2 = next(o for o in run_sweep(tables, cfg, grids, MARKET_ETFS) if o.variant.signal == "raw" and o.fill == control.fill)
    got = rc.control_daily(control, tables, grids, cfg, MARKET_ETFS)
    pd.testing.assert_series_equal(got, phase2.daily[cfg.costs.levels_bps[0]]["gross"])


def test_the_comparison_log_adds_no_trial(tmp_path) -> None:
    cfg, settings = _config(), settings_from_config()
    jan, feb = pd.Period("2017-01", "M"), pd.Period("2017-02", "M")
    compared = rc.Compared({c.label(): rc.Paired(jan, feb, 2, 1.0, 0.75) for c in settings.controls}, pd.DataFrame(), pd.DataFrame())
    entries = rc.log_entries(settings.controls, compared, cfg, settings, {}, NOW)
    assert [e["config"]["kind"] for e in entries] == [rc.KIND, rc.KIND]
    assert rc.KIND in NOT_TRIALS
    experiments.append(tmp_path / rc.OUT_DIR / rc.LOG, entries)
    assert logs(tmp_path) == []
    assert repository_trials(tmp_path) == {}
    # Even read as a phase's experiment log, with a Sharpe ratio, the entries are not trials.
    with_sharpe = [{**e, "metrics": {**e["metrics"], "gross_sharpe": 1.0}} for e in entries]
    experiments.append(tmp_path / rc.OUT_DIR / "experiments.jsonl", with_sharpe)
    assert repository_trials(tmp_path) == {}


def test_a_logged_run_refuses_a_dirty_tree() -> None:
    settings = settings_from_config(date="2026-11-30", digest="0" * 64)
    with pytest.raises(RuntimeError, match="clean tree"):
        rc.logged_state({"git_commit": "abc", "git_dirty": True}, settings)
    with pytest.raises(RuntimeError):
        rc.logged_state({"git_commit": None, "git_dirty": None}, settings)
    state = rc.logged_state({"git_commit": "abc", "git_dirty": False}, settings)
    assert (state["osap_snapshot"], state["osap_digest"]) == ("2026-11-30", "0" * 64)


def _inputs(tmp_path):
    settings = settings_from_config()
    path = osap.download(fake_fetch(served()), tmp_path / "raw", settings, dt.date(2026, 11, 30))
    pinned = settings_from_config(date=path.name, digest=cache.read_manifest(path)["digest"])
    snapshot = osap.pinned_snapshot(tmp_path / "raw", pinned)
    portfolios = {c: osap.read_portfolios(snapshot, c, pinned.signals) for c in pinned.constructions}
    doc = osap.read_signal_doc(snapshot, pinned.signals)
    tables = build_tables(*synthetic_market(), "SPY", MARKET_ETFS)
    last_sessions = rc.month_ends(pd.bdate_range(MARKET_CAL[0], MARKET_CAL[-1] + pd.offsets.MonthEnd(0)))
    return portfolios, doc, cache.read_manifest(snapshot), tables, _config(), pinned, MARKET_ETFS, last_sessions


@pytest.mark.slow
def test_report_end_to_end_cites_its_source_and_rewrites_the_same_bytes(tmp_path) -> None:
    inputs = _inputs(tmp_path)
    manifest = inputs[2]
    release = manifest["release"]
    first = rc.write(rc.run_report(*inputs), tmp_path / "a", release)
    second = rc.write(rc.run_report(*inputs), tmp_path / "b", release)
    assert first == tmp_path / "a" / f"{release}.md"
    text = first.read_text()
    for needed in (osap.CITATION, f"({osap.LICENCE_URL})", release, manifest["revision"], manifest["digest"], f"]({release}.png)"):
        assert needed in text
    assert em_dash_breaches(text) == []
    assert first.read_bytes() == second.read_bytes()
    png = (tmp_path / "a" / rc.chart_name(release)).read_bytes()
    assert png == (tmp_path / "b" / rc.chart_name(release)).read_bytes()
    assert b"Software" not in png
    for signal in osap.RECORD_SIGNALS:
        assert f"### {signal}:" in text
    # Signals start on 2021-03-01 and the synthetic market ends on 2022-03-25, a partial month, which is dropped.
    assert "every control cover, 2021-03 to 2022-02:" in text
    assert "| raw n=1, k=1, open_t1 | 2021-03 | 2022-02 | 12 |" in text
    # The synthetic files hold 100 stocks a leg, and the overlap spans two years.
    assert "a median of 100 stocks long and 100 short" in text and "2 years are 2 points." in text
