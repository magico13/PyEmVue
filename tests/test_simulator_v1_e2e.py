from __future__ import annotations

import datetime
from typing import Generator
from unittest.mock import patch
from urllib.parse import urlparse
import pytest
import requests
from fastapi.testclient import TestClient

from pyemvue.enums import Scale, Unit
from pyemvue.device import ChargerDevice, OutletDevice, VueDevice, VueDeviceChannel
from pyemvue.pyemvue import PyEmVue
from simulator.main import app, state as simulator_state


@pytest.fixture
def simulated_vue() -> Generator[PyEmVue, None, None]:
    """Provide a PyEmVue client connected to the FastAPI simulator via TestClient."""
    client = TestClient(app)

    def forward_to_client(method: str, url: str, **kwargs) -> requests.Response:
        parsed = urlparse(url)
        path = parsed.path
        if parsed.query:
            path += "?" + parsed.query
        json_data = kwargs.get("json")
        headers = kwargs.get("headers")
        params = kwargs.get("params")
        h_resp = client.request(
            method, path, json=json_data, headers=headers, params=params
        )
        r_resp = requests.Response()
        r_resp.status_code = h_resp.status_code
        r_resp._content = h_resp.content
        r_resp.headers = requests.structures.CaseInsensitiveDict(h_resp.headers)
        r_resp.url = url
        return r_resp

    with patch("requests.request", side_effect=forward_to_client):
        vue = PyEmVue()
        assert vue.login_simulator(
            "http://simulator.local", "simulator@simulator.sim", "password"
        ) is True
        yield vue


def test_simulator_v1_login_and_customer(simulated_vue: PyEmVue) -> None:
    """Validate customer details are retrieved and populated upon simulator login."""
    assert simulated_vue.customer is not None
    assert simulated_vue.customer.customer_gid == 1234
    assert simulated_vue.customer.email == "simulator@simulator.sim"
    assert simulated_vue.customer.first_name == "Sim"
    assert simulated_vue.customer.last_name == "Ulator"


def test_simulator_v1_get_devices_hierarchy_and_pruning(
    simulated_vue: PyEmVue,
) -> None:
    """Validate get_devices_v1 retrieves multi-device topology, builds tree hierarchy, and parses CT data."""
    devices = simulated_vue.get_devices_v1()
    assert len(devices) == 7  # Vue + unavailable Vue + 4 plugs + EV charger

    dev_by_gid = {d.device_gid: d for d in devices}
    home = dev_by_gid[1000]
    plug1 = dev_by_gid[1001]
    plug2 = dev_by_gid[1002]
    plug3 = dev_by_gid[1003]
    plug4 = dev_by_gid[1004]
    evse = dev_by_gid[1005]

    # Smart plugs arrive as flat V1 payloads (no nested "outlet" object) and
    # must still deserialize into OutletDevice with their load_gid
    for plug in (plug1, plug2, plug3, plug4):
        assert plug.model == "SSO001"
        assert plug.device_type == "OUTLET"
        assert plug.outlet is not None
        assert plug.outlet.device_gid == plug.device_gid
        assert plug.outlet.load_gid == plug.device_gid

    # Verify root monitor hierarchy
    assert home.device_name == "Home"
    assert home.model == "VUE002"
    assert home.parent_device_id is None
    assert len(home.children) == 5
    assert set(home.children) == {plug1, plug2, plug3, plug4, evse}

    # Verify child devices parent linkage
    for child in (plug1, plug2, plug3, plug4, evse):
        assert child.parent_device_gid == 1000
        assert child.parent_device_id == home.device_id

    # Verify parent channels
    assert plug1.parent_channel_num == "1"
    assert plug1.parent_channel_id == "Branch_1"
    assert plug4.parent_channel_num == "1,2,3"
    assert plug4.parent_channel_id == "Mains"
    assert evse.parent_channel_num == "1,2,3"
    assert evse.parent_channel_id == "Mains"

    # Connectivity (connected/offline_since) lives on the status endpoint,
    # not the device list, so it is asserted in the status fidelity test.

    # Verify channel pruning capabilities on Vue 1000
    channels_by_id = {ch.channel_id: ch for ch in home.channels}
    assert channels_by_id["Mains"].has_data is True
    assert channels_by_id["Mains_A"].has_data is True
    assert channels_by_id["Mains_B"].has_data is True
    assert channels_by_id["Mains_C"].has_data is False

    active_branches = [
        channels_by_id[f"Branch_{i}"] for i in range(1, 9) if channels_by_id[f"Branch_{i}"].has_data
    ]
    assert len(active_branches) == 8
    # Live only exposes branches for CTs configured on the monitor, so a
    # monitor with 8 CTs has no Branch_9+ padding channels
    assert "Branch_9" not in channels_by_id
    assert "Branch_16" not in channels_by_id

    # Verify EVSE device representation. Live V1 device entries carry no
    # nested evCharger object and no rate/status fields, so the library
    # falls back to its flat-entry defaults (charger_on True, 48A cap);
    # real rates live on the status and /v1/devices/evses endpoints
    assert evse.device_type == "EV_CHARGER"
    assert evse.ev_charger is not None
    assert isinstance(evse.ev_charger, ChargerDevice)
    assert evse.ev_charger.category == "EVSE"
    assert evse.ev_charger.charger_on is True
    assert evse.ev_charger.max_charging_rate == 48


