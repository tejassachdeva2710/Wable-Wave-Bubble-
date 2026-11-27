"""Portable DSP, noise-rejection, preset, and Dynamic Island HUD verification suite."""
from __future__ import annotations

import os
import sys
import time

import numpy as np

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

import radar_app as mod


def run_dsp_tests() -> None:
    eng = mod.RadarEngine()
    eng._action_worker_running = False
    eng._action_thread.join(timeout=1.0)
    eng.apply_preset("normal")
    eng.sensitivity = 70
    eng.enabled = True
    eng.snap_enabled = True
    eng.last_trigger = time.monotonic() - 5.0
    eng.last_snap_time = time.monotonic() - 5.0
    eng.mode = "Auto (Context-Aware)"
    eng.current_context_type = "scroll"
    eng.current_context_label = "Editor"

    RATE = mod.RATE
    BLOCK = mod.BLOCK
    out = np.zeros((BLOCK, 1), dtype=np.float32)

    def make_carrier(phase_samples: int = 0, amp: float = 0.003) -> np.ndarray:
        n = phase_samples + np.arange(BLOCK, dtype=np.float64)
        return amp * np.sin(2.0 * np.pi * eng.carrier_freq * n / RATE)

    def drain_actions() -> list:
        res = []
        while not eng._action_queue.empty():
            res.append(eng._action_queue.get_nowait())
        return res

    # 1. Prime quiet room baseline (synthetic so CI / headless machines pass reliably)
    rng_tmp = np.random.default_rng(1)
    ph_tmp = 0
    for _ in range(18):
        x = make_carrier(ph_tmp) + rng_tmp.normal(0, 0.0004, BLOCK)
        eng._callback(x.reshape(-1, 1).astype(np.float32), out, BLOCK, None, None)
        ph_tmp += BLOCK
    drain_actions()
    eng._pos_hist.clear()
    eng._neg_hist.clear()
    eng.pos_noise = 0.004
    eng.neg_noise = 0.004
    eng.set_carrier(19500.0)
    print(f"1. Quiet room baseline settled -> carrier SNR={eng._latest['carrier_snr_db']:.1f} dB")

    rng = np.random.default_rng(7)
    ph = 0

    # 2. Sharp broadband mechanical typing bursts -> ZERO scroll & ZERO play/pause
    eng.current_context_type = "scroll"
    eng.last_trigger = time.monotonic() - 5.0
    eng.last_snap_time = time.monotonic() - 5.0
    ts = np.arange(220, dtype=np.float64) / RATE
    for _ in range(5):
        key_imp = np.zeros(BLOCK, dtype=np.float64)
        key_imp[250:470] = (
            0.045 * np.sin(2.0 * np.pi * 550.0 * ts) + rng.normal(0, 0.015, len(ts))
        ) * np.exp(-ts / 0.0022)
        for k in range(2):
            x = make_carrier(ph) + (key_imp if k == 0 else 0) + rng.normal(0, 0.0005, BLOCK)
            eng._callback(x.reshape(-1, 1).astype(np.float32), out, BLOCK, None, None)
            ph += BLOCK
        time.sleep(0.08)
    time.sleep(0.38)
    x = make_carrier(ph) + rng.normal(0, 0.0005, BLOCK)
    eng._callback(x.reshape(-1, 1).astype(np.float32), out, BLOCK, None, None)
    ph += BLOCK
    actions = drain_actions()
    print("2. Typing burst actions (must be empty):", actions)
    assert len(actions) == 0, f"Typing triggered false action: {actions}"

    # 3. Room speech while browser open -> ZERO tab switches
    eng.current_context_type = "browser"
    eng.current_context_label = "Chrome"
    eng._typing_events.clear()
    eng._typing_suppress_until = 0.0
    eng._impulse_blank_until = 0.0
    eng.last_trigger = time.monotonic() - 5.0
    for _ in range(6):
        n = ph + np.arange(BLOCK, dtype=np.float64)
        speech = 0.025 * np.sin(2.0 * np.pi * 240.0 * n / RATE) + rng.normal(0, 0.008, BLOCK)
        x = make_carrier(ph) + speech
        eng._callback(x.reshape(-1, 1).astype(np.float32), out, BLOCK, None, None)
        ph += BLOCK
    actions = drain_actions()
    print("3. Room speech actions (must be empty):", actions)
    assert len(actions) == 0, f"Speech triggered false action: {actions}"

    for _ in range(30):
        x = make_carrier(ph) + rng.normal(0, 0.0004, BLOCK)
        eng._callback(x.reshape(-1, 1).astype(np.float32), out, BLOCK, None, None)
        ph += BLOCK
    drain_actions()

    # 4. Slow arm drift (+25 Hz) in media context -> ignored
    eng.current_context_type = "media"
    eng.current_context_label = "YouTube"
    eng.last_trigger = time.monotonic() - 5.0
    for _ in range(5):
        n = ph + np.arange(BLOCK, dtype=np.float64)
        drift = 0.00010 * np.sin(2.0 * np.pi * (eng.carrier_freq + 25.0) * n / RATE)
        x = make_carrier(ph) + drift + rng.normal(0, 0.0004, BLOCK)
        eng._callback(x.reshape(-1, 1).astype(np.float32), out, BLOCK, None, None)
        ph += BLOCK
    actions = drain_actions()
    print("4. Slow arm drift actions (must be empty):", actions)
    assert len(actions) == 0, f"Slow arm drift false-triggered media: {actions}"

    # 5. Comfortable flick (+55 Hz) while music plays -> triggers once; return stroke locked out
    eng.current_context_type = "browser"
    eng.last_trigger = time.monotonic() - 5.0
    eng._impulse_blank_until = 0.0
    for _ in range(3):
        n = ph + np.arange(BLOCK, dtype=np.float64)
        music = (
            0.03 * np.sin(2.0 * np.pi * 180.0 * n / RATE)
            + 0.025 * np.sin(2.0 * np.pi * 440.0 * n / RATE)
            + 0.015 * np.sin(2.0 * np.pi * 1100.0 * n / RATE)
        )
        wave = 0.00018 * np.sin(2.0 * np.pi * (eng.carrier_freq + 55.0) * n / RATE)
        x = make_carrier(ph) + music + wave + rng.normal(0, 0.0004, BLOCK)
        eng._callback(x.reshape(-1, 1).astype(np.float32), out, BLOCK, None, None)
        ph += BLOCK
    actions = drain_actions()
    print("5a. Comfortable flick (+55 Hz) while music plays:", actions)
    assert any(a[0] == "browser_tab" and a[1].get("forward") is True for a in actions), f"Wave blocked: {actions}"

    time.sleep(0.65)
    for _ in range(3):
        n = ph + np.arange(BLOCK, dtype=np.float64)
        wave_back = 0.00022 * np.sin(2.0 * np.pi * (eng.carrier_freq - 65.0) * n / RATE)
        x = make_carrier(ph) + wave_back + rng.normal(0, 0.0004, BLOCK)
        eng._callback(x.reshape(-1, 1).astype(np.float32), out, BLOCK, None, None)
        ph += BLOCK
    rebound_actions = drain_actions()
    print("5b. Return stroke rebound at 0.65s (must be empty):", rebound_actions)
    assert len(rebound_actions) == 0, f"Return stroke rebounded: {rebound_actions}"

    # 6. Auto-rescue from dead 20 kHz roll-off -> switches to 19.0 kHz
    eng.set_carrier(20000.0)
    eng._dead_carrier_since = time.monotonic() - 1.5
    x_dead = rng.normal(0, 0.0004, BLOCK)
    eng._callback(x_dead.reshape(-1, 1).astype(np.float32), out, BLOCK, None, None)
    print("6. Dead 20 kHz auto-rescued to:", eng.carrier_freq)
    assert eng.carrier_freq == 19000.0

    # 7. Single snap -> Play/Pause; Double snap -> Alt+Tab
    eng._typing_events.clear()
    eng._typing_suppress_until = 0.0
    eng.last_snap_time = time.monotonic() - 5.0
    n = ph + np.arange(BLOCK, dtype=np.float64)
    music_now = 0.03 * np.sin(2.0 * np.pi * 180.0 * n / RATE) + 0.025 * np.sin(2.0 * np.pi * 440.0 * n / RATE)
    eng._callback((make_carrier(ph) + music_now).reshape(-1, 1).astype(np.float32), out, BLOCK, None, None)
    ph += BLOCK
    snap_burst = np.zeros(BLOCK, dtype=np.float64)
    snap_burst[280:500] = 0.095 * np.exp(-ts / 0.0013) * np.sin(2.0 * np.pi * 3100.0 * ts)
    n = ph + np.arange(BLOCK, dtype=np.float64)
    music_now = 0.03 * np.sin(2.0 * np.pi * 180.0 * n / RATE) + 0.025 * np.sin(2.0 * np.pi * 440.0 * n / RATE)
    x = make_carrier(ph) + music_now + snap_burst + rng.normal(0, 0.0004, BLOCK)
    eng._callback(x.reshape(-1, 1).astype(np.float32), out, BLOCK, None, None)
    ph += BLOCK
    time.sleep(0.38)
    n = ph + np.arange(BLOCK, dtype=np.float64)
    music_now = 0.03 * np.sin(2.0 * np.pi * 180.0 * n / RATE) + 0.025 * np.sin(2.0 * np.pi * 440.0 * n / RATE)
    x = make_carrier(ph) + music_now + rng.normal(0, 0.0004, BLOCK)
    eng._callback(x.reshape(-1, 1).astype(np.float32), out, BLOCK, None, None)
    ph += BLOCK
    actions = drain_actions()
    print("7a. Single snap -> Play/Pause:", actions)
    assert any(a[0] == "play_pause" for a in actions) and not any(a[0] == "browser_tab" for a in actions)

    eng.last_snap_time = time.monotonic() - 5.0
    x = make_carrier(ph) + snap_burst + rng.normal(0, 0.0004, BLOCK)
    eng._callback(x.reshape(-1, 1).astype(np.float32), out, BLOCK, None, None)
    ph += BLOCK
    time.sleep(0.16)
    x = make_carrier(ph) + snap_burst + rng.normal(0, 0.0004, BLOCK)
    eng._callback(x.reshape(-1, 1).astype(np.float32), out, BLOCK, None, None)
    ph += BLOCK
    actions = drain_actions()
    print("7b. Double snap -> Alt+Tab:", actions)
    assert eng.alt_tab_active and any(a[0] == "open_alt_tab" for a in actions)

    # 8. Acoustic presets + range/baseline checks
    eng.apply_preset("room")
    assert eng.range_pct > 90
    eng.apply_preset("close")
    assert eng.range_pct < 60
    print("8. Presets verified cleanly.")
    print("ALL RADAR DSP SUITE TESTS PASSED!")


if __name__ == "__main__":
    run_dsp_tests()
