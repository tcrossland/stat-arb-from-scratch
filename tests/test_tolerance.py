"""The rebuild tolerance: the comparison of two experiment logs, its report, and the overlay it rebuilds under."""

from __future__ import annotations

import datetime as dt
import shutil

import pandas as pd
import pytest

from helpers import MARKET_ETFS, synthetic_market
from statarb.backtest import experiments, tolerance
from statarb.backtest.tolerance import compare, last_run
from statarb.config import OVERLAY_ENV, load_config, repo_root, resolve_path
from statarb.io import write_parquet
from statarb.models.config import load_models_config
from statarb.models.run import development_tables
from statarb.paper.config import backtest_last
from statarb.signals.tables import TABLES, load_tables

OVERLAY = "config/tolerance"
NOW = dt.datetime(2026, 12, 20, tzinfo=dt.UTC)


def _entry(name: str, metrics: dict, snapshot: str = "2026-11-16", when: dt.datetime = NOW) -> dict:
    config = {"kind": "path", "name": name, "fill": "close"}
    state = {"price_snapshot": snapshot}
    return experiments.entry(config, metrics, 1, state, when)


def _log(snapshot: str = "2026-11-16", **overrides) -> list[dict]:
    base = {"a": {"sharpe": 1.0, "ann_return": 0.10}, "b": {"sharpe": 0.5, "ann_return": 0.04}, "c": {"sharpe": -0.2, "ann_return": -0.01}}
    return [_entry(name, {**m, **overrides.get(name, {})}, snapshot) for name, m in base.items()]


def test_identical_logs_differ_nowhere() -> None:
    diffs = compare(_log(), _log("2026-12-15"))
    assert {d.metric for d in diffs} == {"sharpe", "ann_return"}
    assert all(d.largest == 0 and d.entries_differing == 0 and d.entries_compared == 3 for d in diffs)


def test_one_changed_metric_is_found_with_its_entry() -> None:
    later = _log("2026-12-15", b={"sharpe": 0.45})
    by = {d.metric: d for d in compare(_log(), later)}
    assert by["sharpe"].largest == pytest.approx(0.05)
    assert by["sharpe"].config_id == experiments.config_id({"kind": "path", "name": "b", "fill": "close"})
    assert by["sharpe"].entries_differing == 1
    assert by["ann_return"].largest == 0


def test_the_largest_difference_is_absolute_and_entries_are_counted() -> None:
    later = _log("2026-12-15", a={"sharpe": 1.1}, c={"sharpe": -0.5})
    d = {x.metric: x for x in compare(_log(), later)}["sharpe"]
    assert d.largest == pytest.approx(0.3) and d.entries_differing == 2
    assert d.config_id == experiments.config_id({"kind": "path", "name": "c", "fill": "close"})


def test_a_null_on_one_side_only_is_an_infinite_difference() -> None:
    later = _log("2026-12-15", a={"sharpe": None})
    assert {d.metric: d for d in compare(_log(), later)}["sharpe"].largest == float("inf")


def test_nested_metrics_are_compared_leaf_by_leaf_and_labels_are_not() -> None:
    def walk(rows: int, sha: str) -> dict:
        return {"blocks": [{"train_rows": rows, "model_sha256": sha, "chosen": {"lr": 0.1}}, {"train_rows": rows + 5, "model_sha256": sha, "chosen": {"lr": 0.1}}]}

    diffs = {d.metric: d for d in compare([_entry("w", walk(100, "x"))], [_entry("w", walk(101, "y"))])}
    assert set(diffs) == {"blocks[].train_rows", "blocks[].chosen.lr"}
    assert diffs["blocks[].train_rows"].largest == 1 and diffs["blocks[].chosen.lr"].largest == 0


def test_a_table_keyed_by_numbers_is_one_metric() -> None:
    def rates(at_02: float) -> dict:
        return {"turnover_by_rate": {"0.01": 0.0, "0.02": at_02, "0.1": 0.5}, "ann_return": 0.1}

    diffs = {d.metric: d for d in compare([_entry("p", rates(0.2))], [_entry("p", rates(0.25))])}
    assert set(diffs) == {"turnover_by_rate.*", "ann_return"}
    assert diffs["turnover_by_rate.*"].largest == pytest.approx(0.05)


def test_a_row_with_no_difference_names_no_entry() -> None:
    text = tolerance.phase_section("phase-02", _log(), _log("2026-12-15", b={"sharpe": 0.45}))
    assert "| `ann_return` | 0 | — | 0 | 3 |" in text
    assert "| `sharpe` | 0.05 | b (`" in text


def test_a_label_tells_cost_settings_apart() -> None:
    base = {"name": "baseline", "spread": 1.5, "impact_coefficient": 0.1, "no_trade_zone": True, "commission": {"name": "ibkr_pro_fixed", "per_share": 0.005}}
    assert tolerance.label(base) == "baseline, spread=1.5, impact_coefficient=0.1, no_trade_zone=True, commission=ibkr_pro_fixed"
    assert tolerance.label({**base, "spread": 3.0}) != tolerance.label(base)


