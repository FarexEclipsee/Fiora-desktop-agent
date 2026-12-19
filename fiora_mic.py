import collections
import io
import queue
import re
import time
import wave
import json
import os

_CFG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fiora_config.json")
_MIC_CACHE = {"ts": 0.0, "data": {}}


def _get_wake_cfg():
    now = time.time()
    if now - _MIC_CACHE["ts"] > 2.5:
        _MIC_CACHE["ts"] = now
        try:
            with open(_CFG_PATH, "r", encoding="utf-8") as f:
                _MIC_CACHE["data"] = json.load(f).get("wake", {})
        except Exception:
            pass
    return _MIC_CACHE["data"]
import numpy as np
import sounddevice as sd

SAMPLE_RATE = 16000
FRAME_MS = 30
FRAME_SAMPLES = int(SAMPLE_RATE * FRAME_MS / 1000)  # 480 samples
PRE_ROLL_FRAMES = 24  # 720ms captured BEFORE speech starts (never clips first word)

WAKE_PATTERNS = (
    "fiora", "feyora", "feora", "fiore", "fiona", "flora", "viola",
    "wake up", "wakeup", "hey fiora", "hi fiora", "yo fiora",
)
SLEEP_PATTERNS = (
    "go to sleep", "sleep mode", "standby mode", "goodnight fiora", "good night fiora",
)


def pcm16_to_wav_bytes(pcm_int16, sr=SAMPLE_RATE):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(int(sr))
        wf.writeframes(np.asarray(pcm_int16, dtype=np.int16).tobytes())
    return buf.getvalue()


def matches_wake_word(text):
    low = re.sub(r"[^\w\s']", " ", (text or "").lower())
    low = re.sub(r"\s+", " ", low).strip()
    if not low:
        return False
    extra = tuple(str(x).lower() for x in _get_wake_cfg().get('extra_wake_phrases', ()))
    return any(p in low for p in (WAKE_PATTERNS + extra))


def matches_sleep_phrase(text):
    low = re.sub(r"[^\w\s']", " ", (text or "").lower())
    low = re.sub(r"\s+", " ", low).strip()
    return any(p in low for p in SLEEP_PATTERNS)


class SmartMic:
    """Echo-safe continuous mic with rolling pre-roll buffer and adaptive noise floor."""

    def __init__(self, sample_rate=SAMPLE_RATE):
        self.sr = sample_rate
        self._q = queue.Queue(maxsize=250)
        self._stream = None
        self._muted = False
        self._mute_until = 0.0
        self.noise_floor = 160.0

    def _callback(self, indata, frames, time_info, status):
        if self._muted or time.time() < self._mute_until:
            return
        try:
            self._q.put_nowait(indata[:, 0].copy())
        except queue.Full:
            try:
                self._q.get_nowait()
                self._q.put_nowait(indata[:, 0].copy())
            except Exception:
                pass

    def start(self):
        if self._stream is not None:
            return
        self._stream = sd.InputStream(
            samplerate=self.sr,
            channels=1,
            dtype="int16",
            blocksize=FRAME_SAMPLES,
            callback=self._callback,
        )
        self._stream.start()
        self.calibrate(0.55)

    def stop(self):
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:
                pass
            self._stream = None

    def flush(self):
        while not self._q.empty():
            try:
                self._q.get_nowait()
            except queue.Empty:
                break

    def set_muted(self, flag, post_drain=0.28):
        self._muted = bool(flag)
        if not flag:
            self._mute_until = time.time() + post_drain
            self.flush()

    def calibrate(self, duration=0.55):
        self.flush()
        levels = []
        end_t = time.time() + duration
        while time.time() < end_t:
            try:
                blk = self._q.get(timeout=0.1)
                levels.append(float(np.sqrt(np.mean(blk.astype(np.float32) ** 2))))
            except queue.Empty:
                pass
        if levels:
            med = float(np.median(levels))
            self.noise_floor = max(90.0, min(med, 900.0))

    def listen_utterance(self, pause_sec=0.75, max_sec=18.0, min_speech_sec=0.22):
        """Waits for speech, preserves 720ms pre-roll, and finishes after pause_sec of quiet."""
        pre_roll = collections.deque(maxlen=PRE_ROLL_FRAMES)
        chunks = []
        recording = False
        consec_loud = 0
        speech_frames = 0
        silent_frames = 0

        max_frames = int(max_sec * 1000 / FRAME_MS)
        pause_frames = max(8, int(pause_sec * 1000 / FRAME_MS))
        min_frames = max(4, int(min_speech_sec * 1000 / FRAME_MS))

        while True:
            try:
                blk = self._q.get(timeout=0.25)
            except queue.Empty:
                if recording and chunks:
                    break
                continue

            rms = float(np.sqrt(np.mean(blk.astype(np.float32) ** 2)))
            mult = float(_get_wake_cfg().get('mic_trigger_mult', 2.35))
            start_thresh = max(260.0, self.noise_floor * mult)
            cont_thresh = max(210.0, self.noise_floor * 1.75)

            if not recording:
                pre_roll.append(blk)
                if rms >= start_thresh:
                    consec_loud += 1
                    if consec_loud >= 2:  # Ignore single-frame clicks/key taps
                        recording = True
                        chunks.extend(pre_roll)
                        speech_frames = consec_loud
                        silent_frames = 0
                else:
                    consec_loud = 0
                    # Smoothly track ambient room noise while idle
                    if rms < start_thresh * 0.9:
                        self.noise_floor = max(90.0, min(900.0, 0.97 * self.noise_floor + 0.03 * rms))
            else:
                chunks.append(blk)
                if rms >= cont_thresh:
                    speech_frames += 1
                    silent_frames = 0
                else:
                    silent_frames += 1

                if silent_frames >= pause_frames or len(chunks) >= max_frames:
                    if speech_frames >= min_frames:
                        break
                    # Too short (cough/bump) -> reset cleanly
                    recording = False
                    chunks.clear()
                    consec_loud = 0
                    speech_frames = 0
                    silent_frames = 0

        pcm = np.concatenate(chunks).astype(np.int16)
        return pcm, pcm16_to_wav_bytes(pcm, self.sr)
