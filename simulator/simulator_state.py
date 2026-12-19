# SimulatorState of the Emporia API. Holds all the state needed to simulate the API.
from __future__ import annotations

import datetime
import json
import math
import os
from typing import Any, Optional

from simulator import models as simulator_models
from simulator.models import (
    ChannelType,
    CustomerDevicesResponse,
    DeviceListUsage,
    DeviceUsage,
    DeviceUsageResponse,
    ChannelUsage,
    SimulatorChannel,
    SimulatorCharger,
    SimulatorCustomer,
    SimulatorDevice,
    SimulatorDeviceConnected,
    SimulatorLatitudeLongitude,
    SimulatorLocationInformation,
    SimulatorLocationProperties,
    SimulatorOutlet,
    SimulatorSubDevice,
    _format_prose_time,
    _format_time,
)


def _parent_channel_num_to_int(parent: Any, raw: Optional[str]) -> Any:
    """Normalize a device's parent channel to the int channel number live uses.

    The live /v1/devices endpoints report `parent_channel_num` as a plain
    integer channel number (e.g. 1), while the simulator stores channel ids
    like "Branch_1" or "1,2,3" (Mains = channels 1-3, reported as 1).
    """
    if raw is None:
        return None
    if raw.isdigit():
        return int(raw)
    if raw == "1,2,3":
        # The simulator's Mains channel spans 1-3; live reports 1
        return 1
    channels = getattr(parent, "channels", None) if parent is not None else None
    for ch in channels or []:
        ch_id = getattr(ch, "channelId", None) or getattr(ch, "channel_id", None)
        ch_num = getattr(ch, "channelNum", None) or getattr(ch, "channel_num", None)
        if ch_id and ch_id.lower() == raw.lower() and ch_num and ch_num.isdigit():
            return int(ch_num)
    return None


# Chart range limits measured against the live API, which rejects oversized
# ranges with a 400 (PT1H6M40S for seconds, PT13H20M for minutes, PT11760H
# for weeks, PT87840H for years). Scales without an observed live limit fall
# back to a generous sample cap so pathological queries error instead of
# silently truncating.
_CHART_RANGE_LIMITS_SECONDS = {
    "SECOND": 4_000,
    "MINUTE": 48_000,
    "WEEK": 42_336_000,
    "YEAR": 316_224_000,
}
_CHART_SAMPLE_CAP = 50_000
# Live EVSE entries report the Classic model; the simulator seeds a single
# EVSE, so this is a fixed value rather than a per-device attribute.
_EVSE_MODEL = "Classic"
# Fallback 15-minute peak demand (kW) for a monitor with no seeded usage.
_DEFAULT_PEAK_DEMAND_KW = 3.25
_CHART_SCALE_WORDS = {
    "SECOND": "Seconds",
    "MINUTE": "Minutes",
    "FIFTEEN_MINUTES": "Fifteen minutes",
    "HOUR": "Hours",
    "DAY": "Days",
    "WEEK": "Weeks",
    "MONTH": "Months",
    "YEAR": "Years",
}


def _format_iso8601_duration(seconds: float) -> str:
    """Format a duration like the live API's range-limit error messages."""
    hours, remainder = divmod(int(seconds), 3600)
    minutes, secs = divmod(remainder, 60)
    text = "PT"
    if hours:
        text += f"{hours}H"
    if minutes:
        text += f"{minutes}M"
    if secs or text == "PT":
        text += f"{secs}S"
    return text


def _calendar_bin_seconds(
    start: datetime.datetime, end: datetime.datetime, unit: str
) -> list[float]:
    """Seconds for each calendar-month/year bin clipped to [start, end].

    Live chart endpoints bin MONTH/YEAR scales on calendar boundaries, with
    the first and last bins clipped to the requested range.
    """
    tz = start.tzinfo
    if unit == "YEAR":
        cursor = datetime.datetime(start.year, 1, 1, tzinfo=tz)
    else:
        cursor = datetime.datetime(start.year, start.month, 1, tzinfo=tz)
    bins: list[float] = []
    while cursor <= end:
        if unit == "YEAR":
            next_cursor = datetime.datetime(cursor.year + 1, 1, 1, tzinfo=tz)
        elif cursor.month == 12:
            next_cursor = datetime.datetime(cursor.year + 1, 1, 1, tzinfo=tz)
        else:
            next_cursor = datetime.datetime(
                cursor.year, cursor.month + 1, 1, tzinfo=tz
            )
        bin_start = max(cursor, start)
        bin_end = min(next_cursor, end)
        bins.append(max(0.0, (bin_end - bin_start).total_seconds()))
        cursor = next_cursor
    return bins


