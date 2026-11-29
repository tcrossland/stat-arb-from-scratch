"""Chen and Zimmermann's Open Source Asset Pricing portfolio returns (decision record 0012).

    uv run python -m statarb.data.osap --download
    uv run python -m statarb.data.osap

The first downloads the files `config/osap.toml` names, at the commit it names
for the release, into a raw snapshot `osap/<download date>/`, and prints the
lines that pin it. The second checks the pinned snapshot against its digest.
A release is a branch of the dataset, which can take new commits, so the commit,
not the release's name, fixes the bytes.

The data are monthly long-short portfolio returns, in percent, built by Chen
and Zimmermann from CRSP and published under CC BY 4.0. They are read for
comparison and description only: no build input, signal, rule, universe or
frozen record reads them. The code refuses a signal, construction or file that
record 0012 does not name.
"""

from __future__ import annotations

import argparse
import datetime as dt
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pandas as pd

from statarb.config import load_config, raw_store, repo_root
from statarb.data import cache

NAME = "osap"
HOST = "https://huggingface.co"
USER_AGENT = "stat-arb-from-scratch/1 (Python urllib)"
CITATION = (
    'Chen, A. Y. and Zimmermann, T. (2022), "Open Source Cross-Sectional Asset Pricing", '
    "Critical Finance Review 11(2): 207-264"
)
LICENCE = "CC BY 4.0"
LICENCE_URL = "https://creativecommons.org/licenses/by/4.0/"

# What record 0012 names, and nothing else.
RECORD_DATASET = "OpenSourceAP/CrossSection"
RECORD_RECENT = (2016, 2025)
RECORD_WORST_MONTHS = 5
RECORD_SIGNALS = ("STreversal", "Mom12m", "ResidualMomentum", "IndMom")
RECORD_FILES = {
    "screened": "Portfolios/Full Sets Alt/PredictorAltPorts_LiqScreen_ME_gt_NYSE20pct.parquet",
    "original": "Portfolios/Full Sets OP/PredictorPortsFull.parquet",
    "signal_doc": "SignalDoc.csv",
}
CONSTRUCTIONS = ("screened", "original")
FILLS = ("open_t1", "close_t")
LONG_SHORT = "LS"
PORT_COLUMNS = ("signalname", "port", "date", "ret", "Nlong", "Nshort")
COMMIT = re.compile(r"[0-9a-f]{40}")
DOC_COLUMNS = ("Acronym", "Authors", "Year", "SampleStartYear", "SampleEndYear")

Fetch = Callable[[str], bytes]


class RecordError(ValueError):
    """A setting or a request outside what decision record 0012 names."""


@dataclass(frozen=True)
class Control:
    """A raw-return control of record 0012 item 2."""

    signal: str
    lookback_days: int
    holding_days: int
    fill: str

    def label(self) -> str:
        return f"{self.signal} n={self.lookback_days}, k={self.holding_days}, {self.fill}"


@dataclass(frozen=True)
class Settings:
    dataset: str
    release: str
    revision: str          # the commit the release's branch pointed to when pinned
    files: Mapping[str, str]
    snapshot_date: str
    snapshot_digest: str
    comparison_signal: str
    comparison_construction: str
    controls: tuple[Control, ...]
    signals: tuple[str, ...]
    constructions: tuple[str, ...]
    recent: tuple[int, int]
    worst_months: int


