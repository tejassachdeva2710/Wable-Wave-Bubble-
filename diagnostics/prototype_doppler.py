import sounddevice as sd
import numpy as np
import time

RATE = 48000
BLOCK = 1024
CARRIER = 19500.0
LEVEL = 0.15

class DopplerDetector:
    def __init__(self, rate=48000, carrier=19500.0, block_size=1024):
        self.rate = rate
        self.carrier = carrier
        self.block_size = block_size
        self.window_size = 2048
        self.buffer = np.zeros(self.window_size, dtype=np.float32)
        self.window = np.hanning(self.window_size)
        self.freqs = np.fft.rfftfreq(self.window_size, 1 / self.rate)
        
        self.carrier_bin = np.argmin(np.abs(self.freqs - self.carrier))
        self.pos_bins = (self.freqs >= self.carrier + 25) & (self.freqs <= self.carrier + 140)
        self.neg_bins = (self.freqs <= self.carrier - 25) & (self.freqs >= self.carrier - 140)
        
        self.pos_noise = 0.01
        self.neg_noise = 0.01
        self.alpha = 0.05
        
        self.last_trigger = 0.0
        self.cooldown = 0.5
        
    def process_block(self, new_samples):
        # Roll buffer and add new block (hop = 1024, window = 2048)
        self.buffer = np.roll(self.buffer, -len(new_samples))
        self.buffer[-len(new_samples):] = new_samples
        
        # FFT
        spec = np.abs(np.fft.rfft(self.buffer * self.window))
        
        carrier_pwr = spec[self.carrier_bin]
        pos_pwr = float(np.mean(spec[self.pos_bins]))
        neg_pwr = float(np.mean(spec[self.neg_bins]))
        
        # Adaptive noise floor update (only when quiet)
        if pos_pwr < self.pos_noise * 2.0:
            self.pos_noise = (1 - self.alpha) * self.pos_noise + self.alpha * pos_pwr
        if neg_pwr < self.neg_noise * 2.0:
            self.neg_noise = (1 - self.alpha) * self.neg_noise + self.alpha * neg_pwr
            
        pos_snr = pos_pwr / (self.pos_noise + 1e-9)
        neg_snr = neg_pwr / (self.neg_noise + 1e-9)
        
        event = None
        now = time.monotonic()
        if now - self.last_trigger > self.cooldown:
            if pos_snr > 2.5 and pos_pwr > 0.025:
                event = "WAVE_TOWARD (Next Tab)"
                self.last_trigger = now
            elif neg_snr > 2.5 and neg_pwr > 0.025:
                event = "WAVE_AWAY (Prev Tab)"
                self.last_trigger = now
                
        return {
            "carrier": carrier_pwr,
            "pos_pwr": pos_pwr,
            "neg_pwr": neg_pwr,
            "pos_snr": pos_snr,
            "neg_snr": neg_snr,
            "event": event
        }

print("Prototype initialized successfully.")
