"""The rebuild tolerance: how far the experiment logs of a rebuild from a later snapshot differ from the published ones.

`compare` is a pure function of two logs. It matches entries by `config_id`, which comes from the
configuration and so is the same for a run on the pinned snapshot and one under the overlay
`config/tolerance` (the snapshot and the paths are in `run_state`, not in `config`). Phase 5 is the
exception: its entries also record dates taken from the market ETF's sessions (`DATA_DATES`), so they
match only while the later snapshot holds the same sessions; where they differ, the runner names them. For each metric it
returns the largest absolute difference, the entry it falls on and the number of entries that differ at
all. An entry on one side only, or a log that holds a `config_id` twice, raises.

The runner reads the published logs and the rebuilt ones for phases 2 to 5 and writes
`reports/tolerance/<later snapshot>.md`: a table per phase, statistics only. Run it with
`STATARB_CONFIG_OVERLAY=config/tolerance` set, after the six runners have been run under the same overlay.

    STATARB_CONFIG_OVERLAY=config/tolerance uv run python -m statarb.backtest.tolerance
"""

from __future__ import annotations

import argparse
import math
import sys
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any

from statarb.backtest.experiments import read
from statarb.backtest.trials import HOLDOUT_KINDS
from statarb.config import OVERLAY_ENV, load_config, overlay, repo_root, resolve_path

PHASES = ("phase-02", "phase-03", "phase-04", "phase-05")

# Dates phase 5 records in its logged configs from the tables, not from config: a path's first and last
# dates and the walk-forward's development end. They enter `config_id`.
DATA_DATES = ("first_date", "last_date", "development_end")

# Configuration keys a row's label shows beside the name, as `key=value`, so entries of one name can be told apart.
LABEL_KEYS = ("rule", "forecast", "book_size", "cost_bps", "source", "spread", "impact_coefficient", "no_trade_zone")


@dataclass(frozen=True)
class Difference:
    """One metric over the entries both logs hold."""

    metric: str
    largest: float                  # the largest absolute difference; inf where one side is null and the other is not
    config_id: str                  # the entry it falls on (the first in the earlier log's order on a tie; any entry when 0)
    entries_differing: int          # entries where the metric differs at all
    entries_compared: int           # entries that hold the metric


def _numeric(key: str) -> bool:
    try:
        float(key)
    except ValueError:
        return False
    return True


def leaves(value: Any, name: str = "") -> Iterator[tuple[str, tuple[int | str, ...], float | None]]:
    """The numeric leaves of a metrics value as (name, indices, number); a null is (name, indices, None).

    A list index is dropped from the name, so the blocks of a walk-forward are one metric, `blocks[].train_rows`,
    and kept apart in the indices. So is the key of a table keyed by numbers, such as the turnover at each
    partial-adjustment rate, which is one metric, `turnover_by_rate.*`. Strings and booleans are left out: they
    are labels, not measurements.
    """

    def walk(v: Any, path: str, idx: tuple[int | str, ...]) -> Iterator[tuple[str, tuple[int | str, ...], float | None]]:
        if isinstance(v, dict) and v and all(_numeric(str(k)) for k in v):
            for k in sorted(v):
                yield from walk(v[k], f"{path}.*", (*idx, str(k)))
        elif isinstance(v, dict):
            for k in sorted(v):
                yield from walk(v[k], f"{path}.{k}" if path else str(k), idx)
        elif isinstance(v, (list, tuple)):
            for i, item in enumerate(v):
                yield from walk(item, f"{path}[]", (*idx, i))
        elif v is None:
            yield path, idx, None
        elif isinstance(v, (int, float)) and not isinstance(v, bool):
            yield path, idx, float(v)

    yield from walk(value, name, ())


def _by_id(log: Iterable[Mapping[str, Any]], side: str) -> dict[str, Mapping[str, Any]]:
    out: dict[str, Mapping[str, Any]] = {}
    for e in log:
        if e["config_id"] in out:
            raise ValueError(f"the {side} log holds config_id {e['config_id']} twice: pass one run's entries, as `last_run` selects them")
        out[e["config_id"]] = e
    return out


