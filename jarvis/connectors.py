"""Work email and calendar, through the connectors on the signed-in Claude account.

The account may have many connectors. Only the tools chosen here are allowed;
everything else is hidden from Claude, and refused if it is tried anyway."""
import asyncio
import re

from claude_agent_sdk import ClaudeAgentOptions, ClaudeSDKClient

SERVERS = {"microsoft365": ["claude.ai Microsoft 365"]}
MICROSOFT = {"outlook_email_search", "outlook_calendar_search", "read_resource", "outlook_create_draft"}
RESOURCES = ("mail:///messages/", "calendar:///events/")
WAIT_SECONDS = 15

_found = {}  # finding the tools takes a few seconds, so do it once per run


def rule(name):
    """"allow", "ask" (the user has to say yes), or None to keep a tool out."""
    return "ask" if name == "outlook_create_event" else "allow" if name in MICROSOFT else None


def prefix(server):
    return "mcp__" + re.sub(r"[^\w-]", "_", server)


def sort_tools(servers, wanted):
    """Split what the account offers into (allowed, needs a yes, hidden)."""
    allowed, ask, hidden = set(), set(), []
    for server in servers:
        if server["name"] not in wanted:
            hidden.append(prefix(server["name"]))
            continue
        for tool in server.get("tools") or []:
            full = f"{prefix(server['name'])}__{tool['name']}"
            verdict = rule(tool["name"])
            if verdict:
                (allowed if verdict == "allow" else ask).add(full)
            else:
                hidden.append(full)
    return allowed, ask, hidden


def wanted_servers(config):
    return [s for key, names in SERVERS.items() if config[key]["enabled"] for s in names]


async def ready(client, wanted):
    """Wait for the wanted connectors to finish connecting. Returns every connector's status."""
    for _ in range(WAIT_SECONDS * 5):
        servers = (await client.get_mcp_status())["mcpServers"]
        status = {s["name"]: s["status"] for s in servers}
        if status and all(status.get(name, "pending") != "pending" for name in wanted):
            break
        await asyncio.sleep(0.2)
    return servers


async def find(config, environment, connect=ClaudeSDKClient):
    wanted = tuple(wanted_servers(config))
    if wanted and wanted not in _found:
        client = connect(options=ClaudeAgentOptions(
            tools=[], setting_sources=[], permission_mode="dontAsk", env=environment,
            extra_args={"no-session-persistence": None}))
        await client.connect()
        try:
            servers = await ready(client, wanted)
        finally:
            await client.disconnect()
        connected = {s["name"] for s in servers if s["status"] == "connected"}
        for name in wanted:
            if name not in connected:
                print(f"{name.removeprefix('claude.ai ')} isn't connected. Connect it at https://claude.ai/settings/connectors")
        if not connected & set(wanted):
            return set(), set(), None
        _found[wanted] = sort_tools(servers, wanted)
    return _found.get(wanted, (set(), set(), None))


def allowed_input(name, arguments):
    """read_resource also opens files and chats; keep it to email and calendar."""
    return not name.endswith("__read_resource") or str(arguments.get("uri", "")).startswith(RESOURCES)


def describe_event(details):
    def when(value):
        value = value.get("dateTime", "") if isinstance(value, dict) else value
        return str(value)[:16].replace("T", " at ")
    title, start = details.get("subject", "an event"), details.get("start", "an unknown time")
    people = details.get("attendees") or []
    invite = f" and email an invitation to {len(people)} people" if people else ""
    return f"Should I add {title} on {when(start)}{invite}?"
