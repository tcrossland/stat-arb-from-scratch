"""Chen and Zimmermann's reversal series against the decile book, and eight of their series described (record 0012).

    uv run python -m statarb.backtest.reversal_comparison [--no-log]

Reads the snapshot `config/osap.toml` pins, the phase 0 and 1 tables and
`config/backtest.toml`. Runs the two raw-return controls of record 0012 item 2
with the phase 2 sweep's functions, compares their monthly gross returns with
the screened `STreversal` series, and describes the eight series of item 4.
Writes `reports/phase-08/reversal_comparison/<release>.md` and its chart, and
appends the two controls' entries to `reports/phase-08/reversal_comparison.jsonl`,
unless `--no-log`; a logged run refuses a tree with uncommitted changes.
`repository_trials` reads only each phase's `experiments.jsonl`, and its kind is
in `NOT_TRIALS`, so the entries add no trial.
"""

from __future__ import annotations

import argparse
import datetime as dt
import math
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from matplotlib.figure import Figure

from statarb.backtest import experiments
from statarb.backtest.config import BacktestConfig, load_backtest_config
from statarb.backtest.sweep import (
    Grids,
    Variant,
    build_grids,
    daily,
    fill,
    record,
    signal_of,
    targets,
)
from statarb.config import load_config, raw_store, repo_root, resolve_path
from statarb.data import cache, osap
from statarb.data.schema import exchange_calendar
from statarb.factors.report import save_figure
from statarb.paper.config import backtest_last
from statarb.signals.registry import make_signal
from statarb.signals.tables import Tables, load_tables

KIND = "published comparison"         # in statarb.backtest.trials.NOT_TRIALS
OUT_DIR = "phase-08"
REPORT_DIR = "reversal_comparison"    # one report and chart per release, named for it (record 0012 item 6)
LOG = "reversal_comparison.jsonl"
SERIES = "STreversal, screened"
# Their long-short return is on one long and one short dollar; the book's gross return is on its gross
# exposure, half on each side. The book's daily gross return is doubled to put both on one scale.
SCALE = 2.0
CONSTRUCTION_NAMES = {"screened": "above the NYSE's 20th size percentile", "original": "original papers' construction"}


# Description -------------------------------------------------------------------------------------------


def stats(ret: pd.Series) -> dict[str, float]:
    """Months, mean monthly return, its t-statistic (months taken as independent) and the sample skewness."""
    r = ret.dropna().astype(float)
    n = len(r)
    mean = float(r.mean()) if n else math.nan
    sd = float(r.std(ddof=1)) if n > 1 else math.nan
    t = mean / (sd / math.sqrt(n)) if n > 1 and sd > 0 else math.nan
    skew = float(r.skew()) if n > 2 else math.nan
    return {"months": n, "mean": mean, "t": t, "skew": skew}


def series_of(frame: pd.DataFrame, signal: str) -> pd.Series:
    """One signal's long-short returns from `osap.read_portfolios`' rows, indexed by month."""
    rows = frame[frame["signalname"] == signal]
    return pd.Series(rows["ret"].to_numpy(), index=pd.PeriodIndex(rows["date"], freq="M"), name=signal).sort_index()


def between(ret: pd.Series, first: int, last: int) -> pd.Series:
    years = ret.index.year
    return ret[(years >= first) & (years <= last)]


