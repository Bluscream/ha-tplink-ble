"""Fixtures for TP-Link Bluetooth tests."""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from bleak.backends.device import BLEDevice
from bleak.backends.scanner import AdvertisementData
from bluetooth_data_tools import monotonic_time_coarse
from homeassistant.components.bluetooth import (
    BluetoothServiceInfoBleak,
    async_get_advertisement_callback,
)
from homeassistant.setup import async_setup_component
from kasa.exceptions import DeviceError

from custom_components.tplink_ble.kasa_ble import SERVICE_UUID

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Awaitable, Callable, Generator

    from homeassistant.core import HomeAssistant

ADDRESS = "02:00:00:00:10:45"
WIFI_MAC = "02:00:00:00:10:43"
NAME = "L430C_1043"
#: Advertisements: on Wi-Fi and unbound, bound to an account, waiting for Wi-Fi.
UNBOUND = bytes.fromhex("010102000123456789abcdef010180")
BOUND = bytes.fromhex("010202000123456789abcdef010180")
NEEDS_WIFI = bytes.fromhex("010902000123456789abcdef010180")
TPAP = bytes.fromhex("040902000123456789abcdef010180")

BULB_INFO: dict[str, Any] = {
    "model": "L430C",
    "nickname": "Desk Lamp",
    "fw_ver": "1.0.9 Build 250718 Rel.165940",
    "hw_ver": "1.0",
    "device_on": True,
    "brightness": 40,
    "color_temp": 2700,
    "hue": 0,
    "saturation": 100,
    "overheated": False,
    "signal_level": 2,
    "rssi": -61,
    "ssid": "Home",  # the session decodes the Base64 name
    "default_states": {"type": "last_states", "state": {}},
}

#: Replies to the extra reads, as an L430C gives them.
BULB_EXTRAS: dict[str, dict[str, Any]] = {
    "get_on_off_gradually_info": {
        "on_state": {"duration": 1, "enable": True, "max_duration": 60},
        "off_state": {"duration": 3, "enable": False, "max_duration": 60},
    },
    "get_preset_rules": {
        "states": [
            {"brightness": 50, "hue": 0, "saturation": 100, "color_temp": 2700},
            {"brightness": 100, "hue": 240, "saturation": 100, "color_temp": 0},
        ]
    },
    "get_auto_update_info": {"enable": True, "time": 180, "random_range": 120},
    "get_connect_cloud_state": {"status": 0},
    "get_device_time": {"time_diff": 0, "timestamp": 1796643111, "region": ""},
}


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Load the integration from custom_components."""


@pytest.fixture(autouse=True)
def no_jitter() -> Generator[None]:
    """Make the random spread of polls and retries zero, so timings are exact."""
    with patch("custom_components.tplink_ble.coordinator.random.random", return_value=0.0):
        yield


@pytest.fixture(autouse=True)
async def bluetooth(
    hass: HomeAssistant,
    mock_bluetooth: None,  # noqa: ARG001 - requested for its patches
) -> None:
    """Set up Bluetooth with the scanner and adapters mocked out."""
    assert await async_setup_component(hass, "bluetooth", {})
    await hass.async_block_till_done()


def make_service_info(
    data: bytes, address: str = ADDRESS, name: str = NAME, rssi: int = -60
) -> BluetoothServiceInfoBleak:
    """Build a connectable advertisement as Home Assistant's scanner would."""
    service_data = {SERVICE_UUID: data}
    return BluetoothServiceInfoBleak(
        name=name,
        address=address,
        rssi=rssi,
        manufacturer_data={},
        service_data=service_data,
        service_uuids=[],
        source="local",
        device=BLEDevice(address, name, None),
        advertisement=AdvertisementData(
            local_name=name,
            manufacturer_data={},
            service_data=service_data,
            service_uuids=[],
            tx_power=None,
            rssi=rssi,
            platform_data=(),
        ),
        connectable=True,
        time=monotonic_time_coarse(),
        tx_power=None,
    )


def inject(hass: HomeAssistant, info: BluetoothServiceInfoBleak) -> None:
    """Feed an advertisement into Home Assistant's Bluetooth manager."""
    async_get_advertisement_callback(hass)(info)


