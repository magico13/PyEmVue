"""V1 timeseries parsing and API requests."""

from __future__ import annotations

import datetime
from typing import Any
from unittest.mock import MagicMock

import pytest

from pyemvue.device import UsagePoint, UsageTimeseries
from pyemvue.enums import Scale, Unit, UsageAttribute
from pyemvue.pyemvue import PyEmVue


def test_get_usage_timeseries_v1(timeseries_v1_json: dict[str, Any]) -> None:
    vue = PyEmVue()
    vue.auth_v1 = MagicMock()
    response = vue.auth_v1.request.return_value
    response.text = '{"device_usage_series": []}'
    response.json.return_value = timeseries_v1_json

    start = datetime.datetime(2026, 11, 2, 12, tzinfo=datetime.timezone.utc)
    end = datetime.datetime(2026, 11, 2, 12, 3, tzinfo=datetime.timezone.utc)
    result = vue.get_usage_timeseries(
        ["parent", "child"], start, end, scale=Scale.MINUTE, energy_unit=Unit.KWH
    )

    vue.auth_v1.request.assert_called_once_with(
        "get",
        "customers/devices/usage-timeseries",
        params={
            "device_ids": "parent,child",
            "start": "2026-11-02T12:00:00Z",
            "end": "2026-11-02T12:03:00Z",
            "scale": "MINUTE",
            "energy_unit": "KILOWATT_HOURS",
        },
    )
    assert isinstance(result, UsageTimeseries)
    assert result.start == start
    assert result.end == end
    assert result.scale == "MINUTE"
    assert result.energy_unit == "KILOWATT_HOURS"
    assert result.raw == timeseries_v1_json

    device = result.device_usage_series[0]
    assert device.device_id == "parent"
    child, mains = device.channel_usage_series
    assert (child.device_id, child.channel_id, child.built_in) == (
        "child", "Branch_2", False
    )
    assert [point.value for point in child.usages] == [0.05, None, -0.25]
    assert child.usages[0].percentage == 12.5
    assert child.usages[0].included_in_total_usage is True
    assert child.usages[1].raw is None
    assert child.usages[2].attribute is UsageAttribute.GAP_FILLED
    assert (mains.device_id, mains.channel_id, mains.built_in) == (
        "parent", "Mains", True
    )
    assert mains.usages[1].attribute is UsageAttribute.PARTIAL
    assert mains.usages[2].value is None
    assert mains.usages[2].attribute is UsageAttribute.MISSING


def test_get_usage_timeseries_v1_units() -> None:
    vue = PyEmVue()
    vue.auth_v1 = MagicMock()
    vue.auth_v1.request.return_value.text = ""
    result = vue.get_usage_timeseries(
        ["device"], datetime.datetime(2026, 1, 1), datetime.datetime(2026, 1, 2),
        energy_unit=Unit.VOLTS,
    )
    assert result.device_usage_series == []
    assert vue.auth_v1.request.call_args.kwargs["params"]["energy_unit"] == "VOLTAGE"


def test_v1_fifteen_minute_scale() -> None:
    vue = PyEmVue()
    vue.auth_v1 = MagicMock()
    vue.auth_v1.request.return_value.text = ""
    instant = datetime.datetime(2026, 11, 2, tzinfo=datetime.timezone.utc)

    vue.get_device_list_usage_v1([1], instant=instant, scale=Scale.MINUTES_15)
    assert vue.auth_v1.request.call_args.kwargs["params"]["scale"] == "FIFTEEN_MINUTES"

    vue.get_usage_timeseries(
        ["device"], instant, instant + datetime.timedelta(minutes=15),
        scale=Scale.MINUTES_15,
    )
    assert vue.auth_v1.request.call_args.kwargs["params"]["scale"] == "FIFTEEN_MINUTES"


def test_v1_scale_string_and_legacy_enum_value() -> None:
    vue = PyEmVue()
    vue.auth_v1 = MagicMock()
    vue.auth_v1.request.return_value.text = ""
    instant = datetime.datetime(2026, 11, 2, tzinfo=datetime.timezone.utc)

    vue.get_usage_timeseries(["device"], instant, instant, scale="MINUTES_15")
    assert vue.auth_v1.request.call_args.kwargs["params"]["scale"] == "FIFTEEN_MINUTES"
    assert Scale.MINUTES_15.value == "15MIN"
    assert Scale.MINUTES_15.name == "MINUTES_15"


def test_usage_point_unknown_attribute() -> None:
    point = UsagePoint().from_json_dictionary(
        {"value": 0.002, "attribute": "NEW_ATTRIBUTE"}
    )
    assert point.value == 0.002
    assert point.attribute is UsageAttribute.UNKNOWN_VALUE


def test_get_usage_timeseries_v1_requires_login() -> None:
    vue = PyEmVue()
    with pytest.raises(ValueError, match="Not authenticated"):
        vue.get_usage_timeseries(
            ["device"], datetime.datetime(2026, 1, 1), datetime.datetime(2026, 1, 2)
        )
