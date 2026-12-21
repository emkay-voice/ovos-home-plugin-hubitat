"""ovos-home-plugin-hubitat: Hubitat Elevation as one brand of the home.

The devices you give Hubitat's built-in app **Maker API** become part of the
one home (ovos-PHAL-plugin-home), with their rooms: that is the list, kept in
Hubitat. Paste the Maker API link (it holds the hub's address, the app and
its access token) in the form "Connect a brand" on the control panel's page
Home – nothing else to set up.

It talks to Maker API on the hub, and follows the hub's own event socket so
changes come as they happen; if the hub won't open it (Hub Security on), it
asks Maker API every few seconds instead. It does not change Maker API's
settings – its one "URL to POST device events to" stays yours.

Locks, garage doors and security keypads are never part of the home, even
when given to Maker API.
"""
from __future__ import annotations

import asyncio
import json
from typing import Any, AsyncIterator, Callable, Optional
from urllib.parse import parse_qs, quote, urlparse

from ovos_phal_plugin_home import BrandError, BrandHome, Device, HomeBrand, Result, Room
try:
    from ovos_phal_plugin_home import Person
except ImportError:          # a home older than 0.2.9 knows no people
    Person = None
from ovos_utils.log import LOG

#: attributes of devices that open the house – such a device is never part of the home
NEVER = {"lock", "door", "securityKeypad", "codeLength"}
#: numeric attributes -> the contract's state field
NUMBERS = {"temperature": "temperature", "humidity": "humidity", "illuminance": "illuminance",
           "battery": "battery", "power": "power", "energy": "energy", "carbonDioxide": "co2",
           "pm25": "pm25"}
#: attributes of sensors -> (state field, its "true" value, events (true, false))
SENSORS = {"contact": ("open", "open", ("contact.opened", "contact.closed")),
           "motion": ("motion", "active", ("motion.detected", "motion.cleared")),
           "water": ("leak", "wet", ("leak.detected", "leak.cleared")),
           "smoke": ("smoke", "detected", ("smoke.detected", "smoke.cleared"))}
#: button attributes -> the contract's action
BUTTONS = {"pushed": "press", "doubleTapped": "double", "held": "long", "released": "release"}
HEATING = {"heat": "heat", "off": "off", "auto": "auto"}
CT_MIN, CT_MAX = 2000, 6500
POLL = 10


def maker_link(text: str) -> tuple[str, str, str]:
    """The Maker API link -> (hub URL, app id, access token).

    'http://192.168.1.10/apps/api/12/devices?access_token=abc' -> ('http://192.168.1.10', '12', 'abc')
    """
    text = (text or "").strip()
    if not text:
        return "", "", ""
    if "://" not in text:
        text = "http://" + text
    u = urlparse(text)
    parts = u.path.strip("/").split("/")
    app = parts[2] if len(parts) > 2 and parts[:2] == ["apps", "api"] else ""
    token = (parse_qs(u.query).get("access_token") or [""])[0]
    return f"{u.scheme}://{u.netloc}", app, token


# ---- Maker API's devices -> the contract (pure, tested on their own) -----------

def attributes(dev: dict) -> dict[str, Any]:
    """Maker API gives attributes as a map (devices/all) or a list (devices/<id>): a map."""
    attrs = dev.get("attributes") or {}
    if isinstance(attrs, list):
        return {a.get("name"): a.get("currentValue") for a in attrs if a.get("name")}
    return dict(attrs)


def commands(dev: dict) -> set[str]:
    out = set()
    for c in dev.get("commands") or []:
        out.add(c.get("command") if isinstance(c, dict) else c)
    return {c for c in out if c}


def _num(v) -> Optional[float]:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def celsius(v: Optional[float], unit: Optional[str] = None) -> Optional[float]:
    """A temperature in °C. Without a unit, a reading above 45 is taken as °F (a hub set to Fahrenheit)."""
    if v is None:
        return None
    if (unit and "F" in unit) or (not unit and v > 45):
        v = (v - 32) * 5 / 9
    return round(v, 1)


