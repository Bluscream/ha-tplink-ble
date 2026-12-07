# TP-Link Bluetooth

A Home Assistant custom integration that controls TP-Link Tapo devices over Bluetooth, through any
Bluetooth adapter or ESPHome Bluetooth proxy in range. No Wi-Fi, cloud or Tapo app is involved.

Each device you add here is a **separate device** from the one in the
[TP-Link integration](https://www.home-assistant.io/integrations/tplink/). Automations and helpers
can then decide when to use which, for example to fall back to Bluetooth when the Wi-Fi device is
unavailable.

> [!NOTE]
> Devices still waiting for Wi-Fi setup are not offered here. Set them up with
> [TP-Link Toolkit](https://github.com/Bluscream/ha-tplink-toolkit) first.

## What you get

| Entity | Notes |
| :--- | :--- |
| Light | On/off, brightness, color temperature and color, as the bulb supports them. |
| Restart button | Under Diagnostic. Stays usable when the device does not answer polls. |
| Bluetooth signal sensor | Disabled by default. |

## Setup

Devices in range are discovered automatically. You can also add one under **Settings → Devices &
services → Add integration → TP-Link Bluetooth**.

Devices set up with the Tapo app are bound to a TP-Link account and need that account to log in
over Bluetooth. If the TP-Link integration already has the device with stored credentials, those
are used; otherwise the setup asks for the account. Devices set up without the app need nothing.

## Options

| Option | Default | Notes |
| :--- | :--- | :--- |
| Connection | Connect when needed | Connecting takes 6–30 seconds. *Stay connected* makes commands instant, but holds one of the few connections a Bluetooth proxy has (about three), keeps the Tapo app and TP-Link Toolkit from connecting to the device, and keeps the proxy reading the device several times a second. The state is still read at the update interval. |
| Update interval | 300 s | How often the state is read. |

A device serves one Bluetooth connection at a time. In *Connect when needed* mode the connection is
closed 30 seconds after the last request.

## Supported devices

Tested with the L430C bulb. Other Tapo bulbs advertising Bluetooth protocol version 1 or 2 should
work. Plugs and other device types are not offered until their Bluetooth login is verified; devices
using the newer TPAP protocol are not supported yet.

## Development

The Bluetooth protocol lives in python-kasa
([python-kasa#1902](https://github.com/python-kasa/python-kasa/pull/1902)). Until that is released,
a copy is vendored in `custom_components/tplink_ble/kasa_ble`:

```sh
python scripts/vendor_kasa_ble.py /path/to/python-kasa
```

## License

GPL-3.0-or-later.
