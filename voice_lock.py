from __future__ import annotations
from collections import deque
import os
import warnings
import numpy as np
import sounddevice as sd

warnings.filterwarnings("ignore", message=".*key_padding_mask.*")

MODEL_ID = "microsoft/wavlm-base-plus-sv"
_BASE_DIR = os.path.dirname(os.path.abspath(__file__))
VOICEPRINT_FILE = os.path.join(_BASE_DIR, "voiceprint.pt")

# Strict thresholds for WavLM-Base-Plus-SV on a laptop mic
VOICE_THRESHOLD = 0.84
CENTROID_MARGIN = 0.03

# Anti-noise / anti-fan-hum energy gates (measured BEFORE normalization)
MIN_PEAK_RMS = 0.022       # Rejects quiet room ambience / whispers far from mic
MAX_HUM_PEAK = 0.055       # Steady fan hum below this peak with low variance is dropped
MIN_SPEECH_CV = 0.22       # Speech has syllable loudness swings; steady fan hum is flat
MIN_ACTIVE_SEC = 0.30      # At least 0.30s of real voiced audio

_torch = None
_extractor = None
_model = None
_saved_embs = None


def init_voice_lock():
    """Loads WavLM and Farex's saved voiceprints (lazy-imports torch/transformers for faster boot)."""
    global _torch, _extractor, _model, _saved_embs
    if _torch is None:
        import torch
        _torch = torch

    if _model is None:
        from transformers import AutoFeatureExtractor, WavLMForXVector
        print("Loading Voice Lock model...")
        try:
            _extractor = AutoFeatureExtractor.from_pretrained(MODEL_ID, local_files_only=True)
            _model = WavLMForXVector.from_pretrained(MODEL_ID, local_files_only=True)
        except Exception:
            _extractor = AutoFeatureExtractor.from_pretrained(MODEL_ID)
            _model = WavLMForXVector.from_pretrained(MODEL_ID)
        _model.eval()

    if os.path.exists(VOICEPRINT_FILE):
        loaded = _torch.load(VOICEPRINT_FILE, map_location="cpu", weights_only=True)
        if loaded.ndim == 1:
            loaded = loaded.unsqueeze(0)
        _saved_embs = _torch.nn.functional.normalize(loaded.float(), dim=-1)
        print(
            f"[Voice Lock] Armed for Farex ({_saved_embs.shape[0]} voice templates, "
            f"threshold: {VOICE_THRESHOLD}, centroid: {VOICE_THRESHOLD - CENTROID_MARGIN:.2f})."
        )
        return True

    print("[Voice Lock] No voiceprint.pt yet -- run 'python voice_lock.py' to lock to your voice.")
    return False


def _has_real_speech(raw_pcm_int16: bytes, sr_rate: int = 16000) -> tuple[bool, float]:
    """Rejects silence, static, and steady laptop fan hum BEFORE normalization."""
    audio = np.frombuffer(raw_pcm_int16, dtype=np.int16).astype(np.float32) / 32768.0
    if len(audio) < int(sr_rate * 0.35):
        return False, 0.0
    audio = audio - float(np.mean(audio))

    frame_len = int(sr_rate * 0.03)
    n_frames = len(audio) // frame_len
    if n_frames < 5:
        return False, 0.0

    framed = audio[: n_frames * frame_len].reshape(n_frames, frame_len)
    rms = np.sqrt(np.mean(framed ** 2, axis=1))
    peak_rms = float(np.max(rms))
    mean_rms = float(np.mean(rms))
    std_rms = float(np.std(rms))
    cv = std_rms / (mean_rms + 1e-6)

    # 1. Too quiet (ambient room noise / distant talk)
    if peak_rms < MIN_PEAK_RMS:
        return False, peak_rms

    # 2. Flat steady noise (laptop fan / AC hum without syllable dynamics)
    if peak_rms < MAX_HUM_PEAK and cv < MIN_SPEECH_CV:
        return False, peak_rms

    # 3. Require enough voiced frames above both absolute floor and relative peak
    active_thresh = max(0.014, peak_rms * 0.24)
    active_sec = float(np.sum(rms >= active_thresh)) * 0.03
    if active_sec < MIN_ACTIVE_SEC:
        return False, peak_rms

    return True, peak_rms


