import sounddevice as sd
import numpy as np
import sys

RATE = 48000
FREQS = [15000, 17000, 18000, 19000, 19500, 20000, 21000]

print("=== ACOUSTIC PATH TEST ===")
in_dev = 9 # WASAPI Mic Array
out_dev = 8 # WASAPI Speakers

print(f"Using Input Device {in_dev}, Output Device {out_dev} at {RATE} Hz")

def record_and_play(carrier_freq=0, duration=0.8, level=0.15):
    frames = int(duration * RATE)
    t = np.arange(frames) / RATE
    if carrier_freq > 0:
        sig = (level * np.sin(2 * np.pi * carrier_freq * t)).astype(np.float32)
    else:
        sig = np.zeros(frames, dtype=np.float32)
    
    rec = sd.playrec(sig, samplerate=RATE, device=(in_dev, out_dev), channels=1, dtype='float32')
    sd.wait()
    return rec[:, 0]

try:
    print("Measuring ambient noise (no tone)...")
    ambient = record_and_play(0, duration=0.8)
    rms_ambient = np.sqrt(np.mean(ambient**2))
    print(f"Ambient RMS: {rms_ambient:.6f} ({20*np.log10(max(rms_ambient, 1e-7)):.1f} dBFS)\n")

    print(f"{'Freq (Hz)':>10} | {'Mic RMS':>10} | {'Carrier Pwr':>12} | {'Noise Pwr':>10} | {'SNR (dB)':>9} | {'Detected'}")
    print("-" * 70)

    for f in FREQS:
        audio = record_and_play(f, duration=0.8, level=0.15)
        # Skip transient at beginning
        steady = audio[int(0.15 * RATE):]
        rms = np.sqrt(np.mean(steady**2))
        
        # FFT analysis
        n_samples = len(steady)
        window = np.hanning(n_samples)
        fft = np.abs(np.fft.rfft(steady * window))
        freqs = np.fft.rfftfreq(n_samples, 1/RATE)
        
        bin_idx = np.argmin(np.abs(freqs - f))
        # Search small window around carrier (+- 20 Hz)
        carrier_window = (np.abs(freqs - f) <= 20)
        carrier_power = np.max(fft[carrier_window]) if np.any(carrier_window) else 1e-10
        
        # Noise floor (+- 500 Hz excluding +- 50 Hz)
        noise_mask = (np.abs(freqs - f) > 50) & (np.abs(freqs - f) < 500)
        noise_power = np.median(fft[noise_mask]) if np.any(noise_mask) else 1e-10
        
        snr_db = 20 * np.log10(max(carrier_power, 1e-10) / max(noise_power, 1e-10))
        detected = "YES" if snr_db > 12.0 else "NO"
        
        print(f"{f:>10d} | {rms:>10.6f} | {carrier_power:>12.2f} | {noise_power:>10.2f} | {snr_db:>8.1f} dB | {detected}")

except Exception as e:
    print(f"Error during test: {e}", file=sys.stderr)
