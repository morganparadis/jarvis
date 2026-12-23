"""Download the speech models: python -m jarvis.models"""
import urllib.request
from pathlib import Path

from . import config as settings

WAKE = "https://github.com/dscripka/openWakeWord/releases/download/v0.5.1/"
KOKORO = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/"
PIPER = "https://huggingface.co/rhasspy/piper-voices/resolve/main/"


def fetch(url, target):
    if target.exists():
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    print(f"Downloading {target.name}")
    partial = target.with_suffix(target.suffix + ".part")
    urllib.request.urlretrieve(url, partial)
    partial.replace(target)


def main():
    config = settings.load()
    folder = Path(config["runtime_dir"]) / "models"
    for name in ("hey_jarvis_v0.1", "melspectrogram", "embedding_model", "silero_vad"):
        fetch(f"{WAKE}{name}.onnx", folder / "wakeword" / f"{name}.onnx")
    voice = config["voice"]["voice"]
    if "-" in voice:  # Piper, for example en_GB-alan-medium
        region, speaker, quality = voice.split("-")
        base = f"{PIPER}{region[:2]}/{region}/{speaker}/{quality}/{voice}"
        fetch(f"{base}.onnx", folder / "piper" / f"{voice}.onnx")
        fetch(f"{base}.onnx.json", folder / "piper" / f"{voice}.onnx.json")
    else:  # one Kokoro download holds every voice
        for name in ("kokoro-v1.0.onnx", "voices-v1.0.bin"):
            fetch(KOKORO + name, folder / "kokoro" / name)
    from faster_whisper import WhisperModel
    print("Checking the speech recognition model (about 480 MB the first time)")
    WhisperModel(config["voice"]["whisper_model"], device="cpu", compute_type="int8",
                 download_root=str(folder / "whisper"))
    print("Speech models are ready.")


if __name__ == "__main__":
    main()
