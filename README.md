<p align="center">
  <img src="docs/banner.png" alt="TP-Link Bluetooth: control Tapo bulbs without Wi-Fi" width="100%">
</p>

<p align="center">
  <a href="https://hacs.xyz/docs/faq/custom_repositories/"><img src="https://img.shields.io/badge/Marketplace-custom%20repository-41BDF5?logo=homeassistantcommunitystore&logoColor=white" alt="Marketplace custom repository"></a>
  <a href="https://github.com/Bluscream/ha-tplink-ble/releases"><img src="https://img.shields.io/github/v/release/Bluscream/ha-tplink-ble?include_prereleases&sort=semver" alt="Release"></a>
  <img src="https://img.shields.io/badge/Home%20Assistant-2026.10%2B-18BCF2?logo=homeassistant&logoColor=white" alt="Home Assistant 2026.10 or newer">
  <img src="https://img.shields.io/badge/python-3.14-3776AB?logo=python&logoColor=white" alt="Python 3.14">
  <a href="LICENSE"><img src="https://img.shields.io/github/license/Bluscream/ha-tplink-ble" alt="License GPL-3.0-or-later"></a>
  <br>
  <img src="https://img.shields.io/badge/IoT%20class-local%20polling-2ea44f" alt="Local">
  <img src="https://img.shields.io/badge/cloud-not%20required-2ea44f" alt="No cloud">
  <img src="https://img.shields.io/badge/tested-Tapo%20L430C-1747a6" alt="Tested with Tapo L430C">
  <a href="https://docs.astral.sh/ruff/"><img src="https://img.shields.io/badge/lint-ruff%20ALL-D7FF64?logo=ruff&logoColor=black" alt="ruff"></a>
  <img src="https://img.shields.io/badge/types-mypy%20strict-2A6DB2" alt="mypy strict">
</p>

# <img src="custom_components/tplink_ble/brand/icon.png" alt="" width="40" align="top"> TP-Link Bluetooth

> Not affiliated with or endorsed by TP-Link. "TP-Link" and "Tapo" are trademarks of their owner.

