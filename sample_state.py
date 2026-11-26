import urllib.request
import json
import time

for _ in range(12):
    try:
        req = urllib.request.urlopen('http://127.0.0.1:8421/api/state')
        st = json.loads(req.read())
        print(f"Pos SNR: {st['pos_snr']:5.2f} | Neg SNR: {st['neg_snr']:5.2f} | Pos CFAR: {st['pos_cfar']:5.2f} | Neg CFAR: {st['neg_cfar']:5.2f} | Mode: {st['mode']} | Last: {st['last_action']}")
    except Exception as e:
        print('Error:', e)
    time.sleep(0.25)
