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


MDNS_QUESTION = (b"\0\0\0\0\0\1\0\0\0\0\0\0" b"\x0c_nanoleafapi\x04_tcp\x05local\0" b"\0\x0c\x80\1")
SSDP_QUESTION = ('M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\nMAN: "ssdp:discover"\r\nMX: 2\r\n'
                 "ST: {}\r\n\r\n")


def identify(reply):
    """(id, name) from either kind of announcement, or None for other devices."""
    if reply.startswith(b"HTTP"):
        device = re.search(rb"nl-deviceid:\s*(\S+)", reply, re.I)
        name = re.search(rb"nl-devicename:\s*([^\r\n]+)", reply, re.I)
    else:
        device = re.search(rb"\bid=([0-9A-F:]{17})", reply) if b"_nanoleafapi" in reply else None
        name = re.search(rb"[\x01-\x3f]([^\x00-\x1f\xc0]+)\xc0\x0c", reply[12 + 24:])
    return (device[1].decode(), name[1].decode("utf-8", "replace").strip() if name else "Nanoleaf") if device else None


def discover(seconds=6):
    """Ask the network for panels, in both ways they use. Returns [(id, address, name)]."""
    found = {}
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.settimeout(0.5)
        end, asked = time.time() + seconds, 0
        while time.time() < end:
            if time.time() - asked > 2:
                asked = time.time()
                probe.sendto(MDNS_QUESTION, ("224.0.0.251", 5353))
                for kind in ("nanoleaf_aurora:light", "nanoleaf:nl29", "nanoleaf:nl42", "nanoleaf:nl52", "ssdp:all"):
                    probe.sendto(SSDP_QUESTION.format(kind).encode(), ("239.255.255.250", 1900))
            try:
                reply, address = probe.recvfrom(4096)
            except TimeoutError:
                continue
            if known := identify(reply):
                found[known[0]] = address[0], known[1]
    return [(device, *rest) for device, rest in found.items()]


def request(address, path, method="GET", body=None):
    data = None if body is None else json.dumps(body).encode()
    call = urllib.request.Request(f"http://{address}:16021/api/v1/{path}", data, method=method)
    with urllib.request.urlopen(call, timeout=4) as reply:
        text = reply.read()
        return json.loads(text) if text else None


def pair(file, seconds=180):
    """Get a token from each panel set whose power button is held down. Keeps sets paired earlier."""
    devices = discover()
    if not devices:
        raise NanoleafError("No Nanoleaf panels answered. Are they on the same network as this PC?")
    print("Found: " + ", ".join(name for _, _, name in devices))
    print("For each one, open its settings in the Nanoleaf app and tap Connect to API. If that isn't there, hold the")
    print("power button for 5 to 7 seconds until its light flashes. Don't hold a reset button.")
    print("You have three minutes. If a set isn't listed, check that it's on the same Wi-Fi as this PC.")
    panels, end = [], time.time() + seconds
    while time.time() < end and len(panels) < len(devices):
        for device, address, name in devices:
            if device in {p["id"] for p in panels}:
                continue
            try:
                panels.append({"id": device, "address": address, "name": name,
                               "token": request(address, "new", "POST")["auth_token"]})
                print(f"Paired {name}.")
            except (urllib.error.HTTPError, OSError):
                pass  # not in pairing mode yet
        time.sleep(1)
    if not panels:
        raise NanoleafError("The panels never went into pairing mode. Run this again and hold the button longer.")
    new = {p["id"] for p in panels}
    vault.save(file, [p for p in vault.load(file) or [] if p["id"] not in new] + panels)
    return panels


def tools(file):
    panels = vault.load(file)
    if not panels:
        return []

    names = [p.get("name", "Nanoleaf") for p in panels]

    def each(path, method="GET", body=None, lights=""):
        """Send to the panel sets whose name contains `lights`, looking a set up again if its address changed."""
        chosen = [p for p, name in zip(panels, names) if lights.lower() in name.lower()]
        if not chosen:
            raise NanoleafError(f"no lights are called {lights}. There are: {', '.join(names)}")
        replies = []
        for panel in chosen:
            try:
                replies.append(request(panel["address"], f"{panel['token']}/{path}", method, body))
            except urllib.error.HTTPError as error:
                raise NanoleafError(f"the panels answered with error {error.code}") from None
            except OSError:
                address = {device: address for device, address, _ in discover(4)}.get(panel["id"])
                if not address:
                    raise NanoleafError("the panels aren't answering; they may have no power") from None
                panel["address"] = address
                vault.save(file, panels)
                replies.append(request(address, f"{panel['token']}/{path}", method, body))
        return replies

    @beta_tool
    def control_nanoleaf(lights: str = "", power: str = "", brightness: int = -1, color: str = "",
                         effect: str = "") -> str:
        """Control the user's Nanoleaf light panels. Set only what was asked for.

        Args:
            lights: Part of a set's name, from list_nanoleaf_lights, for example Lines. Empty means all of them.
            power: on or off.
            brightness: 0 to 100.
            color: red, orange, yellow, green, teal, cyan, blue, purple, magenta, pink, warm white, white, or cool white.
            effect: The exact name of a saved scene, from list_nanoleaf_lights.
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
            each("effects", "PUT", {"select": effect}, lights)
        if brightness >= 0:
            state["brightness"] = {"value": min(brightness, 100)}
        if state:
            each("state", "PUT", state, lights)
        return "Done." if state or effect else "Nothing to change."

    @beta_tool
    def list_nanoleaf_lights() -> str:
        """List the user's Nanoleaf sets by name, what each is showing now, and the scenes saved on it."""
        lines = []
        for name in names:
            try:
                now, scenes = each("state", lights=name)[0], each("effects/effectsList", lights=name)[0]
                power = "on" if now["on"]["value"] else "off"
                lines.append(f"{name}: {power}, brightness {now['brightness']['value']}. Scenes: {', '.join(scenes)}")
            except NanoleafError as error:
                lines.append(f"{name}: {error}")
        return "\n".join(lines)

    return [control_nanoleaf, list_nanoleaf_lights]
