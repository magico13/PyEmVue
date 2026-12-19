# PyEmVue

A Python Library for reading data from the Emporia Vue energy monitoring system.

Requires Python 3.11 or newer.

The library can be invoked directly to pull back some basic info. On first login with `token_storage_file='keys.json'`, your access tokens are saved to `keys.json` and automatically refreshed on subsequent runs (or you can pre-populate `keys.json` with your email and password):

The backing API documentation can be [accessed here](https://github.com/magico13/PyEmVue/blob/master/api_docs.md)

A local [simulator](docs/simulator.md) of the Emporia cloud API is included for testing without a physical monitor.

keys.json

```json
{
    "username": "you@email.com",
    "password": "password"
}
```

## Usage

### Log in with username/password

```python
from pyemvue import PyEmVue

vue = PyEmVue()
vue.login(username='you@email.com', password='password', token_storage_file='keys.json')
```

`token_storage_file` is an optional file path where the access tokens will be written for reuse in later invocations. It will be updated whenever the tokens are automatically refreshed.

### Log in with access tokens

```python
import json
from pyemvue import PyEmVue

with open('keys.json') as f:
    data = json.load(f)

vue = PyEmVue()
vue.login(id_token=data['id_token'],
    access_token=data['access_token'],
    refresh_token=data['refresh_token'],
    token_storage_file='keys.json')
```


### V1 API (recommended)

> [!NOTE]
> New code should use the V1 API. Legacy AppAPI endpoints are documented in the following section for backward compatibility.

### Get devices (V1 API)

```python
from pyemvue import PyEmVue

vue = PyEmVue()
vue.login(username='you@email.com', password='password')

# Returns modern VueDevice tree with physical hierarchy and active channel status
devices = vue.get_devices_v1()
for device in devices:
    print(f'{device.device_gid}: {device.device_name} (Model: {device.model})')
    for channel in device.channels:
        # has_data indicates if a physical CT is connected or actively reporting
        if channel.has_data:
            print(f'  Channel {channel.channel_num}: {channel.name}')
    for child in device.children:
        print(f'  Nested Device: {child.device_gid} ({child.device_name})')
```

Returns a list of `VueDevice` objects directly from Emporia's `/v1/customers/devices` API. `get_devices_v1()` automatically resolves the physical electrical hierarchy (linking nested sub-panels and chargers via `device.children` and `device.parent_device_id`), populates device names, and sets `channel.has_data` to easily distinguish active CTs from unpopulated ports.

### Get sites (locations)

```python
from pyemvue import PyEmVue

vue = PyEmVue()
vue.login(username='you@email.com', password='password')

sites = vue.get_sites()
for site in sites:
    print(f'Site {site.site_gid}: {site.display_name} ({site.time_zone}) - Rate: ${site.usage_cents_per_kwh}/kWh')
```

Returns a list of `VueSite` objects from `/v1/customers/sites`, representing configured customer locations, timezone, utility rate schedules, and associated device IDs.

### Get usages for devices (V1 multi-device batch)

```python
from pyemvue import PyEmVue

vue = PyEmVue()
vue.login(username='you@email.com', password='password')

# Query instantaneous power across multiple monitors in a single batch call
usages = vue.get_device_list_usage_v1(
    device_gids=[1234, 2345],
    instant=None,
    scale='SECOND',
    energy_unit='KILOWATT_HOURS'
)

for gid, device_usage in usages.items():
    mains = device_usage.channels_by_id.get('Mains')
    print(f'Device {gid} Mains: {mains.usage} kWh (Raw: {mains.raw_usage})')
```

Queries `GET /v1/customers/devices/usages` to retrieve power or energy for multiple devices in a single HTTP request. Channels can be indexed by channel number (`device_usage.channels['1']`) or by channel ID (`device_usage.channels_by_id['Branch_1']`).

### Get split-phase voltage

```python
from pyemvue import PyEmVue
from pyemvue.enums import Scale, Unit

vue = PyEmVue()
vue.login(username='you@email.com', password='password')

# Query instantaneous line voltage for split-phase services
voltages = vue.get_device_list_usage_v1(
    device_gids=[1234],
    instant=None,
    scale=Scale.SECOND,
    energy_unit=Unit.VOLTS
)

device = voltages[1234]
print(f"Mains A: {device.channels_by_id['Mains_A'].usage} V")
print(f"Mains B: {device.channels_by_id['Mains_B'].usage} V")
```

Returns instantaneous voltage readings using `Unit.VOLTS`. On North American split-phase panels, `Mains_A` and `Mains_B` provide individual leg voltages (~120V) and combined line-to-line 240V circuits. On 3-phase installations (e.g. European/Australian 230V/400V wye or commercial delta), `Mains_A`, `Mains_B`, and `Mains_C` provide individual phase voltages.

Only monitors that report voltage appear in the response, and the aggregate `Mains` channel may be `None` even when the individual legs have values — guard with `if channel is not None and channel.usage is not None:` before using readings.

### Get usage timeseries (V1 API)

```python
import datetime
from pyemvue import PyEmVue

vue = PyEmVue()
vue.login(username='you@email.com', password='password')

end = datetime.datetime.now(datetime.timezone.utc)
start = end - datetime.timedelta(minutes=15)
series = vue.get_usage_timeseries(
    device_ids=[device.device_id for device in vue.get_devices_v1()],
    start=start,
    end=end,
    scale='MINUTE',
    energy_unit='KILOWATT_HOURS',
)

for device in series.device_usage_series:
    for channel in device.channel_usage_series:
        print(channel.channel_id, [point.value for point in channel.usages])
```

### Toggle outlets

```python
from pyemvue import PyEmVue

vue = PyEmVue()
vue.login(id_token='id_token',
    access_token='access_token',
    refresh_token='refresh_token')

outlets = vue.get_outlets()
for outlet in outlets:
    vue.update_outlet(outlet, on=(not outlet.outlet_on))
    # alternatively it can be set on the outlet object first
    outlet.outlet_on = not outlet.outlet_on
    outlet = vue.update_outlet(outlet)
```

The `get_outlets` call returns a list of outlets directly but it is also possible to get a full `VueDevice` for the outlet first through the `get_devices` call and access an `OutletDevice` through the `outlet` attribute off of the `VueDevice` (ie `device.outlet`).

The legacy `update_outlet` accepts commands for offline plugs (they are silently ignored by the plug). The V1 endpoint the Emporia web app uses rejects them instead:

```python
# Keyed by the plug serial (device_id), not the gid.
# `acknowledged` is the raw command_acknowledged value (true/false/null);
# the live API reports null even on success, so check `outlets` for the new state.
acknowledged, outlets = vue.set_outlet_state('PLUG_SERIAL', enabled=True)

# Richer per-plug detail than the status endpoint
outlets = vue.get_outlets_v1(['PLUG_SERIAL'])
```

### Control EV Charger (EVSE)

Emporia EV Chargers can be controlled via modern V1 endpoints:

```python
from pyemvue import PyEmVue

vue = PyEmVue()
vue.login(username='you@email.com', password='password')

# Query live charging session telemetry
status = vue.get_evse_control(device_id='<evse_id>')
if status:
    print(f'Status: {status.charger_status}, Active: {status.session_active}')
    print(f'Energy Delivered: {status.energy_delivered} kWh, Cost: ${status.cost}')
    print(f'Active Minutes: {status.active_charging_minutes}, Pilot Limit: {status.offered_amps} A')

# Turn charger on/off via V1 control endpoint
vue.set_evse_state(device_id='<evse_id>', enabled=True)

# Set charging current limit in amps
vue.set_evse_settings(device_id='<evse_id>', charge_rate_amps=32)
```

`get_evse_control()` queries `GET /v1/customers/evse/control` for live session metrics (accumulated kWh, session duration, utility billing cost, and pilot offered current). `set_evse_state()` and `set_evse_settings()` dispatch to `/v1/customers/evse/control` and `/v1/devices/evses/settings`.

Legacy methods `update_charger()` and `get_chargers()` remain functional for backward compatibility but are **deprecated** (emitting `DeprecationWarning`); prefer `get_evses()`, `get_devices_status()`, `set_evse_state()`, and `set_evse_settings()` for new code:

```python
chargers = vue.get_chargers()
for charger in chargers:
    charger.charger_on = not charger.charger_on
    charger.charging_rate = 16
    vue.update_charger(charger)
```

When using `get_devices()` or `get_devices_v1()`, the canonical `EVSEDevice` model is exposed on `device.evse` (with `ChargerDevice` and `device.ev_charger` preserved as backward-compatible aliases).

### Excess Solar Energy Management

Manage Emporia's native surplus solar EV charging:

```python
from pyemvue import PyEmVue

vue = PyEmVue()
vue.login(username='you@email.com', password='password')

# Discover monitors with solar CTs eligible for excess generation control
eg_monitors = vue.get_excess_generation_monitors()
print('Eligible monitors:', [m.device_id for m in eg_monitors.monitors])
print('Non-solar monitors:', eg_monitors.unavailable_monitors)

# Query current excess solar configuration for a monitor
config = vue.get_excess_generation(device_id='<monitor_id>')
print('Active loads:', config.loads)
print('Solar window:', config.solar_window)
print('Sunrise / Sunset:', config.sunrise, config.sunset)

# Configure controllable loads under excess solar
vue.set_excess_generation(
    device_id='<monitor_id>',
    loads=[{'load_gid': 1001, 'enabled': True}],
    solar_window=None
)

# Immediately override solar or scheduled throttling to charge at full power
vue.post_evse_control(device_id='<evse_id>', command='CHARGE_AT_FULL_POWER')
```

Queries `GET /v1/customers/excess-generation` and `GET`/`POST /v1/customers/energy-monitor/excess-generation` to inspect eligible solar monitors, toggle surplus charging on assigned loads, and dispatch immediate `CHARGE_AT_FULL_POWER` overrides.

### Peak Demand Management

Query current-month measured peak demand and configure automated peak demand targets:

```python
from pyemvue import PyEmVue

vue = PyEmVue()
vue.login(username='you@email.com', password='password')

# Query current billing/calendar month 15-minute peak demand (kW)
peak = vue.get_current_month_peak_demand(device_gid=1234)
if peak:
    print(f'Monthly Peak: {peak.peak_demand_kw} kW at {peak.peak_timestamp}')

# Query current peak demand configuration for a monitor
pd_config = vue.get_peak_demand_config(device_id='<monitor_id>')
if pd_config:
    print(f'Enabled: {pd_config.enabled}, Goal: {pd_config.demand_goal_kwatts} kW')

# Update peak demand goal and managed loads
vue.set_peak_demand_config(
    device_id='<monitor_id>',
    enabled=True,
    demand_goal_kwatts=10.5,
    loads=[{'load_gid': 1001, 'enabled': True}],
)
```

Queries `GET /AppAPI?apiMethod=getCurrentMonthPeakDemand`, `GET /v1/customers/peak-demand`, and `GET`/`POST /v1/customers/energy-monitor/peak-demand`.


### Legacy API (AppAPI)

> [!NOTE]
> These endpoints are kept for backward compatibility; prefer the V1 API above.

### Typical Example - Getting Recent Usage
This example prints out the device list and energy usage over the last minute.
```python
#!/usr/bin/python3

import pyemvue
from pyemvue.enums import Scale, Unit

def print_recursive(usage_dict, info, depth=0):
    for gid, device in usage_dict.items():
        for channelnum, channel in device.channels.items():
            name = channel.name
            if name == 'Main':
                name = info[gid].device_name
            print('-'*depth, f'{gid} {channelnum} {name} {channel.usage} kwh')
            if channel.nested_devices:
                print_recursive(channel.nested_devices, info, depth+1)

vue = pyemvue.PyEmVue()
vue.login(username='put_username_here', password='put_password_here', token_storage_file='keys.json')

devices = vue.get_devices()
device_gids = []
device_info = {}
for device in devices:
    if not device.device_gid in device_gids:
        device_gids.append(device.device_gid)
        device_info[device.device_gid] = device
    else:
        device_info[device.device_gid].channels += device.channels

device_usage_dict = vue.get_device_list_usage(deviceGids=device_gids, instant=None, scale=Scale.MINUTE.value, unit=Unit.KWH.value)
print('device_gid channel_num name usage unit')
print_recursive(device_usage_dict, device_info)
```

This will print out something like:
```
device_gid channel_num name usage unit
 1234 1,2,3 Home 0.018625023078918456 kwh
- 2345 1,2,3 Furnace 0.0 kwh
- 2346 1,2,3 EV 0.0 kwh
 1234 1 Oven 0.0 kwh
 1234 2 Dryer 0.0 kwh
 1234 3 Water Heater 0.0 kwh
 1234 4 Kitchen 1 0.0 kwh
- 3456 1,2,3 Washer 2.0127220576742082e-06 kwh
 1234 5 Living Room 0.00031066492724719774 kwh
- 123456 1,2,3 myplug None kwh
- 123457 1,2,3 Tree None kwh
- 123458 1,2,3 Kitchen Counter 5.368702827258442e-05 kwh
 1234 6 Bar Area 0.0020457032945421006 kwh
 1234 7 Kitchen 2 0.0 kwh
 1234 8 Dishwasher 0.0002561144436730279 kwh
 1234 9 Bathroom Heater 0.0 kwh
 1234 10 Microwave 0.0 kwh
 1234 11 AC 0.0 kwh
 1234 12 Basement 0.0011743871887920825 kwh
- 123459 1,2,3 Dehumidifier 0.005342410305036585 kwh
 1234 13 Deck 0.0 kwh
 1234 14 Front Room 0.0027938466452995143 kwh
- 123450 1,2,3 Library 0.0001436362373061446 kwh
 1234 15 Office 0.004370743334687561 kwh
- 123451 1,2,3 Network 0.001209796911216301 kwh
- 123452 1,2,3 Bedroom Fan None kwh
 1234 16 Garage 0.0005456661001841227 kwh
 1234 Balance Balance 0.00037836666266123273 kwh
```


### Get customer details

```python
from pyemvue import PyEmVue

vue = PyEmVue()
vue.login(id_token='id_token',
    access_token='access_token',
    refresh_token='refresh_token')

customer = vue.get_customer_details()
```

Returns a Customer object with email address, name, customer_gid, and creation date

### Get devices

```python
from pyemvue import PyEmVue

vue = PyEmVue()
vue.login(id_token='id_token',
    access_token='access_token',
    refresh_token='refresh_token')

devices = vue.get_devices()
```

Returns a list of VueDevices with device information, including device_gid and list of VueDeviceChannels associated with the device. VueDeviceChannels are passed to other methods to get information for the specific channel.

### Get additional device properties

```python
from pyemvue import PyEmVue

vue = PyEmVue()
vue.login(id_token='id_token',
    access_token='access_token',
    refresh_token='refresh_token')

device1 = vue.get_devices()[0]
print(device1.device_name) # prints ""
device1 = vue.populate_device_properties(device1)
print(device1.device_name) # prints "Home"
```

Updates and returns the passed VueDevice with additional information about the device such as the device name (as set in the app), zip code, timezone, electricity costs, etc.

#### Arguments

- **device**: A VueDevice as returned by `get_devices`. Will be updated and returned.

### Get usages for devices

`See Typical Example above.`

Gets the usage for the given devices (specified by device_gid) over the provided time scale. May need to scale it manually to convert it to a rate, eg for 1 second data `kilowatt={usage in kwh/s}*3600s/1h` or for 1 minute data `kilowatt={usage in kwh/m}*60m/1h`.

#### Arguments

- **deviceGids**: A list of device_gid values pulled from get_devices() or a single device_gid.
- **instant**: What instant of time to check, will default to now if None.
- **scale**: The time scale to check the usage over.
- **unit**: The unit of measurement.

### Get usage over time

```python
import datetime
from pyemvue import PyEmVue
from pyemvue.enums import Scale, Unit

vue = PyEmVue()
vue.login(id_token='id_token',
    access_token='access_token',
    refresh_token='refresh_token')

devices = vue.get_devices()

usage_over_time, start_time = vue.get_chart_usage(devices[0].channels[0], datetime.datetime.now(datetime.timezone.utc)-datetime.timedelta(days=7), datetime.datetime.now(datetime.timezone.utc), scale=Scale.DAY.value, unit=Unit.KWH.value)

print('Usage for the last seven days starting', start_time.isoformat())
for usage in usage_over_time:
    print(usage, 'kwh')
```

Gets the usage in the scale and unit provided over the given time range. Returns a tuple with the first element the usage list and the second the datetime that the range starts.

#### Arguments

- **channel**: A VueDeviceChannel object, typically pulled from a VueDevice.
- **start**: The start time for the time period. Defaults to now if None.
- **end**: The end time for the time period. Default to now if None.
- **scale**: The time scale to check the usage over.
- **unit**: The unit of measurement.

### Get Vehicles and Status (including battery charge level).

> [!WARNING]
> **Deprecated by Emporia — not supported going forward.** Emporia discontinued
> its SmartCar EV integration in February 2024 (app version 3.8.0). Vehicles
> added to the Emporia app before February 6, 2024 may still be listed, but
> their status feed is sunset and status calls typically report `Unavailable`;
> no new vehicles can be added. `get_vehicles()` and `get_vehicle_status()`
> are kept only for backward compatibility with existing SmartCar setups and
> are not actively supported. Emporia EV chargers are unaffected and do not
> require this integration. See
> [Emporia's developer access article](https://help.emporiaenergy.com/en/articles/13297125-developer-access-future-integrations).

Note: this call may take an extended amount of time depending on the vehicle, and may "wake" the vehicle to check status - be mindful of call volume, and aware of 10 second timeout that will hit if the vehicle doesn't reply in time (future may want to increase that).

```python
from pyemvue import PyEmVue

vue = PyEmVue()
vue.login(username='you@email.com', password='password')

vehicles = vue.get_vehicles()
print('List of Vehicles')
for vehicle in vehicles:
    print(f'\t{vehicle.vehicle_gid} ({vehicle.display_name}) - {vehicle.year} {vehicle.make} {vehicle.model}')

print('List of Vehicle Statuses')
for vehicle in vehicles:
    vehicleStatus = vue.get_vehicle_status(vehicle.vehicle_gid)
    if vehicleStatus:
        print(f'\t{vehicleStatus.vehicle_gid} {vehicleStatus.vehicle_state} - Charging: {vehicleStatus.charging_state} Battery level: {vehicleStatus.battery_level}')
```

## Login performance (0.19.1)

`PyEmVue.login()` creates a boto3 Cognito client. Cognito sign-in is unauthenticated,
but an ordinary `boto3.client(...)` still walks the AWS credential chain (including a
probe of the EC2 metadata service) and uses botocore's 60 s connect timeout.

This release:

- Creates that client `UNSIGNED`, with 6 s connect / 10 s read timeouts and at most one retry.
- Shares one Cognito client between the legacy and v1 `Auth` objects.
- Downloads the user pool JWKS once per process, and no longer downloads it to read a token's expiry.
- Skips the redundant refresh-token calls that used to follow a password login and the
  creation of the v1 `Auth` object.
- Adds `tools/measure_login.py`, which times a login against a made-up user (no credentials).

See magico13/ha-emporia-vue#490.

### Async monitoring

```python
import asyncio
from getpass import getpass

from pyemvue import AsyncPyEmVue


async def main():
    async with AsyncPyEmVue() as vue:
        await vue.login(
            username=input("Emporia email: "),
            password=getpass("Emporia password: "),
        )
        for device in await vue.get_devices_v1():
            print(device.device_name, device.device_gid)

        outlets, _ = await vue.get_devices_status()
        for outlet in outlets:
            await vue.update_outlet(outlet, on=not outlet.outlet_on)


asyncio.run(main())
```

The async client uses non-blocking HTTP for Cognito login, token refresh, device discovery, status, outlet control, and usage reads. It returns the same device and usage models as the synchronous client, which remains available.

### Real-time status stream

Instead of polling `/customers/devices/status`, you can subscribe to Emporia's real-time Server-Sent Events (SSE) stream for push updates on device connectivity, EV charger state, and smart plug state. `EmporiaStreamClient` (from `pyemvue.stream`) handles authentication, token refresh on 401, and automatic reconnection with exponential backoff:

```python
import asyncio

from pyemvue import PyEmVue, EmporiaStreamClient
from pyemvue.stream import DeviceStatusDelta


def on_status(delta: DeviceStatusDelta) -> None:
    if delta.is_complete:
        print(f"Initial snapshot: {len(delta.devices_connected)} devices connected")
    elif delta.is_delta and delta.device_id:
        print(f"{delta.device_id}: connected={delta.connected} outlet_on={delta.outlet_on}")


vue = PyEmVue()
vue.login(username='you@email.com', password='password', token_storage_file='keys.json')

stream = EmporiaStreamClient(auth=vue)
stream.add_listener(on_status)

asyncio.run(stream.run())  # runs until cancelled or close() is called
```

Each event is delivered as a `DeviceStatusDelta` with normalized fields (`event_type`, `device_id`, `connected`, `charger_on`, `outlet_on`, charging details, and parsed `evses`/`outlets` lists). `DEVICE_STATUS.COMPLETE` events carry a full state snapshot; `DEVICE_STATUS.DELTA` events carry incremental updates. Use `async for delta in stream.listen():` instead of `run()` if you prefer to iterate over events yourself, and `await stream.close()` to stop cleanly. The stream accepts a `host` override, which is useful for testing against the [simulator](docs/simulator.md).

## Migration Guide (`v0.18.x` / `v0.19.x`)

This section documents breaking API changes introduced in `v0.18.x` and `v0.19.x` to help downstream scripts and integrations migrate cleanly.

### 1. Removal of `Unit.WATTS` in Favor of `Unit.KWH`

Emporia's usage endpoints return **energy** (`kWh`) accumulated over the requested `Scale` interval rather than instantaneous power (`Watts`). `Unit.WATTS` was removed from `pyemvue.enums.Unit` to reflect the underlying API semantics; passing `Unit.KWH.value` (`"KilowattHours"`) is now required.

To convert `Unit.KWH` usage to average power (`kW` or `Watts`), multiply by the interval factor for the requested `Scale`:

| `Scale` | Interval | `kWh` → `kW` Factor | `kWh` → `Watts` Factor |
| :--- | :--- | :--- | :--- |
| `Scale.SECOND` | 1 second | `usage * 3600` | `usage * 3600 * 1000` |
| `Scale.MINUTE` | 1 minute | `usage * 60` | `usage * 60 * 1000` |
| `Scale.MINUTES_15` | 15 minutes | `usage * 4` | `usage * 4 * 1000` |
| `Scale.HOUR` | 1 hour | `usage * 1` | `usage * 1000` |

```python
from pyemvue import PyEmVue
from pyemvue.enums import Scale, Unit

vue = PyEmVue()
vue.login(username='you@email.com', password='password', token_storage_file='keys.json')

devices = vue.get_devices()
device_gids = [d.device_gid for d in devices]

usages = vue.get_device_list_usage(
    deviceGids=device_gids,
    instant=None,
    scale=Scale.MINUTE.value,
    unit=Unit.KWH.value,
)

for gid, usage_device in usages.items():
    for channel_num, channel in usage_device.channels.items():
        if channel.usage is not None:
            watts = channel.usage * 60 * 1000  # Scale.MINUTE -> average Watts
            print(f'{gid} [{channel_num}] {channel.name}: {watts:.1f} W')
```

For instantaneous line voltage, use `Unit.VOLTS.value` (`"Voltage"`).

### 2. `VueUsageDevice` & `VueDeviceChannelUsage` Return Structures

`get_device_list_usage()` and `get_device_list_usage_v1()` return `dict[int, VueUsageDevice]` keyed by `device_gid`:
- **`VueUsageDevice.channels`** is a `dict[str, VueDeviceChannelUsage]` keyed by `channel_num` (e.g. `"1,2,3"`, `"1"`, `"Mains_A"`), **not** a `list`.
- **`VueUsageDevice.channels_by_id`** provides a `dict[str, VueDeviceChannelUsage]` keyed by V1 `channel_id` (e.g. `"Mains"`, `"Branch_1"`).
- **`VueDeviceChannelUsage.nested_devices`** is a `dict[int, VueUsageDevice]` containing any sub-panels or smart plugs nested under that channel.
- **`VueDeviceChannelUsage.usage`** may be `None` when a device or channel did not report data for the requested interval; always guard with `if channel.usage is not None:` before performing arithmetic.

### Disclaimer

This project is not affiliated with or endorsed by Emporia Energy.
