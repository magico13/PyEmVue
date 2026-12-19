"""V1 simulator returns positional usage series, not instant-usage objects."""

from __future__ import annotations

from fastapi.testclient import TestClient
import pytest

from simulator.main import app, state


@pytest.fixture
def client() -> TestClient:
    return TestClient(app)


def query(client: TestClient, **params: str):
    return client.get(
        "/v1/customers/devices/usage-timeseries",
        params={
            "start": "2026-11-02T12:00:00Z",
            "end": "2026-11-02T12:03:00Z",
            "scale": "MINUTE",
            **params,
        },
    )


def test_timeseries_shape_and_device_filtering(client: TestClient) -> None:
    device = state.devices[0]
    response = query(client, device_ids=device.manufacturerDeviceId)
    assert response.status_code == 200
    data = response.json()
    assert set(data) == {"start", "end", "scale", "energy_unit", "device_usage_series"}
    assert data["scale"] == "MINUTE"
    assert data["energy_unit"] == "KILOWATT_HOURS"
    assert len(data["device_usage_series"]) == 1

    series = data["device_usage_series"][0]
    assert series["device_id"] == device.manufacturerDeviceId
    channels = series["channel_usage_series"]
    assert channels
    assert "Mains" in {channel["channel_id"] for channel in channels}
    for channel in channels:
        assert channel["device_id"] == device.manufacturerDeviceId
        assert type(channel["built_in"]) is bool
        assert len(channel["usages"]) == 3
        assert all("value" in sample for sample in channel["usages"])


def test_series_bin_scaling_matches_configured_minute_energy(
    client: TestClient,
) -> None:
    device = state.devices[0]
    device_id = device.manufacturerDeviceId
    minute = query(client, device_ids=device_id).json()
    second = query(
        client,
        device_ids=device_id,
        scale="SECOND",
        end="2026-11-02T12:00:03Z",
    ).json()

    def mains(data: dict):
        return next(
            channel
            for channel in data["device_usage_series"][0]["channel_usage_series"]
            if channel["channel_id"] == "Mains"
        )["usages"]

    assert len(mains(minute)) == 3
    assert len(mains(second)) == 3
    assert mains(minute)[0]["value"] == pytest.approx(
        state.usage_dict_1min[f"{device.deviceGid}_1,2,3"]
    )
    assert mains(second)[0]["value"] * 60 == pytest.approx(mains(minute)[0]["value"])
    assert all(item["value"] == mains(second)[0]["value"] for item in mains(second))
    for scale, end, factor in (
        ("FIFTEEN_MINUTES", "2026-11-02T12:15:00Z", 15),
        ("HOUR", "2026-11-02T13:00:00Z", 60),
    ):
        response = query(client, device_ids=device_id, scale=scale, end=end)
        assert response.status_code == 200
        samples = mains(response.json())
        assert len(samples) == 1
        assert samples[0]["value"] == pytest.approx(mains(minute)[0]["value"] * factor)


def test_voltage_does_not_scale_with_interval(client: TestClient) -> None:
    device_id = state.devices[0].manufacturerDeviceId
    values = []
    for scale, end in [
        ("SECOND", "2026-11-02T12:00:03Z"),
        ("MINUTE", "2026-11-02T12:03:00Z"),
    ]:
        result = query(
            client,
            device_ids=device_id,
            scale=scale,
            end=end,
            energy_unit="VOLTAGE",
        ).json()
        mains_a = next(
            c
            for c in result["device_usage_series"][0]["channel_usage_series"]
            if c["channel_id"] == "Mains_A"
        )
        values.append(mains_a["usages"][0]["value"])
    assert values == [120.4, 120.4]


def test_null_energy_is_missing_not_zero(client: TestClient) -> None:
    device_id = state.devices[0].manufacturerDeviceId
    response = query(client, device_ids=device_id, energy_unit="AMP_HOURS")
    assert response.status_code == 200
    channels = response.json()["device_usage_series"][0]["channel_usage_series"]
    mains = next(c for c in channels if c["channel_id"] == "Mains")
    # Live usage points carry the full key set even when the value is missing
    assert mains["usages"] == [
        {
            "value": None,
            "attribute": "MISSING",
            "percentage": 0.0,
            "raw_usage": None,
            "included_in_total_usage": None,
        }
    ] * 3


def test_existing_instant_usage_route_remains_unchanged(client: TestClient) -> None:
    response = client.get("/v1/customers/devices/usages")
    assert response.status_code == 200
    data = response.json()
    assert "device_usages" in data
    assert "device_usage_series" not in data
    assert data["device_usages"][0]["device_gid"] == state.devices[0].deviceGid


def test_empty_range_and_unknown_id(client: TestClient) -> None:
    result = query(
        client,
        device_ids="absent",
        end="2026-11-02T12:00:00Z",
    ).json()
    assert result["device_usage_series"] == []
    result = query(
        client,
        device_ids=state.devices[0].manufacturerDeviceId,
        end="2026-11-02T12:00:00Z",
    ).json()
    assert all(
        not ch["usages"]
        for ch in result["device_usage_series"][0]["channel_usage_series"]
    )


@pytest.mark.parametrize(
    ("params", "status"),
    [
        ({"scale": "INVALID"}, 400),
        ({"end": "2026-11-01T11:59:00Z"}, 400),
        ({"start": ""}, 422),
    ],
)
def test_invalid_timeseries_queries_fail(
    client: TestClient, params: dict, status: int
) -> None:
    assert query(client, **params).status_code == status
