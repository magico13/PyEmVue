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
from pyemvue.device import VueDevice, VueDeviceChannel
from pyemvue.enums import Scale, Unit
from pyemvue.pyemvue import (
    API_CHART_USAGE,
    API_CUSTOMER_DEVICES,
    API_DEVICES_USAGE,
    API_GET_STATUS,
    _format_time,
)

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
def test_legacy_devices_payload_vocabulary(live_vue: PyEmVue) -> None:
    """Pin legacy device payload details observed live: no zipCode, string combinedVue."""
    response = live_vue.auth.request("get", API_CUSTOMER_DEVICES)
    response.raise_for_status()
    devices = response.json().get("devices") or []
    check(len(devices) > 0, "no devices in legacy customers/devices response")
    for device in devices:
        location = device.get("locationProperties")
        if isinstance(location, dict):
            # Live stopped including zipCode here (older captures had it);
            # its return or further key removal is drift worth catching
            check(
                "zipCode" not in location,
                "locationProperties again includes zipCode (live shape drift)",
            )
        combined = device.get("combinedVue", None)
        check(
            combined is None or isinstance(combined, str),
            "combinedVue is neither null nor a string",
        )
        parsed = VueDevice().from_json_dictionary(device)
        if combined is None or str(combined).strip().lower() in {"", "none", "false"}:
            check(
                parsed.combined_vue is False,
                "unset combinedVue string parsed as combined",
            )


@requires_live
def test_v1_devices_combined_vue_vocabulary(live_vue: PyEmVue) -> None:
    """Pin V1 combined_vue string vocabulary (live sends "NONE", not null/true)."""
    auth_v1 = live_vue.auth_v1
    check(auth_v1 is not None, "no v1 auth session after login")
    response = auth_v1.request("get", "customers/devices")
    response.raise_for_status()
    devices = response.json().get("devices") or []
    check(len(devices) > 0, "no devices in v1 customers/devices response")
    for device in devices:
        combined = device.get("combined_vue", None)
        check(
            combined is None or isinstance(combined, str),
            "combined_vue is neither null nor a string",
        )
        parsed = VueDevice().from_json_dictionary(device)
        if combined is None or str(combined).strip().lower() in {"", "none", "false"}:
            check(
                parsed.combined_vue is False,
                "unset combined_vue string parsed as combined",
            )


@requires_live
def test_chart_usage_day_scale_and_range_limit(live_vue: PyEmVue) -> None:
    """Chart endpoint supports day scales and rejects ranges past the live limit."""
    import datetime

    devices = live_vue.get_devices_v1()
    monitors = [d for d in devices if d.device_type == "MONITOR"]
    if not monitors:
        pytest.skip("no monitors on account")
    channel = VueDeviceChannel(gid=monitors[0].device_gid, channelNum="1,2,3")
    end = datetime.datetime.now(datetime.timezone.utc)
    start = end - datetime.timedelta(days=7)

    # Day scale is accepted and returns one sample per interval
    usage, _ = live_vue.get_chart_usage(
        channel,
        start=start,
        end=end,
        scale=Scale.DAY.value,
        unit=Unit.KWH.value,
    )
    check(isinstance(usage, list), "chart usage day scale did not return a list")

    # Ranges past the live second-scale limit are rejected with 400 rather
    # than silently truncated (limit observed as PT1H6M40S)
    url = API_CHART_USAGE.format(
        deviceGid=channel.device_gid,
        channel=channel.channel_num,
        start=_format_time(start),
        end=_format_time(end),
        scale=Scale.SECOND.value,
        unit=Unit.KWH.value,
    )
    response = live_vue.auth.request("get", url)
    check(
        response.status_code == 400,
        "oversized chart range was not rejected with 400 (live limit drift)",
    )


@requires_live
def test_offline_devices_report_null_usage(live_vue: PyEmVue) -> None:
    """Offline devices report null usage/percentage in the legacy usage tree."""
    import datetime

    status = live_vue.auth.request("get", API_GET_STATUS)
    status.raise_for_status()
    connected = status.json().get("devicesConnected") or []
    offline_gids = [
        entry["deviceGid"]
        for entry in connected
        if entry.get("connected") is False
    ]
    if not offline_gids:
        pytest.skip("no offline devices on account")

    instant = datetime.datetime.now(datetime.timezone.utc)

    def find_device(entries: list, gid: int):
        for entry in entries:
            if entry.get("deviceGid") == gid:
                return entry
            found = find_device(entry.get("nestedDevices") or [], gid)
            if found is not None:
                return found
        return None

    for gid in offline_gids:
        url = API_DEVICES_USAGE.format(
            deviceGids=gid,
            instant=_format_time(instant),
            scale=Scale.MINUTE.value,
            unit=Unit.KWH.value,
        )
        response = live_vue.auth.request("get", url)
        response.raise_for_status()
        tree = response.json().get("deviceListUsages", {}).get("devices") or []
        entry = find_device(tree, gid)
        check(entry is not None, "offline device missing from usage tree")
        for channel_usage in entry.get("channelUsages") or []:
            check(
                channel_usage.get("usage") is None,
                "offline device channel reports a numeric usage",
            )
            check(
                channel_usage.get("percentage") is None,
                "offline device channel reports a numeric percentage",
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