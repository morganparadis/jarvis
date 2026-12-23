"""Real speech models, no microphone: Jarvis's own voice stands in for the user."""
import io
import queue
import threading
import time
from types import SimpleNamespace as NS

import numpy as np
import pytest

from jarvis import config as settings
from jarvis import voice_loop
from jarvis.speech import FRAME, RATE, Ears, SpeechDetector, Voice, WakeWord


@pytest.fixture(scope="module")
def config():
    return settings.load()


@pytest.fixture(scope="module")
def voice(config):
    return Voice(config)


def frames(voice, text, tail=1.5):
    samples = voice.speak(text).astype(np.float32)
    old = np.arange(len(samples)) / voice.rate
    audio = np.interp(np.arange(0, old[-1], 1 / RATE), old, samples).astype(np.int16)
    audio = np.concatenate([np.zeros(RATE, np.int16), audio, np.zeros(int(RATE * tail), np.int16)])
    return [audio[i:i + FRAME] for i in range(0, len(audio) - FRAME + 1, FRAME)]


def test_wake_word(config, voice):
    wake = WakeWord(config)
    assert any([wake.heard(f) for f in frames(voice, "Hey Jarvis!")])
    wake = WakeWord(config)
    assert not any([wake.heard(f) for f in frames(voice, "The weather is lovely today.")])


def test_record_and_transcribe(config, voice):
    detector, ears = SpeechDetector(config), Ears(config)
    audio = detector.record(iter(frames(voice, "Set a timer for ten minutes.")))
    heard = ears.transcribe(audio).lower()
    assert "timer" in heard and ("ten" in heard or "10" in heard)
    assert "timer" in ears.transcribe(io.BytesIO(voice.wav("Set a timer for ten minutes."))).lower()
    silence = [np.zeros(FRAME, np.int16)] * 100
    assert detector.record(iter(silence), wait=2) is None


def test_phone_recording_format(config, voice):
    """Phones send Opus in WebM."""
    import av
    out = io.BytesIO()
    samples = np.concatenate(frames(voice, "Set a timer for ten minutes."))
    with av.open(out, "w", format="webm") as container:
        stream = container.add_stream("libopus", rate=48000, layout="mono")
        frame = av.AudioFrame.from_ndarray(samples.reshape(1, -1), format="s16", layout="mono")
        frame.sample_rate = RATE
        for resampled in av.AudioResampler("s16", "mono", 48000, 960).resample(frame):
            container.mux(stream.encode(resampled))
        container.mux(stream.encode(None))
    out.seek(0)
    assert "timer" in Ears(config).transcribe(out).lower()


def test_speaker_order_and_stop(monkeypatch):
    """No sound device: a slow voice, and a stream that records what would play."""
    import sounddevice
    from jarvis.speech import Speaker
    played = []

    class Stream:
        def __init__(self, **kwargs):
            pass

        def start(self):
            pass

        def write(self, block):
            played.append(int(block[0, 0]))
            time.sleep(0.05)
    monkeypatch.setattr(sounddevice, "OutputStream", Stream)

    def speak(text):
        time.sleep(0.3)
        return np.full(400, int(text), np.int16)
    speaker = Speaker(NS(rate=1000, speak=speak))
    begun = time.monotonic()
    speaker.say("1")
    speaker.say("2")
    speaker.wait()
    assert played == [1] * 4 + [2] * 4 and not speaker.busy
    assert time.monotonic() - begun < 0.95  # one after the other would take 1.0
    played.clear()
    for text in "345":
        speaker.say(text)
    time.sleep(0.4)
    begun = time.monotonic()
    speaker.stop()
    assert time.monotonic() - begun < 0.15 and not speaker.busy
    speaker.say("6")
    speaker.wait()
    assert 6 in played and not {4, 5} & set(played)


def test_whole_conversation(config, voice, monkeypatch):
    """Wake word, question, spoken yes, and reply, with audio fed in at real speed."""
    class QuietSpeaker:
        def __init__(self, *args):
            self.busy, self.said = False, []

        def say(self, text):
            self.said.append(text)

        def beep(self, pitch=0):
            pass

        def stop(self):
            pass

        def wait(self):
            pass
    monkeypatch.setattr(voice_loop, "Speaker", QuietSpeaker)
    loop = voice_loop.VoiceLoop(config, Ears(config), voice)
    heard = []

    def ask(text, say, cancel):
        heard.append(text)
        say("Confirmed." if loop.confirm("Should I?") else "Declined.")
        return ""
    loop.brain = NS(ask=ask)
    pending, finished = queue.Queue(), threading.Event()

    def microphone():
        while not finished.is_set():
            batch = [np.zeros(FRAME, np.int16)] if pending.empty() else frames(voice, pending.get(), 0)
            for frame in batch:
                loop.mic.put(frame)
                time.sleep(FRAME / RATE)

    def user():
        pending.put("Hey Jarvis!")
        time.sleep(3)
        pending.put("What is the weather today?")
        while "Should I?" not in loop.speaker.said and not finished.is_set():
            time.sleep(0.1)
        pending.put("Yes, go ahead.")
    for job in (microphone, user):
        threading.Thread(target=job, daemon=True).start()
    deadline = time.time() + 40
    while not heard and time.time() < deadline:
        loop.step()
    finished.set()
    assert "weather" in heard[0].lower()
    assert loop.speaker.said == ["Should I?", "Confirmed."]
