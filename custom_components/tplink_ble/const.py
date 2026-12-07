"""Constants for TP-Link Bluetooth."""

from __future__ import annotations

from datetime import timedelta
from enum import StrEnum
from typing import Final

DOMAIN: Final = "tplink_ble"
TPLINK_DOMAIN: Final = "tplink"

CONF_AUTH_HASH: Final = "auth_hash"
CONF_CONNECTION_MODE: Final = "connection_mode"
CONF_SCAN_INTERVAL: Final = "scan_interval"
#: When off, the device is never read on a schedule; commands read it back instead.
CONF_POLLING: Final = "polling"
DEFAULT_POLLING: Final = True


class ConnectionMode(StrEnum):
    """How long the Bluetooth connection to a device is held."""

    #: Connect for each update or command, disconnect after a short idle time.
    ON_DEMAND = "on_demand"
    #: Stay connected; fast and fresh, but holds a proxy slot and blocks the app.
    PERSISTENT = "persistent"


DEFAULT_CONNECTION_MODE: Final = ConnectionMode.ON_DEMAND
#: Connecting takes 6 to 30 seconds, so the state is not refreshed often.
DEFAULT_SCAN_INTERVAL: Final = timedelta(minutes=5)
MIN_SCAN_INTERVAL: Final = timedelta(seconds=30)
MAX_SCAN_INTERVAL: Final = timedelta(hours=1)
#: An on-demand connection is closed after this long without requests.
IDLE_DISCONNECT: Final = 30.0
#: Measured on an L430C: a login right after a session is rejected once.
SESSION_GAP: Final = 5.0
#: Seconds before the device restarts, so the reply gets out first.
REBOOT_DELAY: Final = 1
