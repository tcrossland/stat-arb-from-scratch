"""The rebuild tolerance: how far the experiment logs of a rebuild from a later snapshot differ from the published ones.

`compare` is a pure function of two logs. It matches entries by `config_id`, which comes from the
configuration and so is the same for a run on the pinned snapshot and one under the overlay
`config/tolerance` (the snapshot and the paths are in `run_state`, not in `config`). Phase 5 is the
exception: its entries also record dates taken from the market ETF's sessions (`DATA_DATES`), so they
match only while the later snapshot holds the same sessions; where they differ, the runner names them. For each metric it
returns the largest absolute difference, the entry it falls on and the number of entries that differ at
all. An entry on one side only, or a log that holds a `config_id` twice, raises.

`attribute` is a pure function of the bars that differ between the two price snapshots
(`statarb.paper.drift.bar_changes`): it splits them into dates rewritten whole and scattered rows, and
checks them against the daily snapshots between the two, each against the one before, as the drift
reports compare them.

The runner reads the published logs and the rebuilt ones for phases 2 to 5, and the two snapshots and
those between them from the raw store, and writes `reports/tolerance/<later snapshot>.md`: a table per
phase and the attribution, statistics only. Run it with
`STATARB_CONFIG_OVERLAY=config/tolerance` set, after the seven runners of the rebuild have been run under the same overlay.

    STATARB_CONFIG_OVERLAY=config/tolerance uv run python -m statarb.backtest.tolerance
"""

from __future__ import annotations

import argparse
import math
import sys
from collections.abc import Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pandas as pd

from statarb.backtest.experiments import read
from statarb.backtest.trials import HOLDOUT_KINDS
from statarb.config import (
    OVERLAY_ENV,
    load_config,
    overlay,
    raw_store,
    repo_root,
    resolve_path,
)
from statarb.data import cache
from statarb.data.alpaca import Rules
from statarb.data.build import price_rules
from statarb.data.schema import DATE, TICKER
from statarb.data.snapshot import PriceSnapshot
from statarb.paper.drift import (
    COUNTED_FIELDS,
    bar_changes,
    changes_by_date,
    snapshot_pairs,
)

PHASES = ("phase-02", "phase-03", "phase-04", "phase-05")

# Dates phase 5 records in its logged configs from the tables, not from config: a path's first and last
# dates and the walk-forward's development end. They enter `config_id`.
DATA_DATES = ("first_date", "last_date", "development_end")

# Configuration keys a row's label shows beside the name, as `key=value`, so entries of one name can be told apart.
LABEL_KEYS = ("rule", "forecast", "book_size", "cost_bps", "source", "spread", "impact_coefficient", "no_trade_zone")

# A date counts as rewritten whole when at least this share of the tickers both snapshots hold changed a bar on it.
WHOLE_DATE_SHARE = 0.5


@dataclass(frozen=True)
class Difference:
    """One metric over the entries both logs hold."""

    metric: str
    largest: float                  # the largest absolute difference; inf where one side is null and the other is not
    config_id: str                  # the entry it falls on (the first in the earlier log's order on a tie; any entry when 0)
    entries_differing: int          # entries where the metric differs at all
    entries_compared: int           # entries that hold the metric


@dataclass(frozen=True)
class Attribution:
    """The bars that differ between two snapshots, by date, and the same bars in the daily snapshots between them."""

    tickers: int                    # tickers both snapshots hold and pass the rules in, the ones `bar_changes` compares
    whole: pd.DataFrame             # `changes_by_date` rows of the dates rewritten whole
    scattered: pd.DataFrame         # `changes_by_date` rows of every other date with a changed bar
    pairs: int                      # pairs of consecutive daily snapshots in the chain
    chain_rows: int                 # distinct bars any pair changed, on the tickers and dates both snapshots hold
    found_in_chain: int             # bars that differ between the two snapshots and that a pair changed
    undone: int                     # bars a pair changed, on those tickers and dates, that no longer differ
    after_end: int                  # bars a pair changed on those tickers after the earlier snapshot ends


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


def _bar_keys(bars: pd.DataFrame) -> set[tuple[str, pd.Timestamp]]:
    return set(zip(bars[TICKER], pd.to_datetime(bars[DATE]), strict=True))


