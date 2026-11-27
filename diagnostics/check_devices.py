import sounddevice as sd

print("Default devices:", sd.default.device)

ins = []
outs = []
for i, d in enumerate(sd.query_devices()):
    name = f"{i} · {sd.query_hostapis(d['hostapi'])['name']} · {d['name']}"
    if d['max_input_channels'] > 0:
        try:
            sd.check_input_settings(device=i, samplerate=48000, channels=1)
            ins.append([name, i])
        except Exception as e:
            pass
    if d['max_output_channels'] > 0:
        try:
            sd.check_output_settings(device=i, samplerate=48000, channels=1)
            outs.append([name, i])
        except Exception as e:
            pass

print("\n--- Valid Inputs ---")
for x in ins:
    print(x)

print("\n--- Valid Outputs ---")
for x in outs:
    print(x)

# Check what _select_default_devices picks
in_dev = next(
    (i for name, i in ins if 'Microphone' in name and 'WASAPI' in name),
    next((i for name, i in ins if 'WASAPI' in name), ins[0][1])
)
out_dev = next(
    (i for name, i in outs if 'Speakers' in name and 'WASAPI' in name),
    next((i for name, i in outs if 'WASAPI' in name), outs[0][1])
)

print(f"\nSelected: In={in_dev}, Out={out_dev}")

# Now test opening stream
wasapi_in = sd.WasapiSettings(exclusive=True)
try:
    with sd.Stream(device=(in_dev, out_dev), samplerate=48000, blocksize=1024, channels=(1, 1),
                   dtype='float32', extra_settings=(wasapi_in, None)) as s:
        print("Exclusive Stream opened successfully!")
except Exception as e:
    print("Exclusive failed:", e)
    try:
        with sd.Stream(device=(in_dev, out_dev), samplerate=48000, blocksize=1024, channels=(1, 1),
                       dtype='float32') as s2:
            print("Shared Stream opened successfully!")
    except Exception as e2:
        print("Shared failed:", e2)
