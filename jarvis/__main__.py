"""python -m jarvis [option]. Run it with --help to see the options."""
import argparse
import sys

from . import config as settings


def sign_in():
    """Sign in with a Claude subscription. Claude Code on this PC shares this sign-in."""
    import subprocess
    from pathlib import Path

    import claude_agent_sdk
    claude = Path(claude_agent_sdk.__file__).parent / "_bundled" / "claude.exe"
    sys.exit(subprocess.run([claude, "auth", "login"]).returncode)


def phone_link(name):
    """The link carries the access token after #, which browsers don't send to any server."""
    import segno

    from . import phone
    settings.DATA.mkdir(exist_ok=True)
    link = f"https://{name}/#token={phone.access_token()}"
    segno.make(link).terminal(compact=True)
    print("Scan this with your phone's camera. Tailscale has to be on. Anyone with this code and access to your")
    print("Tailscale network can use Jarvis, so don't share it.")


def main():
    parser = argparse.ArgumentParser(prog="jarvis")
    parser.add_argument("--text", action="store_true", help="type instead of talking")
    parser.add_argument("--sign-in", action="store_true", help="sign in with your Claude subscription")
    parser.add_argument("--connect-flow", action="store_true", help="sign in to Flow Personal")
    parser.add_argument("--connect-nanoleaf", action="store_true", help="pair Nanoleaf light panels")
    parser.add_argument("--connect-google", action="store_true", help="sign in to your personal Gmail and Calendar")
    parser.add_argument("--connect-twilio", action="store_true", help="set up phone calls")
    parser.add_argument("--phone-link", action="store_true", help="show the code that opens Jarvis on your phone")
    parser.add_argument("--devices", action="store_true", help="list microphones and speakers")
    args = parser.parse_args()
    if args.sign_in:
        return sign_in()
    if args.connect_flow:
        from . import flow
        print("Opening Flow Personal in your browser. You have five minutes to sign in and allow Jarvis.")
        try:
            flow.sign_in()
            names = [t["name"] for t in flow.usable(flow.FlowClient().list_tools())]
        except (flow.FlowError, OSError) as error:
            sys.exit(f"Could not connect to Flow: {error}")
        print(f"Connected. Tools Jarvis can use: {', '.join(names)}")
        return print("Now set enabled = true under [flow] in config.toml and restart Jarvis.")
    if args.connect_nanoleaf:
        from . import nanoleaf
        try:
            panels = nanoleaf.pair(settings.DATA / "nanoleaf.bin")
        except nanoleaf.NanoleafError as error:
            sys.exit(str(error))
        return print(f"Paired {len(panels)}. Restart Jarvis, then try: turn the panels blue.")
    if args.connect_google:
        from . import google
        file = settings.DATA / "google.bin"
        settings.DATA.mkdir(exist_ok=True)
        try:
            app_file = google.find_app_file()
            print(f"Using {app_file}\nOpening Google in your browser. Sign in with your personal account and tick every box.")
            google.sign_in(file, app_file)
            print(f"Connected to {google.Google(file).check()}. Restart Jarvis to use it.")
        except (google.GoogleError, OSError) as error:
            sys.exit(f"Could not connect to Google: {error}")
        return print("You can delete the client_secret file from Downloads now. Jarvis has saved what it needs.")
    if args.connect_twilio or args.phone_link:
        from . import calls
        try:
            if args.phone_link:
                return phone_link(calls.tailscale_name())
            number = calls.connect()["number"]
        except calls.CallError as error:
            sys.exit(str(error))
        return print(f"Saved. Set enabled = true under [calls] in config.toml and restart Jarvis. Its number is {number}.")
    if args.devices:
        import sounddevice
        return print(sounddevice.query_devices())

    config = settings.load()
    from .brain import Brain
    from .tools import Toolbox
    if args.text:
        ask = lambda question: input(f"{question} (y/n) ").strip().lower().startswith("y")
        brain = Brain(config, Toolbox(config, confirm=ask))
        while True:
            text = input("You: ").strip()
            if text:
                print("Jarvis:", brain.ask(text))

    from .speech import Ears, Voice
    from .voice_loop import VoiceLoop
    print("Loading speech models...")
    ears, voice = Ears(config), Voice(config)
    loop = VoiceLoop(config, ears, voice)
    loop.brain = Brain(config, Toolbox(config, loop.announce, loop.confirm), warm=True)
    if config["phone"]["enabled"]:
        from . import phone
        # Separate conversation from the PC's. With nobody at the PC to ask, risky steps are declined.
        phone.start(config["phone"]["port"], Brain(config, Toolbox(config, loop.announce)), ears, voice)
    if config["calls"]["enabled"]:
        from . import calls, vault
        if twilio := vault.load(settings.DATA / "twilio.bin"):
            calls.start(config["calls"]["port"],
                        calls.Line(twilio, Brain(config, Toolbox(config, loop.announce)), voice, loop.announce))
        else:
            print("Calls are off until you run --connect-twilio.")
    loop.run()


if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, EOFError):
        print("\nGoodbye.")