def test_simulator_v1_get_channels_topology(simulated_vue: PyEmVue) -> None:
    """Validate get_channels queries V1 channel topology with nested devices."""
    channel_devices = simulated_vue.get_channels()
    assert len(channel_devices) == 2  # Home monitor + unavailable Garage monitor

    root_dev = next(dev for dev in channel_devices if dev.device_gid == 1000)
    assert root_dev.device_gid == 1000

    channels_by_id = {ch.channel_id: ch for ch in root_dev.channels}
    mains = channels_by_id["Mains"]
    assert len(mains.nested_devices) == 2
    nested_gids = {nd.device_gid for nd in mains.nested_devices}
    assert nested_gids == {1004, 1005}

    branch_1 = channels_by_id["Branch_1"]
    assert len(branch_1.nested_devices) == 2
    b1_gids = {nd.device_gid for nd in branch_1.nested_devices}
    assert b1_gids == {1001, 1002}

    branch_4 = channels_by_id["Branch_4"]
    assert len(branch_4.nested_devices) == 1
    assert branch_4.nested_devices[0].device_gid == 1003


def test_simulator_v1_get_sites(simulated_vue: PyEmVue) -> None:
    """Validate get_sites deserializes simulated VueSite models."""
    sites = simulated_vue.get_sites()
    assert len(sites) == 1

    site = sites[0]
    assert site.site_gid == 5001
    assert site.display_name == "Home"
    assert site.time_zone == "America/New_York"
    assert site.latitude == pytest.approx(40.0)
    assert site.longitude == pytest.approx(-74.0)
    assert len(site.device_ids) == 7
    assert site.service_address is not None
    assert site.service_address["city"] == "Denver"
    # Live sites entries carry net metering + buyback rate; only `timezone`
    # (no time_zone) for the zone key
    assert site.net_metering == "NET_METERING"
    assert site.buyback_rate_cents_per_kwh == pytest.approx(4.2)


def test_simulator_v1_usages_power_and_split_phase_voltage(
    simulated_vue: PyEmVue,
) -> None:
    """Validate get_device_list_usage_v1 parses instantaneous power and split-phase voltage."""
    # 1. Power usages (KILOWATT_HOURS)
    devices_kwh = simulated_vue.get_device_list_usage_v1(
        device_gids=[1000, 1005], energy_unit=Unit.KWH
    )
    assert 1000 in devices_kwh
    home_kwh = devices_kwh[1000]
    assert "1,2,3" in home_kwh.channels
    assert home_kwh.channels["1,2,3"].channel_id == "Mains"
    assert home_kwh.channels["1,2,3"].usage > 0
    assert "Mains_A" not in home_kwh.channels
    assert "Mains_B" not in home_kwh.channels
    assert "1" in home_kwh.channels
    assert "2" in home_kwh.channels
    assert "Balance" in home_kwh.channels
    assert "TotalUsage" in home_kwh.channels

    # 2. Voltage telemetry (Unit.VOLTS -> VOLTAGE)
    devices_volts = simulated_vue.get_device_list_usage_v1(
        device_gids=[1000, 1005], energy_unit=Unit.VOLTS
    )
    assert 1000 in devices_volts
    home_volts = devices_volts[1000]
    assert home_volts.channels["1,2,3"].usage == pytest.approx(120.75)
    assert home_volts.channels["Mains_A"].usage == pytest.approx(120.4)
    assert home_volts.channels["Mains_B"].usage == pytest.approx(121.1)
    assert home_volts.channels["Mains_C"].usage == pytest.approx(0.0)

    # 3. Amp-hours telemetry (Unit.AMPHOURS -> AMP_HOURS)
    devices_ah = simulated_vue.get_device_list_usage_v1(
        device_gids=[1000, 1005], energy_unit=Unit.AMPHOURS
    )
    assert 1000 in devices_ah
    home_ah = devices_ah[1000]
    assert home_ah.channels["1,2,3"].usage is None
    assert home_ah.channels["Mains_A"].usage > 0
    assert home_ah.channels["Mains_B"].usage > 0

    # EVSE 240V
    assert 1005 in devices_volts
    evse_volts = devices_volts[1005]
    assert evse_volts.channels["1,2,3"].usage == pytest.approx(240.0)


