# <img src='https://raw.githubusercontent.com/emkay-voice/ovos-home-plugin-hubitat/main/icon.png' card_color='#80B830' width='50' height='50' style='vertical-align:bottom'/> ovos-home-plugin-hubitat

[Hubitat Elevation](https://hubitat.com) as one brand of the one home for OpenVoiceOS, [ovos-PHAL-plugin-home](https://github.com/emkay-voice/ovos-PHAL-plugin-home): the lights, outlets, blinds, thermostats, sensors and buttons you give Hubitat's Maker API, with Hubitat's rooms.

Made for [Emkay](https://emkay.ai), and works on any OVOS with the home plugin.

**All in the house.** Maker API's local endpoints on the hub, and the hub's own event socket so changes come as they happen. Nothing goes through Hubitat's cloud.

## Connecting

1. In Hubitat: **Apps → Add Built-In App → Maker API**, and choose the devices the voice may use. That is the list – there is no second one in the control panel.
2. Copy one of the **local** links Maker API shows (`http://192.168.1.10/apps/api/12/devices?access_token=…`).
3. On the control panel's page **Home**, in the form **Connect a brand**: choose Hubitat and paste the link as the address.

The link holds the hub's address, the app and its access token; it is then kept in the house, not in `mycroft.conf`. The brand doesn't change Maker API's settings – its one "URL to POST device events to" stays free for something else.

If Hub Security is on, the hub won't open its event socket to the brand; it then asks Maker API every ten seconds instead.

## Without the control panel

The settings are in `~/.config/mycroft/mycroft.conf`, under `PHAL` → `ovos-PHAL-plugin-home` → `brands` → `hubitat`:

| Setting | Default | What it does |
|---|---|---|
| `maker_api` | not set | One of the local links Maker API shows, with its access token |
| `enabled` | `true` | The brand itself. `false` turns it off |

For example, a Hubitat hub:

```json
{
  "PHAL": {
    "ovos-PHAL-plugin-home": {
      "brands": {
        "hubitat": {
          "maker_api": "http://192.168.1.10/apps/api/12/devices?access_token=YOUR-TOKEN"
        }
      }
    }
  }
}
```

If `mycroft.conf` already has a `PHAL` part, put this inside it. Restart OpenVoiceOS afterwards.

What is in the file wins over what was filled in on the page.

## What comes along

| Hubitat | The home |
|---|---|
| rooms | rooms, merged with other brands' rooms of the same name |
| Switch, SwitchLevel | on/off, brightness |
| ColorControl, ColorTemperature | colour (Hubitat's hue 0–100 ↔ 0–360°) and warmth |
| WindowShade / WindowBlind position | position |
| Thermostat | temperature, the temperature to heat to, heat/auto/off |
| temperature, humidity, illuminance, CO2, power, energy, battery | readings – a hub set to Fahrenheit is turned into °C |
| contact, motion, water, smoke | open/closed, movement, leak, smoke – with events |
| pushed, doubleTapped, held, released | button pressed (the button's number): press, double, long, released |
| PresenceSensor (a phone, a key fob) | someone home or away – never where; coming home or leaving is an event |

**Never:** locks, garage doors and security keypads – even when given to Maker API. Opening the house by voice is left to Hubitat itself.

## Tested

Against Maker API's `devices/all` and the event socket's messages as Hubitat gives them, in the tests – not yet against a hub of our own. Reports from real hubs are very welcome in the issues.

## Questions and ideas

Ask, share an idea or show what you made in [Smart home](https://github.com/orgs/emkay-voice/discussions/categories/smart-home) in Emkay's discussions – reading needs no account. Something that doesn't work goes in this repo's [issues](https://github.com/emkay-voice/ovos-home-plugin-hubitat/issues).

## License

Apache-2.0. Made by [emkay-voice](https://github.com/emkay-voice), maintained by Andreas Lorensen.

The Hubitat logo is a trademark of Hubitat, Inc. It is shown only to say what this plugin works with, taken from [Home Assistant's brands](https://github.com/home-assistant/brands); this plugin is not made or endorsed by them.
