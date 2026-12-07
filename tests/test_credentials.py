"""Tests for finding the login secret of bound devices."""

from __future__ import annotations

import base64
from typing import TYPE_CHECKING

import pytest
from homeassistant.helpers import device_registry as dr
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.tplink_ble.credentials import (
    decode_secret,
    encode_secret,
    tplink_secret,
    wifi_mac_for,
)

from .conftest import ADDRESS

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

SECRET = bytes(range(32))


@pytest.mark.parametrize(
    ("stored", "expected"),
    [
        (base64.b64encode(SECRET).decode(), SECRET),
        (None, None),
        ("%%%", None),
        (base64.b64encode(b"short").decode(), None),
        (12, None),
    ],
    ids=["valid", "missing", "garbage", "wrong-length", "not-a-string"],
)
def test_decode_secret(stored: object, expected: bytes | None) -> None:
    """Only a well-formed 32-byte hash is used; a KLAP v1 or other hash is not."""
    assert decode_secret(stored) == expected


def test_encode_round_trip() -> None:
    """A stored secret decodes to itself; no secret stores nothing."""
    assert decode_secret(encode_secret(SECRET)) == SECRET
    assert encode_secret(None) is None


def test_wifi_mac_for() -> None:
    """The Wi-Fi MAC is the Bluetooth address minus two, with borrow."""
    assert wifi_mac_for(ADDRESS) == "02:00:00:00:10:43"
    assert wifi_mac_for("00:00:00:00:01:01") == "00:00:00:00:00:ff"
    assert wifi_mac_for("nonsense") is None


@pytest.mark.parametrize(
    "connection",
    [(dr.CONNECTION_BLUETOOTH, ADDRESS), (dr.CONNECTION_NETWORK_MAC, "02:00:00:00:10:43")],
    ids=["stored-bluetooth-address", "wifi-mac"],
)
async def test_tplink_secret(hass: HomeAssistant, connection: tuple[str, str]) -> None:
    """The TP-Link entry is found by the stored Bluetooth address or the Wi-Fi MAC."""
    entry = MockConfigEntry(
        domain="tplink", data={"credentials_hash": base64.b64encode(SECRET).decode()}
    )
    entry.add_to_hass(hass)
    dr.async_get(hass).async_get_or_create(config_entry_id=entry.entry_id, connections={connection})
    assert tplink_secret(hass, ADDRESS) == SECRET
    assert tplink_secret(hass, "02:00:00:00:99:99") is None
