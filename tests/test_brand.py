"""Hubitat as a brand: Maker API's devices/all and the hub's event socket, through the real manager."""
import asyncio
import copy
import json
import threading
import time

import pytest
from ovos_bus_client.message import Message

from ovos_home_plugin_hubitat import HubitatBrand, build_home, command_list, maker_link
from ovos_phal_plugin_home import BrandStorage, HomePlugin

LINK = "http://192.168.1.10/apps/api/12/devices?access_token=0f1e-abc"


def cmds(*names):
    return [{"command": n} for n in names]


#: devices/all as Maker API gives it (attributes as a map, commands as objects, rooms)
DEVICES = [
    {"id": "514", "name": "Generic Zigbee RGBW Light", "label": "Loftlampe", "type": "Generic Zigbee RGBW Light",
     "room": "Stue", "capabilities": ["Switch", "SwitchLevel", "ColorControl", "ColorTemperature"],
     "attributes": {"switch": "on", "level": "60", "hue": "50", "saturation": "100", "colorTemperature": "2700",
                    "colorMode": "CT"},
     "commands": cmds("on", "off", "setLevel", "setHue", "setSaturation", "setColor", "setColorTemperature")},
    {"id": "176", "name": "Generic Zigbee Outlet", "label": "Kaffemaskine", "type": "Generic Zigbee Outlet",
     "room": "Køkken", "attributes": {"switch": "off", "power": "0.0"}, "commands": cmds("on", "off", "refresh")},
    {"id": "6", "name": "Generic Z-Wave Contact Sensor", "label": "Hoveddør kontakt", "room": "Entré",
     "attributes": {"contact": "closed", "battery": "100", "tamper": "clear"}, "commands": cmds("configure")},
    {"id": "710", "name": "Generic Zigbee Motion Sensor", "label": "Bevægelse", "room": "Stue",
     "attributes": {"motion": "inactive", "temperature": "70.2", "battery": "88"}, "commands": cmds("refresh")},
    {"id": "88", "name": "Generic Z-Wave Thermostat", "label": "Termostat", "room": "Stue",
     "attributes": {"temperature": "21.5", "heatingSetpoint": "21", "thermostatSetpoint": "21",
                    "thermostatMode": "heat"},
     "commands": cmds("setHeatingSetpoint", "setThermostatMode", "heat", "off", "auto")},
    {"id": "90", "name": "Ikea Fyrtur", "label": "Rullegardin", "room": "Stue",
     "attributes": {"position": "30", "windowShade": "partially open", "level": "30"},
     "commands": cmds("open", "close", "setPosition", "setLevel")},
    {"id": "12", "name": "Ikea Remote", "label": "Fjernbetjening", "room": None,
     "attributes": {"pushed": "1", "held": "1", "numberOfButtons": "5", "battery": "70"}, "commands": cmds("push")},
    {"id": "3", "name": "Schlage Lock", "label": "Hoveddør", "room": "Entré",
     "attributes": {"lock": "locked", "battery": "90"}, "commands": cmds("lock", "unlock")},
    {"id": "4", "name": "Garage", "label": "Garageport", "attributes": {"door": "closed"},
     "commands": cmds("open", "close")},
]


class FakeHub:
    def __init__(self, url, app, token):
        assert (url, app, token) == ("http://192.168.1.10", "12", "0f1e-abc")
        self.devs = copy.deepcopy(DEVICES)
        self.sent = []
        self.queue = None

    async def devices(self):
        return self.devs

    async def command(self, did, command, arg=None):
        self.sent.append((did, command, arg))

    async def events(self):
        self.queue = asyncio.Queue()
        while True:
            yield await self.queue.get()

    async def close(self):
        pass


class Bus:
    def __init__(self):
        self.handlers, self.emitted, self.lock = {}, [], threading.Lock()

    def on(self, t, h):
        self.handlers.setdefault(t, []).append(h)

    def once(self, t, h):
        self.on(t, h)

    def remove(self, t, h):
        pass

    def emit(self, m):
        json.dumps(m.data)
        with self.lock:
            self.emitted.append(m)
        for h in list(self.handlers.get(m.msg_type, [])):
            h(m)

    def last(self, t):
        with self.lock:
            return next((m for m in reversed(self.emitted) if m.msg_type == t), None)


def ask(bus, t, data=None):
    bus.emit(Message(t, data or {}))
    return bus.last(t + ".response").data


def wait(check, seconds=3):
    end = time.time() + seconds
    while not check() and time.time() < end:
        time.sleep(0.02)
    return check()


@pytest.fixture
def home(tmp_path):
    bus = Bus()
    storage = BrandStorage(tmp_path, "hubitat")
    storage.set("maker_api", LINK)
    brand = HubitatBrand({}, storage, hub_factory=FakeHub)
    p = HomePlugin(bus=bus, config={"data_dir": str(tmp_path)}, brands={"hubitat": brand})
    assert wait(lambda: p.status.get("hubitat") == "ok" and brand.hub.queue is not None)
    yield bus, brand, p
    p.shutdown()


def push(p, brand, **ev):
    p.loop.call_soon_threadsafe(brand.hub.queue.put_nowait, {"source": "DEVICE", **ev})


