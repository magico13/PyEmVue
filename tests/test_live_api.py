"""Optional live tests that run read-only calls against the real Emporia API.

These tests are skipped unless all of the following are set:

- ``PYEMVUE_LIVE_TESTS=1``
- ``PYEMVUE_ID_TOKEN``, ``PYEMVUE_ACCESS_TOKEN``, ``PYEMVUE_REFRESH_TOKEN``

Design rules (see docs/live-tests.md):

1. Every write method on the client is replaced by a guard that raises, and
   the underlying auth request layer only allows ``GET``. Even a logic bug
   cannot mutate the account.
2. Assertions check structure and types only, with static failure messages.
   No device names, channel/circuit names, GIDs, addresses, timezones,
   emails, or usage values may appear in test output (pytest's assertion
   rewriting can echo expression values, so bare asserts on those fields are
   avoided in favor of the ``check`` helper).
"""

from __future__ import annotations

import os
from typing import Any

import pytest

from pyemvue import PyEmVue

pytestmark = pytest.mark.live

_REQUIRED_ENV = (
    "PYEMVUE_ID_TOKEN",
    "PYEMVUE_ACCESS_TOKEN",
    "PYEMVUE_REFRESH_TOKEN",
)


def _live_enabled() -> bool:
    return os.environ.get("PYEMVUE_LIVE_TESTS") == "1" and all(
        os.environ.get(name) for name in _REQUIRED_ENV
    )


requires_live = pytest.mark.skipif(
    not _live_enabled(), reason="live tests require PYEMVUE_LIVE_TESTS=1 and token env vars"
)

# Methods that can mutate account or device state. Guarded at the client
# level; the transport-level GET-only check below is the backstop.
_WRITE_METHODS = (
    "update_channel",
    "update_outlet",
    "update_charger",
    "post_evse_control",
    "set_evse_state",
    "set_evse_settings",
    "set_outlet_state",
    "set_excess_generation",
    "set_peak_demand_config",
)


def check(condition: bool, message: str) -> None:
    """Assert with a static message so no response data can leak into output."""
    if not condition:
        raise AssertionError(message)


def _install_guards(vue: PyEmVue) -> None:
    """Block every write path: client methods raise, and only GET reaches the wire."""
    for name in _WRITE_METHODS:
        def _guard(*args: Any, _name: str = name, **kwargs: Any) -> None:
            raise AssertionError(f"write method {_name} called during live tests")

        setattr(vue, name, _guard)

    for auth in (vue.auth, vue.auth_v1):
        if auth is None:
            continue
        original_request = auth.request

        def _get_only(method: str, path: str, *args: Any,
                       _original=original_request, **kwargs: Any) -> Any:
            if str(method).lower() != "get":
                raise AssertionError(
                    f"non-GET request blocked during live tests: {method} {path}"
                )
            return _original(method, path, *args, **kwargs)

        auth.request = _get_only


@pytest.fixture(scope="module")
def live_vue() -> PyEmVue:
    vue = PyEmVue()
    logged_in = vue.login(
        id_token=os.environ["PYEMVUE_ID_TOKEN"],
        access_token=os.environ["PYEMVUE_ACCESS_TOKEN"],
        refresh_token=os.environ["PYEMVUE_REFRESH_TOKEN"],
    )
    if not logged_in:
        pytest.skip("login with provided tokens failed (tokens may be expired/rotated)")
    _install_guards(vue)
    yield vue


@requires_live
def test_login_succeeds(live_vue: PyEmVue) -> None:
    check(live_vue.customer is not None, "customer details were not populated after login")


@requires_live
def test_devices_v1_structure(live_vue: PyEmVue) -> None:
    devices = live_vue.get_devices_v1()
    check(isinstance(devices, list) and len(devices) > 0, "no devices returned")
    for device in devices:
        check(isinstance(device.device_gid, int), "device_gid is not an int")
        check(isinstance(device.device_id, str) and device.device_id, "device_id missing")
        check(isinstance(device.device_type, str), "device_type missing")


@requires_live
def test_device_status_structure(live_vue: PyEmVue) -> None:
    outlets, chargers = live_vue.get_devices_status()
    check(isinstance(outlets, list), "outlets is not a list")
    check(isinstance(chargers, list), "chargers is not a list")
    for outlet in outlets:
        check(isinstance(outlet.outlet_on, bool), "outlet_on is not a bool")
        check(isinstance(outlet.connected, bool), "connected is not a bool")


@requires_live
def test_usages_v1_structure(live_vue: PyEmVue) -> None:
    # The V1 devices response includes vehicle entries with gid 0;
    # the usages endpoint rejects gid 0 with HTTP 403, so filter it out.
    devices = live_vue.get_devices_v1()
    gids = [d.device_gid for d in devices if d.device_gid > 0]
    check(len(gids) > 0, "no positive device gids on account")
    for gid in gids:
        usages = live_vue.get_device_list_usage_v1([gid])
        check(isinstance(usages, dict), "usages is not a dict")
        for usage in usages.values():
            for channel in usage.channels.values():
                check(
                    channel.usage is None or isinstance(channel.usage, (int, float)),
                    "channel usage is not numeric",
                )


@requires_live
def test_timeseries_structure(live_vue: PyEmVue) -> None:
    import datetime

    devices = live_vue.get_devices_v1()
    monitor_ids = [d.device_id for d in devices if d.device_type == "MONITOR"]
    if not monitor_ids:
        pytest.skip("no monitors on account")
    end = datetime.datetime.now(datetime.timezone.utc)
    series = live_vue.get_usage_timeseries(
        monitor_ids, end - datetime.timedelta(minutes=30), end, scale="MINUTE"
    )
    check(series.device_usage_series is not None, "no device_usage_series")
    for device in series.device_usage_series:
        for channel in device.channel_usage_series:
            check(isinstance(channel.usages, list), "usages is not a list")
            for point in channel.usages:
                check(
                    point is None
                    or point.value is None
                    or isinstance(point.value, (int, float)),
                    "timeseries point value is not numeric",
                )