def by_decade(ret: pd.Series) -> pd.DataFrame:
    decades = (ret.index.year // 10) * 10
    rows = [{"decade": f"{d}s", **stats(ret[decades == d])} for d in sorted(set(decades))]
    return pd.DataFrame(rows, columns=["decade", "months", "mean", "t", "skew"])


def periods(doc: pd.Series, recent: tuple[int, int], last_year: int) -> list[tuple[str, int, int]]:
    """The periods of record 0012 item 5, by calendar year: the paper's sample, after it and up to its
    publication year, after that year, and the recent period. A period may be empty."""
    start, end, published = int(doc["SampleStartYear"]), int(doc["SampleEndYear"]), int(doc["Year"])
    return [
        ("paper's sample", start, end),
        ("after the sample, to publication", end + 1, published),
        ("after publication", published + 1, last_year),
        ("recent", recent[0], recent[1]),
    ]


def by_period(ret: pd.Series, doc: pd.Series, recent: tuple[int, int]) -> pd.DataFrame:
    last_year = int(ret.index.year.max())
    rows = [{"period": label, "years": f"{a} to {b}", **stats(between(ret, a, b))} for label, a, b in periods(doc, recent, last_year)]
    return pd.DataFrame(rows, columns=["period", "years", "months", "mean", "t", "skew"])


def worst(ret: pd.Series, k: int) -> pd.DataFrame:
    """The k worst months, worst first; ties broken by date."""
    frame = pd.DataFrame({"month": ret.index.astype(str), "ret": ret.to_numpy()})
    return frame.sort_values(["ret", "month"], kind="mergesort").head(k).reset_index(drop=True)


@dataclass(frozen=True)
class Described:
    signal: str
    construction: str
    first: pd.Period
    last: pd.Period
    decades: pd.DataFrame
    periods: pd.DataFrame
    worst: pd.DataFrame


def describe(portfolios: dict[str, pd.DataFrame], doc: pd.DataFrame, settings: osap.Settings) -> list[Described]:
    """Each named signal in each named construction: decades, periods and worst months."""
    out = []
    for signal in settings.signals:
        for construction in settings.constructions:
            ret = series_of(portfolios[construction], signal)
            out.append(
                Described(
                    signal,
                    construction,
                    ret.index.min(),
                    ret.index.max(),
                    by_decade(ret),
                    by_period(ret, doc.loc[signal], settings.recent),
                    worst(ret, settings.worst_months),
                )
            )
    return out


# Comparison --------------------------------------------------------------------------------------------


def control_variant(control: osap.Control, cfg: BacktestConfig) -> Variant:
    """A control as a phase 2 variant: the raw-return decile book, unscaled."""
    p = cfg.portfolio
    signal = make_signal(control.signal, lookback_days=control.lookback_days, vol_scaled=False, vol_window_days=p.vol_window_days, vol_min_observations=p.vol_min_observations)
    return Variant(control.signal, signal.source, control.lookback_days, False, control.holding_days)


def control_daily(control: osap.Control, tables: Tables, grids: Grids, cfg: BacktestConfig, sector_etfs: dict[str, str]) -> pd.Series:
    """The control's daily gross return on its gross exposure, through the sweep's own functions."""
    variant = control_variant(control, cfg)
    book = targets(variant, signal_of(variant, cfg, sector_etfs).scores(tables), tables, cfg)
    return daily(fill(book, grids, control.fill, cfg), cfg, control.fill, 0.0)["gross"]


def month_ends(sessions: pd.DatetimeIndex) -> pd.Series:
    """The last session of each calendar month, by month, from an exchange calendar's sessions."""
    return sessions.to_series().groupby(sessions.to_period("M")).max()


def monthly(gross: pd.Series, last_sessions: pd.Series, scale: float = SCALE) -> pd.Series:
    """Daily gross returns compounded by calendar month, in percent, on one long and one short dollar.
    The last month is dropped when the days end before its last session (`last_sessions`, by month), so no
    month is partial."""
    if gross.empty:
        return pd.Series(dtype=float, index=pd.PeriodIndex([], freq="M"))
    months = gross.index.to_period("M")
    out = (1.0 + scale * gross).groupby(months).prod().sub(1.0).mul(100.0)
    last = gross.index.max()
    if last < last_sessions[last.to_period("M")]:
        out = out.iloc[:-1]
    return out


def compound(pct: pd.Series) -> float:
    return float((1.0 + pct / 100.0).prod() - 1.0) * 100.0


@dataclass(frozen=True)
class Paired:
    first: pd.Period
    last: pd.Period
    months: int
    correlation: float
    mean_pct: float                       # the control's mean monthly return over the months both cover


@dataclass(frozen=True)
class Compared:
    pairs: dict[str, Paired]              # by control label: the series against that control, over the months both cover
    months: pd.DataFrame                  # by month: the series and every control, in percent, over the months all cover
    yearly: pd.DataFrame                  # by year of `months`: their count, then compounded returns in percent


def compare(series: pd.Series, controls: dict[str, pd.Series]) -> Compared:
    """Each control against the series over the months both cover (record 0012 item 3), and the yearly returns of
    all of them side by side over the months all cover."""
    pairs = {}
    for label, control in controls.items():
        both = pd.concat({SERIES: series, label: control}, axis=1, join="inner").dropna()
        pairs[label] = Paired(both.index.min(), both.index.max(), len(both), float(both[SERIES].corr(both[label])), float(both[label].mean()))
    frame = pd.concat({SERIES: series, **controls}, axis=1, join="inner").dropna()
    years = frame.groupby(frame.index.year)
    yearly = years.apply(lambda g: pd.Series({"months": len(g), **{c: compound(g[c]) for c in frame.columns}}))
    yearly.index.name = "year"
    return Compared(pairs, frame, yearly)


def legs(frame: pd.DataFrame, signal: str, months: pd.PeriodIndex) -> tuple[float, float]:
    """The median count of stocks in the long and the short leg of a signal's portfolio over the given months."""
    rows = frame[(frame["signalname"] == signal) & frame["date"].dt.to_period("M").isin(months)]
    return float(rows["Nlong"].median()), float(rows["Nshort"].median())


# Report ------------------------------------------------------------------------------------------------


def _num(value: Any, digits: int = 2) -> str:
    if isinstance(value, float):
        return "n/a" if not math.isfinite(value) else f"{value:.{digits}f}"
    return str(value)


def _table(header: list[str], rows: list[list[Any]]) -> str:
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    lines += ["| " + " | ".join(_num(v) for v in row) + " |" for row in rows]
    return "\n".join(lines) + "\n"


def yearly_chart(yearly: pd.DataFrame) -> Figure:
    fig = Figure(figsize=(8, 4))
    ax = fig.subplots()
    columns = [c for c in yearly.columns if c != "months"]
    width = 0.8 / len(columns)
    x = np.arange(len(yearly))
    for i, column in enumerate(columns):
        ax.bar(x + (i - (len(columns) - 1) / 2) * width, yearly[column], width, label=column)
    ax.axhline(0.0, color="black", linewidth=0.8)
    ax.set_xticks(x, [str(y) for y in yearly.index])
    ax.set_ylabel("compounded return, percent")
    ax.set_title("Yearly gross returns: the screened STreversal series and the two raw-return controls")
    ax.legend(fontsize=8)
    fig.tight_layout()
    return fig


def chart_name(release: str) -> str:
    return f"{release}.png"


def report_text(
    compared: Compared,
    described: list[Described],
    doc: pd.DataFrame,
    settings: osap.Settings,
    manifest: dict[str, Any],
    cfg: BacktestConfig,
    leg_sizes: tuple[float, float],
) -> str:
    """The report, a pure function of its inputs."""
    first, last = compared.months.index.min(), compared.months.index.max()
    years = len(compared.yearly)
    out = [
        "# Short-term reversal: Chen and Zimmermann's portfolio returns\n",
        ("Decision record 0012 names one published reversal series to compare with the decile book, and eight series to describe "
        "how reversal and momentum behaved before 2016. This report holds both. Generated by "
        "`statarb.backtest.reversal_comparison`; the plan is `docs/plans/archive/reversal-comparison.md`.\n"),
        "## Source\n",
        (f"Monthly long-short portfolio returns from Chen and Zimmermann's Open Source Asset Pricing data: dataset "
        f"`{settings.dataset}`, release `{manifest['release']}` at commit `{manifest['revision']}`, snapshot `{manifest['downloaded']}` "
        f"with digest `{manifest['digest']}`. "
        f"{osap.CITATION}. The data are licensed under [{osap.LICENCE}]({osap.LICENCE_URL}). The statistics below are computed by this "
        "project from their returns, not published by Chen and Zimmermann.\n"),
        "## Comparison\n",
        (f"The series is the long-short portfolio of `STreversal` among stocks {CONSTRUCTION_NAMES['screened']}, rebalanced at each "
        "month's last close. Each control is the phase 2 raw-return decile book, run with the sweep's functions under "
        f"`config/backtest.toml` from {cfg.period.start.isoformat()}, gross of costs and borrow. Its daily gross return is doubled, so it "
        "is on one long and one short dollar as the series is, and compounded by calendar month. A book filled at the open is offset "
        "from the series' month, last close to last close, by about a session at each month's end.\n"),
        "Each control against the series, over the months both cover:\n",
        _table(["control", "first month", "last month", "months", "correlation of monthly returns"], [[label, str(p.first), str(p.last), p.months, p.correlation] for label, p in compared.pairs.items()]),
        f"Yearly compounded returns, percent, over the months the series and every control cover, {first} to {last}:\n",
        _table(["year", "months", *[c for c in compared.yearly.columns if c != "months"]], [[str(y), int(r["months"]), *[r[c] for c in compared.yearly.columns if c != "months"]] for y, r in compared.yearly.iterrows()]),
        f"![Yearly returns]({chart_name(manifest['release'])})\n",
        "## Description\n",
        ("Mean monthly long-short return in percent and its t-statistic, the mean over its standard error with months taken as "
        "independent, by calendar decade and by period. Periods are calendar years: the original paper's sample, the years after it up "
        "to the paper's publication year, the years after that, and the recent period. Skewness is the sample skewness of monthly "
        f"returns. Constructions: screened, stocks {CONSTRUCTION_NAMES['screened']}; original, the {CONSTRUCTION_NAMES['original']}, "
        "microcaps included.\n"),
    ]
    for signal in settings.signals:
        paper = doc.loc[signal]
        mine = [d for d in described if d.signal == signal]
        out.append(f"### {signal}: {paper['Authors']} ({int(paper['Year'])})\n")
        out.append("Months covered: " + "; ".join(f"{d.construction} {d.first} to {d.last}" for d in mine) + ".\n")
        out.append(_table(["period", "years", "construction", "months", "mean", "t", "skew"], [[r["period"], r["years"], d.construction, r["months"], r["mean"], r["t"], r["skew"]] for d in mine for _, r in d.periods.iterrows()]))
        decades = sorted({dec for d in mine for dec in d.decades["decade"]})
        header = ["decade"] + [f"{d.construction} {h}" for d in mine for h in ("months", "mean", "t")]
        rows = []
        for dec in decades:
            row: list[Any] = [dec]
            for d in mine:
                hit = d.decades[d.decades["decade"] == dec]
                row += [int(hit["months"].iloc[0]), hit["mean"].iloc[0], hit["t"].iloc[0]] if len(hit) else [0, math.nan, math.nan]
            rows.append(row)
        out.append(_table(header, rows))
        out.append(f"The {settings.worst_months} worst months, percent:\n")
        out.append(_table(["construction", "month", "return"], [[d.construction, r["month"], r["ret"]] for d in mine for _, r in d.worst.iterrows()]))
    out += [
        "## What these statistics cannot say\n",
        ("- The comparison tests whether the book and an independent build move together, not whether they match in level. The series "
        "ranks on a month's return and rebalances monthly; the controls rank on one or 21 days and rebalance daily, a 1/*k* slice at a time.\n"),
        (f"- The universes differ: over the months compared, the series' legs held a median of {leg_sizes[0]:.0f} stocks long and "
        f"{leg_sizes[1]:.0f} short, above the NYSE's 20th size percentile, from CRSP; the book holds 30 a leg of the 300 most traded "
        "S&P 500 candidates, from Alpaca's prices. Both weight equally.\n"),
        (f"- A weak correlation alone is not evidence of a fault; a sign that disagrees in most years would be. {years} "
        f"{'year is one point' if years == 1 else f'years are {years} points'}.\n"),
        "- The t-statistics take months as independent. Each decade and period is one sample of one construction; no test across them is run.\n",
        "- Any explanation of a decline is a hypothesis, stated with the test that would settle it, on a page of its own.\n",
    ]
    return "\n".join(out)


def log_entries(controls: tuple[osap.Control, ...], compared: Compared, cfg: BacktestConfig, settings: osap.Settings, state: dict, now: dt.datetime) -> list[dict]:
    """One entry per control. `kind` marks it, and the log's name keeps it out of `repository_trials`."""
    entries = []
    for control in controls:
        label = control.label()
        config = {"kind": KIND, "series": SERIES, "release": settings.release, "revision": settings.revision, **record(control_variant(control, cfg), control.fill, 0.0, cfg)}
        pair = compared.pairs[label]
        metrics = {"months": pair.months, "first_month": str(pair.first), "last_month": str(pair.last), "correlation": pair.correlation, "mean_monthly_pct": pair.mean_pct}
        entries.append(experiments.entry(config, metrics, cfg.run.seed, state, now))
    return entries


@dataclass(frozen=True)
class Report:
    text: str
    chart: Figure
    compared: Compared


def run_report(
    portfolios: dict[str, pd.DataFrame],
    doc: pd.DataFrame,
    manifest: dict[str, Any],
    tables: Tables,
    cfg: BacktestConfig,
    settings: osap.Settings,
    sector_etfs: dict[str, str],
    last_sessions: pd.Series,
) -> Report:
    """The comparison and the description from explicit inputs: the snapshot's tables, the backtest's, and the last
    session of each month in the exchange calendar."""
    grids = build_grids(tables)
    controls = {c.label(): monthly(control_daily(c, tables, grids, cfg, sector_etfs), last_sessions) for c in settings.controls}
    comparison = portfolios[settings.comparison_construction]
    compared = compare(series_of(comparison, settings.comparison_signal), controls)
    leg_sizes = legs(comparison, settings.comparison_signal, compared.months.index)
    described = describe(portfolios, doc, settings)
    return Report(report_text(compared, described, doc, settings, manifest, cfg, leg_sizes), yearly_chart(compared.yearly), compared)


def write(report: Report, out_dir: Path, release: str) -> Path:
    """The report and its chart in `out_dir`, named for the release."""
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / f"{release}.md"
    target.write_text(report.text)
    save_figure(report.chart, out_dir / chart_name(release))
    return target


def logged_state(state: dict[str, Any], settings: osap.Settings) -> dict[str, Any]:
    """The run state a logged run records, refused unless the tree is clean: the first logged run is the one."""
    if state["git_dirty"] is not False:
        raise RuntimeError("the tree has uncommitted changes: a logged run is made from a clean tree (or pass --no-log)")
    return {**state, "osap_snapshot": settings.snapshot_date, "osap_digest": settings.snapshot_digest}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--no-log", action="store_true", help=f"do not append to {LOG}")
    args = parser.parse_args(argv)
    root = repo_root()
    data_cfg = load_config("data", root)
    sector_etfs = load_config("factors", root)["sector_etfs"]
    cfg = load_backtest_config(root)
    settings = osap.load_settings(root)
    snapshot = osap.pinned_snapshot(raw_store(data_cfg["paths"]["raw"], root), settings)
    signals = tuple(dict.fromkeys((settings.comparison_signal, *settings.signals)))
    constructions = tuple(dict.fromkeys((settings.comparison_construction, *settings.constructions)))
    portfolios = {c: osap.read_portfolios(snapshot, c, signals) for c in constructions}
    doc = osap.read_signal_doc(snapshot, settings.signals)
    state = None if args.no_log else logged_state(experiments.run_state(root), settings)
    tables = load_tables(resolve_path(data_cfg["paths"]["processed"], root), data_cfg["factors"]["market"], sector_etfs, backtest_last(root))
    calendar = load_config("paper", root)["run"]["calendar"]
    sessions = exchange_calendar(calendar, start=tables.dates[0], end=tables.dates[-1] + pd.offsets.MonthEnd(0)).sessions
    report = run_report(portfolios, doc, cache.read_manifest(snapshot), tables, cfg, settings, sector_etfs, month_ends(sessions))
    out_dir = resolve_path(data_cfg["paths"]["reports"], root) / OUT_DIR
    target = write(report, out_dir / REPORT_DIR, settings.release)
    if state is not None:
        experiments.append(out_dir / LOG, log_entries(settings.controls, report.compared, cfg, settings, state, dt.datetime.now(dt.UTC)))
    print(f"wrote {target.relative_to(root)}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