def attribute(
    direct: pd.DataFrame, chain: list[pd.DataFrame], tickers: Collection[str], end: pd.Timestamp, share: float = WHOLE_DATE_SHARE
) -> Attribution:
    """Split `direct`, the `bar_changes` between two snapshots, into dates rewritten whole and scattered rows,
    and check it against `chain`, the `bar_changes` of each pair of consecutive snapshots between them.

    `tickers` are those both snapshots hold and pass the rules in, and `end` is the earlier snapshot's
    `end_exclusive`: `direct` compares only bars of those tickers before it. The chain is checked on the same bars. Its later pairs
    also compare sessions after `end`, which `direct` cannot hold; they are counted apart, in `after_end`.

    A date is rewritten whole when its changed bars number at least `share` of `tickers`. A bar a pair
    changed and a later pair changed back is in the chain but not in `direct`. A bar in `direct` but in no
    pair is one the chain skipped: a snapshot between them lacked the ticker or failed it on a rule.
    """
    by_date = changes_by_date(direct)
    whole = by_date["rows"] >= share * len(tickers)
    keys = _bar_keys(direct)
    held = set(tickers)
    chained = {k for k in set().union(*(_bar_keys(b) for b in chain)) if k[0] in held}
    within = {k for k in chained if k[1] < end}
    return Attribution(
        tickers=len(held),
        whole=by_date[whole].reset_index(drop=True),
        scattered=by_date[~whole].reset_index(drop=True),
        pairs=len(chain),
        chain_rows=len(within),
        found_in_chain=len(keys & within),
        undone=len(within - keys),
        after_end=len(chained - within),
    )


def snapshot_attribution(raw_root: Path, source: str, earlier: str, later: str, rules: Rules | None) -> Attribution:
    """`attribute` on the raw snapshots: the two named, and every complete one between them."""
    old, new = raw_root / source / earlier, raw_root / source / later
    for path in (old, new):
        if not cache.is_complete(path):
            raise FileNotFoundError(f"the {source} snapshot of {path.name} is missing or incomplete")
    chain = [bar_changes(a, b, rules) for a, b in snapshot_pairs(raw_root, source, earlier) if b.name <= later]
    first, last = PriceSnapshot.open(old), PriceSnapshot.open(new)
    tickers = _compared(first, rules) & _compared(last, rules)
    return attribute(bar_changes(old, new, rules), chain, tickers, pd.Timestamp(first.manifest["end_exclusive"]))


def _compared(snap: PriceSnapshot, rules: Rules | None) -> set[str]:
    """The tickers of a snapshot that `bar_changes` reads: every one but those failing a rule."""
    _, failed = snap.read_all(rules)
    return set(snap.tickers()) - set(failed)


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


def _n(count: int, noun: str) -> str:
    """A count and its noun, singular for one: `_n(1, "bar")` is "1 bar"."""
    return f"{count} {noun}" if count == 1 else f"{count} {noun}s"


def _verb(count: int, one: str, many: str) -> str:
    return one if count == 1 else many


