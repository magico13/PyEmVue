"""Async Emporia monitoring client using the existing PyEmVue models."""

from __future__ import annotations

import datetime
from typing import Any, Optional, Sequence, Union, cast

import aiohttp
from dateutil.parser import parse

from pyemvue.async_auth import AsyncAuth
from pyemvue.customer import Customer
from pyemvue.device import (
    ChannelDevice,
    EVSEDevice,
    OutletDevice,
    VueDevice,
    VueDeviceChannel,
    VueDeviceChannelUsage,
    VueSite,
    VueUsageDevice,
    link_v1_devices,
    parse_device_status,
)
from pyemvue.enums import Scale, Unit
from pyemvue.pyemvue import _V1_ENERGY_UNIT_MAP, _V1_SCALE_MAP, _format_time


class AsyncPyEmVue:
    """Non-blocking counterpart for Emporia monitoring operations.

    The existing PyEmVue synchronous API remains unchanged. Responses use the
    same VueDevice, VueUsageDevice, and related models.
    """

    def __init__(
        self,
        *,
        session: Optional[aiohttp.ClientSession] = None,
        api_url: str = "https://api.emporiaenergy.com",
        cognito_url: str = "https://cognito-idp.us-east-2.amazonaws.com/",
        connect_timeout: float = 10.0,
        total_timeout: float = 60.0,
    ) -> None:
        self._session = session
        self._owns_session = session is None
        self._api_url = api_url.rstrip("/")
        self._cognito_url = cognito_url
        self._connect_timeout = connect_timeout
        self._total_timeout = total_timeout
        self.auth_v1: Optional[AsyncAuth] = None

    async def __aenter__(self) -> AsyncPyEmVue:
        if self._session is None:
            # Explicit timeouts instead of aiohttp's 5-minute total default;
            # a borrowed session keeps whatever timeout the caller configured.
            self._session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(
                    connect=self._connect_timeout, total=self._total_timeout
                )
            )
        return self

    async def __aexit__(self, *args: object) -> None:
        await self.close()

    async def close(self) -> None:
        if self._owns_session and self._session is not None:
            await self._session.close()
            self._session = None
        self.auth_v1 = None

    def _auth(self) -> AsyncAuth:
        if self.auth_v1 is None:
            raise ValueError("Not authenticated. Call login() first.")
        return self.auth_v1

    async def login(
        self,
        username: Optional[str] = None,
        password: Optional[str] = None,
        *,
        tokens: Optional[dict[str, str]] = None,
    ) -> bool:
        """Authenticate with SRP credentials or existing Cognito tokens."""
        if self._session is None:
            await self.__aenter__()
        assert self._session is not None
        auth = AsyncAuth(
            self._session,
            host=f"{self._api_url}/v1",
            cognito_url=self._cognito_url,
            tokens=tokens,
        )
        if tokens is not None:
            if not all(
                auth.tokens.get(key)
                for key in ("id_token", "access_token", "refresh_token")
            ):
                raise ValueError("ID, access, and refresh tokens are required")
        self.auth_v1 = auth
        if tokens is None:
            await auth.login(username or "", password or "")
        return True

    async def respond_to_challenge(
        self, name: str, session: str, responses: dict[str, str]
    ) -> dict[str, str]:
        """Complete an additional Cognito sign-in challenge."""
        return await self._auth().respond_to_challenge(name, session, responses)

    async def get_devices(self) -> list[VueDevice]:
        """Read devices using the legacy endpoint."""
        data = cast(
            dict[str, Any],
            await self._auth().request("GET", "customers/devices", v1=False),
        )
        devices: list[VueDevice] = []
        for item in data.get("devices", []):
            devices.append(VueDevice().from_json_dictionary(item))
            for nested in item.get("devices", []):
                devices.append(VueDevice().from_json_dictionary(nested))
        return devices

    async def get_devices_v1(self, include_channels: bool = True) -> list[VueDevice]:
        data = await self._auth().request("GET", "customers/devices")
        raw_devices = data.get("devices", []) if isinstance(data, dict) else data
        devices = [VueDevice().from_json_dictionary(d) for d in raw_devices]
        return link_v1_devices(devices, include_channels)

    async def get_sites(self) -> list[VueSite]:
        data = await self._auth().request("GET", "customers/sites")
        items = data.get("sites", []) if isinstance(data, dict) else data
        return [VueSite().from_json_dictionary(item) for item in items]

    async def get_channels(self) -> list[ChannelDevice]:
        data = cast(
            list[dict[str, Any]],
            await self._auth().request("GET", "customers/devices/channels"),
        )
        return [ChannelDevice().from_json_dictionary(item) for item in data]

    async def get_customer_details(self) -> Optional[Customer]:
        data = cast(
            dict[str, Any], await self._auth().request("GET", "customers", v1=False)
        )
        return Customer().from_json_dictionary(data) if data else None

    async def get_devices_status(
        self, device_list: Optional[list[VueDevice]] = None
    ) -> tuple[list[OutletDevice], list[EVSEDevice]]:
        data = cast(
            dict[str, Any],
            await self._auth().request("GET", "customers/devices/status"),
        )
        return parse_device_status(data, device_list)

    async def update_outlet(
        self, outlet: OutletDevice, on: Optional[bool] = None
    ) -> OutletDevice:
        """Primarily to turn an outlet on or off. If the on parameter is not provided then uses the value in the outlet object.
        If on parameter provided uses the provided value."""
        if on is not None:
            outlet.outlet_on = on

        data = cast(
            dict[str, Any],
            await self._auth().request(
                "PUT", "devices/outlet", v1=False, json=outlet.as_dictionary()
            ),
        )
        outlet.from_json_dictionary(data)
        return outlet

    async def get_outlets_v1(self, device_ids: Sequence[str]) -> list[OutletDevice]:
        """Gets the details for the specified smart plugs through the V1 API."""
        data = cast(
            dict[str, Any],
            await self._auth().request(
                "GET", "devices/outlets", params={"device_ids": ",".join(device_ids)}
            ),
        )
        return [
            OutletDevice().from_json_dictionary(item)
            for item in (data.get("success") or [])
        ]

    async def set_outlet_state(
        self, device_id: str, enabled: bool
    ) -> tuple[Optional[bool], list[OutletDevice]]:
        """Turns a smart plug on or off through the V1 device settings endpoint.

        Unlike the legacy update_outlet, the API rejects commands for plugs
        that are not connected. Returns (acknowledged, outlets) from the
        status snapshot included in the response. `acknowledged` is the raw
        `command_acknowledged` value (true/false/None) as given by the API;
        the live API currently reports null even on success, so treat the
        `outlets` snapshot - not this flag - as the source of truth.
        """
        data = cast(
            dict[str, Any],
            await self._auth().request(
                "PUT",
                "customers/devices/settings",
                json={
                    "device_id": device_id,
                    "device_type": "OUTLET",
                    "outlet_on": enabled,
                },
            ),
        )
        outlets = [
            OutletDevice().from_json_dictionary(item)
            for item in (data.get("outlets") or [])
        ]
        return data.get("command_acknowledged"), outlets

    async def get_device_list_usage_v1(
        self,
        device_gids: Sequence[Union[int, str]],
        instant: Optional[datetime.datetime] = None,
        scale: Union[Scale, str] = "SECOND",
        energy_unit: Union[Unit, str] = "KILOWATT_HOURS",
    ) -> dict[int, VueUsageDevice]:
        """Read batch usage with the same return model as synchronous PyEmVue."""
        scale_val = _V1_SCALE_MAP.get(
            scale, scale.name if isinstance(scale, Scale) else str(scale)
        )
        unit_val = _V1_ENERGY_UNIT_MAP.get(energy_unit)
        if unit_val is None:
            unit_val = (
                energy_unit.name if isinstance(energy_unit, Unit) else str(energy_unit)
            )
        instant = instant or datetime.datetime.now(datetime.timezone.utc)
        data = await self._auth().request(
            "GET",
            "customers/devices/usages",
            params={
                "device_gids": ",".join(str(gid) for gid in device_gids),
                "instant": _format_time(instant),
                "scale": scale_val,
                "energy_unit": unit_val,
            },
        )
        timestamp = (
            parse(data["instant"])
            if isinstance(data, dict) and data.get("instant")
            else instant
        )
        items = data.get("device_usages", []) if isinstance(data, dict) else data
        return {
            device.device_gid: device
            for item in items
            for device in [
                VueUsageDevice(timestamp=timestamp).from_json_dictionary(item)
            ]
        }

    async def get_chart_usage(
        self,
        channel: Union[VueDeviceChannel, VueDeviceChannelUsage],
        start: Optional[datetime.datetime] = None,
        end: Optional[datetime.datetime] = None,
        scale: str = Scale.SECOND.value,
        unit: str = Unit.KWH.value,
    ) -> tuple[list[Optional[float]], datetime.datetime]:
        """Read legacy history; returns (interval values, first sample time)."""
        start = start or datetime.datetime.now(datetime.timezone.utc)
        end = end or datetime.datetime.now(datetime.timezone.utc)
        if channel.channel_num in ("MainsFromGrid", "MainsToGrid"):
            return [], start
        data = cast(
            dict[str, Any],
            await self._auth().request(
                "GET",
                "AppAPI",
                v1=False,
                params={
                    "apiMethod": "getChartUsage",
                    "deviceGid": str(channel.device_gid),
                    "channel": channel.channel_num,
                    "start": _format_time(start),
                    "end": _format_time(end),
                    "scale": scale,
                    "energyUnit": unit,
                },
            ),
        )
        first = (
            parse(data["firstUsageInstant"]) if data.get("firstUsageInstant") else start
        )
        return data.get("usageList", []), first