def test_simulator_v1_devices_status_dual_schema_and_bearer_auth(
    simulated_vue: PyEmVue,
) -> None:
    """Validate get_devices_status dual schema compatibility and Bearer token verification."""
    dev_list = [VueDevice(gid=1000), VueDevice(gid=1005)]
    outlets, chargers = simulated_vue.get_devices_status(device_list=dev_list)

    assert len(outlets) == 4
    assert all(isinstance(o, OutletDevice) for o in outlets)
    assert len(chargers) == 1
    assert isinstance(chargers[0], ChargerDevice)
    assert chargers[0].charger_on is True

    # Connected status updated on device objects
    assert dev_list[0].connected is True
    assert dev_list[1].connected is True

    # Test Bearer auth rejection for malformed authorization header
    client = TestClient(app)
    bad_resp = client.get(
        "/v1/customers/devices/status", headers={"Authorization": "InvalidTokenFormat"}
    )
    assert bad_resp.status_code == 401
    assert "Invalid Bearer token" in bad_resp.json()["error_message"]


def test_simulator_v1_evse_control_26_metrics(simulated_vue: PyEmVue) -> None:
    """Validate get_evse_control queries live charging session telemetry with all 26 fields."""
    status = simulated_vue.get_evse_control("1005")
    assert status is not None

    # Verify all 26 telemetry metrics. The live payload has no device_id key;
    # the library backfills it from the request parameter.
    assert status.device_id == "1005"
    assert status.session_active is True
    assert status.energy_delivered == pytest.approx(12.35)
    assert status.cost == pytest.approx(1.48)
    assert status.active_charging_minutes == 42
    assert status.charging_rate_kw == pytest.approx(9.6)
    assert status.charging_rate_amps == pytest.approx(40.0)
    assert status.offered_amps == pytest.approx(40.0)
    assert status.plug_in is not None
    assert status.fault_code is None
    assert status.charger_status == "CHARGING"
    assert status.button_action == "MANAGE"
    # Live reports subtext_type under status while excess solar is engaged
    assert status.subtext_type == "EXCESS_SOLAR"
    assert status.subtext_parameters == ["2026-11-01T20:00:00Z"]
    assert status.button_behavior == "OVERRIDE_EXCESS_SOLAR"
    assert status.charging_rate_controller == "EXCESS_SOLAR"
    assert status.charging_rate_controller_warning is None
    assert status.charge_rate_controller_type == "EXCESS_SOLAR"
    assert status.charge_rate_controller_status == "WORKING_CORRECTLY"
    assert status.charge_rate_controller_offline_device_name is None
    assert status.charge_rate_controller_additional_amps == pytest.approx(6.0)
    assert status.charge_rate_controller_guaranteed_amps == pytest.approx(12.0)
    assert status.next_event_type == "START"
    assert status.next_event_time == datetime.datetime(
        2026, 11, 2, 14, 0, tzinfo=datetime.timezone.utc
    )
    assert status.next_event_actor == "SOLAR_WINDOW"
    assert status.next_event_subtext_parameters == ["UtilityPartner"]


