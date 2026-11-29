"""Shared test configuration.

Tests never touch the network. They run on small synthetic fixtures; only the
data build reads the cache or downloads.
"""

from __future__ import annotations

import socket

import pytest


class NetworkAccessError(RuntimeError):
    pass


@pytest.fixture(autouse=True)
def _block_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def guard(*args: object, **kwargs: object) -> None:
        raise NetworkAccessError("tests must not access the network")

    monkeypatch.setattr(socket.socket, "connect", guard)
    monkeypatch.setattr(socket.socket, "connect_ex", guard)
    monkeypatch.setattr(socket, "create_connection", guard)


# --- phase 5 on the synthetic market, built once per session ------------------------------------------
# test_models_run, test_models_holdout and test_paper_choice all read the same development run, and the
# last two the same holdout read; each took seconds to build. They are read-only: a test that changes
# one works on a copy. The imports are inside, so a run that needs neither doesn't load the models.


@pytest.fixture(scope="session")
def phase5_development(tmp_path_factory):
    """The phase 5 development run: its settings, its model directory and its results."""
    from runner_helpers import market_long, market_settings
    from statarb.models.run import run_development

    s = market_settings()
    s.validate()
    models = tmp_path_factory.mktemp("phase5-development")
    return s, models, run_development(s, market_long(), models, {})


@pytest.fixture(scope="session")
def phase5_holdout(phase5_development, tmp_path_factory):
    """The holdout read after the development run: its model directory, the development log, and the read.

    The directory starts as a copy of the development models, so the development
    directory holds only what `run_development` wrote.
    """
    import shutil

    from runner_helpers import NOW, STATE, market_long, written
    from statarb.models.holdout import (
        check_ready,
        development_rates,
        development_trials,
        run_holdout,
    )
    from statarb.models.run import log_entries

    s, development, res = phase5_development
    log = written(log_entries(res.outcomes, res.logged, s.mc, s.cfg, STATE, NOW))
    models = tmp_path_factory.mktemp("phase5-holdout")
    shutil.copytree(development, models, dirs_exist_ok=True)
    read = run_holdout(s, market_long(), models, check_ready(log, s, STATE, repeat=False), development_trials(log, {}), development_rates(log))
    return models, log, read
