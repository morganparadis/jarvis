"""The hands-free loop on the PC: wake word, listen, answer, listen for a follow-up."""
import queue
import re
import threading

from .speech import FRAME, RATE, SpeechDetector, Speaker, WakeWord, find_device

YES = re.compile(r"\b(yes|yeah|yep|sure|ok|okay|go ahead|do it|please do|confirm)\b", re.I)
NO = re.compile(r"\b(no|nope|not|don't|do not|stop|cancel|wait)\b", re.I)

NO_SOUND = """The microphone is connected but sending no sound. Unplug it and plug it back in, or pick
another one: run .\\jarvis.ps1 --devices, then set microphone in config.toml to part of its name."""


def is_yes(text):
    return bool(YES.search(text)) and not NO.search(text)


class VoiceLoop:
    def __init__(self, config, ears, voice):
        self.config = config
        self.ears = ears
        self.wake = WakeWord(config)
        self.detector = SpeechDetector(config)
        self.speaker = Speaker(voice, find_device(config["voice"]["speaker"], "output"))
        self.mic = queue.Queue()
        self.announcements = queue.Queue()
        self.questions = queue.Queue()
        self.cancel = threading.Event()
        self.brain = None  # set by main, since the brain's tools need this object

    def announce(self, text):
        self.announcements.put(text)

    def confirm(self, question):
        """Called from the thinking thread; the main loop asks and answers."""
        answer = queue.Queue()
        self.questions.put((question, answer))
        while not self.cancel.is_set():
            try:
                return answer.get(timeout=0.2)
            except queue.Empty:
                pass
        return False

    def frames(self):
        while True:
            yield self.next_frame()

    def next_frame(self):
        try:
            return self.mic.get(timeout=5)
        except queue.Empty:
            raise SystemExit(NO_SOUND) from None

    def flush(self):
        while not self.mic.empty():
            self.mic.get_nowait()

    def run(self):
        import sounddevice

        def heard(data, count, when, status):
            self.mic.put(data[:, 0].copy())

        with sounddevice.InputStream(samplerate=RATE, blocksize=FRAME, channels=1, dtype="int16",
                                     device=find_device(self.config["voice"]["microphone"], "input"), callback=heard):
            print('Ready. Say "Hey Jarvis". Press Ctrl+C to quit.')
            while True:
                self.step()

    def step(self):
        if not self.announcements.empty() and not self.speaker.busy:
            self.speaker.beep()
            self.speaker.say(self.announcements.get())
        if self.wake.heard(self.next_frame()):
            self.conversation()

    def conversation(self):
        interrupted = True
        while True:
            self.speaker.stop()
            if interrupted:
                self.speaker.beep()
            self.wait_until_quiet()
            audio = self.detector.record(self.frames(), wait=6.0 if interrupted else 5.0)
            if audio is None:
                break
            text = self.ears.transcribe(audio)
            if not text:
                break
            print(f"You: {text}")
            interrupted = self.answer(text)
        self.speaker.beep(440)
        self.wait_until_quiet()

    def wait_until_quiet(self):
        self.speaker.queue.join()
        self.flush()

    def answer(self, text):
        """Reply out loud. Returns True if the user broke in with the wake word."""
        self.cancel = threading.Event()

        def think():
            reply = self.brain.ask(text, self.speaker.say, self.cancel)
            print(f"Jarvis: {reply}")

        worker = threading.Thread(target=think, daemon=True)
        worker.start()
        while worker.is_alive() or self.speaker.busy:
            if not self.questions.empty():
                question, answer = self.questions.get()
                self.speaker.say(question)
                self.wait_until_quiet()
                audio = self.detector.record(self.frames(), wait=8.0)
                answer.put(audio is not None and is_yes(self.ears.transcribe(audio)))
            try:
                frame = self.mic.get(timeout=0.2)
            except queue.Empty:
                continue
            if self.wake.heard(frame):
                self.cancel.set()
                self.speaker.stop()
                worker.join(timeout=30)
                return True
        return False
