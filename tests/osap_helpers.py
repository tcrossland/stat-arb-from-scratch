"""Synthetic stand-ins for Chen and Zimmermann's files: portfolio returns and a signal doc."""

from __future__ import annotations

import io

import numpy as np
import pandas as pd

from statarb.config import load_config
from statarb.data import osap

MONTHS = pd.date_range("1926-01-01", "2025-12-31", freq="BME")
EXTRA = "BM"     # a signal record 0012 does not name, present in the files as in the real ones


def portfolios(seed: int = 0) -> pd.DataFrame:
    """Long format as served: every signal with deciles 01 to 10 and LS, returns in percent."""
    rng = np.random.default_rng(seed)
    rows = []
    for signal, mean in zip((*osap.RECORD_SIGNALS, EXTRA), (1.0, 0.8, 0.6, 0.3, 0.5), strict=True):
        for port in [f"{i:02d}" for i in range(1, 11)] + [osap.LONG_SHORT]:
            ret = rng.normal(mean if port == osap.LONG_SHORT else 1.0, 4.0, len(MONTHS))
            rows.append(pd.DataFrame({"signalname": signal, "port": port, "date": MONTHS, "ret": ret, "signallag": 0.0, "Nlong": 100, "Nshort": 100}))
    return pd.concat(rows, ignore_index=True)


def signal_doc() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "Acronym": [*osap.RECORD_SIGNALS, EXTRA],
            "Cat.Signal": "Predictor",
            "Authors": ["Jegadeesh", "Jegadeesh and Titman", "Blitz, Huij and Martens", "Grinblatt and Moskowitz", "Rosenberg et al."],
            "Year": [1990, 1993, 2011, 1999, 1985],
            "SampleStartYear": [1934, 1964, 1930, 1963, 1973],
            "SampleEndYear": [1987, 1989, 2009, 1995, 1984],
        }
    )


def parquet_bytes(frame: pd.DataFrame) -> bytes:
    buf = io.BytesIO()
    frame.to_parquet(buf, index=False)
    return buf.getvalue()


def served(seed: int = 0) -> dict[str, bytes]:
    """URL -> bytes for every file the config names, as the release serves them."""
    settings = settings_from_config()
    csv = signal_doc().to_csv(index=False).encode("utf-8-sig")
    content = {"screened": parquet_bytes(portfolios(seed)), "original": parquet_bytes(portfolios(seed + 1)), "signal_doc": csv}
    return {osap.file_url(settings.dataset, settings.revision, path): content[name] for name, path in settings.files.items()}


def fake_fetch(files: dict[str, bytes], seen: list[str] | None = None) -> osap.Fetch:
    def fetch(url: str) -> bytes:
        if seen is not None:
            seen.append(url)
        return files[url]

    return fetch


def raw_settings() -> dict:
    return load_config("osap")


def settings_from_config(**snapshot) -> osap.Settings:
    raw = raw_settings()
    raw["snapshot"] = {**raw["snapshot"], **snapshot}
    return osap.parse_settings(raw)
