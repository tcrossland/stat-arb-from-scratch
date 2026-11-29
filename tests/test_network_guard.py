"""The network guard in conftest.py holds in every test, under pytest-xdist workers too."""

from __future__ import annotations

import socket

import pytest

from conftest import NetworkAccessError


def test_a_connection_is_refused() -> None:
    with pytest.raises(NetworkAccessError):
        socket.create_connection(("192.0.2.1", 80), timeout=0.01)


def test_a_raw_socket_cannot_connect() -> None:
    with socket.socket() as s, pytest.raises(NetworkAccessError):
        s.connect(("192.0.2.1", 80))
