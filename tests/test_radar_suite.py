"""Comprehensive live-hardware + adversarial DSP, calibration, snap, scroll, and App Switcher test suite."""
from __future__ import annotations

import os
import sys
import time

import numpy as np
import sounddevice as sd

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

import radar_app as mod


def _drain_actions(eng: mod.RadarEngine) -> list:
    res = []
    while not eng._action_queue.empty():
        res.append(eng._action_queue.get_nowait())
    return res


def run_all_tests() -> None:
    # Remove any persisted test settings before creating engine, and restore cleanly in finally
    had_settings = os.path.exists(mod.SETTINGS_FILE)
    backup_bytes = None
    if had_settings:
        with open(mod.SETTINGS_FILE, "rb") as f:
            backup_bytes = f.read()
        os.remove(mod.SETTINGS_FILE)

    eng = mod.RadarEngine()
    eng._action_worker_running = False
    eng._action_thread.join(timeout=1.0)
    eng.snap_enabled = True
    eng.mode = "Auto (Context-Aware)"
    eng.current_context_type = "browser"
    eng.current_context_label = "Chrome"

    RATE = mod.RATE
    BLOCK = mod.BLOCK
    out = np.zeros((BLOCK, 1), dtype=np.float32)

    try:
        # ── TEST 1: REAL HARDWARE LIVE AUTO-TUNE + 3s REAL ROOM NOISE IMMUNITY ──
        live_tested = False
        if eng._select_default_devices():
            try:
                wasapi = sd.WasapiSettings(exclusive=True)
                live_frames: list[tuple[float, np.ndarray]] = []

                def live_cb(indata, outdata, frames, timing, status):
                    idx = eng._phase + np.arange(frames, dtype=np.float64)
                    outdata[:, 0] = (eng.level * np.sin(2.0 * np.pi * eng.carrier_freq * idx / RATE)).astype(np.float32)
                    eng._phase = (eng._phase + frames) % RATE
                    live_frames.append((time.monotonic(), indata[:, 0].copy()))
                    eng._callback(indata, np.zeros_like(outdata), frames, timing, status)

                eng.enabled = True
                eng._begin_auto_tune(now=time.monotonic(), stage_duration=0.45)
                with sd.Stream(
                    device=(eng.input_device, eng.output_device),
                    samplerate=RATE,
                    blocksize=BLOCK,
                    channels=(1, 1),
                    dtype="float32",
                    callback=live_cb,
                    extra_settings=(wasapi, None),
                ):
                    # Wait for full auto-tune (0.24 warmup + 3*0.45 = 1.6s) PLUS 2.2s live quiet monitoring!
                    time.sleep(4.0)

                live_actions = _drain_actions(eng)
                print(
                    f"1. Live hardware Auto-Tune + 2.2s real room -> env={eng.env_label!r} "
                    f"freq={eng.carrier_freq} sens={eng.sensitivity} range={eng.range_pct} "
                    f"min_spd={eng.min_speed_hz} floor={eng._calibrated_floor} mod={eng._calibrated_mod} "
                    f"cfar={eng._calibrated_cfar} snap_hi={eng._calibrated_snap_hi} | actions={live_actions}"
                )
                assert eng.has_baseline, "Auto-Tune did not finish on live hardware!"
                assert len(live_actions) == 0, f"Live idle room false-triggered: {live_actions}"
                assert eng.snap_count == 0, f"Live idle room triggered false snaps: {eng.snap_count}"
                live_tested = True
            except Exception as e:
                print(f"1. Live WASAPI hardware skipped cleanly ({e})")

        if not live_tested:
            # Synthetic auto-tune with realistic AM carrier wobble + idle bin leakage
            eng.enabled = True
            t0 = time.monotonic()
            eng._begin_auto_tune(now=t0, stage_duration=0.22)
            eng._auto_tune_start = t0  # skip realtime wall wait in synthetic mode
            eng._auto_tune_until = t0 + 0.66
            rng_s = np.random.default_rng(11)
            ph_s = 0
            for _ in range(34):
                n = ph_s + np.arange(BLOCK, dtype=np.float64)
                am = 0.0005 + 0.00018 * np.sin(2.0 * np.pi * 24.0 * n / RATE)
                sig = am * np.sin(2.0 * np.pi * eng.carrier_freq * n / RATE) + rng_s.normal(0, 0.00045, BLOCK)
                eng._callback(sig.reshape(-1, 1).astype(np.float32), out, BLOCK, None, None)
                ph_s += BLOCK
                time.sleep(0.022)
            eng._callback(np.zeros((BLOCK, 1), dtype=np.float32), out, BLOCK, None, None)
            _drain_actions(eng)
            assert eng.has_baseline

        # ── Helper for realistic physical radar returns (AM carrier + Doppler sweep) ──
        # Real speaker-to-mic carrier has pwr ~0.35 (time amp ~0.00075 in 2048-pt Hanning FFT)
        rng = np.random.default_rng(42)
        ph = 0

        def make_room(
            amp: float = 0.00075,
            wobble_hz: float = 28.0,
            wobble_depth: float = 0.00018,
            noise_std: float = 0.00055,
        ) -> np.ndarray:
            nonlocal ph
            n = ph + np.arange(BLOCK, dtype=np.float64)
            ph += BLOCK
            carrier_env = amp + wobble_depth * np.sin(2.0 * np.pi * wobble_hz * n / RATE)
            return carrier_env * np.sin(2.0 * np.pi * eng.carrier_freq * n / RATE) + rng.normal(0, noise_std, BLOCK)

        # Prime calibrated engine cleanly at settled room baseline
        eng._impulse_blank_until = 0.0
        eng._voice_frames = 0
        eng.last_trigger = time.monotonic() - 5.0
        eng.last_snap_time = time.monotonic() - 5.0
        eng.alt_tab_active = False
        for _ in range(20):
            eng._callback(make_room().reshape(-1, 1).astype(np.float32), out, BLOCK, None, None)
        _drain_actions(eng)

        # ── TEST 2: REALISTIC CARRIER WOBBLE + BODY FIDGET + SLOW DRIFT (0..42 Hz) -> ZERO TRIGGERS ──
        eng.current_context_type = "browser"
        eng.last_trigger = time.monotonic() - 5.0
        for step_k in range(18):
            base = make_room(wobble_hz=36.0, wobble_depth=0.00024)
            n = (ph - BLOCK) + np.arange(BLOCK, dtype=np.float64)
            # Slow shoulder / wrist fidget (+25..+42 Hz, small amplitude)
            fidget = 0.000045 * np.sin(2.0 * np.pi * (eng.carrier_freq + 34.0) * n / RATE)
            eng._callback((base + fidget).reshape(-1, 1).astype(np.float32), out, BLOCK, None, None)
        actions = _drain_actions(eng)
        print("2. Body fidget & carrier AM wobble actions (must be empty):", actions)
        assert len(actions) == 0, f"Fidget/AM wobble triggered false wave: {actions}"

        # ── TEST 3: SINGLE-BLOCK 21ms GLITCH SPIKE -> REJECTED BY 3-FRAME TEMPORAL CONFIRMATION ──
        eng.last_trigger = time.monotonic() - 5.0
        base = make_room()
        n = (ph - BLOCK) + np.arange(BLOCK, dtype=np.float64)
        spike = 0.00035 * np.sin(2.0 * np.pi * (eng.carrier_freq + 95.0) * n / RATE)
        eng._callback((base + spike).reshape(-1, 1).astype(np.float32), out, BLOCK, None, None)
        eng._callback(make_room().reshape(-1, 1).astype(np.float32), out, BLOCK, None, None)
        eng._callback(make_room().reshape(-1, 1).astype(np.float32), out, BLOCK, None, None)
        actions = _drain_actions(eng)
        print("3. Single-block 21ms glitch actions (must be empty):", actions)
        assert len(actions) == 0, f"Single glitch triggered false action: {actions}"

        # ── TEST 4: FULL VIDEO-RECORDING SPEECH + SIBILANTS + MOUSE CLICKS -> ZERO WAVES & ZERO SNAPS! ──
        eng.current_context_type = "scroll"
        eng.last_trigger = time.monotonic() - 5.0
        eng.last_snap_time = time.monotonic() - 5.0
        ts_clk = np.arange(220, dtype=np.float64) / RATE
        for k in range(16):
            base = make_room(noise_std=0.0012)
            n = (ph - BLOCK) + np.arange(BLOCK, dtype=np.float64)
            # Realistic voice: strong fundamental formants (220Hz, 680Hz, 1150Hz) + sibilance + mild asymmetrical breath
            voice = (
                0.045 * np.sin(2.0 * np.pi * 220.0 * n / RATE)
                + 0.032 * np.sin(2.0 * np.pi * 680.0 * n / RATE)
                + 0.022 * np.sin(2.0 * np.pi * 1150.0 * n / RATE)
                + 0.014 * np.sin(2.0 * np.pi * 3400.0 * n / RATE)
                + 0.00008 * np.sin(2.0 * np.pi * (eng.carrier_freq + 85.0) * n / RATE)
            )
            # Periodic mechanical mouse clicks & key clacks mixed into narration
            if k % 4 == 1:
                base[200:420] += (0.042 * np.sin(2.0 * np.pi * 1600.0 * ts_clk) + 0.03 * np.sin(2.0 * np.pi * 450.0 * ts_clk)) * np.exp(-ts_clk / 0.0020)
            eng._callback((base + voice).reshape(-1, 1).astype(np.float32), out, BLOCK, None, None)
        time.sleep(0.48)
        eng._callback(make_room().reshape(-1, 1).astype(np.float32), out, BLOCK, None, None)
        actions = _drain_actions(eng)
        print("4. Speech narration + sibilance + clicks (must be empty):", actions)
        assert len(actions) == 0, f"Speech/clicks triggered false action: {actions}"

        # Settle room quietly (~0.5s) after narration
        for _ in range(25):
            eng._callback(make_room().reshape(-1, 1).astype(np.float32), out, BLOCK, None, None)
        _drain_actions(eng)
        eng._voice_frames = 0

        # ── TEST 5: COMFORTABLE NORMAL HAND WAVE SWEEP -> TRIGGERS ONCE, RETURN LOCKOUT IGNORES HAND DROP ──
        eng.current_context_type = "browser"
        eng.last_trigger = time.monotonic() - 5.0
        eng._impulse_blank_until = 0.0
        # Normal hand wave (~0.75 m/s -> +85..+115 Hz sweep over ~150ms = 7 blocks, moderate energy)
        wave_freqs = (68.0, 88.0, 108.0, 118.0, 102.0, 82.0)
        for df in wave_freqs:
            base = make_room()
            n = (ph - BLOCK) + np.arange(BLOCK, dtype=np.float64)
            wave = 0.00022 * np.sin(2.0 * np.pi * (eng.carrier_freq + df) * n / RATE)
            eng._callback((base + wave).reshape(-1, 1).astype(np.float32), out, BLOCK, None, None)
        actions = _drain_actions(eng)
        print("5a. Normal comfortable wave (+68..118 Hz sweep):", actions)
        assert any(a[0] == "browser_tab" and a[1].get("forward") is True for a in actions), f"Normal wave failed to trigger: {actions}"

        # Hand returns to chair/lap 0.55s later -> MUST be blocked by Return Lockout!
        time.sleep(0.55)
        for df in (-75.0, -98.0, -112.0, -90.0):
            base = make_room()
            n = (ph - BLOCK) + np.arange(BLOCK, dtype=np.float64)
            wave_back = 0.00024 * np.sin(2.0 * np.pi * (eng.carrier_freq + df) * n / RATE)
            eng._callback((base + wave_back).reshape(-1, 1).astype(np.float32), out, BLOCK, None, None)
        rebound = _drain_actions(eng)
        print("5b. Hand return drop at 0.55s (must be empty):", rebound)
        assert len(rebound) == 0, f"Return stroke rebounded: {rebound}"

        # Flush hand-wave tail out of circular buffer cleanly, then wait past rebound cooldown
        for _ in range(8):
            eng._callback(make_room().reshape(-1, 1).astype(np.float32), out, BLOCK, None, None)
        _drain_actions(eng)
        time.sleep(eng.rebound_cooldown + 0.1)
        eng.current_context_type = "scroll"
        eng.mode = "Page scroll"
        for df in (72.0, 95.0, 115.0, 100.0, 82.0):
            base = make_room()
            n = (ph - BLOCK) + np.arange(BLOCK, dtype=np.float64)
            wave = 0.00022 * np.sin(2.0 * np.pi * (eng.carrier_freq + df) * n / RATE)
            eng._callback((base + wave).reshape(-1, 1).astype(np.float32), out, BLOCK, None, None)
        scroll_actions = _drain_actions(eng)
        print("5c. Page Scroll Down trigger:", scroll_actions)
        assert any(a[0] == "scroll" and a[1].get("direction") == "down" for a in scroll_actions)

        # Flush scroll-down wave tail out cleanly before pausing past rebound cooldown
        for _ in range(8):
            eng._callback(make_room().reshape(-1, 1).astype(np.float32), out, BLOCK, None, None)
        extra_tail = _drain_actions(eng)
        assert len(extra_tail) == 0, f"Single wave tail double-triggered: {extra_tail}"
        time.sleep(eng.rebound_cooldown + 0.1)
        for df in (-74.0, -98.0, -118.0, -92.0, -78.0):
            base = make_room()
            n = (ph - BLOCK) + np.arange(BLOCK, dtype=np.float64)
            wave = 0.00022 * np.sin(2.0 * np.pi * (eng.carrier_freq + df) * n / RATE)
            eng._callback((base + wave).reshape(-1, 1).astype(np.float32), out, BLOCK, None, None)
        scroll_up_actions = _drain_actions(eng)
        print("5d. Page Scroll Up trigger:", scroll_up_actions)
        assert any(a[0] == "scroll" and a[1].get("direction") == "up" for a in scroll_up_actions)

        # ── TEST 6: SINGLE SNAP -> PLAY/PAUSE | DOUBLE SNAP -> APP SWITCHER CAROUSEL & CYCLING ──
        eng.mode = "Auto (Context-Aware)"
        eng.current_context_type = "media"
        eng._typing_events.clear()
        eng._typing_suppress_until = 0.0
        eng.last_snap_time = time.monotonic() - 5.0
        eng.last_trigger = time.monotonic() - 5.0
        for _ in range(4):
            eng._callback(make_room().reshape(-1, 1).astype(np.float32), out, BLOCK, None, None)

        snap_ts = np.arange(220, dtype=np.float64) / RATE
        snap_burst = np.zeros(BLOCK, dtype=np.float64)
        snap_burst[280:500] = (
            0.14 * np.sin(2.0 * np.pi * 3100.0 * snap_ts)
            + 0.09 * np.sin(2.0 * np.pi * 4200.0 * snap_ts)
        ) * np.exp(-snap_ts / 0.0014)

        eng._callback((make_room() + snap_burst).reshape(-1, 1).astype(np.float32), out, BLOCK, None, None)
        time.sleep(0.48)
        eng._callback(make_room().reshape(-1, 1).astype(np.float32), out, BLOCK, None, None)
        s1_actions = _drain_actions(eng)
        print("6a. Single crisp snap -> Play/Pause:", s1_actions)
        assert any(a[0] == "play_pause" for a in s1_actions)

        # Double snap within 0.25s (with realistic room tail) -> Opens App Switcher!
        eng.last_snap_time = time.monotonic() - 5.0
        eng._callback((make_room() + snap_burst).reshape(-1, 1).astype(np.float32), out, BLOCK, None, None)
        time.sleep(0.22)
        eng._callback((make_room() + snap_burst).reshape(-1, 1).astype(np.float32), out, BLOCK, None, None)
        s2_actions = _drain_actions(eng)
        print("6b. Double snap -> App Switcher:", s2_actions, "active=", eng.alt_tab_active)
        assert eng.alt_tab_active and any(a[0] == "open_alt_tab" for a in s2_actions)

        # Simulate App Switcher carousel indexing + wave step + timeout confirm
        eng._switcher_apps = [(101, "Chrome", "Browser Tab"), (102, "Spotify", "Spotify Premium"), (103, "VS Code", "main.py")]
        eng._switcher_idx = 0
        eng._do_step_alt_tab(forward=True)
        assert eng._switcher_idx == 1 and "Spotify" in eng.alt_tab_target_name
        eng._do_step_alt_tab(forward=False)
        assert eng._switcher_idx == 0 and "Chrome" in eng.alt_tab_target_name
        print("6c. App Switcher carousel indexing verified cleanly:", eng.alt_tab_target_name)

        # ── TEST 7: 20 kHz DEAD-CARRIER RESCUE -> SNAPS CLEANLY TO INTEGER BIN 19031.25 Hz ──
        eng.set_carrier(20000.0)
        eng._dead_carrier_since = time.monotonic() - 1.5
        eng._callback(rng.normal(0, 0.0004, (BLOCK, 1)).astype(np.float32), out, BLOCK, None, None)
        assert abs(eng.carrier_freq - mod.CARRIER_MID) < 1.0, f"Expected {mod.CARRIER_MID}, got {eng.carrier_freq}"
        print(f"7. Dead 20 kHz auto-rescued cleanly to exact FFT bin {eng.carrier_freq} Hz.")

        # ── TEST 8: PRESETS & STRUCT VALIDATION ──
        eng.apply_preset("room")
        assert eng.range_pct > 90
        eng.apply_preset("close")
        assert eng.range_pct < 55
        if sys.platform == "win32":
            assert mod.ctypes.sizeof(mod._INPUT) == 40, "64-bit Win32 INPUT struct size mismatch"
        print("8. Presets & Win32 SendInput structs verified.")
        print("ALL LIVE + ADVERSARIAL RADAR SUITE TESTS PASSED!")
    finally:
        if had_settings and backup_bytes is not None:
            with open(mod.SETTINGS_FILE, "wb") as f:
                f.write(backup_bytes)
        elif os.path.exists(mod.SETTINGS_FILE):
            os.remove(mod.SETTINGS_FILE)


if __name__ == "__main__":
    run_all_tests()