class SimulatorState(object):
    def __init__(self):
        # Render prose connectivity timestamps in the account's local zone so
        # the legacy deviceConnected serializer matches live wall-clock time.
        simulator_models.PROSE_TIME_ZONE = "America/New_York"
        self.customer = SimulatorCustomer(
            customerGid=1234,
            email="simulator@simulator.sim",
            firstName="Sim",
            lastName="Ulator",
            createdAt=datetime.datetime.now(datetime.timezone.utc),
        )
        # Hold the usage for each channel. deviceGid_channelNum : usage
        self.usage_dict_1min: dict[str, Optional[float]] = {}
        self.devices: list[SimulatorDevice] = []
        self.channel_types: list[ChannelType] = []
        self.outlets: list[SimulatorOutlet] = []
        self.chargers: list[SimulatorCharger] = []
        self.default_location_props = SimulatorLocationProperties(
            timeZone="America/New_York",
            latitudeLongitude=SimulatorLatitudeLongitude(
                latitude=40.0, longitude=-74.0
            ),
            utilityRateGid=None,
            deviceName=None,
            displayName=None,
            deviceGid=1234,
            billingCycleStartDay=1,
            usageCentPerKwHour=15.0,
            # Live reports null for every device here
            peakDemandDollarPerKw=None,
            # Populated per device in the add_* helpers (live: monitors,
            # most plugs, and EVSEs carry it; some plugs report null)
            locationInformation=None,
        )

        # V1 excess generation & EVSE telemetry state
        self.evse_session_active: bool = True
        self.evse_active_charging_minutes: int = 42
        self.evse_energy_delivered: float = 12.35
        self.evse_cost: float = 1.48
        self.evse_plug_in: datetime.datetime = datetime.datetime.now(
            datetime.timezone.utc
        ) - datetime.timedelta(minutes=42)
        self.evse_controller: str = "EXCESS_SOLAR"
        self.evse_override_excess_solar: bool = False

        self.excess_generation_loads: list[dict[str, Any]] = [
            {"load_gid": 1005, "enabled": True}
        ]
        self.excess_solar_window: Optional[dict[str, Any]] = {
            "start": {"anchor": "SUNRISE", "offset_seconds": 3600},
            "end": {"anchor": "SUNSET", "offset_seconds": -3600},
        }
        self.excess_sunrise: str = "2026-11-01T14:29:49Z"
        self.excess_sunset: str = "2026-11-02T00:10:38Z"

        # Peak demand configuration for the VUE monitors, keyed by device_id
        self.peak_demand_configs: dict[str, dict[str, Any]] = {
            "A2112A04B4AC67B2B548201": {
                "enabled": False,
                "demand_goal_kwatts": 9.0,
                "loads": [{"load_gid": 1005, "enabled": False}],
            },
            "A2112A04B4AC67B2B1006": {
                "enabled": False,
                "demand_goal_kwatts": 6.0,
                "loads": [],
            },
        }

        script_dir = os.path.dirname(__file__)
        channel_types_file = script_dir + "/channel_types.json"
        self.load_channel_types(channel_types_file)

    def load_channel_types(self, channel_types_file: str):
        with open(channel_types_file, "r") as f:
            self.channel_types = json.load(f)

    def get_device_by_gid(self, gid: Optional[int]) -> Optional[SimulatorDevice]:
        if gid is None:
            return None
        for d in self.devices:
            if d.deviceGid == gid:
                return d
        return None

    def get_device_by_id(self, dev_id: str) -> Optional[SimulatorDevice]:
        for d in self.devices:
            if d.manufacturerDeviceId == dev_id or str(d.deviceGid) == str(dev_id):
                return d
        return None

    def get_customers_devices(self) -> CustomerDevicesResponse:
        return CustomerDevicesResponse(
            customerGid=self.customer.customerGid,
            email=self.customer.email,
            firstName=self.customer.firstName,
            lastName=self.customer.lastName,
            createdAt=self.customer.createdAt,
            devices=self.devices,
        )

    @staticmethod
    def _vue_branch_count(dev: SimulatorDevice) -> int:
        # Number of CT branches configured on a Vue monitor (live only
        # exposes branches for CTs actually installed on the panel)
        return len(dev.devices[0].channels) if dev.devices else 0

    def get_customers_devices_v1(self, include_channels: bool = True) -> dict[str, Any]:
        dev_list = []
        for dev in self.devices:
            parent_dev = self.get_device_by_gid(dev.parentDeviceGid)
            parent_dev_id = parent_dev.manufacturerDeviceId if parent_dev else None
            parent_channel_num = dev.parentChannelNum
            if parent_channel_num:
                if parent_channel_num == "1,2,3":
                    parent_channel_id = "Mains"
                elif parent_channel_num.isdigit():
                    parent_channel_id = f"Branch_{parent_channel_num}"
                else:
                    parent_channel_id = parent_channel_num
            else:
                parent_channel_id = None

            if dev.evCharger is not None:
                dev_type = "EV_CHARGER"
                cat = "EVSE"
                charger = dev.evCharger
                channels = [
                    {
                        "name": None,
                        "multiplier": 1.0,
                        "channel_type_gid": 25,
                        "channel_id": "Mains",
                        "parent_channel_id": None,
                        "channel_classification": "FIFTY_AMP",
                        "has_data": True,
                    }
                ]
            elif dev.outlet is not None:
                dev_type = "OUTLET"
                cat = "OUTLET"
                # The real V1 endpoint returns smart plugs flat: no nested
                # "outlet" object, just load_gid (state lives on the status
                # endpoint), so mirror that shape here
                channels = [
                    {
                        "name": None,
                        "multiplier": 1.0,
                        "channel_type_gid": 23,
                        "channel_id": "Mains",
                        "parent_channel_id": None,
                        "channel_classification": "FIFTY_AMP",
                        "has_data": True,
                    }
                ]
            else:
                # Vue monitor
                dev_type = "MONITOR"
                cat = "MONITOR"
                channels = [
                    {
                        "name": None,
                        "multiplier": 1.0,
                        "channel_type_gid": None,
                        "channel_id": "Mains",
                        "parent_channel_id": None,
                        "channel_classification": "MAIN",
                        "has_data": True,
                    },
                    {
                        "name": None,
                        "multiplier": 1.0,
                        "channel_type_gid": None,
                        "channel_id": "Mains_A",
                        "parent_channel_id": "Mains",
                        "channel_classification": "MAIN",
                        "has_data": True,
                    },
                    {
                        "name": None,
                        "multiplier": 1.0,
                        "channel_type_gid": None,
                        "channel_id": "Mains_B",
                        "parent_channel_id": "Mains",
                        "channel_classification": "MAIN",
                        "has_data": True,
                    },
                    {
                        "name": None,
                        "multiplier": 1.0,
                        "channel_type_gid": None,
                        "channel_id": "Mains_C",
                        "parent_channel_id": "Mains",
                        "channel_classification": "MAIN",
                        "has_data": False,
                    },
                ]
                # Branch CTs derived from configured sub-device channels.
                # Live only returns branches for the CTs actually configured
                # on the monitor (no padding to a fixed port count).
                populated_channels = dev.devices[0].channels if dev.devices else []
                for i in range(1, len(populated_channels) + 1):
                    sub_ch = populated_channels[i - 1]
                    is_solar = (i == 2)
                    ch_name = sub_ch.name if sub_ch.name else (
                        "Solar" if is_solar else f"Channel {i}"
                    )
                    ch_mult = sub_ch.channelMultiplier
                    ch_type_gid = sub_ch.channelTypeGid or (13 if is_solar else 18)
                    channels.append({
                        "name": ch_name,
                        "multiplier": ch_mult,
                        "channel_type_gid": ch_type_gid,
                        "channel_id": f"Branch_{i}",
                        "parent_channel_id": None,
                        "channel_classification": "FIFTY_AMP",
                        "has_data": True,
                    })

            device_item = {
                "device_id": dev.manufacturerDeviceId,
                "device_gid": dev.deviceGid,
                "model": dev.model,
                "firmware": dev.firmware,
                "device_type": dev_type,
                "category": cat,
                "display_name": dev.locationProperties.displayName,
                "site_gid": 5001,
                "parent_device_id": parent_dev_id,
                "parent_channel_id": parent_channel_id,
                "time_zone": dev.locationProperties.timeZone,
                "latitude": dev.locationProperties.latitudeLongitude.latitude,
                "longitude": dev.locationProperties.latitudeLongitude.longitude,
                "utility_rate_gid": dev.locationProperties.utilityRateGid,
                "utility_rate_mods": None,
                "billing_cycle_start_day": dev.locationProperties.billingCycleStartDay,
                "usage_cent_per_kw_hour": dev.locationProperties.usageCentPerKwHour,
                # Live accounts with net metering + a buyback rate report both
                "buyback_rate_cents_per_kwh": 4.2,
                "net_metering": "NET_METERING",
                "energy_managements_configured": [],
                "supported_energy_managements": ["PEAK_DEMAND", "POWER_SMART", "EXCESS_SOLAR"] if dev_type == "MONITOR" else (["LOAD_SHARING", "EXCESS_SOLAR", "POWER_SMART", "PEAK_DEMAND"] if dev_type == "EV_CHARGER" else []),
                "channels": channels if include_channels else [],
            }
            if dev.outlet is not None:
                device_item["load_gid"] = dev.outlet.loadGid
                # Live smart plug entries carry these; plugs are never
                # generation-only or disabled in the simulator
                device_item["disabled_since"] = None
                device_item["generation_only"] = False
            if dev_type == "MONITOR":
                device_item["combined_vue"] = "NONE"
                device_item["primary_vue_device_id"] = None
            if dev_type == "EV_CHARGER":
                # Live V1 device entries carry EVSE hardware fields flat; no
                # nested evCharger/ev_charger object (the library falls back
                # to parsing the flat entry when category == "EVSE")
                device_item["load_gid"] = charger.loadGid
                device_item["evse_model"] = _EVSE_MODEL
                device_item["evse_branding"] = "EMPORIA"
                device_item["evse_power_source"] = "NEMA"
                device_item["evse_color"] = "WHITE"
                device_item["evse_gun_type"] = "J1772"
                device_item["invite2charge_code"] = None
                device_item["breaker_pin"] = charger.breakerPIN
                # Live EVSE entries carry the primary vehicle's brand when one
                # is configured on the account (ours: Tesla via SmartCar)
                device_item["primary_vehicle_brand"] = "TESLA"
                device_item["power_smart_monitor_device_id"] = None
                device_item["power_smart_upgraded"] = False
            dev_list.append(device_item)

        return {"devices": dev_list}

    def get_channels_v1(self) -> list[dict[str, Any]]:
        # Builds V1 channel topology for root devices
        channel_devices = []
        for dev in self.devices:
            if dev.parentDeviceGid is None:
                channel_devices.append(self._build_channel_device(dev))
        return channel_devices

    def _build_channel_device(self, dev: SimulatorDevice) -> dict[str, Any]:
        channels = []
        if dev.model.startswith("VUE"):
            nested_under_mains = [
                self._build_channel_device(child)
                for child in self.devices
                if child.parentDeviceGid == dev.deviceGid and child.parentChannelNum == "1,2,3"
            ]
            channels.append({
                "display_name": "Main",
                "channel_id": "Mains",
                "parent_channel_id": None,
                "channel_num": "1,2,3",
                "sub_type": None,
                "nested_devices": nested_under_mains,
            })
            channels.append({
                "display_name": "Main_A",
                "channel_id": "Mains_A",
                "parent_channel_id": "Mains",
                "channel_num": "Mains_A",
                "sub_type": None,
                "nested_devices": [],
            })
            channels.append({
                "display_name": "Main_B",
                "channel_id": "Mains_B",
                "parent_channel_id": "Mains",
                "channel_num": "Mains_B",
                "sub_type": None,
                "nested_devices": [],
            })
            channels.append({
                "display_name": "Main_C",
                "channel_id": "Mains_C",
                "parent_channel_id": "Mains",
                "channel_num": "Mains_C",
                "sub_type": None,
                "nested_devices": [],
            })
            # Only the CTs configured on the monitor exist as channels
            for i in range(1, self._vue_branch_count(dev) + 1):
                is_solar = (i == 2)
                nested = [
                    self._build_channel_device(child)
                    for child in self.devices
                    if child.parentDeviceGid == dev.deviceGid and child.parentChannelNum == str(i)
                ]
                channels.append({
                    "display_name": "Solar" if is_solar else f"Channel {i}",
                    "channel_id": f"Branch_{i}",
                    "parent_channel_id": None,
                    "sub_type": "Solar" if is_solar else None,
                    "nested_devices": nested,
                })
        else:
            # Live nested plug/EVSE channels carry a sub_type label
            if dev.evCharger is not None:
                sub_type = "EV Charger"
            elif dev.outlet is not None:
                sub_type = "Smart Outlet"
            else:
                sub_type = None
            channels.append({
                "display_name": dev.locationProperties.deviceName or "Main",
                "channel_id": "Mains",
                "parent_channel_id": None,
                "channel_num": "1,2,3",
                "sub_type": sub_type,
                "nested_devices": [],
            })

        return {
            "device_gid": dev.deviceGid,
            "device_id": dev.manufacturerDeviceId,
            "channels": channels,
            # Live channel topology carries linked_devices (empty unless the
            # device is linked to a channel of another monitor)
            "linked_devices": [],
        }

    def get_sites_v1(self) -> dict[str, Any]:
        return {
            "sites": [
                {
                    "site_gid": 5001,
                    "display_name": "Home",
                    "latitude": self.default_location_props.latitudeLongitude.latitude,
                    "longitude": self.default_location_props.latitudeLongitude.longitude,
                    # Live sites entries carry `timezone` only (no time_zone)
                    "timezone": self.default_location_props.timeZone,
                    "device_ids": [d.manufacturerDeviceId for d in self.devices],
                    "customer_emails": [self.customer.email],
                    "service_address": {
                        "address": "123 Energy Way",
                        "address2": None,
                        "city": "Denver",
                        "state": "CO",
                        "postal": "80202",
                        "country_code": "USA",
                    },
                    "billing_cycle_start_day": 1,
                    "usage_cents_per_kwh": self.default_location_props.usageCentPerKwHour,
                    "buyback_rate_cents_per_kwh": 4.2,
                    "net_metering": "NET_METERING",
                    "utility_provider": None,
                    "utility_rate_gid": None,
                    "utility_rate_mods": None,
                }
            ]
        }

    def get_usages_v1(
        self,
        device_gids: Optional[str] = None,
        instant: Optional[datetime.datetime] = None,
        scale: str = "SECOND",
        energy_unit: str = "KILOWATT_HOURS",
    ) -> dict[str, Any]:
        if not instant:
            instant = datetime.datetime.now(datetime.timezone.utc)

        target_gids = set()
        if device_gids:
            for g in device_gids.split(","):
                g = g.strip()
                if g.isdigit():
                    target_gids.add(int(g))

        device_usages = []
        unit_upper = energy_unit.upper()
        is_voltage = unit_upper in ("VOLTAGE", "VOLTS")
        is_amp_hours = unit_upper in ("AMP_HOURS", "AMPHOURS")

        for dev in self.devices:
            if target_gids and dev.deviceGid not in target_gids:
                continue

            channel_usages = []
            if dev.model.startswith("VUE"):
                # Live: an offline monitor reports a single Mains channel
                # with null usage regardless of the requested energy unit
                # (offline 8-CT monitor 7466 -> Mains: null/0.0/null only)
                if not dev.deviceConnected.connected:
                    channel_usages.append({
                        "device_gid": dev.deviceGid,
                        "channel_id": "Mains",
                        "usage": None,
                        "percentage": 0.0,
                        "raw_usage": None,
                        "included_in_total_usage": None,
                        "nested_devices": [],
                    })
                elif is_voltage:
                    channel_usages.append({
                        "device_gid": dev.deviceGid,
                        "channel_id": "Mains",
                        "usage": 120.75,
                        "percentage": 100.0,
                        "raw_usage": 120.75,
                        "included_in_total_usage": None,
                        "nested_devices": [],
                    })
                    channel_usages.append({
                        "device_gid": dev.deviceGid,
                        "channel_id": "Mains_A",
                        "usage": 120.4,
                        "percentage": None,
                        "raw_usage": 120.4,
                        "included_in_total_usage": None,
                        "nested_devices": [],
                    })
                    channel_usages.append({
                        "device_gid": dev.deviceGid,
                        "channel_id": "Mains_B",
                        "usage": 121.1,
                        "percentage": None,
                        "raw_usage": 121.1,
                        "included_in_total_usage": None,
                        "nested_devices": [],
                    })
                    channel_usages.append({
                        "device_gid": dev.deviceGid,
                        "channel_id": "Mains_C",
                        "usage": 0.0,
                        "percentage": None,
                        "raw_usage": 0.0,
                        "included_in_total_usage": None,
                        "nested_devices": [],
                    })
                elif is_amp_hours:
                    mains_usage = (
                        self.usage_dict_1min.get(f"{dev.deviceGid}_1,2,3", 85 * 240 / 60000)
                        or 0.0
                    )
                    mains_ah = mains_usage * 1000.0 / 120.0
                    nested_mains = [
                        self._build_usage_device(child, is_voltage)
                        for child in self.devices
                        if child.parentDeviceGid == dev.deviceGid
                        and child.parentChannelNum == "1,2,3"
                    ]
                    channel_usages.append({
                        "device_gid": dev.deviceGid,
                        "channel_id": "Mains",
                        "usage": None,
                        "percentage": 0.0,
                        "raw_usage": None,
                        "included_in_total_usage": None,
                        "nested_devices": nested_mains,
                    })
                    channel_usages.append({
                        "device_gid": dev.deviceGid,
                        "channel_id": "Mains_A",
                        "usage": mains_ah * 0.501,
                        "percentage": 0.0,
                        "raw_usage": None,
                        "included_in_total_usage": None,
                        "nested_devices": [],
                    })
                    channel_usages.append({
                        "device_gid": dev.deviceGid,
                        "channel_id": "Mains_B",
                        "usage": mains_ah * 0.499,
                        "percentage": 0.0,
                        "raw_usage": None,
                        "included_in_total_usage": None,
                        "nested_devices": [],
                    })
                    for i in range(1, self._vue_branch_count(dev) + 1):
                        ch_usage = self.usage_dict_1min.get(f"{dev.deviceGid}_{i}", 0.0) or 0.0
                        nested_ch = [
                            self._build_usage_device(child, is_voltage)
                            for child in self.devices
                            if child.parentDeviceGid == dev.deviceGid
                            and child.parentChannelNum == str(i)
                        ]
                        channel_usages.append({
                            "device_gid": dev.deviceGid,
                            "channel_id": f"Branch_{i}",
                            "usage": ch_usage * 1000.0 / 120.0,
                            "percentage": 0.0,
                            "raw_usage": None,
                            "included_in_total_usage": None,
                            "nested_devices": nested_ch,
                        })
                    channel_usages.append({
                        "device_gid": dev.deviceGid,
                        "channel_id": "TotalUsage",
                        "usage": mains_ah,
                        "percentage": 0.0,
                        "raw_usage": None,
                        "included_in_total_usage": None,
                        "nested_devices": [],
                    })
                else:
                    mains_usage = self.usage_dict_1min.get(f"{dev.deviceGid}_1,2,3", 85 * 240 / 60000) or 0.0

                    nested_mains = [
                        self._build_usage_device(child, is_voltage)
                        for child in self.devices
                        if child.parentDeviceGid == dev.deviceGid and child.parentChannelNum == "1,2,3"
                    ]
                    channel_usages.append({
                        "device_gid": dev.deviceGid,
                        "channel_id": "Mains",
                        "usage": mains_usage,
                        "percentage": 100.0,
                        # Live reports raw_usage=null on the monitor's Mains
                        # channel (only branch CTs ever carry a float raw)
                        "raw_usage": None,
                        "included_in_total_usage": None,
                        "nested_devices": nested_mains,
                    })
                    for i in range(1, self._vue_branch_count(dev) + 1):
                        ch_usage = self.usage_dict_1min.get(f"{dev.deviceGid}_{i}", 0.0) or 0.0
                        ch_raw = ch_usage * 1000.0
                        pct = (ch_usage / mains_usage * 100.0) if mains_usage else 0.0
                        nested_ch = [
                            self._build_usage_device(child, is_voltage)
                            for child in self.devices
                            if child.parentDeviceGid == dev.deviceGid and child.parentChannelNum == str(i)
                        ]
                        channel_usages.append({
                            "device_gid": dev.deviceGid,
                            "channel_id": f"Branch_{i}",
                            "usage": ch_usage,
                            "percentage": pct,
                            "raw_usage": ch_raw,
                            "included_in_total_usage": True,
                            "nested_devices": nested_ch,
                        })
                    bal_usage = self.usage_dict_1min.get(f"{dev.deviceGid}_Balance", 42.5 * 240 / 60000) or 0.0
                    channel_usages.append({
                        "device_gid": dev.deviceGid,
                        "channel_id": "Balance",
                        "usage": bal_usage,
                        "percentage": (bal_usage / mains_usage * 100.0) if mains_usage else 0.0,
                        # Live: Mains/TotalUsage/Balance carry raw_usage=null
                        "raw_usage": None,
                        "included_in_total_usage": None,
                        "nested_devices": [],
                    })
                    channel_usages.append({
                        "device_gid": dev.deviceGid,
                        "channel_id": "TotalUsage",
                        "usage": mains_usage,
                        "percentage": 100.0,
                        "raw_usage": None,
                        "included_in_total_usage": None,
                        "nested_devices": [],
                    })
            else:
                # An offline device reports usage=null with percentage=0.0
                # (live: offline plug 180318 -> usage null, percentage 0.0)
                offline = not dev.deviceConnected.connected
                if is_voltage:
                    volts = 240.0 if dev.evCharger is not None else 120.0
                    channel_usages.append({
                        "device_gid": dev.deviceGid,
                        "channel_id": "Mains",
                        "usage": None if offline else volts,
                        "percentage": 0.0 if offline else 100.0,
                        "raw_usage": None if offline else volts,
                        "included_in_total_usage": None,
                        "nested_devices": [],
                    })
                    channel_usages.append({
                        "device_gid": dev.deviceGid,
                        "channel_id": "Mains_A",
                        "usage": None if offline else 120.0,
                        "percentage": None,
                        "raw_usage": None if offline else 120.0,
                        "included_in_total_usage": None,
                        "nested_devices": [],
                    })
                    channel_usages.append({
                        "device_gid": dev.deviceGid,
                        "channel_id": "Mains_B",
                        "usage": None if offline else (120.0 if dev.evCharger is not None else 0.0),
                        "percentage": None,
                        "raw_usage": None if offline else (120.0 if dev.evCharger is not None else 0.0),
                        "included_in_total_usage": None,
                        "nested_devices": [],
                    })
                else:
                    usage = self.usage_dict_1min.get(f"{dev.deviceGid}_1,2,3", 0.0) or 0.0
                    channel_usages.append({
                        "device_gid": dev.deviceGid,
                        "channel_id": "Mains",
                        "usage": None if offline else usage,
                        "percentage": 0.0 if offline else 100.0,
                        "raw_usage": None if offline else usage * 1000.0,
                        "included_in_total_usage": None,
                        "nested_devices": [],
                    })

            device_usages.append({
                "device_gid": dev.deviceGid,
                "channel_usages": channel_usages,
            })

        return {
            "instant": _format_time(instant),
            "scale": scale,
            "energy_unit": "VOLTAGE" if is_voltage else energy_unit,
            "device_usages": device_usages,
        }

    def get_usage_timeseries_v1(
        self,
        device_ids: Optional[str],
        start: datetime.datetime,
        end: datetime.datetime,
        scale: str,
        energy_unit: str,
    ) -> dict[str, Any]:
        """Build positional samples using the configured simulator power values."""
        interval_seconds = {
            "SECOND": 1,
            "MINUTE": 60,
            "FIFTEEN_MINUTES": 900,
            "HOUR": 3600,
        }.get(scale)
        if interval_seconds is None:
            raise ValueError(f"Unsupported timeseries scale: {scale}")
        if end < start:
            raise ValueError("end cannot precede start")

        duration = (end - start).total_seconds()
        bins = math.ceil(duration / interval_seconds)
        selected = set(device_ids.split(",")) if device_ids else None
        snapshot = self.get_usages_v1(scale="MINUTE", energy_unit=energy_unit)
        devices = []
        for reading in snapshot["device_usages"]:
            device = self.get_device_by_gid(reading["device_gid"])
            if device is None:
                continue
            device_id = device.manufacturerDeviceId
            if selected is not None and device_id not in selected:
                continue
            # Live offline devices report percentage=null on every usage
            # point (value null + attribute=MISSING)
            offline = not device.deviceConnected.connected
            channels = []
            for sample in reading["channel_usages"]:
                value = sample["usage"]
                raw_usage = sample.get("raw_usage")
                percentage = None if offline else sample.get("percentage")
                if value is not None and energy_unit != "VOLTAGE":
                    value *= interval_seconds / 60
                if raw_usage is not None and energy_unit != "VOLTAGE":
                    raw_usage *= interval_seconds / 60
                # Live usage points always carry attribute/percentage/
                # raw_usage/included_in_total_usage alongside value. Normal
                # points have attribute=null; points with no data (offline
                # devices) are marked attribute="MISSING".
                point = {
                    "value": value,
                    "attribute": None if value is not None else "MISSING",
                    "percentage": percentage,
                    "raw_usage": raw_usage,
                    "included_in_total_usage": sample.get("included_in_total_usage"),
                }
                channels.append(
                    {
                        "device_id": device_id,
                        "channel_id": sample["channel_id"],
                        "built_in": sample["channel_id"]
                        in {
                            "Mains",
                            "Mains_A",
                            "Mains_B",
                            "Mains_C",
                            "Balance",
                            "TotalUsage",
                        },
                        "usages": [point.copy() for _ in range(bins)],
                    }
                )
            devices.append(
                {
                    "device_id": device_id,
                    "channel_usage_series": channels,
                }
            )

        return {
            "start": _format_time(start),
            "end": _format_time(end),
            "scale": scale,
            "energy_unit": energy_unit,
            "device_usage_series": devices,
        }

    def _build_usage_device(self, dev: SimulatorDevice, is_voltage: bool) -> dict[str, Any]:
        # Nested channel usages: live always reports raw_usage=null here, and
        # an offline nested device reports usage=null with percentage=0.0.
        offline = not dev.deviceConnected.connected
        if is_voltage:
            volts = 240.0 if dev.evCharger is not None else 120.0
            usages = [
                {
                    "device_gid": dev.deviceGid,
                    "channel_id": "Mains",
                    "usage": None if offline else volts,
                    "percentage": 0.0 if offline else 100.0,
                    "raw_usage": None,
                    "included_in_total_usage": None,
                    "nested_devices": [],
                }
            ]
        else:
            u = self.usage_dict_1min.get(f"{dev.deviceGid}_1,2,3", 0.0) or 0.0
            usages = [
                {
                    "device_gid": dev.deviceGid,
                    "channel_id": "Mains",
                    "usage": None if offline else u,
                    "percentage": 0.0 if offline else 100.0,
                    "raw_usage": None,
                    "included_in_total_usage": None,
                    "nested_devices": [],
                }
            ]
        return {
            "device_gid": dev.deviceGid,
            "channel_usages": usages,
        }

    def get_status(self) -> dict[str, Any]:
        """Legacy GET /customers/devices/status payload.

        Live shape: batteries, devicesConnected (camelCase, gid-only),
        evChargers (camelCase UI fields), loads, outlets (camelCase). The
        V1 snake_case shape lives in get_status_v1.
        """
        devices_connected = [
            {
                "deviceGid": d.deviceGid,
                "connected": d.deviceConnected.connected,
                # Live legacy status reports offlineSince as the prose form
                # ("since Feb 23, 2025, 6:21 PM"), not ISO
                "offlineSince": (
                    _format_prose_time(d.deviceConnected.offlineSince)
                    if d.deviceConnected.offlineSince
                    else None
                ),
            }
            for d in self.devices
        ]

        ev_chargers = []
        for d in self.devices:
            if d.evCharger is None:
                continue
            charger = d.evCharger
            ev_chargers.append({
                "deviceGid": d.deviceGid,
                "loadGid": charger.loadGid,
                # Static UI strings matching the live account's standby state;
                # the simulator does not model live charging-session messages
                "message": "EV is not accepting charge",
                "status": "Standby",
                "icon": "CarConnected",
                "iconLabel": "Offering Charge",
                "debugCode": "311",
                "iconDetailText": (
                    "Check your vehicle for a scheduled charge time."
                ),
                "faultText": None,
                "proControlCode": None,
                "breakerPIN": charger.breakerPIN,
                "chargerOn": charger.chargerOn,
                "chargingRate": charger.chargingRate,
                "maxChargingRate": charger.maxChargingRate,
                "loadManagementEnabled": False,
                "hideChargeRateSliderText": None,
            })

        # Seed loads from the account-global excess-generation config,
        # de-duplicated by load gid. Live instead reports one entry per load
        # gid each monitor manages; modeling true per-monitor load assignment
        # is out of scope, so every monitor shares the same seeded loads.
        loads: list[dict[str, Any]] = []
        seen_load_gids: set[int] = set()
        for d in self.devices:
            if not d.model.startswith("VUE"):
                continue
            for load in self.excess_generation_loads:
                gid = int(load.get("load_gid", 0))
                if gid and gid not in seen_load_gids:
                    seen_load_gids.add(gid)
                    loads.append({
                        "loadGid": gid,
                        "schedulesEnabled": False,
                        "nextScheduledEventText": None,
                        "peakDemandEnabled": False,
                        "excessGenerationEnabled": bool(load.get("enabled", False)),
                        "energyManagementText": None,
                        "energyManagementOverridden": False,
                        "warningText": None,
                    })

        outlets = [
            {
                "deviceGid": d.deviceGid,
                "outletOn": d.outlet.outletOn,
                "loadGid": d.outlet.loadGid,
            }
            for d in self.devices
            if d.outlet is not None
        ]

        return {
            "batteries": [],
            "devicesConnected": devices_connected,
            "evChargers": ev_chargers,
            "loads": loads,
            "outlets": outlets,
        }

    def get_status_v1(
        self, command_acknowledged: Optional[bool] = None
    ) -> dict[str, Any]:
        evses = []
        for d in self.devices:
            if d.evCharger is not None:
                charger = d.evCharger
                offline_str = (
                    _format_time(d.deviceConnected.offlineSince)
                    if d.deviceConnected.offlineSince
                    else None
                )
                # Live V1 shape: snake_case keys only, no camelCase aliases
                evses.append({
                    "device_id": d.manufacturerDeviceId,
                    "device_gid": d.deviceGid,
                    "load_gid": charger.loadGid,
                    "connected": d.deviceConnected.connected,
                    "offline_since": offline_str,
                    "charging_rate": charger.chargingRate,
                    "max_charging_rate": charger.maxChargingRate,
                    "charger_status": "CHARGING" if charger.chargerOn else "DISCONNECTED_OFF",
                    "temperature_derated": False,
                    "active_energy_managements": [],
                    "overridden_energy_managements": [],
                    "next_scheduled_event": None,
                    "override": None,
                })
        outlets = []
        for d in self.devices:
            if d.outlet is not None:
                offline_str = (
                    _format_time(d.deviceConnected.offlineSince)
                    if d.deviceConnected.offlineSince
                    else None
                )
                outlets.append({
                    "device_id": d.manufacturerDeviceId,
                    "device_gid": d.deviceGid,
                    "load_gid": d.outlet.loadGid,
                    "outlet_on": d.outlet.outletOn,
                    "connected": d.deviceConnected.connected,
                    "offline_since": offline_str,
                    "active_energy_managements": [],
                    "overridden_energy_managements": [],
                    "next_scheduled_event": None,
                    "override": None,
                })
        devices_conn = []
        for d in self.devices:
            # Live devices_connected uses the prose offline form, unlike the
            # ISO form used by the outlets/evses/monitors lists above/below
            offline_str = (
                _format_prose_time(d.deviceConnected.offlineSince)
                if d.deviceConnected.offlineSince
                else None
            )
            devices_conn.append({
                "device_id": d.manufacturerDeviceId,
                "device_gid": d.deviceGid,
                "connected": d.deviceConnected.connected,
                "offline_since": offline_str,
            })

        monitors = []
        for d in self.devices:
            if d.model.startswith("VUE"):
                offline_str = (
                    _format_time(d.deviceConnected.offlineSince)
                    if d.deviceConnected.offlineSince
                    else None
                )
                monitors.append({
                    "device_id": d.manufacturerDeviceId,
                    "device_gid": d.deviceGid,
                    "connected": d.deviceConnected.connected,
                    "offline_since": offline_str,
                })

        return {
            "command_acknowledged": command_acknowledged,
            "evses": evses,
            "outlets": outlets,
            "devices_connected": devices_conn,
            "monitors": monitors,
            "thermostats": [],
            "appliances": [],
            "vehicles": [],
            "batteries": [],
        }

    def get_evse_control(self, device_id: Optional[str] = None) -> dict[str, Any]:
        charger_dev = None
        for d in self.devices:
            if d.evCharger is not None:
                if not device_id or d.manufacturerDeviceId == device_id or str(d.deviceGid) == str(device_id):
                    charger_dev = d
                    break

        dev_id = charger_dev.manufacturerDeviceId if charger_dev else (device_id or "D2112A04B4AC6C4523421")
        charger = (
            charger_dev.evCharger
            if charger_dev
            else (self.chargers[0] if not device_id and self.chargers else None)
        )
        is_on = charger.chargerOn if charger else True
        rate_amps = float(charger.chargingRate) if charger else 40.0
        max_amps = float(charger.maxChargingRate) if charger else 40.0
        kw = (rate_amps * 240.0 / 1000.0) if is_on else 0.0

        plug_in_str = _format_time(self.evse_plug_in) if is_on else None
        next_event_time_str = "2026-11-02T14:00:00Z"

        status_str = "CHARGING" if is_on else "DISCONNECTED_OFF"
        button_act = "MANAGE" if is_on else "TURN_ON"
        button_beh = "OVERRIDE_EXCESS_SOLAR" if is_on else None
        # Live reports subtext_type under status whenever excess solar is
        # engaged, even mid-charge (PAUSED only once the session was
        # overridden); null when nothing is configured.
        if self.evse_override_excess_solar:
            subtext = "EXCESS_SOLAR_PAUSED"
        elif is_on:
            subtext = "EXCESS_SOLAR"
        else:
            subtext = None
        subtext_params = ["2026-11-01T20:00:00Z"]

        # Live key set: nested status/button_info/charge_rate_controller/
        # next_event objects only; no flat mirrors, no device_id
        return {
            "status": {
                "charger_status": status_str,
                "subtext_type": subtext,
                "subtext_parameters": subtext_params,
            },
            "next_event": {
                "event_type": "START",
                "event_time": next_event_time_str,
                "event_actor": "SOLAR_WINDOW",
                "subtext_parameters": ["UtilityPartner"],
            },
            "fault_code": None,
            "button_info": {
                "text": button_act,
                "behavior": button_beh,
            },
            "session_active": self.evse_session_active and is_on,
            "active_charging_minutes": self.evse_active_charging_minutes if is_on else None,
            "cost": self.evse_cost if is_on else None,
            "energy_delivered": self.evse_energy_delivered if is_on else None,
            "charging_rate_kw": kw if is_on else None,
            "charging_rate_controller": self.evse_controller if is_on else None,
            "charging_rate_controller_warning": None,
            "charge_rate_controller": {
                "controller_type": "EXCESS_SOLAR",
                "status": "WORKING_CORRECTLY",
                "local_pcs_status": "NORMAL",
                "offline_device_name": None,
                "additional_amps": 6.0,
                "guaranteed_amps": 12.0,
            },
            "charging_rate_amps": int(rate_amps) if is_on else None,
            "offered_amps": int(max_amps) if is_on else None,
            "plug_in": plug_in_str,
        }

    def post_evse_control(self, device_id: str, command: str) -> bool:
        cmd = command.strip().upper()
        charger_dev = self.get_device_by_id(device_id) if device_id else None
        charger = (
            charger_dev.evCharger
            if charger_dev and charger_dev.evCharger
            else (self.chargers[0] if not device_id and self.chargers else None)
        )
        if not charger:
            return False

        if cmd == "TURN_ON":
            charger.chargerOn = True
            self.evse_session_active = True
            self.set_channel_1min_watts(charger.deviceGid, "1,2,3", charger.chargingRate * 240)
        elif cmd == "TURN_OFF":
            charger.chargerOn = False
            self.evse_session_active = False
            self.set_channel_1min_watts(charger.deviceGid, "1,2,3", 0.0)
        elif cmd == "CHARGE_AT_FULL_POWER":
            charger.chargerOn = True
            charger.chargingRate = charger.maxChargingRate
            self.evse_session_active = True
            self.evse_controller = "MANUAL"
            self.evse_override_excess_solar = True
            self.set_channel_1min_watts(charger.deviceGid, "1,2,3", charger.maxChargingRate * 240)
        else:
            raise ValueError(f"Unknown EVSE control command: {command}")
        return True

    def get_evses_v1(self, device_ids: Optional[list[str]] = None) -> dict[str, Any]:
        # Live key set for GET /v1/devices/evses (flat snake_case entries)
        success_list = []
        matched_ids: set[str] = set()
        for d in self.devices:
            if d.evCharger is None:
                continue
            if (
                device_ids is not None
                and d.manufacturerDeviceId not in device_ids
                and str(d.deviceGid) not in device_ids
            ):
                continue
            matched_ids.add(d.manufacturerDeviceId)
            matched_ids.add(str(d.deviceGid))
            c = d.evCharger
            parent_dev = self.get_device_by_gid(d.parentDeviceGid)
            parent_device_id = parent_dev.manufacturerDeviceId if parent_dev else None
            # Live reports parent_channel_num as a plain int (channel 1);
            # map the simulator's "1,2,3" (Mains) channel id to 1.
            parent_channel_num: Any = _parent_channel_num_to_int(
                parent_dev, d.parentChannelNum
            )
            connected_changed = _format_time(
                d.deviceConnected.offlineSince or self.customer.createdAt
            )
            success_list.append({
                "device_id": d.manufacturerDeviceId,
                "category": "EVSE",
                "name": d.locationProperties.deviceName or "EV",
                "device_description": None,
                "connected": d.deviceConnected.connected,
                "connected_changed_time": connected_changed,
                "time_zone": d.locationProperties.timeZone,
                "firmware": d.firmware,
                "latitude": d.locationProperties.latitudeLongitude.latitude,
                "longitude": d.locationProperties.latitudeLongitude.longitude,
                "parent_device_id": parent_device_id,
                "parent_channel_num": parent_channel_num,
                "excess_solar_configured": False,
                "peak_demand_configured": False,
                "energy_management_active": "NONE",
                # Live entries carry the key but list configured managements
                "energy_managements_configured": [],
                "energy_managements_active": [],
                "evse_product": "Emporia EVSE",
                "evse_model": _EVSE_MODEL,
                "evse_branding": "EMPORIA",
                "evse_power_source": "NEMA",
                "evse_color": "WHITE",
                "evse_gun_type": "J1772",
                "power_smart_configuration": None,
                "power_smart_upgraded": False,
                "breaker_pin": c.breakerPIN,
                "partner_schedule_status": "NONE",
                "vehicle_charging": False,
                "vehicle_connected": False,
                "billing_cycle_start_day": d.locationProperties.billingCycleStartDay,
                "charge_rate_amps": c.chargingRate,
                "max_charge_rate_amps": c.maxChargingRate,
                "charger_on": c.chargerOn,
            })
        error_list = (
            [dev_id for dev_id in device_ids if dev_id not in matched_ids]
            if device_ids is not None
            else []
        )
        return {"success": success_list, "error": error_list}

    def set_evse_settings_v1(self, settings: list[dict[str, Any]]) -> dict[str, Any]:
        success_ids = []
        for item in settings:
            dev_id = str(item.get("device_id", ""))
            rate = int(item.get("charge_rate_amps", 40))
            dev = self.get_device_by_id(dev_id) if dev_id else None
            if dev and dev.evCharger:
                dev.evCharger.chargingRate = rate
                if dev.evCharger.chargerOn:
                    self.set_channel_1min_watts(dev.deviceGid, "1,2,3", rate * 240)
                success_ids.append(dev_id)
        return {"success": success_ids}

    def get_outlets_v1(self, device_ids: Optional[list[str]] = None) -> dict[str, Any]:
        """Return V1 smart plug details matching GET /v1/devices/outlets."""
        success_list: list[dict[str, Any]] = []
        matched_ids: set[str] = set()
        for d in self.devices:
            if d.outlet is None:
                continue
            if (
                device_ids is not None
                and d.manufacturerDeviceId not in device_ids
                and str(d.deviceGid) not in device_ids
            ):
                continue
            matched_ids.add(d.manufacturerDeviceId)
            matched_ids.add(str(d.deviceGid))
            parent_dev = self.get_device_by_gid(d.parentDeviceGid)
            parent_device_id = parent_dev.manufacturerDeviceId if parent_dev else None
            parent_channel_num: Any = _parent_channel_num_to_int(
                parent_dev, d.parentChannelNum
            )
            connected_changed = _format_time(
                d.deviceConnected.offlineSince or self.customer.createdAt
            )
            success_list.append(
                {
                    "device_id": d.manufacturerDeviceId,
                    "category": "OUTLET",
                    "name": d.locationProperties.deviceName or "",
                    "device_description": None,
                    "connected": d.deviceConnected.connected,
                    "connected_changed_time": connected_changed,
                    "time_zone": d.locationProperties.timeZone,
                    "firmware": d.firmware,
                    "latitude": d.locationProperties.latitudeLongitude.latitude,
                    "longitude": d.locationProperties.latitudeLongitude.longitude,
                    "parent_device_id": parent_device_id,
                    "parent_channel_num": parent_channel_num,
                    "excess_solar_configured": False,
                    "peak_demand_configured": False,
                    "energy_management_active": "NONE",
                    "energy_managements_configured": [],
                    "energy_managements_active": [],
                    "outlet_on": d.outlet.outletOn,
                    "billing_cycle_start_day": d.locationProperties.billingCycleStartDay,
                }
            )
        error_list = (
            [dev_id for dev_id in device_ids if dev_id not in matched_ids]
            if device_ids is not None
            else []
        )
        return {"success": success_list, "error": error_list}

    def set_device_settings_v1(
        self,
        device_id: str,
        device_type: str,
        outlet_on: Optional[bool] = None,
    ) -> dict[str, Any]:
        """Update V1 device settings and return a status snapshot."""
        dev = self.get_device_by_id(device_id) if device_id else None
        if dev is None:
            raise LookupError(f"Device {device_id} not found")
        if device_type.strip().upper() != "OUTLET":
            raise ValueError(f"Unsupported device_type: {device_type}")
        if dev.outlet is None:
            raise ValueError(f"Device {device_id} is not an outlet")
        if outlet_on is None:
            raise ValueError("outlet_on is required for OUTLET settings")
        if not dev.deviceConnected.connected:
            raise ValueError(f"Device {device_id} is not connected")
        dev.outlet.outletOn = bool(outlet_on)
        # The live API returns command_acknowledged: null on successful settings
        # updates, so mirror that instead of an explicit True
        return self.get_status_v1(command_acknowledged=None)

    def get_excess_generation_monitors(self) -> dict[str, Any]:
        monitors = []
        unavailable = []
        for d in self.devices:
            if d.model.startswith("VUE"):
                if d.unavailable:
                    # Live reports unavailable monitors as bare device ids
                    unavailable.append(d.manufacturerDeviceId)
                else:
                    monitors.append({
                        "device_id": d.manufacturerDeviceId,
                        "enabled": True,
                    })
        return {
            "monitors": monitors,
            "unavailable_monitors": unavailable,
        }

    def get_excess_generation(self, device_id: str) -> dict[str, Any]:
        return {
            "device_id": device_id,
            "loads": self.excess_generation_loads,
            "solar_window": self.excess_solar_window,
            "sunrise": self.excess_sunrise,
            "sunset": self.excess_sunset,
        }

    def set_excess_generation(
        self,
        device_id: str,
        loads: list[dict[str, Any]],
        solar_window: Optional[dict[str, Any]] = None,
        sunrise: Optional[str] = None,
        sunset: Optional[str] = None,
    ) -> bool:
        self.excess_generation_loads = loads
        if solar_window is not None:
            self.excess_solar_window = solar_window
        if sunrise is not None:
            self.excess_sunrise = sunrise
        if sunset is not None:
            self.excess_sunset = sunset
        return True

    def get_peak_demand_monitors(self) -> dict[str, Any]:
        """Return customer-level peak demand monitor status for VUE monitors."""
        peak_demands = []
        for d in self.devices:
            if d.model.startswith("VUE"):
                config = self.peak_demand_configs.get(d.manufacturerDeviceId)
                peak_demands.append(
                    {
                        "device_id": d.manufacturerDeviceId,
                        "enabled": bool(config["enabled"]) if config else False,
                        "demand_goal_kwatts": (
                            config["demand_goal_kwatts"] if config else None
                        ),
                    }
                )
        return {"peak_demands": peak_demands}

    def get_peak_demand_config(self, device_id: str) -> dict[str, Any]:
        """Return the peak demand configuration for one energy monitor."""
        # Reading config must not mutate state; unknown devices get the
        # same defaults a fresh monitor would report, without persisting
        config = self.peak_demand_configs.get(device_id) or {
            "enabled": False,
            "demand_goal_kwatts": None,
            "loads": [],
        }
        return {
            "device_id": device_id,
            "demand_goal_kwatts": config["demand_goal_kwatts"],
            "loads": [dict(load) for load in config["loads"]],
        }

    def set_peak_demand_config(
        self,
        device_id: str,
        enabled: bool,
        demand_goal_kwatts: Optional[float] = None,
        loads: Optional[list[dict[str, Any]]] = None,
    ) -> bool:
        config = self.peak_demand_configs.setdefault(
            device_id,
            {"enabled": False, "demand_goal_kwatts": None, "loads": []},
        )
        config["enabled"] = bool(enabled)
        if demand_goal_kwatts is not None:
            config["demand_goal_kwatts"] = float(demand_goal_kwatts)
        if loads is not None:
            config["loads"] = [dict(load) for load in loads]
        return True

    def get_chart_usage(
        self,
        device_gid: Optional[int],
        channel: Optional[str],
        start: Optional[datetime.datetime],
        end: Optional[datetime.datetime],
        scale: str,
        energy_unit: str,
    ) -> dict[str, Any]:
        """Build a getChartUsage payload from the configured channel power.

        Each sample carries the energy for one scale interval in the requested
        energy unit; the simulator holds a flat power value, so every sample
        repeats it.
        """
        if device_gid is None or channel is None:
            raise ValueError("deviceGid and channel are required")
        end = end or datetime.datetime.now(datetime.timezone.utc)
        start = start or end
        if end < start:
            raise ValueError("end cannot precede start")

        # The legacy AppAPI uses "1S"/"1MIN" style scales; the V1 API uses the
        # long names. Accept both.
        canonical = {
            "1S": "SECOND",
            "SECOND": "SECOND",
            "1MIN": "MINUTE",
            "MINUTE": "MINUTE",
            "15MIN": "FIFTEEN_MINUTES",
            "FIFTEEN_MINUTES": "FIFTEEN_MINUTES",
            "1H": "HOUR",
            "HOUR": "HOUR",
            "1D": "DAY",
            "DAY": "DAY",
            "1W": "WEEK",
            "WEEK": "WEEK",
            "1MON": "MONTH",
            "MONTH": "MONTH",
            "1Y": "YEAR",
            "YEAR": "YEAR",
        }.get(scale)
        if canonical is None:
            raise ValueError(f"Unsupported chart scale: {scale}")
        if energy_unit not in ("KilowattHours", "KILOWATT_HOURS"):
            raise ValueError(f"Energy unit {energy_unit} not yet supported")

        if canonical in ("MONTH", "YEAR"):
            bin_seconds = _calendar_bin_seconds(start, end, canonical)
            samples = len(bin_seconds)
            # Approximate scale length used only for the sample-cap limit
            unit_seconds = 31_536_000 if canonical == "YEAR" else 2_678_400
        else:
            interval = {
                "SECOND": 1,
                "MINUTE": 60,
                "FIFTEEN_MINUTES": 900,
                "HOUR": 3600,
                "DAY": 86400,
                "WEEK": 604800,
            }[canonical]
            # Live counts both endpoints (7 days at 1D -> 8 samples)
            samples = int((end - start).total_seconds() / interval) + 1
            bin_seconds = [float(interval)] * samples
            unit_seconds = interval

        limit = _CHART_RANGE_LIMITS_SECONDS.get(canonical)
        if limit is None:
            limit = _CHART_SAMPLE_CAP * unit_seconds
        if samples > _CHART_SAMPLE_CAP or (end - start).total_seconds() > limit:
            # Mirror the live rejection so oversized ranges 400 instead of
            # silently truncating
            raise ValueError(
                f"requesting {_CHART_SCALE_WORDS[canonical]} data from "
                f"{_format_time(start)} to {_format_time(end)} is larger than "
                f"the allowed limit of {_format_iso8601_duration(limit)}"
            )

        usage_1min = self.usage_dict_1min.get(f"{device_gid}_{channel}")
        device = self.get_device_by_gid(device_gid)
        if usage_1min is None or (
            device is not None and not device.deviceConnected.connected
        ):
            # Live returns a full list of null samples for offline devices
            usage_list: list[Optional[float]] = [None] * samples
        elif canonical in ("MONTH", "YEAR"):
            # Stored usage is kWh for one minute; scale each calendar bin
            # by its clipped length
            usage_list = [usage_1min * secs / 60 for secs in bin_seconds]
        else:
            value = usage_1min * unit_seconds / 60
            usage_list = [value] * samples

        return {
            "firstUsageInstant": _format_time(start),
            "usageList": usage_list,
        }

    def get_current_month_peak_demand(
        self, device_gid: Optional[int] = None
    ) -> dict[str, Any]:
        """Return a measured 15-minute peak demand snapshot for a monitor."""
        # Mirror the live shape: {"peakDemand": {"value": ..., "instant": ...}}
        # Live reports the observed peak per monitor; the simulator holds a
        # flat per-channel power, so derive the snapshot from the monitor's
        # mains usage ("1,2,3") to stay consistent with getChartUsage for the
        # same device. Monitors without seeded usage (including offline ones)
        # fall back to a fixed value.
        value = _DEFAULT_PEAK_DEMAND_KW
        usage_1min = (
            self.usage_dict_1min.get(f"{device_gid}_1,2,3")
            if device_gid is not None
            else None
        )
        if usage_1min is not None:
            # usage_1min is kWh for one minute; with flat power the 15-minute
            # demand equals the power, so scale to kW
            value = usage_1min * 60
        return {
            "peakDemand": {
                "value": value,
                "instant": _format_time(
                    datetime.datetime.now(datetime.timezone.utc)
                ),
            }
        }

    def get_devices_usage(
        self,
        deviceGids: Optional[str],
        instant: datetime.datetime,
        scale: str,
        energyUnit: str,
    ) -> DeviceUsageResponse:
        if scale != "1MIN" or energyUnit != "KilowattHours":
            raise ValueError(
                f"Scale {scale} or energyUnit {energyUnit} not yet supported"
            )
        deviceListUsage = DeviceListUsage(
            energyUnit=energyUnit, scale=scale, instant=instant, devices=[]
        )
        response = DeviceUsageResponse(deviceListUsages=deviceListUsage)
        root = self.build_tree(None, None)
        deviceListUsage.devices = root
        return response

    def build_tree(
        self, parentDeviceGid: Optional[int], parentChannelNum: Optional[str]
    ) -> list[DeviceUsage]:
        devices_at_level: list[DeviceUsage] = []
        for device in self.devices:
            if (
                device.parentDeviceGid == parentDeviceGid
                and device.parentChannelNum == parentChannelNum
            ):
                device_usage = DeviceUsage(deviceGid=device.deviceGid, channelUsages=[])
                # Live reports usage/percentage as null for offline devices
                # (they stop reporting entirely rather than reporting zero)
                offline = not device.deviceConnected.connected
                channel_usages: list[ChannelUsage] = []
                for channel in device.channels:
                    usage = None if offline else self.usage_dict_1min.get(
                        f"{device.deviceGid}_{channel.channelNum}", 0.0
                    )
                    channel_usages.append(
                        ChannelUsage(
                            name=channel.name or "Main",
                            percentage=None if offline else 0.0,
                            usage=usage,
                            deviceGid=device.deviceGid,
                            channelNum=channel.channelNum,
                            # Live offline devices report empty nestedDevices
                            nestedDevices=[]
                            if offline
                            else self.build_tree(
                                device.deviceGid, channel.channelNum
                            ),
                        )
                    )
                for sub_device in device.devices:
                    for channel in sub_device.channels:
                        usage = None if offline else self.usage_dict_1min.get(
                            f"{sub_device.deviceGid}_{channel.channelNum}", 0.0
                        )
                        channel_usages.append(
                            ChannelUsage(
                                name=channel.name or "Main",
                                percentage=None if offline else 0.0,
                                usage=usage,
                                deviceGid=sub_device.deviceGid,
                                channelNum=channel.channelNum,
                                nestedDevices=[]
                                if offline
                                else self.build_tree(
                                    sub_device.deviceGid, channel.channelNum
                                ),
                            )
                        )
                if len(channel_usages) > 1:
                    balance_usage = None if offline else self.usage_dict_1min.get(
                        f"{device.deviceGid}_Balance", 0.0
                    )
                    channel_usages.append(
                        ChannelUsage(
                            name="Balance",
                            percentage=None if offline else 0.0,
                            usage=balance_usage,
                            deviceGid=device.deviceGid,
                            channelNum="Balance",
                            nestedDevices=[],
                        )
                    )
                device_usage.channelUsages = channel_usages
                devices_at_level.append(device_usage)
        return devices_at_level

    def set_location_properties(
        self, location_properties: SimulatorLocationProperties, propagate: bool = True
    ):
        self.default_location_props = location_properties.model_copy()
        if propagate:
            for device in self.devices:
                device_name = device.locationProperties.deviceName
                device.locationProperties = location_properties.model_copy()
                device.locationProperties.deviceGid = device.deviceGid
                device.locationProperties.deviceName = device_name

    @staticmethod
    def _default_location_information(
        num_electric_cars: str = "0",
    ) -> SimulatorLocationInformation:
        """Location info live carries on monitors/most plugs (no vehicle keys).

        EVSEs add primaryVehicle/primaryVehicleBrand; a few plugs and offline
        devices report locationInformation as null instead.
        """
        return SimulatorLocationInformation(
            airConditioning="true",
            heatSource="electricFurnace",
            locationSqFt="2000",
            numElectricCars=num_electric_cars,
            locationType="houseMultiLevel",
            numPeople="4",
        )

    def add_outlet(
        self,
        gid: int,
        name: Optional[str],
        on: bool = True,
        parentDeviceGid: Optional[int] = None,
        parentChannelNum: Optional[str] = None,
        offline: bool = False,
    ) -> SimulatorOutlet:
        for device in self.devices:
            if device.deviceGid == gid:
                raise Exception(f"Device gid {gid} already exists")
        outlet = SimulatorOutlet(deviceGid=gid, outletOn=on, loadGid=gid)
        self.outlets.append(outlet)
        outlet_device = SimulatorDevice(
            deviceGid=gid,
            manufacturerDeviceId=f"B0000C89109103c{gid}",
            model="SSO001",
            firmware="Outlet-488",
            parentDeviceGid=parentDeviceGid,
            parentChannelNum=parentChannelNum,
            locationProperties=self.default_location_props.model_copy(),
            outlet=outlet,
            evCharger=None,
            battery=None,
            # Live status reports offline_since as null for online devices and
            # a timestamp for offline ones; seeding one offline plug exercises
            # both branches realistically
            deviceConnected=SimulatorDeviceConnected(
                deviceGid=gid,
                connected=not offline,
                offlineSince=(
                    datetime.datetime(2026, 12, 1, 12, 0, tzinfo=datetime.timezone.utc)
                    if offline
                    else None
                ),
            ),
            devices=[],
            channels=[
                SimulatorChannel(
                    deviceGid=gid,
                    name=None,
                    channelNum="1,2,3",
                    channelMultiplier=1.0,
                    channelTypeGid=23,
                    type="FiftyAmp",
                    channelId="Mains",
                )
            ],
        )

        outlet_device.locationProperties.deviceGid = gid
        outlet_device.locationProperties.deviceName = name
        outlet_device.locationProperties.displayName = name
        # Live carries locationInformation on online plugs but reports null
        # for offline ones; seed the dict only when the plug is online.
        outlet_device.locationProperties.locationInformation = (
            None if offline else self._default_location_information()
        )
        self.devices.append(outlet_device)
        return outlet

    def add_charger(
        self,
        gid: int,
        name: Optional[str],
        on: bool = True,
        breakerSize: int = 50,
        parentDeviceGid: Optional[int] = None,
        parentChannelNum: Optional[str] = None,
    ) -> SimulatorCharger:
        for device in self.devices:
            if device.deviceGid == gid:
                raise Exception(f"Device gid {gid} already exists")
        charger = SimulatorCharger(
            deviceGid=gid,
            loadGid=gid,
            chargerOn=on,
            chargingRate=4 * breakerSize // 5,
            maxChargingRate=4 * breakerSize // 5,
        )
        self.chargers.append(charger)
        charger_device = SimulatorDevice(
            deviceGid=gid,
            manufacturerDeviceId=(
                "D2112A04B4AC6C4523421"
                if gid == 1005
                else f"D2112A04B4AC6C452{gid}"
            ),
            model="VVDN01",
            firmware="EVCharger-467",
            parentDeviceGid=parentDeviceGid,
            parentChannelNum=parentChannelNum,
            locationProperties=self.default_location_props.model_copy(),
            outlet=None,
            evCharger=charger,
            battery=None,
            deviceConnected=SimulatorDeviceConnected(
                deviceGid=gid, connected=True, offlineSince=None
            ),
            devices=[],
            channels=[
                SimulatorChannel(
                    deviceGid=gid,
                    name=None,
                    channelNum="1,2,3",
                    channelMultiplier=1.0,
                    channelTypeGid=25,
                    type="FiftyAmp",
                    channelId="Mains",
                )
            ],
        )

        charger_device.locationProperties.deviceGid = gid
        charger_device.locationProperties.deviceName = name
        charger_device.locationProperties.displayName = name
        # Live legacy payloads carry locationInformation (incl. the primary
        # vehicle brand) on EVSE entries only
        charger_device.locationProperties.locationInformation = (
            SimulatorLocationInformation(
                airConditioning="true",
                heatSource="electricFurnace",
                locationSqFt="2000",
                numElectricCars="1",
                locationType="houseMultiLevel",
                numPeople="4",
                primaryVehicle="Model 3",
                primaryVehicleBrand="TESLA",
            )
        )
        self.devices.append(charger_device)
        return charger

    def add_vue(
        self,
        gid: int,
        name: Optional[str],
        channelCount: int = 8,
        parentDeviceGid: Optional[int] = None,
        parentChannelNum: Optional[str] = None,
        unavailable: bool = False,
    ) -> SimulatorDevice:
        for device in self.devices:
            if device.deviceGid == gid:
                raise Exception(f"Device gid {gid} already exists")
        vue = SimulatorDevice(
            deviceGid=gid,
            unavailable=unavailable,
            manufacturerDeviceId=(
                "A2112A04B4AC67B2B548201"
                if gid == 1000
                else f"A2112A04B4AC67B2B{gid}"
            ),
            model="VUE002",
            firmware="Vue2-434",
            parentDeviceGid=parentDeviceGid,
            parentChannelNum=parentChannelNum,
            locationProperties=self.default_location_props.model_copy(),
            outlet=None,
            evCharger=None,
            battery=None,
            # Live reports unavailable monitors as offline with an
            # offlineSince timestamp; online monitors carry connected=true.
            deviceConnected=SimulatorDeviceConnected(
                deviceGid=gid,
                connected=not unavailable,
                offlineSince=(
                    datetime.datetime(2026, 11, 15, 9, 30, tzinfo=datetime.timezone.utc)
                    if unavailable
                    else None
                ),
            ),
            devices=[],
            channels=[],
        )
        vue.channels.append(
            SimulatorChannel(
                deviceGid=gid,
                name=None,
                channelNum="1,2,3",
                channelMultiplier=1.0,
                channelTypeGid=None,
                type="Main",
                channelId="Mains",
            )
        )
        if channelCount > 0:
            subDevice = SimulatorSubDevice(
                deviceGid=gid,
                manufacturerDeviceId="SXA2112A04B4AC67B2F12345",
                model="WAT001",
                firmware=None,
                channels=[],
            )
            vue.devices.append(subDevice)
            for i in range(1, channelCount + 1):
                subDevice.channels.append(
                    SimulatorChannel(
                        deviceGid=gid,
                        name="Channel " + str(i),
                        channelNum=str(i),
                        channelMultiplier=1.0,
                        channelTypeGid=18,
                        type="FiftyAmp",
                        channelId=f"Branch_{i}",
                    )
                )
        vue.locationProperties.deviceGid = gid
        vue.locationProperties.deviceName = name
        vue.locationProperties.displayName = name
        # Live monitors carry locationInformation (no vehicle keys) and the
        # literal string "None" for combinedVue, which the library maps to
        # False via _parse_combined_vue (not a truthy bool).
        vue.locationProperties.locationInformation = (
            self._default_location_information()
        )
        vue.combinedVue = "None"
        self.devices.append(vue)
        return vue

    def delete_device(self, gid: int) -> Optional[SimulatorDevice]:
        for device in self.devices:
            if device.deviceGid == gid:
                self.devices.remove(device)
                return device
        return None

    def set_channel_1min_watts(
        self, deviceGid: int, channelNum: str, watts: Optional[float]
    ):
        if watts is None:
            usage = None
        else:
            scaler = 60 * 1000
            usage = watts / scaler
        self.set_channel_1min_usage(deviceGid, channelNum, usage)

    def set_channel_1min_usage(
        self, deviceGid: int, channelNum: str, usage: Optional[float]
    ):
        self.usage_dict_1min[f"{deviceGid}_{channelNum}"] = usage

    def get_channel_1min_usage(self, deviceGid: int, channelNum: str) -> Optional[float]:
        return self.usage_dict_1min.get(f"{deviceGid}_{channelNum}", 0.0)

    def set_channel_bidirectionality(
        self, deviceGid: int, channelNum: str, bidirectional: bool
    ):
        new_type = "FiftyAmpBidirectional" if bidirectional else "FiftyAmp"
        for device in self.devices:
            if device.deviceGid == deviceGid:
                for channel in device.channels:
                    if channel.channelNum == channelNum:
                        channel.type = new_type
                        return
                for sub_device in device.devices:
                    for channel in sub_device.channels:
                        if channel.channelNum == channelNum:
                            channel.type = new_type
                            return
        raise Exception(f"Device {deviceGid} or channel {channelNum} not found")