def _trim_speech(raw_pcm_int16: bytes, sr_rate: int = 16000) -> np.ndarray:
    audio = np.frombuffer(raw_pcm_int16, dtype=np.int16).astype(np.float32) / 32768.0
    if len(audio) < 1600:
        return audio
    audio = audio - float(np.mean(audio))

    frame_len = int(sr_rate * 0.04)
    n_frames = len(audio) // frame_len
    if n_frames > 4:
        framed = audio[: n_frames * frame_len].reshape(n_frames, frame_len)
        rms = np.sqrt(np.mean(framed ** 2, axis=1))
        peak_rms = float(np.max(rms))
        if peak_rms > 0.012:
            active = rms >= max(0.014, peak_rms * 0.25)
            padded = active.copy()
            for shift in (-1, 1):
                shifted = np.roll(active, shift)
                if shift > 0:
                    shifted[:shift] = False
                else:
                    shifted[shift:] = False
                padded |= shifted
            kept = framed[padded].reshape(-1)
            if len(kept) >= int(sr_rate * 0.30):
                audio = kept

    if len(audio) > int(sr_rate * 2.5):
        audio = audio[: int(sr_rate * 2.5)]
    peak = float(np.max(np.abs(audio)))
    if peak > 0.01:
        audio = audio * (0.9 / peak)
    return audio


def _extract_embedding(raw_pcm_int16: bytes):
    audio = _trim_speech(raw_pcm_int16, sr_rate=16000)
    inputs = _extractor(audio, sampling_rate=16000, return_tensors="pt", padding=True)
    with _torch.no_grad():
        emb = _model(**inputs).embeddings
    return _torch.nn.functional.normalize(emb, dim=-1).squeeze(0).cpu()


def verify_speaker(raw_pcm_int16: bytes, threshold: float | None = None) -> tuple[bool, float]:
    if _saved_embs is None:
        return True, 1.0
    if len(raw_pcm_int16) < 11200:  # < 0.35s @ 16kHz int16
        return False, 0.0

    ok_audio, _peak = _has_real_speech(raw_pcm_int16, sr_rate=16000)
    if not ok_audio:
        return False, 0.0

    thresh = VOICE_THRESHOLD if threshold is None else max(float(threshold), VOICE_THRESHOLD)
    emb = _extract_embedding(raw_pcm_int16)
    scores = _torch.matmul(_saved_embs, emb)
    best_score = float(_torch.max(scores).item())

    # Require BOTH best template match AND centroid match (blocks other voices)
    if scores.numel() >= 2:
        centroid_score = float(scores[-1].item())
        passed = (best_score >= thresh) and (centroid_score >= (thresh - CENTROID_MARGIN))
        return passed, centroid_score

    return best_score >= thresh, best_score


def _record_sample(prompt_text: str, style_hint: str) -> bytes:
    sr_rate = 16000
    block = 1600
    pre_buf = deque(maxlen=5)
    frames = []
    speaking = False
    silent_chunks = 0

    input(f"\nPress [Enter], then say ({style_hint}): \"{prompt_text}\"")
    print("  [Listening...]")

    with sd.InputStream(samplerate=sr_rate, channels=1, dtype="int16", blocksize=block) as stream:
        cal = [stream.read(block)[0] for _ in range(5)]
        noise = float(np.mean([np.sqrt(np.mean(c.astype(np.float32) ** 2)) for c in cal]))
        threshold = max(450.0, noise * 2.5)

        for step in range(120):
            chunk, _ = stream.read(block)
            rms = float(np.sqrt(np.mean(chunk.astype(np.float32) ** 2)))
            if not speaking:
                pre_buf.append(chunk.copy())
                if rms > threshold:
                    speaking = True
                    frames.extend(pre_buf)
                elif step > 60:
                    print("  [Nothing heard -- try again]")
                    return b""
            else:
                frames.append(chunk.copy())
                if rms < threshold * 0.8:
                    silent_chunks += 1
                    if silent_chunks >= 8:
                        break
                else:
                    silent_chunks = 0

    print("  [Captured]")
    return b"".join(f.tobytes() for f in frames)


if __name__ == "__main__":
    init_voice_lock()
    prompts = [
        ("Wake up Fiora", "normal voice"),
        ("Wake up Fiora", "fast, casual voice"),
        ("Hey Fiora, open Google Chrome and play a song", "normal voice"),
        ("Wake up Fiora, I'm back", "softer / relaxed voice"),
        ("Fiora, what's the weather in Delhi right now?", "fast voice"),
        ("Okay go to sleep Fiora", "normal voice"),
    ]

    print("\n=== Farex Strict Multi-Style Voice Enrollment ===")
    embeddings = []
    for phrase, hint in prompts:
        raw = b""
        while True:
            raw = _record_sample(phrase, hint)
            ok_audio, pk = _has_real_speech(raw, sr_rate=16000)
            if ok_audio:
                break
            print(f"  [Too quiet / mostly background noise (peak={pk:.3f}) -- speak clearly closer to mic]")
        embeddings.append(_extract_embedding(raw))

    stacked = _torch.stack(embeddings)
    centroid = _torch.nn.functional.normalize(stacked.mean(dim=0, keepdim=True), dim=-1)
    templates = _torch.cat([stacked, centroid], dim=0)
    _torch.save(templates, VOICEPRINT_FILE)
    print(f"\nSaved {templates.shape[0]} clean voice templates to {VOICEPRINT_FILE}!")