def _difference(a: float | None, b: float | None) -> float:
    if a is None or b is None:
        return 0.0 if a is b else math.inf
    return abs(a - b)


def compare(earlier: Iterable[Mapping[str, Any]], later: Iterable[Mapping[str, Any]]) -> list[Difference]:
    """Per metric, the differences between the entries of two logs that share a `config_id`, in order of metric name.

    Raises ValueError for an entry on one side only, a repeated `config_id`, or two entries whose metrics
    do not have the same shape (a metric on one side only, or lists of different lengths).
    """
    a, b = _by_id(earlier, "earlier"), _by_id(later, "later")
    if a.keys() != b.keys():
        only_a, only_b = sorted(a.keys() - b.keys()), sorted(b.keys() - a.keys())
        raise ValueError(f"the logs hold different entries: {len(only_a)} only in the earlier ({only_a[:3]}), {len(only_b)} only in the later ({only_b[:3]})")
    largest: dict[str, tuple[float, str]] = {}
    differing: dict[str, int] = {}
    compared: dict[str, int] = {}
    for cid, left in a.items():
        mine = {(n, idx): v for n, idx, v in leaves(left["metrics"])}
        theirs = {(n, idx): v for n, idx, v in leaves(b[cid]["metrics"])}
        if mine.keys() != theirs.keys():
            raise ValueError(f"entry {cid} has different metrics in the two logs: {sorted(mine.keys() ^ theirs.keys())[:3]}")
        worst: dict[str, float] = {}
        for key, value in mine.items():
            name = key[0]
            worst[name] = max(worst.get(name, 0.0), _difference(value, theirs[key]))
        for name, d in worst.items():
            compared[name] = compared.get(name, 0) + 1
            differing[name] = differing.get(name, 0) + (d > 0)
            if name not in largest or d > largest[name][0]:
                largest[name] = (d, cid)
    return [Difference(name, largest[name][0], largest[name][1], differing[name], compared[name]) for name in sorted(largest)]


def data_dates(log: Iterable[Mapping[str, Any]]) -> set[tuple[str, str]]:
    """The dates a log's configs took from the tables (`DATA_DATES`), as (key, date) pairs."""
    return {(k, str(e["config"][k])) for e in log for k in DATA_DATES if e["config"].get(k) is not None}


def shifted_dates(earlier: Iterable[Mapping[str, Any]], later: Iterable[Mapping[str, Any]]) -> str:
    """A sentence naming the recorded dates on one side only, or "" when the two logs record the same ones."""
    a, b = data_dates(earlier), data_dates(later)
    if a == b:
        return ""
    return (
        f" The dates the entries took from the tables differ (the market ETF's sessions, or `[period]` of config/models.toml): {sorted(a - b)[:4]} only in the earlier, "
        f"{sorted(b - a)[:4]} only in the later."
    )


