"""python -m jarvis [--text | --sign-in | --connect-flow | --devices]"""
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


def main():
    parser = argparse.ArgumentParser(prog="jarvis")
    parser.add_argument("--text", action="store_true", help="type instead of talking")
    parser.add_argument("--sign-in", action="store_true", help="sign in with your Claude subscription")
    parser.add_argument("--connect-flow", action="store_true", help="sign in to Flow Personal")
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
    loop.brain = Brain(config, Toolbox(config, loop.announce, loop.confirm))
    if config["phone"]["enabled"]:
        from . import phone
        # Separate conversation from the PC's. With nobody at the PC to ask, risky steps are declined.
        phone.start(config["phone"]["port"], Brain(config, Toolbox(config, loop.announce)), ears, voice)
    loop.run()


if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, EOFError):
        print("\nGoodbye.")