def test_simulator_v1_evse_control_commands_and_override(
    simulated_vue: PyEmVue,
) -> None:
    """Validate post_evse_control handles TURN_OFF, TURN_ON, and CHARGE_AT_FULL_POWER."""
    # 1. Turn charger off
    assert simulated_vue.set_evse_state("1005", enabled=False) is True
    off_status = simulated_vue.get_evse_control("1005")
    assert off_status.charger_status == "DISCONNECTED_OFF"
    assert off_status.session_active is False

    # 2. Turn charger on
    assert simulated_vue.set_evse_state("1005", enabled=True) is True
    on_status = simulated_vue.get_evse_control("1005")
    assert on_status.charger_status == "CHARGING"
    assert on_status.session_active is True

    # 3. Full power override
    assert (
        simulated_vue.post_evse_control(
            device_id="1005", command="CHARGE_AT_FULL_POWER"
        )
        is True
    )
    override_status = simulated_vue.get_evse_control("1005")
    assert override_status.charger_status == "CHARGING"
    assert override_status.session_active is True
    assert override_status.charging_rate_controller == "MANUAL"
    assert override_status.subtext_type == "EXCESS_SOLAR_PAUSED"

    # 4. Invalid command validation
    with pytest.raises(ValueError, match="Unsupported EVSE control command"):
        simulated_vue.post_evse_control("1005", command="INVALID_CMD")


def test_simulator_v1_evse_settings_and_rate_adjustment(
    simulated_vue: PyEmVue,
) -> None:
    """Validate get_evses and set_evse_settings update pilot charge rate in simulator state."""
    evses = simulated_vue.get_evses(["D2112A04B4AC6C4523421"])
    assert len(evses) == 1
    assert evses[0].charging_rate == 40
    assert evses[0].max_charging_rate == 40

    # Adjust charge rate to 32 amps
    success = simulated_vue.set_evse_settings("D2112A04B4AC6C4523421", charge_rate_amps=32)
    assert success is True

    # Verify updated pilot current persists in simulator
    updated_evses = simulated_vue.get_evses(["D2112A04B4AC6C4523421"])
    assert updated_evses[0].charging_rate == 32


def test_simulator_v1_excess_solar_discovery_and_configuration(
    simulated_vue: PyEmVue,
) -> None:
    """Validate excess generation monitors discovery and dynamic load configuration."""
    # 1. Discover monitors with solar generation CTs; the seeded Garage
    # monitor is reported unavailable (bare device id, like the live account)
    eg_monitors = simulated_vue.get_excess_generation_monitors()
    assert eg_monitors is not None
    assert len(eg_monitors.monitors) == 1
    assert eg_monitors.monitors[0].device_id == "A2112A04B4AC67B2B548201"
    assert eg_monitors.monitors[0].enabled is True
    assert eg_monitors.unavailable_monitors == [
        simulator_state.get_device_by_gid(1006).manufacturerDeviceId
    ]

    # 2. Query initial excess solar configuration
    config = simulated_vue.get_excess_generation("A2112A04B4AC67B2B548201")
    assert config is not None
    assert config.device_id == "A2112A04B4AC67B2B548201"
    assert len(config.loads) == 1
    assert config.loads[0].load_gid == 1005
    assert config.loads[0].enabled is True
    assert config.solar_window is not None
    assert config.sunrise == "2026-11-01T14:29:49Z"
    assert config.sunset == "2026-11-02T00:10:38Z"

    # 3. Update excess generation configuration (disable EVSE load)
    update_success = simulated_vue.set_excess_generation(
        device_id="A2112A04B4AC67B2B548201",
        loads=[{"load_gid": 1005, "enabled": False}],
    )
    assert update_success is True

    # Verify updated state in simulator
    updated_config = simulated_vue.get_excess_generation("A2112A04B4AC67B2B548201")
    assert updated_config is not None
    assert updated_config.loads[0].enabled is False


def test_simulator_v1_sse_stream_endpoint() -> None:
    """Validate simulator SSE event stream endpoint returns DEVICE_STATUS stream."""
    client = TestClient(app)
    response = client.get("/v1/customers/stream?event_types=DEVICE_STATUS")
    assert response.status_code == 200
    assert "text/event-stream" in response.headers["content-type"]
    assert "DEVICE_STATUS" in response.text


