from __future__ import annotations

import datetime
from typing import TYPE_CHECKING, Any, Optional
from pydantic import BaseModel, Field, field_serializer, model_serializer


def _format_time(time: datetime.datetime) -> str:
    """Convert time to utc, then format."""
    # check if aware
    if time.tzinfo and time.tzinfo.utcoffset(time) is not None:
        # aware, convert to utc
        time = time.astimezone(datetime.timezone.utc)
    else:
        # unaware, assume it's already utc
        time = time.replace(tzinfo=datetime.timezone.utc)
    time = time.replace(tzinfo=None)  # make it unaware
    iso_formatted = time.isoformat()
    # drop the milliseconds
    if "." in iso_formatted:
        return iso_formatted[: iso_formatted.rfind(".")] + "Z"
    return iso_formatted + "Z"


# Time zone used to render prose connectivity timestamps ("since ...").
# Set by SimulatorState so the legacy deviceConnected serializer (which has
# no per-device zone) matches the account's local wall-clock time.
PROSE_TIME_ZONE: Optional[str] = None

# Explicit English tables: strftime("%b")/("%p") are locale-dependent, and
# the library's prose connectivity parser only understands English names.
_MONTH_NAMES = (
    "Jan", "Feb", "Mar", "Apr", "May", "Jun",
    "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
)


def _format_prose_time(
    time: datetime.datetime, time_zone: Optional[str] = None
) -> str:
    """Format like live connectivity payloads: "since Apr 9, 2026, 9:08 AM".

    Live emits this prose form (no timezone) in the legacy devices/status
    payloads and the V1 devices_connected list, while the V1 outlets/evses/
    monitors lists use ISO 8601. Live reports the local wall-clock minute
    (seconds truncated), so we round to the minute too.
    """
    zone = time_zone or PROSE_TIME_ZONE
    if time.tzinfo and time.tzinfo.utcoffset(time) is not None:
        if zone:
            try:
                from zoneinfo import ZoneInfo

                time = time.astimezone(ZoneInfo(zone))
            except Exception:  # noqa: BLE001 - fall back to utc
                time = time.astimezone(datetime.timezone.utc)
        else:
            time = time.astimezone(datetime.timezone.utc)
    else:
        time = time.replace(tzinfo=None)
    time = time.replace(second=0, microsecond=0)
    hour = time.hour % 12 or 12
    meridiem = "AM" if time.hour < 12 else "PM"
    return (
        f"since {_MONTH_NAMES[time.month - 1]} {time.day}, {time.year}, "
        f"{hour}:{time.minute:02d} {meridiem}"
    )


class SimulatorBase(BaseModel):
    class Config:
        json_encoders = {datetime.datetime: _format_time}


class SimulatorCustomer(SimulatorBase):
    customerGid: int
    email: str
    firstName: str
    lastName: str
    createdAt: datetime.datetime
    # Live GET /customers carries an actor envelope the library ignores but
    # the real API always returns; mirror it for strict fidelity
    actor: dict[str, Any] = {
        "json": {"empty": False, "mapType": "SimulatorActor"},
    }


class SimulatorOutlet(SimulatorBase):
    deviceGid: int
    outletOn: bool
    loadGid: int


class SimulatorChargerRequest(SimulatorBase):
    deviceGid: int
    loadGid: int
    chargerOn: bool
    chargingRate: int
    maxChargingRate: int
    breakerPIN: Optional[str] = None


class SimulatorCharger(SimulatorBase):
    deviceGid: int
    loadGid: int
    message: str = "EV is not accepting charge"
    status: str = "Standby"
    icon: str = "CarConnected"
    iconLabel: str = "Offering Charge"
    debugCode: str = "311"
    iconDetailText: str = "Check your vehicle for a scheduled charge time."
    faultText: Optional[str] = None
    proControlCode: Optional[str] = None
    breakerPIN: Optional[str] = "0000"
    chargerOn: bool = True
    chargingRate: int = 40
    maxChargingRate: int = 40
    loadManagementEnabled: bool = False
    hideChargeRateSliderText: Optional[str] = None

    def set_to_standby(self):
        self.message = "EV is not accepting charge"
        self.status = "Standby"
        self.icon = "CarConnected"
        self.iconLabel = "Offering Charge"
        self.debugCode = "311"
        self.iconDetailText = "Check your vehicle for a scheduled charge time."


class SimulatorDeviceConnected(SimulatorBase):
    deviceGid: int
    connected: bool
    offlineSince: Optional[datetime.datetime]

    @field_serializer("offlineSince")
    def _serialize_offline_since(
        self, value: Optional[datetime.datetime], _info: Any
    ) -> Optional[str]:
        # The legacy deviceConnected payload uses the prose form live emits
        # ("since Apr 9, 2026, 9:08 AM"), not the ISO form used elsewhere.
        return _format_prose_time(value) if value is not None else None


class SimulatorChannel(SimulatorBase):
    deviceGid: int
    name: Optional[str]
    channelNum: str
    channelMultiplier: float = 1.0
    channelTypeGid: Optional[int]
    type: str
    parentChannelNum: Optional[str] = None
    # Legacy channels carry channelId ("Mains", "Branch_N") and mergedChannelId
    channelId: Optional[str] = None
    mergedChannelId: Optional[str] = None


class SimulatorLatitudeLongitude(SimulatorBase):
    latitude: float
    longitude: float


