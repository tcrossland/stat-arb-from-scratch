"""The momentum forward run's drift report (decision record 0010, as amended on 2026-11-28), on the synthetic market:
a momentum ledger run through the job's own functions, against its backtest over the earlier dates."""

from __future__ import annotations

import dataclasses
import datetime as dt
import re
import shutil
import subprocess
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import pytest

from helpers import MARKET_CAL, em_dash_breaches
from runner_helpers import market_long, market_settings
from statarb.backtest import experiments
from statarb.config import OVERLAY_ENV, repo_root
from statarb.io import write_parquet
from statarb.paper import daily, drift, ledger, momentum, reproduce
from statarb.paper.config import TRAILING
from statarb.paper.day import (
    backtest_path,
    ledger_day,
    momentum_strategy,
    session_inputs,
    strategy_of,
    strategy_panels,
)
from statarb.paper.frozen import FrozenConfigError
from statarb.paper.report import write_drift_report
from test_paper_day import META
from test_paper_momentum import RESIDUAL, TOTAL

NY = ZoneInfo("America/New_York")
FIRST = 200                                   # the run's first session, as a position in MARKET_CAL
DAYS = 30
SNAPSHOT = META.snapshot


@pytest.fixture(scope="module")
def run(tmp_path_factory):
    """A total-return momentum ledger of DAYS sessions, on disk where the report reads it, and the config that names it."""
    settings, long = market_settings(), market_long()
    strategy = momentum_strategy(settings, TOTAL, 500_000)
    first = MARKET_CAL[FIRST]
    root = tmp_path_factory.mktemp("root")
    cfg = momentum.MomentumConfig(
        momentum.RunSettings(first.date(), "XNYS", dt.time(6, 0), 500_000, TOTAL.window_days, TOTAL.skip_days, TOTAL.decile, TOTAL.holding_days),
        momentum.Paths(str(root / "paper-momentum")),
        (momentum.PathSpec("total-return", "momentum", "0123456789abcdef"),),
    )
    spec = cfg.runs[0]
    folder = momentum.paper_dir(root, cfg) / spec.name
    carry = ledger.Carry.flat(())
    for date in MARKET_CAL[FIRST : FIRST + DAYS]:
        frame, _ = ledger_day(session_inputs(long, date, first, strategy), carry, META)
        ledger.write_day(folder / momentum.LEDGER, frame)
        carry = ledger.carry_of(frame)
    experiments.append(folder / momentum.RUNS, [{"status": "done", "backup": "pushed: abc", "as_of": "a"},
                                                {"status": "incomplete", "message": "waiting", "as_of": "b"}])
    reversal = root / "paper" / daily.LEDGER
    for date in MARKET_CAL[FIRST : FIRST + DAYS]:
        _reversal_day(reversal, date, SNAPSHOT)
    return root, cfg, spec, strategy, long, reversal, drift.read_ledger(folder / momentum.LEDGER)


def _reversal_day(reversal: Path, date: pd.Timestamp, snapshot: str) -> None:
    frame = pd.DataFrame({"date": [date], "ticker": ["S00"], "snapshot": [snapshot]})
    write_parquet(frame, ledger.path_for(reversal, date), ["ticker"])


def _entry(long, strategy) -> dict:
    """The path's development backtest as a log entry: from its first book to the day before the run's first session."""
    start = momentum.first_book(strategy_panels(long, MARKET_CAL[FIRST - 1], MARKET_CAL[0], strategy).plab, strategy)
    return {"config_id": "f00dfeedf00dfeed", "config": {"first_date": str(MARKET_CAL[start].date()), "last_date": str(MARKET_CAL[FIRST - 1].date())}}


