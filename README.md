# Jarvis

A personal voice assistant for Windows. Say "Hey Jarvis," talk, and it answers out loud. Claude does the thinking. The wake word, speech recognition, and voice all run on this PC.

## Set up

1. Get an API key at <https://platform.claude.com>. API use is billed separately from a Claude subscription. (If you have the `ant` CLI, `ant auth login` works in place of a key: <https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart>.)
2. On a new PC, install Python 3.12, then run `powershell -ExecutionPolicy Bypass -File setup.ps1`. Add `-RuntimeDir C:\JarvisRuntime` to choose where about 1.5 GB of libraries and speech models go.
3. Save the key: `& ".\Start Jarvis.cmd" --set-key`
4. Double-click `Start Jarvis.cmd`.

Options: `--text` to type instead of talk, `--devices` to list microphones and speakers.

## Using it

- Say "Hey Jarvis," wait for the beep, and talk. After a reply it listens a few more seconds, so you can follow up without the wake word.
- Say "Hey Jarvis" while it is talking to cut it off.
- Try "open Spotify," "turn it down," "set a ten minute timer," "find my resume," "add a personal task to call the dentist," or "remember that I take my coffee black."

Settings are in `config.toml`. Restart Jarvis after changing them.

## What leaves this PC

Audio never does. The text of what you say, Jarvis's replies, and anything its tools read (file names, tasks, and, if you turn them on, email, calendar, smart home devices, and Flow) go to the Claude API. The default model requires Anthropic to keep that data for 30 days.

`data/` holds your remembered facts, tasks, phone token, and Flow sign-in. Git ignores it, along with `.env` and `config.toml`.

## Safety limits

- It can draft email but has no way to send it.
- It can't control locks, garage doors, or alarms. On its own it can't delete files or run programs that aren't in the Start menu; if you turn on Flow, a Flow command you approve could.
- After it reads email, a calendar, or the web, it asks for a spoken "yes" before it opens a website, saves a memory or task, or controls a device. From a phone, those steps are declined.

## Personal and work

Tasks are kept in separate personal and work lists that contain only what you tell Jarvis. It has no connection to any client's systems. Don't connect it to a client's VM, Slack, or Outlook without that client's written approval, because what it reads goes to the Claude API.

## Optional: email and calendar

Set `enabled = true` under `[outlook]`. This needs classic Outlook and reads its default account. If that is a work account, check with your employer first.

## Optional: smart home

This needs [Home Assistant](https://www.home-assistant.io). Set `enabled = true` and the address under `[home_assistant]`, then add `HASS_TOKEN=your long-lived token` to `.env`.

## Optional: your other computers, through Flow Personal

1. Run `& ".\Start Jarvis.cmd" --connect-flow`, then sign in and allow Jarvis in the browser. The sign-in is encrypted for your Windows account in `data/`.
2. Set `enabled = true` under `[flow]` and restart Jarvis.

Jarvis can look things up freely. For anything that isn't marked read-only it reads the request aloud and waits for your "yes," and Flow's own approval still applies after that. It can't approve requests in Flow or take screenshots. From the phone app, only lookups work.

What Flow returns goes to the Claude API. Only add computers you own, never a client's.

## Optional: talk from your phone

1. Install [Tailscale](https://tailscale.com) on this PC and your phone, signed in to the same account.
2. Set `enabled = true` under `[phone]` and restart Jarvis.
3. Run `tailscale serve --bg 8765`. It prints a private `https://` address. Don't use `tailscale funnel`, which would make it public.
4. Open that address on your phone and paste the token from `data/phone_token.txt`.

The PC has to be on with Jarvis running.

## Tests

`D:\JarvisRuntime\venv\Scripts\python.exe -m pytest`
