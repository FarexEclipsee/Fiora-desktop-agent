import glob
import os
import subprocess
import imageio_ffmpeg
import sounddevice as sd
from pocket_tts import TTSModel, export_model_state

# Finds Strategy.mp3 / .m4a / .wav automatically in your Mobile Devices folder
matches = glob.glob(r"C:\Users\farex\Downloads\Mobile Devices\Strategy.*")
if not matches:
    raise FileNotFoundError("Couldn't find Strategy.* in Downloads\\Mobile Devices")

src = matches[0]
print(f"Found: {src}")

# Grab a 10-second clip starting at 0:15 (adjust START_SEC if the intro is still instrumental)
START_SEC = "15"
DURATION_SEC = "10"

ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
subprocess.run(
    [ffmpeg, "-y", "-ss", START_SEC, "-t", DURATION_SEC, "-i", src, "-ac", "1", "-ar", "24000", "fiora_voice.wav"],
    check=True,
)
print("Saved trimmed clip -> fiora_voice.wav")

print("Cloning voice with Pocket TTS...")
model = TTSModel.load_model()
state = model.get_state_for_audio_prompt("fiora_voice.wav")
export_model_state(state, "fiora_voice.safetensors")
print("Saved fast voice state -> fiora_voice.safetensors")

print("Playing test preview...")
audio = model.generate_audio(state, "Hey Farex, what's up? Testing out my new voice right now.").detach().cpu().numpy()
sd.play(audio, model.sample_rate)
sd.wait()