def _path_drift(run, monkeypatch, now=None) -> drift.Drift:
    root, cfg, spec, strategy, long, reversal, _ = run
    monkeypatch.setattr(momentum, "frozen_entry", lambda _root, _spec: _entry(long, strategy))
    monkeypatch.setattr(momentum, "reversal_ledger", lambda _root: reversal)
    last = MARKET_CAL[FIRST + DAYS - 1]
    now = now or dt.datetime.combine((last + pd.Timedelta(days=1)).date(), dt.time(5, 0), NY)   # before the run time: nothing due
    d = momentum.path_drift(root, now, cfg, spec, strategy, lambda: ("2021-03-02", long), lambda: long)
    assert d is not None
    return d


# The measures --------------------------------------------------------------------------------------


def test_a_momentum_strategy_is_compared_without_the_calibration(run) -> None:
    *_, strategy, _long, _reversal, _frame = run
    keys = [m.key for m in drift.measures_for(strategy)]
    assert keys == ["turnover", "exposure", "signal_sd", "ic", "net", *(m.key for m in drift.EXPOSURE_MEASURES)]
    reversal = strategy_of(market_settings(), "baseline", "no-trade zone", TRAILING, 500_000)
    assert drift.measures_for(reversal) == drift.MEASURES + drift.EXPOSURE_MEASURES


def test_book_measures_from_a_momentum_ledger_equal_the_backtest(run) -> None:
    *_, strategy, long, _reversal, frame = run
    path = backtest_path(strategy_panels(long, MARKET_CAL[FIRST + DAYS - 1], MARKET_CAL[FIRST], strategy), strategy).daily
    cols = ["turnover", "exposure", "net"]
    np.testing.assert_allclose(drift.book_measures(frame)[cols], path[cols], rtol=1e-12, atol=1e-15)
    assert (drift.book_measures(frame)["turnover"] > 0).sum() > DAYS // 2


def test_rebuilt_targets_match_the_ledger_and_a_revision_shows_from_its_date(run) -> None:
    *_, strategy, long, _reversal, frame = run
    last, first = MARKET_CAL[FIRST + DAYS - 1], MARKET_CAL[FIRST]
    same = drift.decision_changes(frame, strategy_panels(long, last, first, strategy))
    assert len(same) == DAYS and (same[["target_names", "move_names"]] == 0).all().all()
    when = MARKET_CAL[FIRST + 10]
    revised = {k: v.copy() for k, v in long.items()}
    r = revised["returns"]
    r.loc[r["date"] == when, "ret"] += 0.5                  # a revised bar enters total-return momentum after the skip
    dc = drift.decision_changes(frame, strategy_panels(revised, last, first, strategy)).set_index("date")
    changed = dc.index[dc["target_names"] > 0]
    assert len(changed) > 0 and changed.min() > when and (dc["move_names"] == 0).all()


@pytest.mark.parametrize("rule", [TOTAL, RESIDUAL], ids=["total-return", "residual"])
def test_both_paths_measure_market_and_sector_exposure_from_their_first_day_with_a_book(rule) -> None:
    settings, long = market_settings(), market_long()
    strategy = momentum_strategy(settings, rule, 500_000)
    first, days = MARKET_CAL[FIRST], 8
    carry, frames = ledger.Carry.flat(()), []
    for date in MARKET_CAL[FIRST : FIRST + days]:
        frame, _ = ledger_day(session_inputs(long, date, first, strategy), carry, META)
        frames.append(frame)
        carry = ledger.carry_of(frame)
    frame = pd.concat(frames, ignore_index=True)
    panels = strategy_panels(long, MARKET_CAL[FIRST + days - 1], first, strategy)
    ref = reproduce.frozen_panels(long, strategy, _entry(long, strategy))
    got = drift.against_reference(frame, panels, ref, strategy, drift.ramp_up(panels, strategy))
    live = got["live_exposure"]
    booked = live["gross"] > 0
    held_from = int(np.argmax(booked.to_numpy()))
    assert held_from == 2 and booked.iloc[held_from:].all()               # decided at the first close, filled at the next open, held into the third session
    assert live.loc[booked, ["model_beta", "sector_abs", "fitted", "held_return"]].notna().all().all()
    by_key = {c.measure.key: c for c in got["comparisons"]}
    for m in drift.EXPOSURE_MEASURES:
        assert by_key[m.key].days == days - held_from and by_key[m.key].windows > 0 and by_key[m.key].verdict != "no data"
    assert got["ref_exposure"]["model_beta"].notna().sum() > 100


