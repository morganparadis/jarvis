"""Nanoleaf light panels, controlled directly over the home network."""
import json
import re
import socket
import time
import urllib.error
import urllib.request

from anthropic import beta_tool

from . import vault

COLORS = {"red": 0, "orange": 28, "yellow": 55, "green": 120, "teal": 170, "cyan": 185, "blue": 225,
          "purple": 275, "magenta": 300, "pink": 330}
WHITES = {"warm white": 2700, "white": 4000, "cool white": 6000}


class NanoleafError(Exception):
    pass


def discover(seconds=6):
    """Ask the network for panels. Returns [(id, address)]."""
    found = {}
    message = ('M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\nMAN: "ssdp:discover"\r\nMX: 2\r\n'
               "ST: {}\r\n\r\n")
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.settimeout(0.5)
        end, asked = time.time() + seconds, 0
        while time.time() < end:
            if time.time() - asked > 2:
                asked = time.time()
                for kind in ("nanoleaf_aurora:light", "nanoleaf:nl29", "nanoleaf:nl42", "nanoleaf:nl52", "ssdp:all"):
                    probe.sendto(message.format(kind).encode(), ("239.255.255.250", 1900))
            try:
                reply, address = probe.recvfrom(4096)
            except TimeoutError:
                continue
            device = re.search(rb"nl-deviceid:\s*(\S+)", reply, re.I)
            if device:
                found[device[1].decode()] = address[0]
    return list(found.items())


def request(address, path, method="GET", body=None):
    data = None if body is None else json.dumps(body).encode()
    call = urllib.request.Request(f"http://{address}:16021/api/v1/{path}", data, method=method)
    with urllib.request.urlopen(call, timeout=4) as reply:
        text = reply.read()
        return json.loads(text) if text else None


def pair(file, seconds=60):
    """Get a token from each panel set whose power button is held down."""
    devices = discover()
    if not devices:
        raise NanoleafError("No Nanoleaf panels answered. Are they on the same network as this PC?")
    print(f"Found {len(devices)}. Hold the power button on the panels for 5 to 7 seconds, until the light flashes.")
    panels, end = [], time.time() + seconds
    while time.time() < end and len(panels) < len(devices):
        for device, address in devices:
            if device in {p["id"] for p in panels}:
                continue
            try:
                panels.append({"id": device, "address": address,
                               "token": request(address, "new", "POST")["auth_token"]})
            except (urllib.error.HTTPError, OSError):
                pass  # not in pairing mode yet
        time.sleep(1)
    if not panels:
        raise NanoleafError("The panels never went into pairing mode. Run this again and hold the button longer.")
    vault.save(file, panels)
    return panels


def tools(file):
    panels = vault.load(file)
    if not panels:
        return []

    def each(path, method="GET", body=None):
        """Send to every panel set, looking a set up again if its address changed."""
        replies = []
        for panel in panels:
            try:
                replies.append(request(panel["address"], f"{panel['token']}/{path}", method, body))
            except urllib.error.HTTPError as error:
                raise NanoleafError(f"the panels answered with error {error.code}") from None
            except OSError:
                address = dict(discover(4)).get(panel["id"])
                if not address:
                    raise NanoleafError("the panels aren't answering; they may have no power") from None
                panel["address"] = address
                vault.save(file, panels)
                replies.append(request(address, f"{panel['token']}/{path}", method, body))
        return replies

    @beta_tool
    def control_nanoleaf(power: str = "", brightness: int = -1, color: str = "", effect: str = "") -> str:
        """Control the user's Nanoleaf light panels. Set only what was asked for.

        Args:
            power: on or off.
            brightness: 0 to 100.
            color: red, orange, yellow, green, teal, cyan, blue, purple, magenta, pink, warm white, white, or cool white.
            effect: The exact name of a saved scene, from list_nanoleaf_effects.
        """
        state = {}
        if power:
            if power not in ("on", "off"):
                return "power must be on or off."
            state["on"] = {"value": power == "on"}
        if color:
            if color in WHITES:
                state["ct"] = {"value": WHITES[color]}
            elif color in COLORS:
                state |= {"hue": {"value": COLORS[color]}, "sat": {"value": 100}}
            else:
                return f"Pick a color from: {', '.join([*COLORS, *WHITES])}."
        if effect:
            each("effects", "PUT", {"select": effect})
        if brightness >= 0:
            state["brightness"] = {"value": min(brightness, 100)}
        if state:
            each("state", "PUT", state)
        return "Done." if state or effect else "Nothing to change."

    @beta_tool
    def list_nanoleaf_effects() -> str:
        """List the scenes saved on the Nanoleaf panels, and what they are showing now."""
        now, names = each("state")[0], sorted({n for reply in each("effects/effectsList") for n in reply})
        power = "on" if now["on"]["value"] else "off"
        return f"Currently {power}, brightness {now['brightness']['value']}. Scenes: {', '.join(names)}"

    return [control_nanoleaf, list_nanoleaf_effects]