def last_run(log: Iterable[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """The entries of the last run that wrote any, a holdout read apart: one run's entries share `recorded_at`.

    A published log is append-only, so it holds every run of its phase and, in phase 5, the holdout's.
    """
    development = [e for e in log if e["config"].get("kind") not in HOLDOUT_KINDS]
    if not development:
        return []
    newest = max(e["recorded_at"] for e in development)
    return [e for e in development if e["recorded_at"] == newest]


def snapshots(log: Iterable[Mapping[str, Any]]) -> set[str]:
    return {e["price_snapshot"] for e in log}


def label(config: Mapping[str, Any]) -> str:
    """A short name for an entry from its configuration: the name it was logged under, else its main settings."""
    if config.get("name"):
        parts = [str(config["name"])]
    else:
        keys = ("kind", "signal", "lookback_days", "holding_days", "horizon", "vol_scaled", "fill", "cost_bps")
        parts = [f"{k}={config[k]}" for k in keys if config.get(k) is not None]
    extra = [f"{k}={config[k]}" for k in LABEL_KEYS if config.get(k) is not None]
    commission = config.get("commission")
    if isinstance(commission, Mapping) and commission.get("name"):
        extra.append(f"commission={commission['name']}")
    return ", ".join(parts + [e for e in extra if e not in parts])


def _fmt(x: float) -> str:
    return "inf" if math.isinf(x) else f"{x:.3g}"


def phase_section(phase: str, earlier: list[Mapping[str, Any]], later: list[Mapping[str, Any]]) -> str:
    """The report's table for one phase."""
    diffs = compare(earlier, later)
    configs = {e["config_id"]: e["config"] for e in earlier}
    lines = [
        f"## {phase}",
        "",
        f"{len(earlier)} entries on each side, matched by `config_id`. {sum(d.largest > 0 for d in diffs)} of {len(diffs)} metrics differ in at least one entry.",
        "",
        "| Metric | Largest absolute difference | Entry it falls on | Entries differing | Entries compared |",
        "|---|---|---|---|---|",
    ]
    for d in sorted(diffs, key=lambda d: (-d.largest, d.metric)):
        entry = f"{label(configs[d.config_id])} (`{d.config_id}`)" if d.largest else "—"
        lines.append(f"| `{d.metric}` | {_fmt(d.largest)} | {entry} | {d.entries_differing} | {d.entries_compared} |")
    return "\n".join(lines) + "\n"


def report(sections: Mapping[str, tuple[list[Mapping[str, Any]], list[Mapping[str, Any]]]], earlier_snapshot: str, later_snapshot: str) -> str:
    """The whole report: a table per phase, from each phase's earlier and later entries."""
    head = [
        f"# Rebuild tolerance: snapshot {later_snapshot} against {earlier_snapshot}",
        "",
        f"The experiment logs of phases 2 to 5 rebuilt from the snapshot of {later_snapshot}, against the published logs, from the snapshot of {earlier_snapshot}.",
        "Entries match by `config_id`. A difference is the absolute difference of a metric between the two entries; a metric that is null on one side only counts as `inf`.",
        "Strings, such as a model's file and hash, are not compared. A metric keyed by a number, such as the turnover at each partial-adjustment rate, is one row, `.*`.",
        "Where no entry differs, no entry is named.",
        "",
    ]
    return "\n".join(head) + "\n".join(phase_section(p, *sections[p]) + "\n" for p in sections)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--published", default="reports", help="the published reports folder, relative to the repository root")
    args = parser.parse_args(argv)

    root = repo_root()
    if overlay() is None:
        print(f"{OVERLAY_ENV} is not set: it must name the overlay the rebuild ran under", file=sys.stderr)
        return 2
    later_dir = resolve_path(load_config("data", root)["paths"]["reports"], root)
    later_snapshot = load_config("data", root)["source"]["snapshot"]
    published = resolve_path(args.published, root)
    if later_dir == published:
        print("the overlay's reports folder is the published one: nothing to compare", file=sys.stderr)
        return 2
    sections = {}
    earlier_snapshot = ""
    for phase in PHASES:
        earlier = last_run(read(published / phase / "experiments.jsonl"))
        later = last_run(read(later_dir / phase / "experiments.jsonl"))
        if not earlier or not later:
            print(f"{phase}: the {'published' if not earlier else 'rebuilt'} log is empty", file=sys.stderr)
            return 1
        if snapshots(later) != {later_snapshot} or len(snapshots(earlier)) != 1 or later_snapshot in snapshots(earlier):
            print(f"{phase}: the logs' snapshots are {sorted(snapshots(earlier))} and {sorted(snapshots(later))}, not an earlier one and {later_snapshot}", file=sys.stderr)
            return 1
        earlier_snapshot = next(iter(snapshots(earlier)))
        try:
            phase_section(phase, earlier, later)
        except ValueError as err:
            print(f"{phase}: {err}.{shifted_dates(earlier, later)}", file=sys.stderr)
            return 1
        sections[phase] = (earlier, later)
    text = report(sections, earlier_snapshot, later_snapshot)
    out = published / "tolerance" / f"{later_snapshot}.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text)
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