def test_moved_sessions_are_named_when_phase_5_entries_do_not_match() -> None:
    def path(first: str) -> dict:
        return experiments.entry({"kind": "path", "name": "p", "first_date": first, "last_date": "2025-11-13"}, {"sharpe": 1.0}, 1, {}, NOW)

    assert tolerance.shifted_dates([path("2019-01-02")], [path("2019-01-02")]) == ""
    note = tolerance.shifted_dates([path("2019-01-02")], [path("2019-01-03")])
    assert "('first_date', '2019-01-02')" in note and "('first_date', '2019-01-03')" in note
    with pytest.raises(ValueError, match="only in the earlier"):
        compare([path("2019-01-02")], [path("2019-01-03")])


def test_an_entry_on_one_side_only_raises() -> None:
    with pytest.raises(ValueError, match="only in the later"):
        compare(_log(), [*_log("2026-12-15"), _entry("d", {"sharpe": 0.0})])
    with pytest.raises(ValueError, match="only in the earlier"):
        compare(_log(), _log("2026-12-15")[:2])


def test_a_repeated_config_id_or_a_changed_shape_raises() -> None:
    with pytest.raises(ValueError, match="twice"):
        compare([*_log(), *_log()], _log("2026-12-15"))
    with pytest.raises(ValueError, match="different metrics"):
        compare([_entry("a", {"sharpe": 1.0})], [_entry("a", {"sharpe": 1.0, "extra": 2.0})])


def test_last_run_takes_the_newest_run_and_leaves_the_holdout_out() -> None:
    old, new = dt.datetime(2026, 11, 16, tzinfo=dt.UTC), dt.datetime(2026, 11, 17, tzinfo=dt.UTC)
    holdout = experiments.entry({"kind": "holdout path", "name": "h"}, {"sharpe": 1.0}, 1, {}, dt.datetime(2026, 11, 18, tzinfo=dt.UTC))
    log = [_entry("a", {"sharpe": 1.0}, when=old), _entry("a", {"sharpe": 2.0}, when=new), _entry("b", {"sharpe": 3.0}, when=new), holdout]
    assert [e["metrics"]["sharpe"] for e in last_run(log)] == [2.0, 3.0]
    assert last_run([]) == []


def test_the_report_is_a_table_per_phase_and_holds_no_values_but_differences() -> None:
    later = _log("2026-12-15", b={"sharpe": 0.45})
    text = tolerance.report({"phase-02": (_log(), later), "phase-03": (_log(), _log("2026-12-15"))}, "2026-11-16", "2026-12-15")
    assert "## phase-02" in text and "## phase-03" in text
    assert "| `sharpe` | 0.05 | b (`" in text


# The runner -------------------------------------------------------------------


@pytest.fixture
def root(tmp_path, monkeypatch):
    shutil.copytree(repo_root() / "config", tmp_path / "config")
    (tmp_path / "config" / "tolerance" / "data.toml").write_text(
        '[source]\nsnapshot = "2026-12-15"\n[paths]\nreports = "rebuilt"\n'
    )
    monkeypatch.setattr(tolerance, "repo_root", lambda: tmp_path)
    monkeypatch.setenv(OVERLAY_ENV, OVERLAY)
    return tmp_path


def _write_logs(root, later_entries: dict[str, list[dict]] | None = None) -> None:
    for phase in tolerance.PHASES:
        experiments.append(root / "reports" / phase / "experiments.jsonl", _log())
        experiments.append(root / "rebuilt" / phase / "experiments.jsonl", (later_entries or {}).get(phase, _log("2026-12-15")))


def test_the_runner_writes_the_report_named_for_the_later_snapshot(root) -> None:
    _write_logs(root, {"phase-04": _log("2026-12-15", a={"sharpe": 1.25})})
    assert tolerance.main([]) == 0
    text = (root / "reports" / "tolerance" / "2026-12-15.md").read_text()
    assert all(f"## {p}" in text for p in tolerance.PHASES)
    assert "| `sharpe` | 0.25 |" in text


def test_the_runner_stops_on_an_entry_on_one_side_only(root, capsys) -> None:
    _write_logs(root, {"phase-03": _log("2026-12-15")[:2]})
    assert tolerance.main([]) == 1
    assert "only in the earlier" in capsys.readouterr().err
    assert not (root / "reports" / "tolerance").exists()


def test_the_runner_names_moved_sessions(root, capsys) -> None:
    def path(first: str, snapshot: str) -> dict:
        return experiments.entry({"kind": "path", "name": "p", "first_date": first}, {"sharpe": 1.0}, 1, {"price_snapshot": snapshot}, NOW)

    _write_logs(root, {"phase-05": [path("2019-01-03", "2026-12-15")]})
    (root / "reports" / "phase-05" / "experiments.jsonl").unlink()
    experiments.append(root / "reports" / "phase-05" / "experiments.jsonl", [path("2019-01-02", "2026-11-16")])
    assert tolerance.main([]) == 1
    err = capsys.readouterr().err
    assert "phase-05: the logs hold different entries" in err and "the market ETF's sessions, or `[period]`" in err