def test_the_maker_api_link():
    assert maker_link(LINK) == ("http://192.168.1.10", "12", "0f1e-abc")
    assert maker_link("192.168.1.10/apps/api/7/devices/all?access_token=x") == ("http://192.168.1.10", "7", "x")
    assert maker_link("http://192.168.1.10") == ("http://192.168.1.10", "", "")
    assert not HubitatBrand({"maker_api": "http://192.168.1.10"}).paired


def test_the_devices():
    home = build_home(DEVICES)
    d = {x.name: x for x in home.devices}
    # the lock and the garage door are left out
    assert set(d) == {"Loftlampe", "Kaffemaskine", "Hoveddør kontakt", "Bevægelse", "Termostat", "Rullegardin",
                      "Fjernbetjening"}
    lamp = d["Loftlampe"]
    assert lamp.kind == "light" and lamp.room == "stue"
    assert lamp.state == {"on": True, "brightness": 60, "color": {"h": 180, "s": 100}, "color_temp": 2700}
    assert d["Kaffemaskine"].kind == "outlet" and d["Kaffemaskine"].state == {"on": False, "power": 0.0}
    assert d["Hoveddør kontakt"].state == {"open": False, "battery": 100}
    # a hub set to Fahrenheit: 70.2 °F
    assert d["Bevægelse"].state == {"motion": False, "temperature": 21.2, "battery": 88}
    t = d["Termostat"]
    assert t.kind == "climate" and t.state == {"temperature": 21.5, "target_temperature": 21.0, "heating": "heat"}
    assert d["Rullegardin"].kind == "blind" and d["Rullegardin"].state == {"position": 30}
    assert d["Fjernbetjening"].kind == "button" and d["Fjernbetjening"].room is None
    assert {r.name for r in home.rooms} == {"Stue", "Køkken", "Entré"}


def test_commands():
    d = {x.name: x for x in build_home(DEVICES).devices}
    lamp = d["Loftlampe"]
    assert command_list(lamp, {"on": True, "brightness": 30}, 500) == [("setLevel", "30,0.5")]
    assert command_list(lamp, {"on": False}, None) == [("off", None)]
    assert command_list(lamp, {"on": True, "color": {"h": 0, "s": 100}}, None) == [
        ("on", None), ("setHue", "0"), ("setSaturation", "100")]
    assert command_list(d["Rullegardin"], {"position": 100}, None) == [("setPosition", "100")]
    assert command_list(d["Termostat"], {"target_temperature": 22.5, "heating": "auto"}, None) == [
        ("setHeatingSetpoint", "22.5"), ("setThermostatMode", "auto")]


def test_through_the_manager(home):
    bus, brand, p = home
    got = {d["name"]: d for d in ask(bus, "ovos.home.get")["devices"]}
    assert got["Loftlampe"]["id"] == "hubitat:514" and got["Loftlampe"]["room"] == "home:stue"
    r = ask(bus, "ovos.home.set", {"target": {"devices": ["hubitat:176"]}, "set": {"on": True}})
    assert r["ok"] and brand.hub.sent[-1] == ("176", "on", None)


def test_events(home):
    bus, brand, p = home
    ask(bus, "ovos.home.get")
    push(p, brand, name="contact", value="open", deviceId=6, displayName="Hoveddør kontakt")
    assert wait(lambda: bus.last("ovos.home.event") is not None)
    ev = bus.last("ovos.home.event").data
    assert (ev["type"], ev["device"], ev["room"]) == ("contact.opened", "hubitat:6", "home:entré")
    push(p, brand, name="held", value="2", deviceId=12)
    assert wait(lambda: bus.last("ovos.home.event").data["type"] == "button.pressed")
    assert bus.last("ovos.home.event").data["data"] == {"button": "2", "action": "long"}
    push(p, brand, name="hue", value="0", deviceId=514)
    assert wait(lambda: ask(bus, "ovos.home.device.get", {"id": "hubitat:514"})["device"]["state"]["color"]
                == {"h": 0, "s": 100})
    push(p, brand, name="temperature", value="20.0", unit="°C", deviceId=710)
    assert wait(lambda: ask(bus, "ovos.home.device.get", {"id": "hubitat:710"})["device"]["state"]["temperature"]
                == 20.0)
    # a device not given to Maker API is not heard
    push(p, brand, name="switch", value="on", deviceId=999)
    push(p, brand, name="lock", value="unlocked", deviceId=3)
    time.sleep(0.2)
    assert bus.last("ovos.home.event").data["device"] == "hubitat:12"


def test_presence_sensors_are_people_home_or_away():
    devices = DEVICES + [
        {"id": "90", "label": "Mors telefon", "room": "", "attributes": {"presence": "present"}, "commands": []},
        {"id": "91", "label": "Far", "room": "", "attributes": {"presence": "not present", "battery": 80}, "commands": []}]
    home = build_home(devices)
    assert [(p.name, p.home) for p in home.people] == [("Mors telefon", True), ("Far", False)]
    assert not {"Mors telefon", "Far"} & {d.name for d in home.devices}
