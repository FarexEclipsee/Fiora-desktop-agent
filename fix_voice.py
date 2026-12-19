import inspect
import math
import sys
import numpy as np
import soundfile as sf
from scipy.signal import resample_poly, sosfilt
from pocket_tts import TTSModel, export_model_state


def make_warmth_sos(fs=24000, low_db=3.0, high_db=-3.5):
    def shelf(f0, gain_db, high=False):
        A = 10.0 ** (gain_db / 40.0)
        w0 = 2.0 * math.pi * f0 / fs
        cw, sw = math.cos(w0), math.sin(w0)
        alpha = sw / math.sqrt(2.0)
        two_sa = 2.0 * math.sqrt(A) * alpha
        if not high:
            b0 = A * ((A + 1) - (A - 1) * cw + two_sa)
            b1 = 2 * A * ((A - 1) - (A + 1) * cw)
            b2 = A * ((A + 1) - (A - 1) * cw - two_sa)
            a0 = (A + 1) + (A - 1) * cw + two_sa
            a1 = -2 * ((A - 1) + (A + 1) * cw)
            a2 = (A + 1) + (A - 1) * cw - two_sa
        else:
            b0 = A * ((A + 1) + (A - 1) * cw + two_sa)
            b1 = -2 * A * ((A - 1) + (A + 1) * cw)
            b2 = A * ((A + 1) + (A - 1) * cw - two_sa)
            a0 = (A + 1) - (A - 1) * cw + two_sa
            a1 = 2 * ((A - 1) - (A + 1) * cw)
            a2 = (A + 1) - (A - 1) * cw - two_sa
        return [b0 / a0, b1 / a0, b2 / a0, 1.0, a1 / a0, a2 / a0]
    return np.array([shelf(320.0, low_db, False), shelf(4200.0, high_db, True)], dtype=np.float64)


def load_calm_tts():
    sig = inspect.signature(TTSModel.load_model).parameters
    kw = {"temp": 0.55}
    if "sampler_decode_steps" in sig:
        kw["sampler_decode_steps"] = 3
    elif "lsd_decode_steps" in sig:
        kw["lsd_decode_steps"] = 3
    return TTSModel.load_model(**kw)


inp = sys.argv[1] if len(sys.argv) > 1 else "fiora_voice.wav"
start_s = float(sys.argv[2]) if len(sys.argv) > 2 else 0.0

audio, sr = sf.read(inp, dtype="float32")
if audio.ndim > 1:
    audio = np.mean(audio, axis=1)
if start_s > 0:
    audio = audio[int(start_s * sr):]
if sr != 24000:
    audio = resample_poly(audio, 24000, sr).astype(np.float32)
    sr = 24000

# Keep Adobe-enhanced vocal warmth untouched; just avoid clipping
peak = float(np.max(np.abs(audio)))
if peak > 0.80:
    audio = (audio / peak) * 0.70

sf.write("fiora_clean_ref.wav", audio, sr)
print(f"Saved untouched warm reference -> fiora_clean_ref.wav ({len(audio)/sr:.2f}s)")

model = load_calm_tts()
state = model.get_state_for_audio_prompt("fiora_clean_ref.wav")
export_model_state(state, "fiora_voice.safetensors")

test_line = "Hey Fair-ex, I'm up. Chill, what's the move today?"
raw = model.generate_audio(state, test_line).detach().cpu().numpy().astype(np.float64)
warm = sosfilt(make_warmth_sos(model.sample_rate), raw).astype(np.float32) * 0.65
sf.write("fiora_after.wav", np.clip(warm, -1.0, 1.0), model.sample_rate)
print("Done! Rebuilt fiora_voice.safetensors and saved fiora_after.wav")