def test_the_runner_stops_without_the_overlay_or_on_the_wrong_snapshot(root, monkeypatch, capsys) -> None:
    _write_logs(root, {"phase-02": _log("2026-11-16")})
    assert tolerance.main([]) == 1
    assert "not an earlier one" in capsys.readouterr().err
    monkeypatch.delenv(OVERLAY_ENV)
    assert tolerance.main([]) == 2


# The overlay ------------------------------------------------------------------


def test_the_committed_overlay_moves_the_snapshot_and_every_output_path_and_nothing_else(monkeypatch) -> None:
    monkeypatch.delenv(OVERLAY_ENV, raising=False)
    base = load_config("data")
    monkeypatch.setenv(OVERLAY_ENV, OVERLAY)
    over = load_config("data")
    assert over["source"]["snapshot"] == "2026-12-15" and over["source"]["digest"] != base["source"]["digest"]
    assert over["source"]["name"] == base["source"]["name"]
    for key in ("processed", "models", "reports"):
        assert over["paths"][key].startswith("data/derived/tolerance-2026-12-15/") and over["paths"][key] != base["paths"][key]
    assert over["paths"]["raw"] == base["paths"]["raw"] and over["paths"]["paper"] == base["paths"]["paper"]
    assert {k: v for k, v in over.items() if k not in ("source", "paths")} == {k: v for k, v in base.items() if k not in ("source", "paths")}
    for name in ("backtest", "costs", "factors", "models", "paper", "portfolio"):
        assert load_config(name) == load_config(name, repo_root()) and (repo_root() / "config" / "tolerance" / f"{name}.toml").exists() is False


def test_a_logged_config_does_not_hold_the_snapshot_or_the_paths() -> None:
    # `config_id` matches entries across the two snapshots only while no logged config names either.
    state = experiments.run_state(repo_root(), {"name": "alpaca", "snapshot": "2026-12-15"})
    assert state["price_snapshot"] == "2026-12-15" and "config" not in state


def _shifted(frames: tuple[pd.DataFrame, ...], years: int = 5) -> dict[str, pd.DataFrame]:
    """The synthetic market moved `years` on, so its sessions run past a real last date."""
    out = {}
    for name, frame in zip(TABLES, frames, strict=True):
        frame = frame.copy()
        for col in frame.columns[frame.dtypes.astype(str).str.startswith("datetime")]:
            frame[col] = frame[col] + pd.DateOffset(years=years)
        out[name] = frame
    return out


def test_each_runner_under_the_overlay_stops_at_its_own_last_date(tmp_path, monkeypatch) -> None:
    long = _shifted(synthetic_market(seed=5))
    assert long["prices"]["date"].min() < pd.Timestamp("2026-11-13") and long["prices"]["date"].max() > pd.Timestamp("2026-11-16")
    shutil.copytree(repo_root() / "config", tmp_path / "config")
    (tmp_path / "config" / "tolerance" / "data.toml").write_text('[paths]\nprocessed = "processed"\n')
    monkeypatch.setenv(OVERLAY_ENV, OVERLAY)
    processed = resolve_path(load_config("data", tmp_path)["paths"]["processed"], tmp_path)
    for name, frame in long.items():
        keys = [c for c in ("date", "ticker", "valid_from") if c in frame.columns]
        write_parquet(frame, processed / f"{name}.parquet", keys)

    # Phases 2 to 4 load their tables as `load_tables(processed, market, sector_etfs, backtest_last(root))`.
    assert backtest_last(tmp_path) == pd.Timestamp("2026-11-15")
    tables = load_tables(processed, "SPY", MARKET_ETFS, backtest_last(tmp_path))
    sessions = long["prices"]["date"].drop_duplicates()
    assert tables.dates[-1] == sessions[sessions <= pd.Timestamp("2026-11-15")].max() < sessions.max()
    assert load_tables(processed, "SPY", MARKET_ETFS).dates[-1] > pd.Timestamp("2026-11-15")

    # Phase 5 cuts every long table at its development end.
    period = load_models_config(tmp_path).period
    assert period.development_end == dt.date(2025, 11, 13)
    earlier = _shifted(synthetic_market(seed=5), years=4)
    assert earlier["prices"]["date"].min() < pd.Timestamp("2025-11-13") < earlier["prices"]["date"].max()
    cut = development_tables(earlier, period)
    assert {name: frame["date"].max() for name, frame in cut.items() if "date" in frame.columns} == {
        name: earlier[name].loc[earlier[name]["date"] <= pd.Timestamp("2025-11-13"), "date"].max() for name in cut if "date" in cut[name].columns
    }
    assert all(frame["date"].max() <= pd.Timestamp("2025-11-13") for frame in cut.values() if "date" in frame.columns)
