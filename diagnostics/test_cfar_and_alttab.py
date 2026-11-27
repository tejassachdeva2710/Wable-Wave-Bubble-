import sounddevice as sd
import numpy as np
import time

RATE = 48000
CARRIER = 19500.0
BLOCK = 1024
window_size = 2048
window = np.hanning(window_size)
freqs = np.fft.rfftfreq(window_size, 1.0/RATE)

carrier_bin = np.argmin(np.abs(freqs - CARRIER))
pos_band = (freqs >= CARRIER + 25) & (freqs <= CARRIER + 135)
neg_band = (freqs <= CARRIER - 25) & (freqs >= CARRIER - 135)
out_band = ((freqs >= CARRIER + 220) & (freqs <= CARRIER + 600)) | ((freqs <= CARRIER - 220) & (freqs >= CARRIER - 600))

wasapi_in = sd.WasapiSettings(exclusive=True)

print("Testing 3 seconds of CFAR noise baseline with simulated silence...")
# Play tone and record 2 seconds
t = np.arange(int(2.5 * RATE)) / RATE
out_sig = (0.14 * np.sin(2 * np.pi * CARRIER * t)).astype(np.float32)

rec = sd.playrec(out_sig, samplerate=RATE, device=(9, 8), channels=1, dtype='float32',
                 extra_settings=(wasapi_in, None))
sd.wait()
audio = rec[:, 0]

print(f"{'Time':>6} | {'Pos':>8} | {'Neg':>8} | {'Ref(Noise)':>10} | {'Pos CFAR':>9} | {'Neg CFAR':>9} | {'Contrast (+/-)'}")
print("-" * 75)

for start in range(int(0.2*RATE), len(audio) - window_size, BLOCK):
    chunk = audio[start:start+window_size] * window
    spec = np.abs(np.fft.rfft(chunk))
    
    pos = float(np.mean(spec[pos_band]))
    neg = float(np.mean(spec[neg_band]))
    ref = float(np.median(spec[out_band]))
    
    pos_cfar = pos / (ref + 1e-7)
    neg_cfar = neg / (ref + 1e-7)
    contrast = pos / (neg + 1e-7)
    
    t_sec = start / RATE
    print(f"{t_sec:5.2f}s | {pos:8.4f} | {neg:8.4f} | {ref:10.4f} | {pos_cfar:9.2f} | {neg_cfar:9.2f} | {contrast:10.2f}")
