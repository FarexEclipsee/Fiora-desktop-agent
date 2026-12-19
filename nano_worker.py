import json
import os
import sys
import tempfile
import warnings
import wave
import numpy as np

warnings.filterwarnings("ignore")
PROTO_OUT = sys.stdout
sys.stdout = sys.stderr

SAMPLE_RATE = 24000
START_SPEECH_TOKEN = 6561
STOP_SPEECH_TOKEN = 6562
SILENCE_TOKEN = 4299


def send(obj):
    PROTO_OUT.write("NANO_RES:" + json.dumps(obj) + "\n")
    PROTO_OUT.flush()


def _load_wav_24k(path, max_sec=10.0):
    with wave.open(path, "rb") as wf:
        sr = wf.getframerate()
        ch = wf.getnchannels()
        sw = wf.getsampwidth()
        raw = wf.readframes(wf.getnframes())
    if sw == 2:
        audio = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    elif sw == 4:
        audio = np.frombuffer(raw, dtype=np.int32).astype(np.float32) / 2147483648.0
    else:
        audio = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    if ch > 1:
        audio = audio.reshape(-1, ch).mean(axis=1)
    if sr != SAMPLE_RATE and len(audio) > 1:
        new_len = max(1, int(round(len(audio) * SAMPLE_RATE / sr)))
        audio = np.interp(
            np.linspace(0, len(audio) - 1, new_len, dtype=np.float32),
            np.arange(len(audio), dtype=np.float32),
            audio,
        ).astype(np.float32)
    max_samples = int(SAMPLE_RATE * max_sec)
    if len(audio) > max_samples:
        audio = audio[:max_samples]
    return audio[np.newaxis, :].astype(np.float32)


