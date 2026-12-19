"""The rebuild tolerance: the comparison of two experiment logs, its report, and the overlay it rebuilds under."""

from __future__ import annotations

import datetime as dt
import shutil

import numpy as np
import pandas as pd
import pytest

from helpers import (
    MARKET_ETFS,
    daily_snapshot,
    em_dash_breaches,
    flat_bars,
    synthetic_market,
)
from statarb.backtest import experiments, tolerance
from statarb.backtest.tolerance import (
    attribute,
    attribution_section,
    compare,
    last_run,
    snapshot_attribution,
)
from statarb.config import OVERLAY_ENV, load_config, repo_root, resolve_path
from statarb.data.alpaca import RuleError
from statarb.data.snapshot import PriceSnapshot
from statarb.io import write_parquet
from statarb.models.config import load_models_config
from statarb.models.run import development_tables
from statarb.paper.config import backtest_last
from statarb.paper.drift import BAR_CHANGE_COLUMNS, BAR_FIELDS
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
    assert "is named.\n\n## phase-02" in text and "## Attribution" not in text


# The attribution ----------------------------------------------------------------


def _changed(*bars: tuple[str, str, str]) -> pd.DataFrame:
    """`bar_changes` rows: (ticker, date, the one field changed)."""
    rows = []
    for ticker, date, field in bars:
        flags = {f: f == field for f in BAR_FIELDS}
        rows.append({"ticker": ticker, "date": pd.Timestamp(date), **flags, "price_change": 0.0, "split": False})
    return pd.DataFrame(rows, columns=BAR_CHANGE_COLUMNS)


def test_a_whole_date_rewrite_is_told_from_scattered_rows_and_checked_against_the_chain() -> None:
    direct = _changed(
        ("AAA", "2020-01-02", "volume"), ("BBB", "2020-01-02", "volume"), ("CCC", "2020-01-02", "high"),
        ("AAA", "2021-06-01", "close"), ("DDD", "2022-03-01", "volume"),
    )
    chain = [
        _changed(
            ("AAA", "2020-01-02", "volume"), ("BBB", "2020-01-02", "volume"),
            ("DDD", "2021-09-01", "close"),                                      # changed here, changed back below
            ("EEE", "2020-01-02", "volume"),                                     # a ticker the earlier snapshot lacks
        ),
        _changed(
            ("CCC", "2020-01-02", "high"), ("AAA", "2021-06-01", "close"), ("DDD", "2022-03-01", "volume"),
            ("DDD", "2021-09-01", "close"),
            ("AAA", "2023-02-01", "volume"),                                     # a session after the earlier snapshot ends
        ),
    ]
    tickers, end = {"AAA", "BBB", "CCC", "DDD"}, pd.Timestamp("2023-01-01")
    a = attribute(direct, chain, tickers, end)
    assert list(a.whole["date"]) == [pd.Timestamp("2020-01-02")] and a.whole.loc[0, "rows"] == 3
    assert a.whole.loc[0, "volume"] == 2 and a.whole.loc[0, "high"] == 1
    assert list(a.scattered["rows"]) == [1, 1] and int(a.scattered["close"].sum()) == 1
    assert (a.tickers, a.pairs, a.chain_rows, a.found_in_chain, a.undone, a.after_end) == (4, 2, 6, 5, 1, 1)
    assert attribute(direct, chain, tickers | {"EEE", "FFF", "GGG"}, end).whole.empty   # 3 of 7 is under half

    text = attribution_section(a, "2026-11-16", "2026-12-15")
    assert "- 5 bars on 3 dates differ." in text and "| 2020-01-02 | 3 | 0 | 1 | 0 | 0 | 2 |" in text
    assert "All 5 bars that differ overall are among them. 1 bar a pair changed no longer differs: a later snapshot changed it back." in text
    assert "The pairs also changed 1 bar on sessions after the snapshot of 2026-11-16 ends" in text
    missed = attribution_section(attribute(direct, chain[:1], tickers, end), "2026-11-16", "2026-12-15")
    assert "Of the 5 bars that differ overall, 2 are among them, and 3 are not: a snapshot between them lacked the ticker" in missed
    assert not em_dash_breaches(text)


