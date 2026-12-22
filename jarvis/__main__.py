"""python -m jarvis [--text | --set-key | --connect-flow | --devices]"""
import argparse
import getpass
import sys

from . import config as settings


def set_key():
    key = getpass.getpass("Paste your Anthropic API key (it stays hidden), then press Enter: ").strip()
    if not key:
        sys.exit("Nothing entered.")
    env = settings.ROOT / ".env"
    lines = env.read_text("utf-8-sig").splitlines() if env.exists() else []
    lines = [line for line in lines if not line.startswith("ANTHROPIC_API_KEY=")]
    env.write_text("\n".join([*lines, f"ANTHROPIC_API_KEY={key}"]) + "\n", "utf-8")
    print("Saved to .env, which git ignores.")


def main():
    parser = argparse.ArgumentParser(prog="jarvis")
    parser.add_argument("--text", action="store_true", help="type instead of talking")
    parser.add_argument("--set-key", action="store_true", help="save your Anthropic API key")
    parser.add_argument("--connect-flow", action="store_true", help="sign in to Flow Personal")
    parser.add_argument("--devices", action="store_true", help="list microphones and speakers")
    args = parser.parse_args()
    if args.set_key:
        return set_key()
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
