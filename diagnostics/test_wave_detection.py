import sounddevice as sd
import numpy as np
import time

RATE = 48000
CARRIER = 19500.0 # 19.5 kHz: high enough to be completely inaudible, low enough for great transducer response
LEVEL = 0.15
DURATION = 4.0

wasapi_in = sd.WasapiSettings(exclusive=True)

frames = int(DURATION * RATE)
t = np.arange(frames) / RATE
out_sig = (LEVEL * np.sin(2 * np.pi * CARRIER * t)).astype(np.float32)

print(f"Recording {DURATION}s in WASAPI Exclusive mode at {CARRIER} Hz...")
rec = sd.playrec(out_sig, samplerate=RATE, device=(9, 8), channels=1, dtype='float32',
                 extra_settings=(wasapi_in, None))
sd.wait()
audio = rec[:, 0]

chunk_size = 2048
hop = 1024 # 50% overlap (~21ms step)
window = np.hanning(chunk_size)
freqs = np.fft.rfftfreq(chunk_size, 1/RATE)

carrier_bin = np.argmin(np.abs(freqs - CARRIER))
pos_band = (freqs >= CARRIER + 25) & (freqs <= CARRIER + 150)
neg_band = (freqs <= CARRIER - 25) & (freqs >= CARRIER - 150)

print(f"Carrier Bin: {carrier_bin} ({freqs[carrier_bin]:.1f} Hz)")
print(f"Positive Doppler: {freqs[pos_band][0]:.1f} - {freqs[pos_band][-1]:.1f} Hz")
print(f"Negative Doppler: {freqs[neg_band][0]:.1f} - {freqs[neg_band][-1]:.1f} Hz")
print("\n" + "="*70)
print(f"{'Time':>7} | {'Carrier':>9} | {'Pos Doppler':>12} | {'Neg Doppler':>12} | {'Ratio (+/-)':>12} | {'Motion'}")
print("="*70)

for start in range(int(0.2*RATE), len(audio) - chunk_size, hop * 4): # skip startup transient, print every ~85ms
    chunk = audio[start:start+chunk_size] * window
    spec = np.abs(np.fft.rfft(chunk))
    
    c_pwr = spec[carrier_bin]
    pos_pwr = np.mean(spec[pos_band])
    neg_pwr = np.mean(spec[neg_band])
    
    ratio = pos_pwr / (neg_pwr + 1e-9)
    status = "STILL"
    if pos_pwr > 0.05 and ratio > 1.8:
        status = ">> APPROACHING"
    elif neg_pwr > 0.05 and ratio < 0.55:
        status = "<< RECEDING"
        
    t_sec = start / RATE
    print(f"{t_sec:6.2f}s | {c_pwr:9.3f} | {pos_pwr:12.5f} | {neg_pwr:12.5f} | {ratio:12.2f} | {status}")