class SimulatorLocationInformation(SimulatorBase):
    airConditioning: str = "true"
    heatSource: str = "electricFurnace"
    locationSqFt: str = "2000"
    numElectricCars: str = "0"
    locationType: str = "houseMultiLevel"
    numPeople: str = "4"
    # Live locationInformation carries primaryVehicle(Brand) only; EVSEs
    # include them, monitors/outlets omit the keys entirely
    primaryVehicle: Optional[str] = None
    primaryVehicleBrand: Optional[str] = None

    @model_serializer
    def _serialize(self) -> dict[str, Any]:
        # Live omits the primaryVehicle keys entirely on non-EVSE devices
        # rather than emitting nulls, so drop any unset optional keys.
        # (Dump __dict__ directly; model_dump() would recurse here.)
        data = dict(self.__dict__)
        return {k: v for k, v in data.items() if v is not None}


class SimulatorLocationProperties(SimulatorBase):
    timeZone: str
    latitudeLongitude: SimulatorLatitudeLongitude
    utilityRateGid: Optional[int]
    deviceName: Optional[str]
    displayName: Optional[str]
    deviceGid: int
    billingCycleStartDay: int
    usageCentPerKwHour: float
    # Live reports null for every device on this account
    peakDemandDollarPerKw: Optional[float] = None
    locationInformation: Optional[SimulatorLocationInformation] = None
    # Live locationProperties carries utilityRateMods (null here); live no
    # longer includes zipCode in this payload (older captures had it)
    utilityRateMods: Optional[Any] = None


class SimulatorSubDevice(SimulatorBase):
    deviceGid: int
    manufacturerDeviceId: str
    model: str
    firmware: Optional[str]
    channels: list[SimulatorChannel]


class SimulatorDevice(SimulatorBase):
    deviceGid: int
    manufacturerDeviceId: str
    model: str
    firmware: Optional[str]
    parentDeviceGid: Optional[int]
    parentChannelNum: Optional[str]
    locationProperties: SimulatorLocationProperties
    outlet: Optional[SimulatorOutlet]
    evCharger: Optional[SimulatorCharger]
    battery: Optional[dict[str, Any]]
    deviceConnected: SimulatorDeviceConnected
    devices: list[SimulatorSubDevice]
    channels: list[SimulatorChannel]
    # Legacy device entries carry combinedVue (string or null) and primaryVueGid
    combinedVue: Optional[str] = None
    primaryVueGid: Optional[int] = None
    # Live accounts can have monitors listed as unavailable for excess
    # generation; such monitors are reported separately from eligible ones.
    # Internal simulator state only — not part of any live payload.
    unavailable: bool = Field(default=False, exclude=True)


class CustomerDevicesResponse(SimulatorBase):
    customerGid: int
    email: str
    firstName: str
    lastName: str
    createdAt: datetime.datetime
    devices: list[SimulatorDevice]


class ChannelType(SimulatorBase):
    channelTypeGid: int
    description: str
    selectable: bool
    allowsBidirectional: bool


class CreateOutletRequest(SimulatorBase):
    deviceGid: int
    outletOn: bool = True
    name: Optional[str] = None
    parentDeviceGid: Optional[int] = None
    parentChannelNum: Optional[str] = None


class CreateChargerRequest(SimulatorBase):
    deviceGid: int
    chargerOn: bool = True
    name: Optional[str] = None
    breakerSize: int = 50
    parentDeviceGid: Optional[int] = None
    parentChannelNum: Optional[str] = None


class CreateVueRequest(SimulatorBase):
    deviceGid: int
    name: Optional[str] = None
    channelCount: int = 8
    parentDeviceGid: Optional[int] = None
    parentChannelNum: Optional[str] = None


class UpdateUsageRequest(SimulatorBase):
    watts: Optional[float] = None
    usage: Optional[float] = None
    scale: Optional[str] = "1MIN"


if TYPE_CHECKING:
    from .models import DeviceUsage  # Avoid circular import


class ChannelUsage(SimulatorBase):
    name: str
    # Offline devices report percentage=null alongside usage=null
    percentage: Optional[float]
    nestedDevices: list["DeviceUsage"]
    usage: Optional[float]
    deviceGid: int
    channelNum: str


class DeviceUsage(SimulatorBase):
    deviceGid: int
    channelUsages: list[ChannelUsage]


class DeviceListUsage(SimulatorBase):
    devices: list[DeviceUsage]
    energyUnit: str
    instant: datetime.datetime
    scale: str


class DeviceUsageResponse(SimulatorBase):
    deviceListUsages: DeviceListUsage


# V1 Request & Response Models


class EvseControlCommandRequest(SimulatorBase):
    device_id: str
    command: str


class EvseSettingItem(SimulatorBase):
    device_id: str
    charge_rate_amps: int


class EvseSettingsRequest(SimulatorBase):
    settings: list[EvseSettingItem]


class ExcessGenerationConfigRequest(SimulatorBase):
    device_id: str
    loads: list[dict[str, Any]]
    solar_window: Optional[dict[str, Any]] = None
    sunrise: Optional[str] = None
    sunset: Optional[str] = None


class DeviceSettingsRequest(SimulatorBase):
    device_id: str
    device_type: str
    outlet_on: Optional[bool] = None


class PeakDemandConfigRequest(SimulatorBase):
    device_id: str
    enabled: bool
    demand_goal_kwatts: Optional[float] = None
    loads: Optional[list[dict[str, Any]]] = None