def attribution_section(a: Attribution, earlier_snapshot: str, later_snapshot: str) -> str:
    """The report's attribution: counts and dates only."""
    whole_rows, scattered_rows = int(a.whole["rows"].sum()), int(a.scattered["rows"].sum())
    total, closes = whole_rows + scattered_rows, int(a.scattered["close"].sum())
    lines = [
        "## Attribution",
        "",
        (
            f"The bars of the snapshot of {later_snapshot} that differ from those of {earlier_snapshot} on the dates both hold, "
            f"read with today's rules as the drift report reads them. {_n(a.tickers, 'ticker')} {_verb(a.tickers, 'is', 'are')} in both and pass the rules in both."
        ),
        "",
        f"- {_n(total, 'bar')} on {_n(len(a.whole) + len(a.scattered), 'date')} {_verb(total, 'differs', 'differ')}.",
        (
            f"- {_n(len(a.whole), 'date')} {_verb(len(a.whole), 'was', 'were')} rewritten whole, {_n(whole_rows, 'bar')}: "
            f"a date counts as whole when at least {WHOLE_DATE_SHARE:.0%} of the tickers in both changed a bar on it."
        ),
        (
            f"- The other {_n(scattered_rows, 'bar')} {_verb(scattered_rows, 'is', 'are')} scattered over {_n(len(a.scattered), 'date')}. "
            f"{closes} of them {_verb(closes, 'changes', 'change')} the close."
        ),
        "",
    ]
    if len(a.whole):
        lines += [
            "The dates rewritten whole, with the bars changed and how many of them change each field:",
            "",
            "| Date | Bars | " + " | ".join(f.capitalize() for f in COUNTED_FIELDS) + " |",
            "|---" * (2 + len(COUNTED_FIELDS)) + "|",
        ]
        for r in a.whole.itertuples(index=False):
            lines.append(f"| {pd.Timestamp(r.date):%Y-%m-%d} | {r.rows} | " + " | ".join(str(getattr(r, f)) for f in COUNTED_FIELDS) + " |")
        lines.append("")
    missed = total - a.found_in_chain
    if not missed:
        found = f"{'The one bar' if total == 1 else f'All {total} bars'} that {_verb(total, 'differs', 'differ')} overall {_verb(total, 'is', 'are')} among them."
    else:
        found = (
            f"Of the {_n(total, 'bar')} that {_verb(total, 'differs', 'differ')} overall, {a.found_in_chain} {_verb(a.found_in_chain, 'is', 'are')} "
            f"among them, and {missed} {_verb(missed, 'is', 'are')} not: a snapshot between them lacked the ticker or failed it on a rule, "
            "so its pairs skipped it."
        )
    if a.undone:
        undone = (
            f"{_n(a.undone, 'bar')} a pair changed {_verb(a.undone, 'no longer differs', 'no longer differ')}: "
            f"a later snapshot changed {_verb(a.undone, 'it', 'them')} back."
        )
    else:
        undone = "No bar a pair changed was changed back."
    lines += [
        (f"The {_n(a.pairs, 'pair')} of daily snapshots between them, each against the one before as the drift reports compare them, "
        f"changed {_n(a.chain_rows, 'distinct bar')} on the tickers and dates both snapshots compare. {found} {undone} "
        f"The pairs also changed {_n(a.after_end, 'bar')} on sessions after the snapshot of {earlier_snapshot} ends, "
        "which this comparison does not cover."),
        "",
    ]
    return "\n".join(lines)


def report(
    sections: Mapping[str, tuple[list[Mapping[str, Any]], list[Mapping[str, Any]]]],
    earlier_snapshot: str,
    later_snapshot: str,
    attribution: Attribution | str | None = None,
) -> str:
    """The whole report: a table per phase, from each phase's earlier and later entries, then the attribution,
    or the reason it was not measured."""
    head = [
        f"# Rebuild tolerance: snapshot {later_snapshot} against {earlier_snapshot}",
        "",
        f"The experiment logs of phases 2 to 5 rebuilt from the snapshot of {later_snapshot}, against the published logs, from the snapshot of {earlier_snapshot}.",
        "",
        "Entries match by `config_id`. A difference is the absolute difference of a metric between the two entries; a metric that is null on one side only counts as `inf`.",
        "Strings, such as a model's file and hash, are not compared. A metric keyed by a number, such as the turnover at each partial-adjustment rate, is one row, `.*`.",
        "Where no entry differs, no entry is named.",
        "",
        "",
    ]
    if isinstance(attribution, Attribution):
        tail = "\n" + attribution_section(attribution, earlier_snapshot, later_snapshot)
    elif attribution:
        tail = f"\n## Attribution\n\nNot measured: {attribution}.\n"
    else:
        tail = ""
    return "\n".join(head) + "\n".join(phase_section(p, *sections[p]) + "\n" for p in sections) + tail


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
    cfg = load_config("data", root)
    source = cfg["source"]["name"]
    try:
        attribution = snapshot_attribution(raw_store(cfg["paths"]["raw"], root), source, earlier_snapshot, later_snapshot, price_rules(source, root))
    except FileNotFoundError as err:
        # A reader rebuilding from their own snapshot has no copy of the one behind the published logs.
        attribution = f"the attribution needs both snapshots in the raw store, and {err}"
        print(f"no attribution: {err}", file=sys.stderr)
    text = report(sections, earlier_snapshot, later_snapshot, attribution)
    out = published / "tolerance" / f"{later_snapshot}.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text)
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
