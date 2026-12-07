"""Login secrets for devices bound to a TP-Link account."""

from __future__ import annotations

import base64
import binascii
from typing import TYPE_CHECKING

from homeassistant.helpers import device_registry as dr

from .const import TPLINK_DOMAIN
from .kasa_ble.srp import auth_hash

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

_CREDENTIALS_HASH = "credentials_hash"
_AUTH_HASH_LEN = 32
#: Observed on every L430C: Bluetooth MAC = Wi-Fi MAC + 2.
_BLE_MAC_OFFSET = 2


def account_secret(username: str, password: str) -> bytes:
    """Return the Bluetooth login secret of a TP-Link account."""
    return auth_hash(username, password)


def encode_secret(secret: bytes | None) -> str | None:
    """Return the secret as stored in the config entry."""
    return base64.b64encode(secret).decode() if secret else None


def decode_secret(stored: object) -> bytes | None:
    """Return a stored secret, or None if it is missing or malformed."""
    if not isinstance(stored, str):
        return None
    try:
        secret = base64.b64decode(stored, validate=True)
    except binascii.Error, ValueError:
        return None
    return secret if len(secret) == _AUTH_HASH_LEN else None


def wifi_mac_for(ble_address: str) -> str | None:
    """Return the Wi-Fi MAC of the device with this Bluetooth address."""
    digits = "".join(ch for ch in ble_address.upper() if ch in "0123456789ABCDEF")
    if len(digits) != 12:  # noqa: PLR2004 - six bytes
        return None
    value = (int(digits, 16) - _BLE_MAC_OFFSET) % (1 << 48)
    raw = f"{value:012X}"
    return ":".join(raw[i : i + 2] for i in range(0, 12, 2)).lower()


def tplink_secret(hass: HomeAssistant, ble_address: str) -> bytes | None:
    """Return the login secret the TP-Link integration stores for this device.

    The TP-Link integration keeps the KLAP local authentication hash of its
    account, which is also the Bluetooth login secret of a bound device. The
    device is matched by its Bluetooth address stored on the TP-Link device,
    or by its Wi-Fi MAC, which is the Bluetooth address minus two.
    """
    registry = dr.async_get(hass)
    connections = {(dr.CONNECTION_BLUETOOTH, ble_address.upper())}
    if (wifi_mac := wifi_mac_for(ble_address)) is not None:
        connections.add((dr.CONNECTION_NETWORK_MAC, wifi_mac))
    for entry in hass.config_entries.async_entries(TPLINK_DOMAIN):
        for connection in connections:
            if registry.async_get_device_by_connection(connection, entry.entry_id):
                return decode_secret(entry.data.get(_CREDENTIALS_HASH))
    return None
