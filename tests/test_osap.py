"""Chen and Zimmermann's files: settings held to record 0012, the download, the pinned snapshot and reading."""

from __future__ import annotations

import datetime as dt
import io
import json
import urllib.error

import pandas as pd
import pytest

from osap_helpers import (
    EXTRA,
    fake_fetch,
    portfolios,
    raw_settings,
    served,
    settings_from_config,
)
from statarb.data import cache, osap

TODAY = dt.date(2026, 11, 30)


def _snapshot(tmp_path, seen=None):
    settings = settings_from_config()
    path = osap.download(fake_fetch(served(), seen), tmp_path, settings, TODAY)
    return path, settings_from_config(date=path.name, digest=cache.read_manifest(path)["digest"])


def test_the_config_names_what_record_0012_names() -> None:
    settings = settings_from_config()
    assert settings.signals == osap.RECORD_SIGNALS
    assert settings.constructions == osap.CONSTRUCTIONS
    assert dict(settings.files) == osap.RECORD_FILES
    assert [c.label() for c in settings.controls] == ["raw n=1, k=1, open_t1", "raw n=21, k=21, close_t"]


@pytest.mark.parametrize(
    "section, key, value",
    [
        ("description", "signals", ["STreversal", "BM"]),
        ("description", "recent", [2015, 2025]),
        ("description", "worst_months", 10),
        ("source", "dataset", "OpenSourceAP/Other"),
        ("source", "revision", "Data-Release-2026.10"),
        ("description", "constructions", ["screened", "value-weighted"]),
        ("comparison", "signal", "Mom12m"),
        ("comparison", "construction", "original"),
        ("comparison", "controls", [{"signal": "raw", "lookback_days": 5, "holding_days": 5, "fill": "open_t1"}]),
    ],
)
def test_settings_outside_the_record_are_refused(section, key, value) -> None:
    raw = raw_settings()
    raw[section][key] = value
    with pytest.raises(osap.RecordError):
        osap.parse_settings(raw)


def test_another_file_is_refused() -> None:
    raw = raw_settings()
    raw["source"]["files"]["daily"] = "DailyPortfolios/Predictor.parquet"
    with pytest.raises(osap.RecordError):
        osap.parse_settings(raw)


def test_urls_name_the_commit_and_quote_the_path() -> None:
    commit = "dd1054254c4501776432caa6d7ce5ecd9586f6a9"
    url = osap.file_url("OpenSourceAP/CrossSection", commit, "Portfolios/Full Sets OP/PredictorPortsFull.parquet")
    assert url == f"https://huggingface.co/datasets/OpenSourceAP/CrossSection/resolve/{commit}/Portfolios/Full%20Sets%20OP/PredictorPortsFull.parquet"
    with pytest.raises(osap.RecordError):
        osap.file_url("OpenSourceAP/CrossSection", "Data-Release-2026.10", "SignalDoc.csv")


def test_download_keeps_the_files_as_served_with_their_sources_in_the_manifest(tmp_path) -> None:
    seen: list[str] = []
    path, _ = _snapshot(tmp_path, seen)
    assert path == tmp_path / "osap" / TODAY.isoformat()
    settings = settings_from_config()
    assert len(seen) == 3 and all(f"/resolve/{settings.revision}/" in url for url in seen)
    manifest = cache.read_manifest(path)
    assert (manifest["release"], manifest["revision"]) == (settings.release, settings.revision)
    assert manifest["licence"] == "CC BY 4.0" and "Chen" in manifest["citation"]
    assert sorted(manifest["files"]) == ["original.parquet", "screened.parquet", "signal_doc.csv"]
    for name, url in manifest["urls"].items():
        assert (path / name).read_bytes() == served()[url]


def test_an_unpinned_snapshot_is_refused(tmp_path) -> None:
    _snapshot(tmp_path)
    with pytest.raises(cache.SnapshotDigestError):
        osap.pinned_snapshot(tmp_path, settings_from_config(date="", digest=""))


def test_a_snapshot_whose_digest_differs_from_the_pin_is_refused(tmp_path) -> None:
    path, _ = _snapshot(tmp_path)
    with pytest.raises(cache.SnapshotDigestError):
        osap.pinned_snapshot(tmp_path, settings_from_config(date=path.name, digest="0" * 64))


@pytest.mark.parametrize("key, value", [("release", "Data-Release-2025.10"), ("revision", "f" * 40)])
def test_a_snapshot_of_another_release_or_commit_is_refused(tmp_path, key, value) -> None:
    _, pinned = _snapshot(tmp_path)
    raw = raw_settings()
    raw["source"][key] = value
    raw["snapshot"] = {"date": pinned.snapshot_date, "digest": pinned.snapshot_digest}
    with pytest.raises(osap.RecordError):
        osap.pinned_snapshot(tmp_path, osap.parse_settings(raw))


def test_reading_keeps_the_long_short_rows_of_the_named_signals(tmp_path) -> None:
    _, pinned = _snapshot(tmp_path)
    path = osap.pinned_snapshot(tmp_path, pinned)
    frame = osap.read_portfolios(path, "screened", osap.RECORD_SIGNALS)
    assert list(frame.columns) == ["signalname", "date", "ret", "Nlong", "Nshort"]
    assert set(frame["signalname"]) == set(osap.RECORD_SIGNALS)
    assert len(frame) == 4 * 1200
    with pytest.raises(osap.RecordError):
        osap.read_portfolios(path, "screened", ("STreversal", EXTRA))
    doc = osap.read_signal_doc(path, osap.RECORD_SIGNALS)
    assert list(doc.index) == list(osap.RECORD_SIGNALS)
    assert doc.loc["STreversal", ["SampleStartYear", "SampleEndYear", "Year"]].tolist() == [1934, 1987, 1990]


def test_two_rows_for_one_month_are_refused(tmp_path) -> None:
    frame = portfolios()
    frame = pd.concat([frame, frame[(frame["signalname"] == "Mom12m") & (frame["port"] == osap.LONG_SHORT)].head(1)], ignore_index=True)
    snapshot = tmp_path / "snap"
    snapshot.mkdir()
    frame.to_parquet(snapshot / "screened.parquet", index=False)
    with pytest.raises(osap.RecordError, match="Mom12m"):
        osap.read_portfolios(snapshot, "screened", osap.RECORD_SIGNALS)


class _Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_fetch_retries_a_server_error_and_refuses_http() -> None:
    calls, waits = [], []

    def opener(request, timeout):
        calls.append(request.full_url)
        if len(calls) == 1:
            raise urllib.error.HTTPError(request.full_url, 503, "busy", {}, None)
        return _Response(b"data")

    fetch = osap.https_fetch(opener=opener, sleep=waits.append)
    assert fetch("https://huggingface.co/x") == b"data"
    assert len(calls) == 2 and waits == [10.0]
    with pytest.raises(ValueError):
        fetch("http://huggingface.co/x")


def test_fetch_does_not_retry_a_refusal() -> None:
    def opener(request, timeout):
        raise urllib.error.HTTPError(request.full_url, 404, "missing", {}, None)

    with pytest.raises(urllib.error.HTTPError):
        osap.https_fetch(opener=opener, sleep=lambda s: None)("https://huggingface.co/x")


def test_the_manifest_is_valid_json_and_the_snapshot_read_only(tmp_path) -> None:
    path, _ = _snapshot(tmp_path)
    json.loads((path / cache.MANIFEST).read_text())
    assert not (path / "screened.parquet").stat().st_mode & 0o222
    assert pd.read_parquet(path / "screened.parquet").shape[0] == 5 * 11 * 1200