def test_simulator_v1_get_outlets(simulated_vue: PyEmVue) -> None:
    """Validate get_outlets_v1 returns plug details including mixed parent channel formats."""
    plugs = simulated_vue.get_outlets_v1(
        ["B0000C89109103c1001", "B0000C89109103c1004", "UNKNOWN_PLUG"]
    )
    assert len(plugs) == 2

    plugs_by_id = {plug.device_id: plug for plug in plugs}
    plug1 = plugs_by_id["B0000C89109103c1001"]
    assert plug1.name == "plug1"
    assert plug1.outlet_on is True
    assert plug1.connected is True
    assert plug1.connected_changed_time is not None

    plug4 = plugs_by_id["B0000C89109103c1004"]
    assert plug4.name == "plug4"
    assert plug4.outlet_on is False
    assert plug4.connected is True


def test_simulator_v1_set_outlet_state_online_toggle(
    simulated_vue: PyEmVue, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Validate set_outlet_state toggles an online smart plug and returns status snapshot."""
    plug1_dev = simulator_state.get_device_by_id("B0000C89109103c1001")
    assert plug1_dev is not None and plug1_dev.outlet is not None
    monkeypatch.setattr(plug1_dev.outlet, "outletOn", plug1_dev.outlet.outletOn)

    acknowledged, outlets = simulated_vue.set_outlet_state(
        "B0000C89109103c1001", enabled=False
    )
    # The live API returns command_acknowledged: null on success and the
    # library passes it through as given, so the simulator must not claim True
    assert acknowledged is None
    outlets_by_id = {o.device_id: o for o in outlets}
    assert outlets_by_id["B0000C89109103c1001"].outlet_on is False
    assert outlets_by_id["B0000C89109103c1001"].connected is True

    status_outlets, _ = simulated_vue.get_devices_status()
    status_by_id = {o.device_id: o for o in status_outlets}
    assert status_by_id["B0000C89109103c1001"].outlet_on is False

    acknowledged_on, outlets_on = simulated_vue.set_outlet_state(
        "B0000C89109103c1001", enabled=True
    )
    assert acknowledged_on is None
    assert {o.device_id: o for o in outlets_on}["B0000C89109103c1001"].outlet_on is True


def test_simulator_v1_set_outlet_state_offline_rejection(
    simulated_vue: PyEmVue, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Validate set_outlet_state rejects offline plugs with HTTP 400 and status reports offline_since."""
    plug2_dev = simulator_state.get_device_by_id("B0000C89109103c1002")
    assert plug2_dev is not None and plug2_dev.outlet is not None
    offline_ts = datetime.datetime(2026, 12, 1, 12, 0, tzinfo=datetime.timezone.utc)
    monkeypatch.setattr(plug2_dev.deviceConnected, "connected", False)
    monkeypatch.setattr(plug2_dev.deviceConnected, "offlineSince", offline_ts)

    status_outlets, _ = simulated_vue.get_devices_status()
    plug2_status = next(o for o in status_outlets if o.device_id == "B0000C89109103c1002")
    assert plug2_status.connected is False
    assert plug2_status.offline_since == offline_ts

    with pytest.raises(requests.HTTPError) as exc_info:
        simulated_vue.set_outlet_state("B0000C89109103c1002", enabled=True)
    assert exc_info.value.response is not None
    assert exc_info.value.response.status_code == 400
    assert "not connected" in exc_info.value.response.text


def test_simulator_v1_device_settings_validation_errors() -> None:
    """Validate PUT /v1/customers/devices/settings returns 404 for unknown and 400 for non-outlet devices."""
    client = TestClient(app)

    unknown_resp = client.put(
        "/v1/customers/devices/settings",
        json={
            "device_id": "NONEXISTENT_SERIAL",
            "device_type": "OUTLET",
            "outlet_on": True,
        },
    )
    assert unknown_resp.status_code == 404

    vue_dev = simulator_state.get_device_by_gid(1000)
    assert vue_dev is not None
    non_outlet_resp = client.put(
        "/v1/customers/devices/settings",
        json={
            "device_id": vue_dev.manufacturerDeviceId,
            "device_type": "OUTLET",
            "outlet_on": True,
        },
    )
    assert non_outlet_resp.status_code == 400


def test_simulator_v1_peak_demand_config_routes(
    simulated_vue: PyEmVue,
) -> None:
    """Validate peak demand monitor list and per-monitor config GET/POST round trip."""
    client = TestClient(app)

    # Customer-level monitor list reflects the VUE monitors' stored configs
    # (the Garage monitor is listed too; the unavailable flag only affects
    # the excess-generation endpoints)
    monitors = simulated_vue.get_peak_demand_monitors()
    assert monitors is not None
    vue_serial = simulator_state.get_device_by_gid(1000).manufacturerDeviceId
    garage_serial = simulator_state.get_device_by_gid(1006).manufacturerDeviceId
    assert monitors["peak_demands"] == [
        {
            "device_id": vue_serial,
            "enabled": False,
            "demand_goal_kwatts": 9.0,
        },
        {
            "device_id": garage_serial,
            "enabled": False,
            "demand_goal_kwatts": 6.0,
        },
    ]

    # Unknown monitor falls back to a disabled default config. The live
    # per-monitor config payload carries no "enabled" key; enablement is
    # reported through the customer-level list.
    cfg_resp = client.get(
        "/customers/energy-monitor/peak-demand",
        params={"device_id": "UNKNOWN_MONITOR"},
    )
    assert cfg_resp.status_code == 200
    assert cfg_resp.json() == {
        "device_id": "UNKNOWN_MONITOR",
        "demand_goal_kwatts": None,
        "loads": [],
    }

    # POST updates the config and it reads back through both routes
    ok = simulated_vue.set_peak_demand_config(
        device_id="UNKNOWN_MONITOR",
        enabled=True,
        demand_goal_kwatts=11.25,
        loads=[{"load_gid": 1005, "enabled": True}],
    )
    assert ok is True

    cfg = simulated_vue.get_peak_demand_config("UNKNOWN_MONITOR")
    assert cfg is not None
    assert cfg.device_id == "UNKNOWN_MONITOR"
    # The config payload has no "enabled" key, so the parser keeps its default
    assert cfg.enabled is False
    assert cfg.demand_goal_kwatts == pytest.approx(11.25)
    assert len(cfg.loads) == 1
    assert cfg.loads[0].load_gid == 1005
    assert cfg.loads[0].enabled is True


def test_simulator_v1_app_api_method_dispatch(simulated_vue: PyEmVue) -> None:
    """Validate /AppAPI dispatches on apiMethod for peak demand and chart usage."""
    # getCurrentMonthPeakDemand returns the nested peakDemand payload. The
    # value is derived from the monitor's mains usage (85A * 240V = 20.4 kW).
    peak = simulated_vue.get_current_month_peak_demand(1000)
    assert peak is not None
    assert peak.device_gid == 1000
    assert peak.peak_demand_kw == pytest.approx(20.4)
    assert peak.peak_timestamp is not None

    # getChartUsage returns one sample per scale interval for the channel.
    # The monitor's mains channel is seeded at 85A * 240V at module load.
    end = datetime.datetime(2026, 1, 1, 0, 1, tzinfo=datetime.timezone.utc)
    start = end - datetime.timedelta(minutes=1)
    usage, instant = simulated_vue.get_chart_usage(
        VueDeviceChannel(gid=1000, channelNum="1,2,3"),
        start=start,
        end=end,
        scale=Scale.SECOND.value,
        unit=Unit.KWH.value,
    )
    # 60 seconds at SECOND scale yields 61 samples; mains draws 85A * 240V
    assert len(usage) == 61
    assert instant == start
    expected_per_second = (85 * 240 / 60000) / 60
    assert usage[0] == pytest.approx(expected_per_second)

    # Default dispatch still serves device list usages
    usages = simulated_vue.get_device_list_usage(
        "1000", instant=start, scale=Scale.MINUTE.value
    )
    assert 1000 in usages


def test_simulator_chart_scales_limits_and_offline() -> None:
    """Validate chart scale vocabulary, live-style range limits, and offline nulls."""
    client = TestClient(app)

    def chart(**params: str):
        params.setdefault("apiMethod", "getChartUsage")
        params.setdefault("deviceGid", "1000")
        params.setdefault("channel", "1,2,3")
        return client.get("/AppAPI", params=params)

    # Live supports day/week scales with inclusive endpoint counting
    # (7 days at 1D -> 8 samples)
    end = datetime.datetime(2026, 1, 8, tzinfo=datetime.timezone.utc)
    start = end - datetime.timedelta(days=7)
    resp = chart(start=start.isoformat(), end=end.isoformat(), scale="1D")
    assert resp.status_code == 200
    assert len(resp.json()["usageList"]) == 8

    # Month bins follow calendar months, clipped to the requested range
    start = datetime.datetime(2026, 1, 10, tzinfo=datetime.timezone.utc)
    end = start + datetime.timedelta(days=30)
    resp = chart(start=start.isoformat(), end=end.isoformat(), scale="1MON")
    assert resp.status_code == 200
    usage_list = resp.json()["usageList"]
    # Jan 10-31 (22 days) then Feb 1-9 (8 days)
    assert len(usage_list) == 2
    assert usage_list[0] / usage_list[1] == pytest.approx(22 / 8)

    # Live rejects ranges past the per-scale limit instead of truncating
    start = datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc)
    end = start + datetime.timedelta(hours=2)
    assert chart(start=start.isoformat(), end=end.isoformat(), scale="1S").status_code == 400

    # Unknown scales remain a client error, not a 500
    assert chart(
        start=start.isoformat(), end=end.isoformat(), scale="10S"
    ).status_code == 400

    # Offline devices get a full list of null samples (plug3, offline)
    resp = chart(
        deviceGid="1003",
        start=start.isoformat(),
        end=(start + datetime.timedelta(minutes=2)).isoformat(),
        scale="1MIN",
    )
    assert resp.status_code == 200
    usage_list = resp.json()["usageList"]
    assert len(usage_list) == 3
    assert all(value is None for value in usage_list)


