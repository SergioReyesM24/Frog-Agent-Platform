"""Local Spanish neural narration. No voice cloning or remote synthesis APIs."""
import hashlib
import json
import wave
from pathlib import Path
from urllib.request import urlretrieve

from piper import PiperVoice, SynthesisConfig

root = Path(__file__).resolve().parents[1]
models = root / '.cache' / 'voices'
audio = root / 'public' / 'audio'
models.mkdir(parents=True, exist_ok=True)
audio.mkdir(parents=True, exist_ok=True)
name = 'es_ES-davefx-medium'
base = 'https://huggingface.co/rhasspy/piper-voices/resolve/main/es/es_ES/davefx/medium/'
for filename in (name + '.onnx', name + '.onnx.json', 'MODEL_CARD'):
    target = models / (name + '.MODEL_CARD' if filename == 'MODEL_CARD' else filename)
    if not target.exists():
        urlretrieve(base + filename, target)

voice = PiperVoice.load(str(models / (name + '.onnx')))
phonemes = ''.join(p for sentence in voice.phonemize('pul rikuésts') for p in sentence)
if 'rikwˈests' not in phonemes:
    raise RuntimeError('El motor no produce la pronunciación prevista para pull requests')
narration = json.loads((root / 'src' / 'narration.json').read_text(encoding='utf-8'))
lines = [cue['text'] for cue in narration]
windows = [cue['durationInFrames'] / 30 for cue in narration]
manifest = []
for index, (line, window) in enumerate(zip(lines, windows), 1):
    target = audio / f'voice-{index}.wav'
    scale = 1.0
    for attempt in range(3):
        with wave.open(str(target), 'wb') as out:
            voice.synthesize_wav(line, out, syn_config=SynthesisConfig(
                speaker_id=0, length_scale=scale, noise_scale=.6,
                noise_w_scale=.75, volume=.8))
        with wave.open(str(target), 'rb') as recorded:
            seconds = recorded.getnframes() / recorded.getframerate()
        if seconds <= window:
            break
        scale *= (window - .15) / seconds
    if seconds > window:
        raise RuntimeError(f'Scene {index}: {seconds:.3f}s exceeds {window:.3f}s')
    manifest.append(dict(scene=index, voice='Piper davefx (es-ES)',
                         lengthScale=scale, seconds=round(seconds, 3), window=window,
                         spokenText=line))
    print(f'Scene {index}: {seconds:.3f}s, length scale {scale:.3f}', flush=True)

manifest_path = audio / 'voice-manifest.json'
manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
# A separate audition file lets the user judge the new voice without the video mix.
(root.parent / 'output' / 'muestra-voz-masculina.wav').write_bytes((audio / 'voice-1.wav').read_bytes())
(root.parent / 'output' / 'muestra-narrativa-v4.wav').write_bytes((audio / 'voice-3.wav').read_bytes())
model_hash = hashlib.sha256((models / (name + '.onnx')).read_bytes()).hexdigest()
(audio / 'voice-model.json').write_text(json.dumps(dict(
    model=name, speaker='davefx', speakerId=0, sha256=model_hash,
    source=base, pronunciationPhonemes=phonemes,
    license='Dataset: CC0; see VOICE-LICENSE.md',
), indent=2), encoding='utf-8')