def read_device(dev: dict) -> Optional[tuple[str, dict]]:
    """(kind, capabilities) for one Maker API device, or None."""
    attrs, cmds = attributes(dev), commands(dev)
    if attrs.keys() & NEVER:
        return None
    caps: dict[str, dict] = {}
    if "switch" in attrs and {"on", "off"} <= cmds:
        caps["on_off"] = {}
    if "level" in attrs and "setLevel" in cmds and "position" not in attrs:
        caps["brightness"] = {}
    if "colorTemperature" in attrs and "setColorTemperature" in cmds:
        caps["color_temp"] = {"min": CT_MIN, "max": CT_MAX}
    if "hue" in attrs and "saturation" in attrs and {"setHue", "setSaturation"} <= cmds:
        caps["color"] = {}
    if "position" in attrs and "setPosition" in cmds:
        caps["position"] = {}
    if "thermostatSetpoint" in attrs or "heatingSetpoint" in attrs:
        if "setHeatingSetpoint" in cmds:
            caps["target_temperature"] = {"min": 5, "max": 30, "step": 0.5}
    if "thermostatMode" in attrs and "setThermostatMode" in cmds:
        caps["heating"] = {"modes": ["heat", "off", "auto"]}
    for attr, field in NUMBERS.items():
        if attr in attrs:
            caps[field] = {}
    for attr, (field, _, _) in SENSORS.items():
        if attr in attrs:
            caps["contact" if field == "open" else field] = {}
    if attrs.keys() & set(BUTTONS):
        caps["button"] = {}
    if not caps:
        return None
    driver = f"{dev.get('type') or ''} {dev.get('name') or ''}".lower()
    if caps.keys() & {"brightness", "color", "color_temp"}:
        kind = "light"
    elif "position" in caps:
        kind = "blind"
    elif "target_temperature" in caps:
        kind = "climate"
    elif "on_off" in caps:
        kind = "fan" if "fan" in driver else "outlet" if any(w in driver for w in ("outlet", "plug")) else "switch"
    elif "button" in caps:
        kind = "button"
    else:
        kind = "sensor"
    return kind, caps


def attr_state(name: str, value: Any, unit: Optional[str] = None) -> dict:
    """The contract's state fields for one attribute's value."""
    if value is None:
        return {}
    if name == "switch":
        return {"on": value == "on"}
    if name == "level":
        v = _num(value)
        return {} if v is None else {"brightness": int(round(v))}
    if name == "colorTemperature":
        v = _num(value)
        return {} if not v else {"color_temp": int(round(v))}
    if name == "hue":
        v = _num(value)          # Hubitat's hue is 0–100
        return {} if v is None else {"_hue": round(v * 3.6)}
    if name == "saturation":
        v = _num(value)
        return {} if v is None else {"_sat": round(v)}
    if name == "position":
        v = _num(value)
        return {} if v is None else {"position": int(round(v))}
    if name in ("thermostatSetpoint", "heatingSetpoint"):
        v = celsius(_num(value), unit)
        return {} if v is None else {"target_temperature": v}
    if name == "thermostatMode":
        return {"heating": HEATING[value]} if value in HEATING else {}
    if name == "temperature":
        v = celsius(_num(value), unit)
        return {} if v is None else {"temperature": v}
    if name in NUMBERS:
        v = _num(value)
        if v is None:
            return {}
        return {NUMBERS[name]: int(round(v)) if name == "battery" else round(v, 2)}
    if name in SENSORS:
        field, true, _ = SENSORS[name]
        return {field: value == true}
    return {}


def device_state(dev: dict, caps: dict) -> dict:
    state: dict[str, Any] = {}
    attrs = attributes(dev)
    for name, value in attrs.items():
        if name == "thermostatSetpoint" and "heatingSetpoint" in attrs:
            continue
        state.update(attr_state(name, value))
    return fold_color(state, caps)


def fold_color(state: dict, caps: dict, current: Optional[dict] = None) -> dict:
    """Hubitat keeps hue and saturation apart; the contract has one colour."""
    h, s = state.pop("_hue", None), state.pop("_sat", None)
    if "color" in caps and (h is not None or s is not None):
        was = (current or {}).get("color") or {"h": 0, "s": 0}
        state["color"] = {"h": was["h"] if h is None else h, "s": was["s"] if s is None else s}
    return {k: v for k, v in state.items() if _field_cap(k) in caps}


def _field_cap(field: str) -> str:
    return {"on": "on_off", "open": "contact"}.get(field, field)


def person_of(dev: dict):
    """A presence sensor (a phone, a key fob) is someone home or away – never where."""
    value = str(attributes(dev).get("presence") or "").lower()
    home = True if value == "present" else False if value == "not present" else None
    return Person(str(dev["id"]), dev.get("label") or dev.get("name") or str(dev["id"]), home)