A Home Assistant custom integration that controls TP-Link Tapo bulbs over Bluetooth, through any
Bluetooth adapter or [ESPHome Bluetooth proxy](https://esphome.io/components/bluetooth_proxy.html)
in range. No Wi-Fi, cloud or Tapo app is involved.

Tapo devices keep their Bluetooth setup service running after they join Wi-Fi. This integration
logs in to it and uses it as a second way to reach the device: when the Wi-Fi hangs, the router
is down or the device is on a network Home Assistant cannot reach.

Each device you add here is a **separate device** from the one in the
[TP-Link integration](https://www.home-assistant.io/integrations/tplink/). Automations and helpers
decide when to use which; see [Falling back to Bluetooth](#falling-back-to-bluetooth).

> [!NOTE]
> Devices still waiting for Wi-Fi setup are not offered here. Set them up with
> [TP-Link Toolkit](https://github.com/Bluscream/ha-tplink-toolkit) first, or keep them off
> Wi-Fi entirely and add them once they are bound to an account.

## Entities

The same entities as the TP-Link integration, read and changed over Bluetooth, plus the
Bluetooth signal:

| Entity | What it does |
| :--- | :--- |
| Light | On/off, brightness, color temperature and color, as the bulb supports them. |
| **Light preset** select | Shows one of the presets stored on the bulb. |
| **Power-on state** select | *Last state*, or *Current state*: always start with the brightness and color the light has right now. |
| **Smooth on** / **Smooth off** numbers | Fade duration in seconds; 0 turns the fade off. |
| **Auto-update enabled** switch | Whether the device installs firmware updates on its own. |
| **Refresh** button | Reads the device now, e.g. with polling turned off. Stays usable when the last read failed. |
| **Restart** button | Stays usable when the device does not answer polls. |
| **Factory reset** button | Erases the device. Disabled by default; enable it on the device page when you need it. Afterwards set the device up again with TP-Link Toolkit. |
| **Overheated**, **Cloud connection** | Diagnostics. |
| **Signal level**, **Signal strength**, **SSID** | The device's **Wi-Fi** link, readable while Wi-Fi is down. Signal strength and SSID are disabled by default. |
| **Device time** | The device's clock. Disabled by default. |
| **Bluetooth signal** sensor | Signal strength of the device's advertisements. Disabled by default. |

Entities appear only for what the device reports. Each poll reads all of them in one connection.

## Setup

Devices in range are discovered automatically. You can also add one under **Settings → Devices &
services → Add integration → TP-Link Bluetooth**.

Devices set up with the Tapo app are bound to a TP-Link account and need that account to log in
over Bluetooth. If the TP-Link integration already has the device with stored credentials, those
are used and the device takes its name from there; otherwise the setup asks for the account.
Devices set up without the app need nothing. If a device is bound to an account later, Home
Assistant asks you to log in again.

## Options

| Option | Default | What it does |
| :--- | :--- | :--- |
| Connection | Connect when needed | Connecting takes 6–30 seconds. *Stay connected* makes commands instant, but holds one of the few connections a Bluetooth proxy has (about three), keeps the Tapo app and TP-Link Toolkit from connecting to the device, and keeps the proxy reading the device several times a second. The state is still read at the update interval. |
| Update interval | 300 s | How often the state is read while polling. A failed read is retried after 30 seconds, then less often while the device stays unreachable. |

### Without polling

Polling can be turned off per device with Home Assistant's own switch: the device entry's menu
→ **System options** → **Enable polling for changes**. The device is then only contacted for
commands: each command reads the state back in the same connection (well under a second
extra), and after a restart the last known state is shown without connecting. Changes made
elsewhere (the Tapo app, the TP-Link integration, a wall switch) show up with the next
command, or when you press the device's **Refresh** button.

A device serves one Bluetooth connection at a time. In *Connect when needed* mode the connection is
closed 30 seconds after the last request, and logins to one device are at least 5 seconds apart:
an L430C rejects a login that starts right after the previous session ended.

## Falling back to Bluetooth

A script that switches the light over Wi-Fi and uses Bluetooth only when the Wi-Fi device is
unavailable:

```yaml
script:
  desk_lamp_on:
    sequence:
      - action: light.turn_on
        target:
          entity_id: >
            {{ 'light.desk_lamp_bluetooth'
               if is_state('light.desk_lamp', 'unavailable')
               else 'light.desk_lamp' }}
        data:
          brightness_pct: 40
```

## Debug logging

Connections, logins and polls are logged at debug level. Turn it on while investigating, without
a restart, and off again afterwards:

```yaml
action: logger.set_level
data:
  custom_components.tplink_ble: debug
```

## Supported devices

Tested with the L430C bulb on firmware 1.0.9. Other Tapo bulbs advertising Bluetooth protocol
version 1 or 2 should work. Plugs and other device types are not offered until their Bluetooth
login is verified; devices using the newer TPAP protocol are not supported yet.

## Installation

Add this repository as a custom repository in the Marketplace (category: integration), install
**TP-Link Bluetooth** and restart Home Assistant.

## Development

The Bluetooth protocol lives in python-kasa as `kasa.ble`
([python-kasa#1902](https://github.com/python-kasa/python-kasa/pull/1902)). Until a release
includes it, `custom_components/tplink_ble/kasa_ble` carries a copy; each file names the commit it
came from. Refresh it with:

```bash
python scripts/vendor_kasa_ble.py ../python-kasa
```

The icon, logos and banner are drawn as SVG in `docs/`; Home Assistant reads the PNGs from
`custom_components/tplink_ble/brand/`. Re-render them with `resvg` on the PATH:

```bash
python scripts/render_brand.py
```

Checks, run in a Linux environment with the dev dependencies installed:

```bash
ruff format --check . && ruff check . && mypy custom_components tests scripts && pytest
```

## License

GPL-3.0-or-later, as the vendored python-kasa code.
