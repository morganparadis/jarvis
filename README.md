# Jarvis

A personal voice assistant for Windows. Say "Hey Jarvis," talk, and it answers out loud. Claude does the thinking. The wake word, speech recognition, and voice all run on this PC.

## Set up

1. You need a paid Claude plan. Jarvis uses the same limits as the rest of your Claude use, and it ignores API keys.
2. On a new PC, install Python 3.12, then run `powershell -ExecutionPolicy Bypass -File setup.ps1`. Add `-RuntimeDir C:\JarvisRuntime` to choose where about 2 GB of libraries and speech models go.
3. If Claude Code isn't already signed in on this PC, run `& ".\Start Jarvis.cmd" --sign-in`. Jarvis and Claude Code share one sign-in, so changing it changes both. Run it again whenever Jarvis says it isn't signed in.
4. Double-click `Start Jarvis.cmd`.

Options: `--text` to type instead of talk, `--devices` to list microphones and speakers.

## Using it

- Say "Hey Jarvis," wait for the beep, and talk. After a reply it listens a few more seconds, so you can follow up without the wake word.
- Say "Hey Jarvis" while it is talking to cut it off.
- Try "open Spotify," "turn it down," "set a ten minute timer," "find my resume," "add a personal task to call the dentist," or "remember that I take my coffee black."

Settings are in `config.toml`. Restart Jarvis after changing them.

To change the voice, set `voice` under `[voice]`. The British men are `bm_george`, `bm_lewis`, `bm_daniel`, and `bm_fable`. On a slow PC, `en_GB-alan-medium` answers sooner but sounds less natural; run `setup.ps1` again to download it.

## What leaves this PC

On the PC and in the phone app, audio never does. (Phone calls go through Twilio.) The text of what you say, Jarvis's replies, and anything its tools read (file names, tasks, and, if you turn them on, email, calendar, smart home devices, and Flow) go to Claude through the account signed in on this PC. If that is a work account, the conversations run under your employer's plan and its data rules, so check that they're fine with personal use. The default model requires Anthropic to keep that data for 30 days.

Jarvis doesn't save conversation transcripts on this PC, and it can't use the files or other connectors that Claude Code on this PC can.

`data/` holds your remembered facts, tasks, phone token, and Flow sign-in. Git ignores it, along with `.env` and `config.toml`.

## Safety limits

- It can draft email but has no way to send it.
- It can't control locks, garage doors, or alarms. On its own it can't delete files or run programs that aren't in the Start menu; if you turn on Flow, a Flow command you approve could.
- After it reads email, a calendar, or the web, it asks for a spoken "yes" before it opens a website, saves a memory or task, or controls a device. From a phone, those steps are declined.

## Personal and work

Tasks are kept in separate personal and work lists. Outlook is treated as work, and Gmail and Google Calendar as personal. It has no connection to any client's systems. Don't connect it to a client's VM, Slack, or Outlook without that client's written approval, because what it reads goes to Claude.

## Optional: work email and calendar (Outlook)

This uses the Microsoft 365 connector on the Claude account signed in on this PC.

1. At <https://claude.ai/settings/connectors>, connect Microsoft 365.
2. Set `enabled = true` under `[microsoft365]` and restart Jarvis.

Jarvis can search and read email and calendars, save drafts, and add events after you say "yes." It can't send, delete, or forward. Slack, files, and every other connector on the account stay hidden from it.

## Optional: personal email and calendar (Google)

This is a direct sign-in between this PC and Google. It isn't linked to your Claude account, though what Jarvis reads still goes to Claude. You make a small private Google app once:

1. Signed in to Google with your personal account, open <https://console.cloud.google.com/auth/overview/personal>. Create a project if it asks for one, and choose **Desktop app**. This mode lets only you sign in.
2. Download the JSON file it offers. Leave it in Downloads.
3. Turn on the [Gmail API](https://console.cloud.google.com/apis/library/gmail.googleapis.com) and the [Google Calendar API](https://console.cloud.google.com/apis/library/calendar-json.googleapis.com) for the same project.
4. Run `& ".\Start Jarvis.cmd" --connect-google` and tick every box on Google's page.
5. Set `enabled = true` under `[google]` and restart Jarvis.

Jarvis can search and read Gmail, save drafts, read your calendars, and add events after you say "yes." Google has no drafts-only permission, so the sign-in could technically send mail, but Jarvis has no tool that does.

To disconnect, delete `data/google.bin` and remove the app at <https://myaccount.google.com/connections>.

## Optional: Nanoleaf lights

Run `& ".\Start Jarvis.cmd" --connect-nanoleaf`. Then, in the Nanoleaf app, open each set's settings and tap **Connect to API**. If that isn't there, hold the set's power button for 5 to 7 seconds until its light flashes. Restart Jarvis and say, "Turn the Lines blue." Run it again to add more sets.

## Optional: smart home

This needs [Home Assistant](https://www.home-assistant.io). Set `enabled = true` and the address under `[home_assistant]`, then add `HASS_TOKEN=your long-lived token` to `.env`.

## Optional: your other computers, through Flow Personal

1. Run `& ".\Start Jarvis.cmd" --connect-flow`, then sign in and allow Jarvis in the browser. The sign-in is encrypted for your Windows account in `data/`.
2. Set `enabled = true` under `[flow]` and restart Jarvis.

Jarvis can look things up freely. For anything that isn't marked read-only it reads the request aloud and waits for your "yes," and Flow's own approval still applies after that. It can't approve requests in Flow, take screenshots, control the mouse and keyboard, or reset a computer. From the phone app, only lookups work.

What Flow returns goes to Claude. Only add computers you own, never a client's.

## Optional: talk from your phone

1. Install [Tailscale](https://tailscale.com) on this PC and your phone, signed in to the same account.
2. In the Tailscale admin console, under DNS, turn on MagicDNS and HTTPS certificates.
3. Run `tailscale serve --bg --https=443 http://127.0.0.1:8765`. Only your own Tailscale devices can reach it.
4. Set `enabled = true` under `[phone]` and restart Jarvis.
5. Run `& ".\Start Jarvis.cmd" --phone-link` and scan the code with your phone. Then add the page to your home screen.

The PC has to be on with Jarvis running.

## Optional: phone calls

Jarvis can call you ("call me at 5 to remind me about the dentist"), and you can call Jarvis from your own phone, including through your car. This needs a paid [Twilio](https://www.twilio.com) account: about $1.15 a month for a number, plus about 1 to 2 cents a minute and 2 cents each time you speak.

1. Set up Tailscale as above, and buy a US number with voice on Twilio.
2. Run `tailscale funnel --bg --https=8443 http://127.0.0.1:8766`. This opens one address to the whole internet so that Twilio can reach Jarvis. The phone app stays private.
3. Run `& ".\Start Jarvis.cmd" --connect-twilio`. It asks for your Twilio details, your cell number, and a PIN.
4. Set `enabled = true` under `[calls]` and restart Jarvis.

Jarvis answers only requests signed by Twilio, only calls from your cell number, and only after your PIN. It calls only your own number, at most 10 times a day. What you say on a call goes through Twilio, which turns it into text. Steps that need a spoken "yes" are declined on calls.

To turn it off, run `tailscale funnel --https=8443 off`.

## Tests

`D:\JarvisRuntime\venv\Scripts\python.exe -m pytest`

To include tests against the real Claude, which use a little of your plan, set `$env:JARVIS_LIVE = "1"` first.
