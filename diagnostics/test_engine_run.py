import sys
sys.path.insert(0, r'C:\Users\Tejas Sachdeva\Documents\Codex\2026-11-24\acoustic-doppler-radar-control-your-pc')
from radar_app import RadarEngine
import time

print('Testing RadarEngine initialization...')
e = RadarEngine()
ins, outs = e.devices()
print(f'Found {len(ins)} inputs and {len(outs)} outputs.')
print('Starting engine...')
e.start()
print('Running for 2.0s...')
time.sleep(2.0)
st = e._latest
print(f"Engine enabled: {st['enabled']}, Carrier SNR: {st['carrier_snr_db']} dB, Mic RMS: {st['mic_rms_db']} dBFS, Carrier Detected: {st['carrier_detected']}")
print(f"Pos SNR: {st['pos_snr']}, Neg SNR: {st['neg_snr']}, Threshold: {st['threshold_snr']}")
e.stop()
print('Engine stopped cleanly.')