def test_simulator_offline_devices_report_null_usages() -> None:
    """Offline devices report null usage across legacy tree, V1 usages, and channels."""
    client = TestClient(app)

    # Legacy usage tree: the offline plug reports usage/percentage null
    resp = client.get("/AppAPI", params={"scale": "1MIN"})
    assert resp.status_code == 200
    devices = resp.json()["deviceListUsages"]["devices"]
    home = next(d for d in devices if d["deviceGid"] == 1000)
    branch_4 = next(c for c in home["channelUsages"] if c["channelNum"] == "4")
    plug3 = next(d for d in branch_4["nestedDevices"] if d["deviceGid"] == 1003)
    assert plug3["channelUsages"][0]["usage"] is None
    assert plug3["channelUsages"][0]["percentage"] is None
    branch_1 = next(c for c in home["channelUsages"] if c["channelNum"] == "1")
    plug1 = next(d for d in branch_1["nestedDevices"] if d["deviceGid"] == 1001)
    assert plug1["channelUsages"][0]["usage"] is not None

    # V1 usages: an offline monitor reports a single null Mains channel
    resp = client.get(
        "/v1/customers/devices/usages", params={"device_gids": "1006"}
    )
    assert resp.status_code == 200
    reading = resp.json()["device_usages"][0]
    assert len(reading["channel_usages"]) == 1
    mains = reading["channel_usages"][0]
    assert mains["channel_id"] == "Mains"
    assert mains["usage"] is None
    assert mains["percentage"] == 0.0

    # Devices list: the Garage monitor (0 configured CTs) has no branch channels
    resp = client.get("/v1/customers/devices")
    garage = next(
        d for d in resp.json()["devices"] if d["device_gid"] == 1006
    )
    assert not any(
        ch["channel_id"].startswith("Branch_") for ch in garage["channels"]
    )


