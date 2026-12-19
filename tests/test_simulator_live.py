"""Smoke tests that run the simulator as a live HTTP server.

The other simulator-backed tests forward requests to the FastAPI app
in-process via TestClient. These tests exercise the real transport
stack instead: a uvicorn server, actual sockets, and SimulatedAuth's
plain HTTP requests against it.
"""

from __future__ import annotations

import socket
import subprocess
import sys
import time
from typing import Generator

import pytest
import requests

from pyemvue import PyEmVue


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait_for_server(url: str, proc: subprocess.Popen, timeout: float = 15.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"simulator server exited early: {proc.returncode}")
        try:
            if requests.get(url, timeout=1).status_code == 200:
                return
        except requests.ConnectionError:
            time.sleep(0.2)
    raise TimeoutError(f"simulator server did not start within {timeout}s")


@pytest.fixture(scope="module")
def simulator_url() -> Generator[str, None, None]:
    pytest.importorskip("uvicorn")
    port = _free_port()
    proc = subprocess.Popen(
        [
            sys.executable, "-m", "uvicorn", "simulator.main:app",
            "--host", "127.0.0.1", "--port", str(port), "--log-level", "warning",
        ],
    )
    try:
        url = f"http://127.0.0.1:{port}"
        _wait_for_server(f"{url}/customers", proc)
        yield url
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


def test_login_and_devices_over_live_http(simulator_url: str) -> None:
    vue = PyEmVue()
    assert vue.login_simulator(host=simulator_url) is True
    devices = vue.get_devices_v1()
    assert devices
    assert any(d.device_type == "MONITOR" for d in devices)


def test_legacy_devices_prose_offline_since(simulator_url: str) -> None:
    """End-to-end: the simulator's prose offlineSince parses to a real datetime.

    Live /customers/devices sends offlineSince as "since Dec 1, 2026, 7:00 AM"
    style prose; the library must not silently fall back to datetime.min.
    """
    import datetime

    vue = PyEmVue()
    assert vue.login_simulator(host=simulator_url) is True
    devices = {d.device_gid: d for d in vue.get_devices()}

    # plug3 (gid 1003) is seeded offline at 2026-12-01 12:00 UTC; the
    # simulator renders it in the account zone (America/New_York, EST)
    offline = devices[1003]
    assert offline.connected is False
    assert offline.offline_since != datetime.datetime.min
    assert offline.offline_since.date() == datetime.date(2026, 12, 1)
    assert offline.offline_since.hour == 7

    # plug1 (gid 1001) is online and keeps the default sentinel
    online = devices[1001]
    assert online.connected is True
    assert online.offline_since == datetime.datetime.min


def test_outlet_toggle_over_live_http(simulator_url: str) -> None:
    vue = PyEmVue()
    assert vue.login_simulator(host=simulator_url) is True
    outlets, _ = vue.get_devices_status()
    assert outlets
    outlet = outlets[0]
    expected = not outlet.outlet_on
    updated = vue.update_outlet(outlet, on=expected)
    assert updated.outlet_on == expected