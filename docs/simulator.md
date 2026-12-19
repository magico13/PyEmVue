# Emporia API Simulator

The `simulator/` package contains a FastAPI application that mocks the Emporia cloud API (`https://api.emporiaenergy.com`). It lets you develop and test code against realistic request/response shapes — both the legacy `/AppAPI` endpoints and the modern `/v1` endpoints — without a physical Emporia monitor or real credentials.

The test suite uses the simulator extensively: most `tests/test_v1_*.py` and `tests/test_simulator_*.py` files exercise the library against it via FastAPI's `TestClient`.

## Running the simulator

Install the dev dependencies (which include FastAPI) plus uvicorn:

```bash
pip install -e ".[dev]" uvicorn
uvicorn simulator.main:app --port 8000
```

The app is exposed as `simulator.main:app`, so any ASGI server works, and you can also mount it in-process with `fastapi.testclient.TestClient` (no server needed), as the tests do:

```python
from fastapi.testclient import TestClient
from simulator.main import app

client = TestClient(app)
resp = client.get("/v1/customers/devices")
```

## Pointing the library at the simulator

`PyEmVue.login_simulator(host, ...)` swaps in a `SimulatedAuth` object that bypasses Cognito entirely and sends plain requests to the given host:

```python
from pyemvue import PyEmVue

vue = PyEmVue()
ok = vue.login_simulator(host="http://localhost:8000")
devices = vue.get_devices_v1()
```

Both the legacy and V1 auth objects are set up (the V1 one using bearer tokens), matching how the real API is structured. `EmporiaStreamClient` also accepts a `host` override for testing against the simulator's stream endpoints.

Note: the simulator only implements the endpoints the library and test suite use; it is not a complete clone of Emporia's API.

## Examples

All of these run against a simulator started with `uvicorn simulator.main:app --port 8000` (or in-process via `TestClient`, as shown above).

### Devices and usage

```python
import datetime
from pyemvue import PyEmVue
from pyemvue.enums import Scale

vue = PyEmVue()
vue.login_simulator(host="http://localhost:8000")

# Device topology: monitor with sub-panel channels, plugs, and chargers
devices = vue.get_devices_v1()
for device in devices:
    print(device.device_gid, device.device_name, device.device_type)

# Energy usage per channel for the last minute
usages = vue.get_device_list_usage_v1(
    [d.device_gid for d in devices], scale=Scale.MINUTE
)
for gid, usage in usages.items():
    for channel_num, channel in usage.channels.items():
        if channel.usage is not None:
            print(gid, channel_num, f"{channel.usage:.4f} kWh")
```

### Usage timeseries

```python
import datetime
from pyemvue import PyEmVue
from pyemvue.enums import Scale

vue = PyEmVue()
vue.login_simulator(host="http://localhost:8000")

monitor = next(d for d in vue.get_devices_v1() if d.device_type == "MONITOR")
end = datetime.datetime.now(datetime.timezone.utc)
start = end - datetime.timedelta(hours=1)

series = vue.get_usage_timeseries(
    [monitor.device_id], start, end, scale=Scale.MINUTE
)
for device in series.device_usage_series:
    for channel in device.channel_usage_series:
        values = [p.value for p in channel.usages]
        print(channel.channel_id, values)
```

Samples are positional: `usages[i]` corresponds to the interval starting at `start + i * scale`, and may be `None` or carry an `attribute` (`GAP_FILLED`, `PARTIAL`, `MISSING`, `FUTURE`) — see [api_docs.md](../api_docs.md) for the full response shape.

### Device status and smart plug control

```python
from pyemvue import PyEmVue

vue = PyEmVue()
vue.login_simulator(host="http://localhost:8000")

outlets, chargers = vue.get_devices_status()
for outlet in outlets:
    print(outlet.device_gid, "on:", outlet.outlet_on, "connected:", outlet.connected)

# Toggle the first plug
outlet = outlets[0]
updated = vue.update_outlet(outlet, on=not outlet.outlet_on)
print("now:", updated.outlet_on)
```

`get_devices_status()` returns `OutletDevice` and `ChargerDevice` objects without device names; join on `device_gid`/`device_id` with the results of `get_devices_v1()` if you need friendly names.

One intentional fidelity difference: the live API's write responses are eventually consistent, so a plug or EVSE change can take a second or two to show up in a follow-up read. The simulator applies state changes immediately, so simulator tests can re-read without waiting. Code that scripts live write/read cycles should still allow for that lag.