def test_simulator_peak_demand_get_does_not_persist_defaults() -> None:
    """A GET for an unknown device must not insert a config entry."""
    client = TestClient(app)
    resp = client.get(
        "/v1/customers/energy-monitor/peak-demand",
        params={"device_id": "UNKNOWN_SERIAL_123"},
    )
    assert resp.status_code == 200
    assert resp.json() == {
        "device_id": "UNKNOWN_SERIAL_123",
        "demand_goal_kwatts": None,
        "loads": [],
    }
    assert "UNKNOWN_SERIAL_123" not in simulator_state.peak_demand_configs


def test_simulator_v1_status_and_device_list_fidelity_fields(
    simulated_vue: PyEmVue,
) -> None:
    """Validate status and device list carry the fields the live API returns."""
    client = TestClient(app)

    status = client.get("/v1/customers/devices/status").json()
    # 1006 is seeded as an unavailable (offline) monitor; the V1 monitors
    # list reports offline_since as ISO 8601 for offline devices
    assert status["monitors"] == [
        {
            "device_id": "A2112A04B4AC67B2B548201",
            "device_gid": 1000,
            "connected": True,
            "offline_since": None,
        },
        {
            "device_id": simulator_state.get_device_by_gid(1006).manufacturerDeviceId,
            "device_gid": 1006,
            "connected": False,
            "offline_since": "2026-11-15T09:30:00Z",
        },
    ]
    # Offline connectivity is reported on the status endpoint: plug3 is
    # seeded offline (ISO offline_since in the outlets list, prose form in
    # devices_connected), while online devices report connected=true.
    outlets_by_gid = {o["device_gid"]: o for o in status["outlets"]}
    assert outlets_by_gid[1003]["connected"] is False
    assert outlets_by_gid[1003]["offline_since"] == "2026-12-01T12:00:00Z"
    assert outlets_by_gid[1001]["connected"] is True
    assert outlets_by_gid[1001]["offline_since"] is None
    devices_connected_by_gid = {
        dc["device_gid"]: dc for dc in status["devices_connected"]
    }
    assert devices_connected_by_gid[1003]["connected"] is False
    assert devices_connected_by_gid[1003]["offline_since"] == (
        "since Dec 1, 2026, 7:00 AM"
    )
    assert devices_connected_by_gid[1006]["connected"] is False
    assert devices_connected_by_gid[1000]["connected"] is True
    # Live V1 status is snake_case only; no camelCase aliases or legacy keys
    assert "evChargers" not in status
    assert "devicesConnected" not in status
    evse = status["evses"][0]
    assert "chargerOn" not in evse
    assert "chargingRate" not in evse
    assert evse["temperature_derated"] is False
    assert evse["active_energy_managements"] == []
    assert evse["overridden_energy_managements"] == []
    assert evse["next_scheduled_event"] is None
    assert evse["override"] is None
    outlet = status["outlets"][0]
    assert outlet["active_energy_managements"] == []
    assert outlet["override"] is None
    assert status["thermostats"] == []
    assert status["appliances"] == []
    assert status["vehicles"] == []

    # The V1 device list carries device_type; the legacy /customers/devices
    # route returns the older model shape without it
    devices = client.get("/v1/customers/devices").json()["devices"]
    by_type = {d["device_type"]: d for d in devices}
    plug = by_type["OUTLET"]
    assert plug["disabled_since"] is None
    assert plug["generation_only"] is False
    monitor = by_type["MONITOR"]
    assert monitor["combined_vue"] == "NONE"
    assert monitor["primary_vue_device_id"] is None
    assert monitor["utility_rate_gid"] is None
    assert monitor["utility_rate_mods"] is None
    # Live accounts with net metering + buyback rate report both on devices
    assert monitor["buyback_rate_cents_per_kwh"] == pytest.approx(4.2)
    assert monitor["net_metering"] == "NET_METERING"
    evse_item = by_type["EV_CHARGER"]
    assert evse_item["primary_vehicle_brand"] == "TESLA"
    assert evse_item["evse_model"] == "Classic"
    assert evse_item["evse_branding"] == "EMPORIA"
    assert evse_item["evse_power_source"] == "NEMA"
    assert evse_item["evse_color"] == "WHITE"
    assert evse_item["evse_gun_type"] == "J1772"
    assert evse_item["power_smart_upgraded"] is False
    assert evse_item["invite2charge_code"] is None
    assert evse_item["power_smart_monitor_device_id"] is None

    # Library-level parsing picks up the EVSE and plug V1 fields
    devices_v1 = simulated_vue.get_devices_v1()
    evse_dev = next(d for d in devices_v1 if d.device_type == "EV_CHARGER")
    assert evse_dev.ev_charger is not None
    assert evse_dev.ev_charger.evse_model == "Classic"
    assert evse_dev.ev_charger.evse_gun_type == "J1772"
    assert evse_dev.ev_charger.breaker_pin == "0000"
    plug_dev = next(d for d in devices_v1 if d.device_type == "OUTLET")
    assert plug_dev.outlet is not None
    assert plug_dev.outlet.generation_only is False
    assert plug_dev.outlet.disabled_since is None