def parse_settings(raw: Mapping[str, Any]) -> Settings:
    """`config/osap.toml` as settings, refused where it names anything record 0012 does not."""
    source, comparison, description = raw["source"], raw["comparison"], raw["description"]
    files = dict(source["files"])
    if files != RECORD_FILES:
        raise RecordError(f"[source.files] must be the files record 0012 names: {RECORD_FILES}")
    signals = tuple(description["signals"])
    constructions = tuple(description["constructions"])
    _named(signals, RECORD_SIGNALS, "signal")
    _named(constructions, CONSTRUCTIONS, "construction")
    if comparison["signal"] != "STreversal" or comparison["construction"] != "screened":
        raise RecordError("record 0012 compares with STreversal in the screened construction alone")
    controls = tuple(Control(c["signal"], int(c["lookback_days"]), int(c["holding_days"]), c["fill"]) for c in comparison["controls"])
    expected = (Control("raw", 1, 1, "open_t1"), Control("raw", 21, 21, "close_t"))
    if controls != expected:
        raise RecordError(f"record 0012 item 2 names two controls: {[c.label() for c in expected]}")
    if source["dataset"] != RECORD_DATASET:
        raise RecordError(f"record 0012 names the dataset {RECORD_DATASET}")
    if not COMMIT.fullmatch(str(source["revision"])):
        raise RecordError("[source] revision must be the 40-character commit the release's branch points to")
    first, last = (int(y) for y in description["recent"])
    if (first, last) != RECORD_RECENT or int(description["worst_months"]) != RECORD_WORST_MONTHS:
        raise RecordError(f"record 0012 item 5 fixes the recent years {list(RECORD_RECENT)} and {RECORD_WORST_MONTHS} worst months")
    snapshot = raw.get("snapshot", {})
    return Settings(
        dataset=source["dataset"],
        release=source["release"],
        revision=str(source["revision"]),
        files=files,
        snapshot_date=str(snapshot.get("date", "")),
        snapshot_digest=str(snapshot.get("digest", "")),
        comparison_signal=comparison["signal"],
        comparison_construction=comparison["construction"],
        controls=controls,
        signals=signals,
        constructions=constructions,
        recent=(first, last),
        worst_months=int(description["worst_months"]),
    )


def _named(values: tuple[str, ...], allowed: tuple[str, ...], what: str) -> None:
    unknown = [v for v in values if v not in allowed]
    if unknown or len(set(values)) != len(values) or not values:
        raise RecordError(f"record 0012 names the {what}s {list(allowed)}; got {list(values)}")


def load_settings(root: Path | None = None) -> Settings:
    return parse_settings(load_config("osap", root))


# Download ----------------------------------------------------------------------------------------------


def file_url(dataset: str, revision: str, path: str) -> str:
    """The address of one file at a commit of the dataset: `resolve/<commit>/<path>`, so the bytes are that commit's."""
    if not COMMIT.fullmatch(revision):
        raise RecordError(f"not a commit: {revision!r}")
    return f"{HOST}/datasets/{dataset}/resolve/{revision}/{urllib.parse.quote(path)}"


def snapshot_name(name: str, path: str) -> str:
    """The file's name in the snapshot: its config name with the source's suffix."""
    return name + Path(path).suffix.lower()


def https_fetch(
    opener: Callable[..., Any] = urllib.request.urlopen,
    sleep: Callable[[float], None] = time.sleep,
    retries: int = 3,
) -> Fetch:
    """GET over https with retries on a server error or a dropped connection. The only network access here."""

    def fetch(url: str) -> bytes:
        if urllib.parse.urlsplit(url).scheme != "https":
            raise ValueError("a file's address must be https")
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        for attempt in range(retries + 1):
            try:
                with opener(request, timeout=300) as response:
                    return response.read()
            except urllib.error.HTTPError as exc:
                if exc.code != 429 and exc.code < 500:
                    raise
                if attempt == retries:
                    raise
            except (urllib.error.URLError, TimeoutError):
                if attempt == retries:
                    raise
            sleep(10.0 * (attempt + 1))
        raise AssertionError("unreachable")

    return fetch


def download(fetch: Fetch, raw_root: Path, settings: Settings, today: dt.date, log: Callable[[str], None] = lambda m: None) -> Path:
    """One snapshot of the files `settings` names, at the release's pinned commit, kept as served; returns its path."""
    writer = cache.SnapshotWriter(raw_root, NAME, today)
    sources = {}
    for name, path in settings.files.items():
        url = file_url(settings.dataset, settings.revision, path)
        log(f"downloading {path}")
        writer.write_bytes(snapshot_name(name, path), fetch(url))
        sources[snapshot_name(name, path)] = url
    return writer.commit(
        {
            "source": NAME,
            "dataset": settings.dataset,
            "release": settings.release,
            "revision": settings.revision,
            "downloaded": today.isoformat(),
            "urls": sources,
            "citation": CITATION,
            "licence": LICENCE,
            "licence_url": LICENCE_URL,
        }
    )