def _save_wav_pcm16(path, audio, sr=SAMPLE_RATE):
    pcm = (np.clip(audio.reshape(-1), -1.0, 1.0) * 32767.0).astype(np.int16)
    with wave.open(path, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(int(sr))
        wf.writeframes(pcm.tobytes())


class KitsuMateNanoONNX:
    def __init__(self, model_dir, ref_wav):
        import onnxruntime as ort
        from tokenizers import Tokenizer

        phys_cores = max(1, (os.cpu_count() or 4) // 2)
        so = ort.SessionOptions()
        so.intra_op_num_threads = phys_cores
        so.inter_op_num_threads = 1
        so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL

        manifest = json.load(open(os.path.join(model_dir, "manifest.json"), encoding="utf-8"))
        layout = manifest["layouts"]["cpu_speed"]

        self.tokenizer = Tokenizer.from_file(os.path.join(model_dir, "tokenizer.json"))
        self.speech_encoder = ort.InferenceSession(
            os.path.join(model_dir, layout["speech-encoder"]), sess_options=so, providers=["CPUExecutionProvider"]
        )
        self.embed_tokens = ort.InferenceSession(
            os.path.join(model_dir, layout["embed-tokens"]), sess_options=so, providers=["CPUExecutionProvider"]
        )
        self.language_model = ort.InferenceSession(
            os.path.join(model_dir, layout["language-model"]), sess_options=so, providers=["CPUExecutionProvider"]
        )
        self.conditional_decoder = ort.InferenceSession(
            os.path.join(model_dir, layout["conditional-decoder"]), sess_options=so, providers=["CPUExecutionProvider"]
        )

        # Inspect KV cache inputs dynamically (12 layers, 12 heads, dim 64)
        self.kv_specs = []
        for inp in self.language_model.get_inputs():
            if inp.name.startswith("past_key_values."):
                heads = inp.shape[1] if isinstance(inp.shape[1], int) else 12
                dim = inp.shape[3] if isinstance(inp.shape[3], int) else 64
                dtype = np.float16 if inp.type == "tensor(float16)" else np.float32
                self.kv_specs.append((inp.name, heads, dim, dtype))

        # Pre-compute and cache Fiora's reference voice embeddings once at boot
        audio_values = _load_wav_24k(ref_wav)
        (
            self.audio_features,
            self.audio_tokens,
            self.speaker_embeddings,
            self.speaker_features,
        ) = self.speech_encoder.run(None, {"audio_values": audio_values})

    def _sample_next(self, logits, generated_ids, temperature=0.75, top_p=0.92, rep_penalty=1.2):
        scores = logits[0].astype(np.float64, copy=True)

        # Repetition penalty on previously generated speech tokens
        if rep_penalty != 1.0 and len(generated_ids) > 0:
            uniq = np.unique(generated_ids)
            vals = scores[uniq]
            scores[uniq] = np.where(vals < 0, vals * rep_penalty, vals / rep_penalty)

        # Never emit START_SPEECH_TOKEN again
        scores[START_SPEECH_TOKEN] = -1e9

        if temperature <= 0.05:
            return int(np.argmax(scores))

        scores = scores / temperature
        scores -= np.max(scores)
        probs = np.exp(scores)
        probs /= np.sum(probs)

        if 0.0 < top_p < 1.0:
            order = np.argsort(probs)[::-1]
            sorted_p = probs[order]
            cdf = np.cumsum(sorted_p)
            cutoff = int(np.searchsorted(cdf, top_p)) + 1
            keep = order[:max(1, cutoff)]
            kp = probs[keep]
            kp /= np.sum(kp)
            return int(np.random.choice(keep, p=kp))

        return int(np.random.choice(len(probs), p=probs))

    def generate(self, text):
        text = text.strip()
        if not text:
            return np.zeros((0,), dtype=np.float32)

        enc = self.tokenizer.encode(text)
        ids = list(enc.ids)
        if not ids:
            return np.zeros((0,), dtype=np.float32)

        input_ids = np.array([ids], dtype=np.int64)
        generated = [START_SPEECH_TOKEN]
        max_new_tokens = min(420, max(90, len(text) * 5))

        past_kv = {}
        attention_mask = None
        position_ids = None

        for step in range(max_new_tokens):
            inputs_embeds = self.embed_tokens.run(None, {"input_ids": input_ids})[0]
            if step == 0:
                inputs_embeds = np.concatenate((self.audio_features, inputs_embeds), axis=1)
                bsz, seq_len, _ = inputs_embeds.shape
                past_kv = {
                    name: np.zeros((bsz, heads, 0, dim), dtype=dtype)
                    for name, heads, dim, dtype in self.kv_specs
                }
                attention_mask = np.ones((bsz, seq_len), dtype=np.int64)
                position_ids = np.arange(seq_len, dtype=np.int64).reshape(1, -1)

            lm_in = {
                "inputs_embeds": inputs_embeds,
                "attention_mask": attention_mask,
                "position_ids": position_ids,
            }
            lm_in.update(past_kv)

            outs = self.language_model.run(None, lm_in)
            logits = outs[0][:, -1, :]
            present_kv = outs[1:]

            next_id = self._sample_next(logits, generated)
            if next_id == STOP_SPEECH_TOKEN:
                break
            generated.append(next_id)

            input_ids = np.array([[next_id]], dtype=np.int64)
            attention_mask = np.concatenate([attention_mask, np.ones((1, 1), dtype=np.int64)], axis=1)
            position_ids = position_ids[:, -1:] + 1
            for j, (name, _, _, _) in enumerate(self.kv_specs):
                past_kv[name] = present_kv[j]

        # Drop START_SPEECH_TOKEN and any out-of-range tokens, then append 3 silence tokens
        speech = [tok for tok in generated[1:] if 0 <= tok < START_SPEECH_TOKEN]
        if not speech:
            return np.zeros((0,), dtype=np.float32)

        speech_arr = np.array([speech], dtype=np.int64)
        silence = np.full((1, 3), SILENCE_TOKEN, dtype=np.int64)
        full_tokens = np.concatenate((self.audio_tokens, speech_arr, silence), axis=1)

        wav = self.conditional_decoder.run(
            None,
            {
                "speech_tokens": full_tokens,
                "speaker_embeddings": self.speaker_embeddings,
                "speaker_features": self.speaker_features,
            },
        )[0].reshape(-1).astype(np.float32)

        # Auto-trim reference prompt prefix if decoder returns prompt + generated waveform
        prompt_len = int(self.audio_tokens.shape[1])
        gen_len = int(speech_arr.shape[1] + silence.shape[1])
        expected_gen = gen_len * 960
        expected_full = (prompt_len + gen_len) * 960
        if abs(len(wav) - expected_full) < abs(len(wav) - expected_gen):
            wav = wav[prompt_len * 960 :]

        return wav


def main():
    base = os.path.dirname(os.path.abspath(__file__))
    ref_path = sys.argv[1] if len(sys.argv) > 1 else os.path.join(base, "fiora_voice.wav")
    model_dir = os.path.join(base, "kitsumate_onnx")

    try:
        engine = KitsuMateNanoONNX(model_dir, ref_path)
        _ = engine.generate("Hey.")  # Warm up ONNX INT8 kernels
        send({"ready": True, "sr": SAMPLE_RATE})
    except Exception as e:
        send({"ready": False, "error": f"{type(e).__name__}: {e}"})
        return

    idx = 0
    tmp_dir = tempfile.gettempdir()
    while True:
        line = sys.stdin.readline()
        if not line:
            break
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
            if req.get("cmd") == "quit":
                break
            text = (req.get("text") or "").strip()
            if not text:
                send({"ok": False, "error": "empty"})
                continue
            audio = engine.generate(text)
            if len(audio) == 0:
                send({"ok": False, "error": "empty_audio"})
                continue
            idx += 1
            out_path = os.path.join(tmp_dir, f"fiora_onnx_{os.getpid()}_{idx}.wav")
            _save_wav_pcm16(out_path, audio, SAMPLE_RATE)
            send({"ok": True, "path": out_path, "sr": SAMPLE_RATE})
        except Exception as e:
            send({"ok": False, "error": f"{type(e).__name__}: {e}"})


if __name__ == "__main__":
    main()