def build_home(devices: list[dict]) -> BrandHome:
    rooms: dict[str, Room] = {}
    out, people = [], []
    for dev in devices or []:
        if "presence" in attributes(dev):
            if Person is not None:
                people.append(person_of(dev))
            continue
        got = read_device(dev)
        if not got:
            continue
        kind, caps = got
        room = (dev.get("room") or "").strip() or None
        if room:
            rooms.setdefault(room.lower(), Room(room.lower(), room))
        name = dev.get("label") or dev.get("name") or str(dev["id"])
        out.append(Device(str(dev["id"]), name, kind, caps, device_state(dev, caps),
                          room.lower() if room else None))
    home = BrandHome(list(rooms.values()), out)
    if Person is not None:
        home.people = people
    return home


def command_list(dev: Device, values: dict, transition_ms: Optional[int]) -> list[tuple[str, Optional[str]]]:
    """Maker API commands (command, argument) for the contract's absolute values on one device."""
    caps = dev.capabilities
    if values.get("on") is False:
        return [("off", None)]
    out: list[tuple[str, Optional[str]]] = []
    if "brightness" in values and "brightness" in caps:
        arg = str(values["brightness"])
        if transition_ms:
            arg += f",{round(transition_ms / 1000, 1)}"
        out.append(("setLevel", arg))
    if "color" in values and "color" in caps:
        out.append(("setHue", str(round(values["color"]["h"] / 3.6))))
        out.append(("setSaturation", str(values["color"]["s"])))
    if "color_temp" in values and "color_temp" in caps:
        out.append(("setColorTemperature", str(values["color_temp"])))
    if values.get("on") and "on_off" in caps and not any(c == "setLevel" for c, _ in out):
        out.insert(0, ("on", None))
    if "position" in values and "position" in caps:
        out.append(("setPosition", str(values["position"])))
    if "target_temperature" in values and "target_temperature" in caps:
        out.append(("setHeatingSetpoint", str(values["target_temperature"])))
    if "heating" in values and "heating" in caps:
        out.append(("setThermostatMode", values["heating"]))
    return out


# ---- talking to the hub -----------------------------------------------------

class Hub:
    """Maker API, and the hub's event socket."""

    def __init__(self, url: str, app: str, token: str):
        self.url, self.app, self.token = url, app, token
        self._session = None

    async def _get(self, path: str):
        import aiohttp
        if self._session is None:
            self._session = aiohttp.ClientSession()
        sep = "&" if "?" in path else "?"
        async with self._session.get(f"{self.url}/apps/api/{self.app}/{path}{sep}access_token={quote(self.token)}",
                                     timeout=aiohttp.ClientTimeout(total=15), ssl=False) as r:
            if r.status in (401, 403):
                raise BrandError("refused", "Maker API refused the access token")
            if r.status >= 400:
                raise BrandError("brand_error", f"Maker API answered {r.status} on {path}")
            text = await r.text()
            try:
                return json.loads(text) if text.strip() else None
            except ValueError:
                return None

    async def devices(self) -> list[dict]:
        got = await self._get("devices/all")
        if not isinstance(got, list):
            raise BrandError("brand_error", "Maker API didn't give a list of devices")
        return got

    async def command(self, device_id: str, command: str, arg: Optional[str] = None) -> None:
        path = f"devices/{quote(device_id)}/{quote(command)}"
        if arg is not None:
            path += f"/{quote(arg, safe=',')}"
        await self._get(path)

    async def events(self) -> AsyncIterator[dict]:
        """The hub's event socket: every device event on the hub."""
        import aiohttp
        if self._session is None:
            self._session = aiohttp.ClientSession()
        ws_url = self.url.replace("http://", "ws://", 1).replace("https://", "wss://", 1) + "/eventsocket"
        async with self._session.ws_connect(ws_url, heartbeat=30, ssl=False) as ws:
            async for msg in ws:
                if msg.type != aiohttp.WSMsgType.TEXT:
                    continue
                try:
                    yield json.loads(msg.data)
                except ValueError:
                    continue

    async def close(self) -> None:
        if self._session is not None:
            await self._session.close()
            self._session = None