# Reading -----------------------------------------------------------------------------------------------


def pinned_snapshot(raw_root: Path, settings: Settings) -> Path:
    """The snapshot `config/osap.toml` pins, verified against its digest. Refuses an unpinned one."""
    if not settings.snapshot_date or not settings.snapshot_digest:
        raise cache.SnapshotDigestError("config/osap.toml pins no snapshot: download one and pin its date and digest")
    path = cache.select_snapshot(raw_root, NAME, settings.snapshot_date, settings.snapshot_digest)
    manifest = cache.read_manifest(path)
    for key, value in (("release", settings.release), ("revision", settings.revision)):
        if manifest.get(key) != value:
            raise RecordError(f"{path}: {key} {manifest.get(key)!r} is not the configured {value!r}")
    return path


def read_portfolios(snapshot: Path, construction: str, signals: tuple[str, ...]) -> pd.DataFrame:
    """The long-short rows of the named signals in one construction: signalname, date, ret (percent), and the
    legs' counts Nlong and Nshort. Refuses a signal with two rows for one month."""
    _named(signals, RECORD_SIGNALS, "signal")
    _named((construction,), CONSTRUCTIONS, "construction")
    frame = pd.read_parquet(snapshot / snapshot_name(construction, RECORD_FILES[construction]), columns=list(PORT_COLUMNS))
    rows = frame[(frame["port"] == LONG_SHORT) & frame["signalname"].isin(signals)]
    missing = sorted(set(signals) - set(rows["signalname"]))
    if missing:
        raise RecordError(f"{construction}: no long-short rows for {missing}")
    out = rows.assign(date=pd.to_datetime(rows["date"]), ret=rows["ret"].astype(float))[["signalname", "date", "ret", "Nlong", "Nshort"]]
    out = out.dropna(subset=["ret"]).sort_values(["signalname", "date"]).reset_index(drop=True)
    twice = out[out.assign(month=out["date"].dt.to_period("M")).duplicated(["signalname", "month"], keep=False)]
    if not twice.empty:
        raise RecordError(f"{construction}: two long-short rows for one month: {sorted(set(twice['signalname']))}")
    return out


def read_signal_doc(snapshot: Path, signals: tuple[str, ...]) -> pd.DataFrame:
    """Each named signal's paper, publication year and sample years, by acronym."""
    _named(signals, RECORD_SIGNALS, "signal")
    doc = pd.read_csv(snapshot / snapshot_name("signal_doc", RECORD_FILES["signal_doc"]), encoding="utf-8-sig", usecols=list(DOC_COLUMNS))
    doc = doc.set_index("Acronym").loc[list(signals)]
    for column in ("Year", "SampleStartYear", "SampleEndYear"):
        doc[column] = doc[column].astype(int)
    return doc


# Runner ------------------------------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--download", action="store_true", help="download a new snapshot and print the lines that pin it")
    args = parser.parse_args(argv)
    root = repo_root()
    raw_root = raw_store(load_config("data", root)["paths"]["raw"], root)
    settings = load_settings(root)
    if args.download:
        path = download(https_fetch(), raw_root, settings, dt.date.today(), log=lambda m: print(m, file=sys.stderr))
        manifest = cache.read_manifest(path)
        print(f"{path}\n\nPin it in config/osap.toml:\n\n[snapshot]\ndate = \"{path.name}\"\ndigest = \"{manifest['digest']}\"")
        return 0
    path = pinned_snapshot(raw_root, settings)
    print(f"{path}: matches the pinned digest, release {settings.release}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