# Same bars as the reversal run ---------------------------------------------------------------------


def test_days_read_from_another_snapshot_or_missing_from_the_reversal_ledger_are_listed(run, tmp_path) -> None:
    *_, frame = run
    reversal = tmp_path / "ledger"
    days = sorted(frame["date"].unique())
    for date in days[:-1]:
        _reversal_day(reversal, pd.Timestamp(date), SNAPSHOT)
    assert momentum.snapshots_apart(frame, reversal).empty is False                   # the last day is missing
    _reversal_day(reversal, pd.Timestamp(days[-1]), SNAPSHOT)
    assert momentum.snapshots_apart(frame, reversal).empty
    _reversal_day(reversal, pd.Timestamp(days[3]), "2099-01-01")
    ledger.path_for(reversal, pd.Timestamp(days[5])).unlink()
    apart = momentum.snapshots_apart(frame, reversal)
    assert list(apart["date"]) == [days[3], days[5]]
    assert apart["reversal"].iloc[0] == "2099-01-01" and pd.isna(apart["reversal"].iloc[1]) and set(apart["snapshot"]) == {SNAPSHOT}


# The report ----------------------------------------------------------------------------------------


def test_the_report_compares_the_path_with_its_backtest(run, monkeypatch) -> None:
    d = _path_drift(run, monkeypatch)
    by_key = {c.measure.key: c for c in d.comparisons}
    assert list(by_key) == [m.key for m in drift.measures_for(run[3])]
    assert d.ramp_up == TOTAL.holding_days + 1 and by_key["turnover"].days == DAYS - TOTAL.holding_days - 1
    assert by_key["exposure"].verdict == "within"                      # the whole book is held from the day after the last slice fills
    assert by_key["net"].days == DAYS and all(c.windows > 0 for c in d.comparisons)
    assert d.reference_span[1] == MARKET_CAL[FIRST - 1]                  # the reference reads no day of the run
    assert d.snapshots_apart.empty and not d.calibrated and d.lagging == []
    assert (d.decisions["target_names"] == 0).all()
    assert d.runs["by_status"] == {"done": 1, "incomplete": 1}


def test_the_report_leaves_out_the_calibration_and_points_at_the_reversal_report(run, monkeypatch, tmp_path) -> None:
    d = _path_drift(run, monkeypatch)
    name = f"{d.last:%Y-%m-%d}"
    path = write_drift_report(d, tmp_path / "total-return")
    text = path.read_text()
    assert text.startswith(f"# Drift report: momentum forward run (total-return path) to {name}\n")
    assert "`uv run python -m statarb.paper.momentum drift`" in text and "f00dfeedf00dfeed" in text
    assert "- Turnover, signal distribution and IC:" in text and "- Gross exposure, for context:" in text
    assert "- Market and sector exposure, for context:" in text and "the realised beta's standard error is" in text
    assert "slope" not in text.lower() and "expected move" not in text.lower()
    assert "`reports/phase-06/drift/`" in text and "Tickers the source failed" not in text
    assert f"Each of the {DAYS} ledger days was built from the snapshot the reversal ledger records" in text
    assert f"{DAYS} of {DAYS} days are identical" in text and "waiting" in text
    assert em_dash_breaches(text) == []
    first = (path.read_bytes(), (tmp_path / "total-return" / f"{name}.png").read_bytes())
    write_drift_report(d, tmp_path / "total-return")
    assert (path.read_bytes(), (tmp_path / "total-return" / f"{name}.png").read_bytes()) == first


