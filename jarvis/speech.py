"""Local speech: wake word, speech to text, and text to speech. No audio leaves the PC."""
import io
import queue
import threading
import wave
from pathlib import Path

import numpy as np

RATE = 16000
FRAME = 1280  # 80 ms, the size the wake word model expects


def find_device(name, kind):
    """Index of the first `kind` ("input" or "output") device whose name contains `name`. None = default."""
    if not name:
        return None
    import sounddevice
    api = sounddevice.query_hostapis(sounddevice.default.hostapi)
    for index in api["devices"]:
        device = sounddevice.query_devices(index)
        if device[f"max_{kind}_channels"] and name.lower() in device["name"].lower():
            return index
    raise SystemExit(f'No {kind} device has "{name}" in its name. Run .\\jarvis.ps1 --devices to see them.')


def decode(file):
    """Phone recordings (WebM, MP4, WAV) to 16 kHz int16. faster-whisper's own decoder breaks on newer av."""
    import av
    resampler = av.AudioResampler(format="s16", layout="mono", rate=RATE)
    with av.open(file) as container:
        parts = [out.to_ndarray().reshape(-1) for frame in container.decode(audio=0)
                 for out in resampler.resample(frame)]
    parts += [out.to_ndarray().reshape(-1) for out in resampler.resample(None)]
    return np.concatenate(parts) if parts else np.zeros(0, np.int16)


class Ears:
    def __init__(self, config):
        from faster_whisper import WhisperModel
        folder = Path(config["runtime_dir"]) / "models"
        self.lock = threading.Lock()
        self.model = WhisperModel(config["voice"]["whisper_model"], device="cpu",
                                  compute_type="int8", cpu_threads=6, download_root=str(folder / "whisper"))

    def transcribe(self, audio):
        """`audio` is 16 kHz int16 samples, or a file-like object in any common format."""
        if not isinstance(audio, np.ndarray):
            audio = decode(audio)
        audio = audio.astype(np.float32) / 32768
        with self.lock:
            segments, _ = self.model.transcribe(audio, language="en", beam_size=1, vad_filter=True,
                                                initial_prompt="Hey Jarvis.")
            return " ".join(s.text.strip() for s in segments).strip()


class WakeWord:
    def __init__(self, config):
        from openwakeword.model import Model
        folder = Path(config["runtime_dir"]) / "models" / "wakeword"
        self.threshold = config["voice"]["wake_threshold"]
        self.model = Model(
            wakeword_models=[str(folder / "hey_jarvis_v0.1.onnx")], inference_framework="onnx",
            melspec_model_path=str(folder / "melspectrogram.onnx"),
            embedding_model_path=str(folder / "embedding_model.onnx"))

    def heard(self, frame):
        if max(self.model.predict(frame).values()) >= self.threshold:
            self.model.reset()
            return True
        return False


class Voice:
    def __init__(self, config):
        from piper_tts import PiperVoice
        folder = Path(config["runtime_dir"]) / "models" / "piper"
        self.lock = threading.Lock()
        self.voice = PiperVoice.load(str(folder / f"{config['voice']['piper_voice']}.onnx"))
        self.rate = self.voice.config.sample_rate

    def speak(self, text):
        """Returns int16 samples at self.rate."""
        with self.lock:
            parts = [np.frombuffer(c.audio_int16_bytes, np.int16) for c in self.voice.synthesize(text)]
        return np.concatenate(parts) if parts else np.zeros(0, np.int16)

    def wav(self, text):
        out = io.BytesIO()
        with wave.open(out, "wb") as file:
            file.setnchannels(1)
            file.setsampwidth(2)
            file.setframerate(self.rate)
            file.writeframes(self.speak(text).tobytes())
        return out.getvalue()


class Speaker:
    """Plays sentences in order on a background thread and can be cut off."""

    def __init__(self, voice, device=None):
        import sounddevice
        self.voice = voice
        self.queue = queue.Queue()
        self.stopped = threading.Event()
        self.stream = sounddevice.OutputStream(samplerate=voice.rate, channels=1, dtype="int16", device=device)
        self.stream.start()
        threading.Thread(target=self._work, daemon=True).start()

    def say(self, text):
        self.queue.put(text)

    def beep(self, pitch=880):
        t = np.arange(int(self.voice.rate * 0.12)) / self.voice.rate
        self.queue.put((np.sin(2 * np.pi * pitch * t) * np.hanning(len(t)) * 6000).astype(np.int16))

    @property
    def busy(self):
        return self.queue.unfinished_tasks > 0

    def stop(self):
        """Drop everything queued and return once playback has ended."""
        self.stopped.set()
        self.queue.join()
        self.stopped.clear()

    def _work(self):
        while True:
            item = self.queue.get()
            try:
                if not self.stopped.is_set():
                    samples = self.voice.speak(item) if isinstance(item, str) else item
                    step = self.voice.rate // 10
                    for i in range(0, len(samples), step):
                        if self.stopped.is_set():
                            break
                        self.stream.write(samples[i:i + step].reshape(-1, 1))
            except Exception as error:
                print(f"[speaker] {error!r}")
            finally:
                self.queue.task_done()


class SpeechDetector:
    """Decides when someone starts and stops talking."""

    def __init__(self, config):
        from openwakeword.vad import VAD
        folder = Path(config["runtime_dir"]) / "models" / "wakeword"
        self.vad = VAD(model_path=str(folder / "silero_vad.onnx"))

    def record(self, frames, wait=5.0, pause=0.9, limit=30.0):
        """Collect one utterance from an iterator of frames. None if nobody speaks."""
        self.vad.reset_states()
        kept, talking, quiet, elapsed = [], False, 0.0, 0.0
        for frame in frames:
            seconds = len(frame) / RATE
            elapsed += seconds
            kept.append(frame)
            if self.vad.predict(frame, frame_size=640) > 0.5:
                talking, quiet = True, 0.0
            else:
                quiet += seconds
            if not talking:
                kept = kept[-6:]  # keep a little lead-in so the first word isn't clipped
                if elapsed > wait:
                    return None
            elif quiet > pause or elapsed > limit:
                break
        return np.concatenate(kept) if talking else None