def test_the_attribution_reads_the_two_snapshots_and_the_chain_between_them_only(tmp_path) -> None:
    raw, days = tmp_path / "raw", pd.bdate_range("2026-11-02", periods=6)
    base = np.array([10.0, 11.0, 12.0, 13.0, 14.0, 15.0])
    first = {t: flat_bars(days[:5], base[:5]) for t in ("AAA", "BBB", "CCC")}          # ends before days[5]
    second = {t: flat_bars(days, base) for t in first}
    for frame in second.values():
        frame.loc[1, "volume"] = 2e6                                             # a whole date rewritten
    second["CCC"].loc[2, "close"] = 12.5                                         # changed here, changed back in `third`
    third = {t: f.copy() for t, f in second.items()}
    third["BBB"].loc[3, "close"] = 13.5                                          # one of three: scattered
    third["CCC"].loc[2, "close"] = 12.0
    third["AAA"].loc[5, "volume"] = 3e6                                          # a session the first snapshot lacks
    after = {t: f.copy() for t, f in third.items()}
    after["AAA"].loc[4, "close"] = 15.0                                         # after the later snapshot: not read
    for name, bars in (("2026-11-09", first), ("2026-11-10", second), ("2026-11-11", third), ("2026-11-12", after)):
        daily_snapshot(raw, name, bars, str((pd.Timestamp(bars["AAA"]["date"].max()) + pd.Timedelta(days=1)).date()))
    a = snapshot_attribution(raw, "synthetic", "2026-11-09", "2026-11-11", None)
    assert a.tickers == 3 and list(a.whole["date"]) == [days[1]] and list(a.scattered["date"]) == [days[3]]
    assert (a.pairs, a.chain_rows, a.found_in_chain, a.undone, a.after_end) == (2, 5, 4, 1, 1)
    with pytest.raises(FileNotFoundError, match="the synthetic snapshot of 2026-11-13 is missing"):
        snapshot_attribution(raw, "synthetic", "2026-11-09", "2026-11-13", None)


def test_a_ticker_failing_a_rule_in_either_snapshot_is_left_out_of_the_chain_too(tmp_path, monkeypatch) -> None:
    # `bar_changes` skips a ticker that fails a rule in either snapshot it compares, so the direct comparison
    # never reads CCC; its changes between the two must not count as changed back.
    raw, days = tmp_path / "raw", pd.bdate_range("2026-11-02", periods=5)
    base = np.array([10.0, 11.0, 12.0, 13.0, 14.0])
    first = {t: flat_bars(days, base) for t in ("AAA", "BBB", "CCC")}
    second = {t: f.copy() for t, f in first.items()}
    third = {t: f.copy() for t, f in second.items()}
    third["CCC"].loc[2, "close"] = 12.5
    for name, bars in (("2026-11-09", first), ("2026-11-10", second), ("2026-11-11", third)):
        daily_snapshot(raw, name, bars, "2026-11-09")
    read = PriceSnapshot.bars

    def bars(self, ticker, rules):
        if self.path.name == "2026-11-09" and ticker == "CCC":
            raise RuleError("fails a rule in the earlier snapshot only")
        return read(self, ticker, rules)

    monkeypatch.setattr(PriceSnapshot, "bars", bars)
    a = snapshot_attribution(raw, "synthetic", "2026-11-09", "2026-11-11", None)
    assert a.tickers == 2
    assert (a.pairs, a.chain_rows, a.found_in_chain, a.undone, a.after_end) == (2, 0, 0, 0, 0)


# The runner -------------------------------------------------------------------


@pytest.fixture
def root(tmp_path, monkeypatch):
    shutil.copytree(repo_root() / "config", tmp_path / "config")
    (tmp_path / "config" / "tolerance" / "data.toml").write_text(
        '[source]\nsnapshot = "2026-12-15"\n[paths]\nreports = "rebuilt"\n'
    )
    monkeypatch.setattr(tolerance, "repo_root", lambda: tmp_path)
    monkeypatch.setattr(tolerance, "snapshot_attribution", lambda *args: attribute(_changed(("AAA", "2020-01-02", "volume")), [], {"AAA", "BBB", "CCC"}, pd.Timestamp("2026-11-16")))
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
    assert "## Attribution" in text and "- 1 bar on 1 date differs." in text
    assert "Of the 1 bar that differs overall, 0 are among them, and 1 is not" in text and "No bar a pair changed was changed back." in text


def test_without_the_snapshots_the_report_says_the_attribution_was_not_measured(root, tmp_path, monkeypatch, capsys) -> None:
    _write_logs(root)
    monkeypatch.setattr(tolerance, "snapshot_attribution", snapshot_attribution)
    monkeypatch.setenv("STATARB_RAW", str(tmp_path / "empty"))
    assert tolerance.main([]) == 0
    assert "no attribution" in capsys.readouterr().err
    text = (root / "reports" / "tolerance" / "2026-12-15.md").read_text()
    assert all(f"## {p}" in text for p in tolerance.PHASES)
    assert "## Attribution\n\nNot measured: the attribution needs both snapshots in the raw store, and " in text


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