def test_a_day_from_another_snapshot_is_shown(run, monkeypatch, tmp_path) -> None:
    d = _path_drift(run, monkeypatch)
    apart = pd.DataFrame({"date": [d.last], "snapshot": [SNAPSHOT], "reversal": [None]}).astype({"date": "datetime64[ns]"})
    text = write_drift_report(dataclasses.replace(d, snapshots_apart=apart), tmp_path).read_text()
    assert f"1 of {DAYS} ledger days were not built" in text and "not in the reversal ledger" in text


def test_nothing_to_report_for_a_path_with_no_ledger_day(run, tmp_path) -> None:
    _root, cfg, spec, strategy, *_ = run
    empty = dataclasses.replace(cfg, paths=momentum.Paths(str(tmp_path / "paper-momentum")))
    never = lambda: pytest.fail("read tables for an empty ledger")
    assert momentum.path_drift(tmp_path, dt.datetime(2021, 6, 1, tzinfo=dt.UTC), empty, spec, strategy, never, never) is None


def test_the_reports_are_written_per_path_where_the_jobs_dirty_flag_ignores_them(run, monkeypatch, tmp_path) -> None:
    d = _path_drift(run, monkeypatch)
    monkeypatch.setattr(momentum, "path_drifts", lambda _root, _now: [(run[2], d), (momentum.PathSpec("residual", "residual_momentum", ""), None)])
    monkeypatch.setattr(momentum.frozen, "reports_dir", lambda _root: tmp_path / "reports")
    out = momentum.write_drifts(tmp_path, dt.datetime(2021, 6, 1, tzinfo=dt.UTC))
    assert out[0]["status"] == "written" and out[0]["snapshots_apart"] == 0
    assert out[0]["report"] == str(Path("reports") / momentum.DRIFT / "total-return" / f"{d.last:%Y-%m-%d}.md")
    assert out[1] == {"path": "residual", "status": "nothing to report", "message": "the ledger has no day yet"}

    def git(*args):
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)

    git("init", "-q")
    git("-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "--allow-empty", "-m", "start")
    assert daily.job_git_state(tmp_path, tmp_path / "reports")["git_dirty"] is False
    (tmp_path / "code.py").write_text("x = 1")
    assert daily.job_git_state(tmp_path, tmp_path / "reports")["git_dirty"] is True


# Refusals ------------------------------------------------------------------------------------------


def _no_drift(monkeypatch) -> None:
    def refuse(*args, **kwargs):
        raise AssertionError("the momentum drift report read a ledger or tables before the frozen check")

    monkeypatch.setattr(momentum, "path_drift", refuse)
    monkeypatch.setattr(momentum.drift, "latest_tables", refuse)
    monkeypatch.setattr(momentum, "drift_reference", refuse)


@pytest.fixture
def unfrozen(tmp_path):
    """A copy of the repository's config with no momentum record frozen."""
    shutil.copytree(repo_root() / "config", tmp_path / "config")
    path = tmp_path / "config" / f"{momentum.NAME}.toml"
    path.write_text(re.sub(r'^config_hash = "[0-9a-f]*"$', 'config_hash = ""', path.read_text(), flags=re.MULTILINE))
    return tmp_path


def test_the_report_refuses_with_a_record_unfrozen(unfrozen, monkeypatch) -> None:
    monkeypatch.setattr(momentum, "repo_root", lambda: unfrozen)
    _no_drift(monkeypatch)
    with pytest.raises(FrozenConfigError, match="config_hash is not set"):
        momentum.main(["drift"])


def test_the_report_refuses_under_a_config_overlay(unfrozen, monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(momentum, "repo_root", lambda: unfrozen)
    monkeypatch.setenv(OVERLAY_ENV, str(tmp_path))
    _no_drift(monkeypatch)
    with pytest.raises(FrozenConfigError, match=OVERLAY_ENV):
        momentum.main(["drift"])