class HubitatBrand(HomeBrand):
    name = "hubitat"
    display_name = "Hubitat"
    settings = {"address": "maker_api"}

    def __init__(self, config: Optional[dict] = None, storage=None,
                 hub_factory: Optional[Callable[[str, str, str], Any]] = None):
        super().__init__(config, storage)
        self._factory = hub_factory or Hub
        self.hub = None
        self.home = BrandHome()
        self._task: Optional[asyncio.Task] = None

    @property
    def link(self) -> tuple[str, str, str]:
        return maker_link(self.setting("maker_api"))

    @property
    def paired(self) -> bool:
        return all(self.link)

    @property
    def hosts(self) -> list[str]:
        return [urlparse(self.link[0]).hostname] if self.paired else []

    async def start(self) -> None:
        if not self.paired:
            return
        self.hub = self._factory(*self.link)
        await self.hub.devices()       # fails here if the link is wrong
        self._task = asyncio.get_running_loop().create_task(self._follow())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            self._task = None
        if self.hub is not None:
            await self.hub.close()
            self.hub = None

    async def _follow(self) -> None:
        """The event socket while it works; asking Maker API every few seconds when it doesn't."""
        while True:
            try:
                async for ev in self.hub.events():
                    self.on_hub_event(ev)
            except asyncio.CancelledError:
                return
            except Exception as e:  # noqa: BLE001
                LOG.info(f"hubitat brand: no event socket ({e}); asking Maker API every {POLL} s")
            try:
                await self._poll_for(60)
            except asyncio.CancelledError:
                return

    async def _poll_for(self, seconds: float) -> None:
        end = asyncio.get_running_loop().time() + seconds
        while asyncio.get_running_loop().time() < end:
            await asyncio.sleep(POLL)
            try:
                devices = await self.hub.devices()
            except Exception as e:  # noqa: BLE001
                LOG.info(f"hubitat brand: hub not answering: {e}")
                continue
            for raw in devices:
                dev = self._device(str(raw.get("id")))
                if dev is not None:
                    self._apply(dev, device_state(raw, dev.capabilities), events=True)

    # ---- the home -------------------------------------------------------------

    async def get_home(self) -> BrandHome:
        if self.hub is None:
            raise BrandError("unavailable", "not connected to the hub")
        self.home = build_home(await self.hub.devices())
        return self.home

    def _device(self, did: str) -> Optional[Device]:
        return next((d for d in self.home.devices if d.id == did), None)

    def on_hub_event(self, ev: dict) -> None:
        if ev.get("source") not in (None, "DEVICE"):
            return
        if ev.get("name") == "presence":
            return self.home_changed()            # someone came home or left: the home reads its people again
        dev = self._device(str(ev.get("deviceId")))
        if dev is None:          # not given to Maker API
            return
        name, value = ev.get("name"), ev.get("value")
        if name in BUTTONS and "button" in dev.capabilities:
            self.event("button.pressed", dev.id, {"button": str(value), "action": BUTTONS[name]})
            return
        new = fold_color(attr_state(name, value, ev.get("unit")), dev.capabilities, dev.state)
        self._apply(dev, new, events=True)

    def _apply(self, dev: Device, new: dict, events: bool) -> None:
        before = dict(dev.state)
        changed = {k: v for k, v in new.items() if before.get(k) != v}
        if not changed:
            return
        dev.state.update(changed)
        self.update(dev.id, changed)
        if not events:
            return
        for attr, (field, _, evs) in SENSORS.items():
            if field in changed and field in before:
                self.event(evs[0] if changed[field] else evs[1], dev.id)
        if "battery" in changed and changed["battery"] <= 10 and before.get("battery", 100) > 10:
            self.event("battery.low", dev.id, {"battery": changed["battery"]})

    async def set(self, changes, transition_ms=None):
        results = []
        for did, values in changes.items():
            dev = self._device(did)
            if dev is None:
                results.append(Result(did, False, "unknown_device"))
                continue
            cmds = command_list(dev, values, transition_ms)
            if not cmds:
                results.append(Result(did, False, "not_supported"))
                continue
            try:
                for command, arg in cmds:
                    await self.hub.command(did, command, arg)
                results.append(Result(did))
            except BrandError as e:
                results.append(Result(did, False, e.code))
            except Exception as e:  # noqa: BLE001
                LOG.error(f"hubitat brand: {did}: {e}")
                results.append(Result(did, False, "unavailable"))
        return results
