import sounddevice as sd
import numpy as np
import time

RATE = 48000
CARRIER = 20000.0
LEVEL = 0.15
DURATION = 4.0 # 4 seconds

print(f"Testing carrier tone at {CARRIER} Hz for {DURATION}s...")
frames = int(DURATION * RATE)
t = np.arange(frames) / RATE
out_sig = (LEVEL * np.sin(2 * np.pi * CARRIER * t)).astype(np.float32)

rec = sd.playrec(out_sig, samplerate=RATE, device=(9, 8), channels=1, dtype='float32')
sd.wait()
audio = rec[:, 0]

# Analyze in chunks of 2048 samples (approx 43ms window)
chunk_size = 2048
hop = 512
window = np.hanning(chunk_size)
freqs = np.fft.rfftfreq(chunk_size, 1/RATE)

carrier_bin = np.argmin(np.abs(freqs - CARRIER))
pos_band = (freqs >= CARRIER + 20) & (freqs <= CARRIER + 150)
neg_band = (freqs <= CARRIER - 20) & (freqs >= CARRIER - 150)

print(f"\nCarrier bin: {carrier_bin} ({freqs[carrier_bin]:.1f} Hz)")
print(f"Pos Doppler bins: {np.sum(pos_band)} bins ({freqs[pos_band][0]:.1f} to {freqs[pos_band][-1]:.1f} Hz)")
print(f"Neg Doppler bins: {np.sum(neg_band)} bins ({freqs[neg_band][0]:.1f} to {freqs[neg_band][-1]:.1f} Hz)")

print("\nTime (s) | Carrier Pwr | Pos Sideband | Neg Sideband | Ratio (+/-)")
print("-" * 65)

for start in range(0, len(audio) - chunk_size, hop * 4): # print every ~170ms
    chunk = audio[start:start+chunk_size] * window
    spec = np.abs(np.fft.rfft(chunk))
    
    c_pwr = spec[carrier_bin]
    pos_pwr = np.mean(spec[pos_band])
    neg_pwr = np.mean(spec[neg_band])
    
    ratio = pos_pwr / (neg_pwr + 1e-10)
    t_sec = start / RATE
    print(f"{t_sec:7.2f}s | {c_pwr:11.2f} | {pos_pwr:12.4f} | {neg_pwr:12.4f} | {ratio:10.2f}")