class FakeSession:
    """Stands in for a logged-in kasa_ble session."""

    def __init__(self, info: dict[str, Any]) -> None:
        """Answer with *info*."""
        self.info = dict(info)
        self.extras = {method: dict(reply) for method, reply in BULB_EXTRAS.items()}
        self.queries: list[tuple[str, Any]] = []
        #: How often the device info was read.
        self.reads = 0
        self.rebooted: list[int] = []
        self.error: Exception | None = None

    async def get_device_info(self) -> dict[str, Any]:
        """Return the device info."""
        if self.error is not None:
            raise self.error
        self.reads += 1
        return dict(self.info)

    async def query(self, method: str, params: Any = None) -> dict[str, Any]:
        """Record a request, answer reads and apply writes."""
        if self.error is not None:
            raise self.error
        if method in self.extras:
            return dict(self.extras[method])
        if method.startswith("get_"):
            msg = f"{method} failed with error code -40210"
            raise DeviceError(msg)
        self.queries.append((method, params))
        if method == "set_device_info":
            self.info.update(params)
        elif (getter := "get_" + method.removeprefix("set_")) in self.extras:
            self.extras[getter] = {**self.extras[getter], **params}
        return {}

    async def reboot(self, delay: int = 1) -> None:
        """Record a restart."""
        self.rebooted.append(delay)


class FakeConnection:
    """Replaces DeviceConnection; records how it was built."""

    instances: list[FakeConnection] = []  # noqa: RUF012 - shared test registry
    session: FakeSession

    def __init__(
        self, hass: HomeAssistant, address: str, auth_hash: bytes | None, *, persistent: bool
    ) -> None:
        """Record the arguments."""
        del hass
        self.address = address
        self.auth_hash = auth_hash
        self.persistent = persistent
        self.closed = False
        FakeConnection.instances.append(self)

    async def run(self, work: Callable[[FakeSession], Awaitable[Any]]) -> Any:
        """Run *work* on the shared fake session."""
        return await work(FakeConnection.session)

    async def close(self) -> None:
        """Record closing."""
        self.closed = True


MODULE = "custom_components.tplink_ble.connection"


class Stack:
    """Patched Bluetooth stack under DeviceConnection: counts connections and sessions."""

    def __init__(self) -> None:
        """Start with a reachable device."""
        self.device: object | None = object()
        self.connects = 0
        self.sessions_open = 0
        self.client = MagicMock()
        self.client.disconnect = AsyncMock()
        self.session = FakeSession({"model": "L430C"})
        self.auth_hash: bytes | None = None
        self.disconnected_callback: Any = None

    async def establish(self, _cls: object, _device: object, _name: str, **kwargs: Any) -> Any:
        """Stand in for bleak_retry_connector.establish_connection."""
        self.connects += 1
        self.disconnected_callback = kwargs["disconnected_callback"]
        return self.client

    @asynccontextmanager
    async def open_session(self, client: object, *, auth_hash: bytes | None) -> AsyncIterator[Any]:
        """Stand in for kasa_ble.open_session."""
        assert client is self.client
        self.auth_hash = auth_hash
        self.sessions_open += 1
        try:
            yield self.session
        finally:
            self.sessions_open -= 1


@pytest.fixture
def stack() -> Generator[Stack]:
    """Patch device lookup, connection and login under a real DeviceConnection."""
    fake = Stack()
    with (
        patch(f"{MODULE}.async_ble_device_from_address", lambda *_a, **_k: fake.device),
        patch(f"{MODULE}.establish_connection", fake.establish),
        patch(f"{MODULE}.open_session", fake.open_session),
    ):
        yield fake


@pytest.fixture
def device() -> Generator[FakeSession]:
    """Patch the Bluetooth connection with a fake bulb."""
    FakeConnection.instances = []
    FakeConnection.session = FakeSession(BULB_INFO)
    with (
        patch("custom_components.tplink_ble.DeviceConnection", FakeConnection),
        patch("custom_components.tplink_ble.config_flow.DeviceConnection", FakeConnection),
    ):
        yield FakeConnection.session