Response shapes were verified against the live API with a read-only, shapes-only comparison: every route the library parses now returns the same key set and value types as live, with two deliberate exceptions. The legacy `/customers/devices/status` route returns the legacy camelCase shape (`batteries`, `devicesConnected`, `evChargers`, `loads`, `outlets`) while `/v1/customers/devices/status` returns the snake_case-only V1 shape.

The simulator also seeds *realistic values* matched to a live account, not just shapes: net metering with a buyback rate, `primary_vehicle_brand` on the EVSE, `locationInformation` on monitors/most plugs (null on the offline plug), and `combinedVue: "None"` on monitors. It seeds one **offline** smart plug and reports the second monitor as **unavailable/offline**, so the offline branches are exercised: `offline_since` is rendered as the prose form (`"since Dec 1, 2026, 7:00 AM"`) in the legacy `devicesConnected` and the V1 `devices_connected` list, and as ISO 8601 in the V1 `outlets`/`evses`/`monitors` lists — matching how live reports each. Offline devices report `usage: null` with `percentage: 0.0`, and their timeseries points carry `attribute: "MISSING"`.

Two intentional extras remain: the simulator seeds an *active* EV charging session (`/v1/customers/evse/control`) and a *configured* solar window (excess-generation), whereas a given live account may be idle/unconfigured on both. Remaining differences from any single live account are account-data dependent (fields that are null there but populated elsewhere, e.g. `next_event`, site data) or stem from the simulator not modeling a nested second Vue monitor under the root monitor's channels.

### Known limitations & future work

- **Nested Vue monitor (to add).** The live comparison account nests a second
  Vue monitor under the root monitor's Mains channel (a monitor-in-monitor
  topology). The simulator has no nested Vue, so its nested channels are always
  plugs / the EVSE — they carry a `sub_type` (`"Smart Outlet"`/`"EV Charger"`)
  and a null `parent_channel_id`, whereas live's nested *monitor* channel
  carries `sub_type: null` and `parent_channel_id: "Mains"`. Seeding a Vue
  parented under the root's Mains channel (with its own `Mains*` channels and
  the EVSE/plugs nested under it) would close the remaining
  `/v1/customers/devices/channels` shape differences and exercise the
  library's multi-level hierarchy parsing one level deeper.
- **Vehicle routes are intentionally absent.** Emporia discontinued the
  SmartCar EV integration in Feb 2024, so the vehicle API surface is
  legacy-only and is not modeled by the simulator (see the vehicle deprecation
  note in [api_docs.md](../api_docs.md)).

### Manipulating mock state

The simulator-only endpoint `PUT /simulator/device/{deviceGid}/channel/{channelNum}/usage` lets you inject usage values so you can test how your code reacts to specific readings:

```python
import requests

requests.put(
    "http://localhost:8000/simulator/device/1000/channel/1/usage",
    json={"scale": "1MIN", "usage": 0.25},
)
```

## What it covers

- V1 endpoints (the priority): `/v1/customers/devices`, `/v1/customers/sites`, `/v1/customers/devices/usages`, `/v1/customers/devices/usage-timeseries`, `/v1/customers/devices/status`, `/v1/devices/evses`, `/v1/devices/outlets`, EV charger control, excess-solar and peak-demand config, device status streams
- Legacy endpoints: `/customers`, `/customers/devices`, `/customers/devices/status` (legacy camelCase shape), `/AppAPI` (device-list usages, chart usage, current-month peak demand), outlet/charger control — still present for backward compatibility, but new work should target the V1 endpoints
- Simulator-only helper endpoints (not part of the real API) for manipulating mock state, e.g. setting a channel's usage:

  ```
  PUT /simulator/device/{deviceGid}/channel/{channelNum}/usage
  ```

## Layout

| File | Purpose |
| --- | --- |
| `simulator/main.py` | FastAPI app and route definitions (legacy + V1 + simulator helpers) |
| `simulator/models.py` | Pydantic request/response models |
| `simulator/simulator_state.py` | In-memory mock state: customers, devices, channels, usage history, outlet/charger state |
| `simulator/channel_types.json` | Channel type reference data |

State is held in memory per process, so restarts reset everything. When adding or changing library features that hit Emporia endpoints, prefer adding a simulator route plus a test here first — response shapes in `api_docs.md` are grounded in what the simulator and captured fixtures agree on.