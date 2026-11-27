<div align="center">

# Wable — Ultrasonic Dynamic Island & Touchless PC Control

**Turn your laptop's built-in speaker and microphone into a sub-25ms acoustic Doppler radar and an interactive 100+ FPS Dynamic Island HUD for Windows 11.**

*Zero cameras. Zero external sensors. Zero cloud connectivity. 100% local.*

![Windows 11](https://img.shields.io/badge/Windows_11-WASAPI_Exclusive-0078D4?style=flat-square&logo=windows)
![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?style=flat-square&logo=python&logoColor=white)
![Latency](https://img.shields.io/badge/Latency-%3C25ms-30D158?style=flat-square)
![Privacy](https://img.shields.io/badge/Camera-None_Required-111827?style=flat-square)
![HUD](https://img.shields.io/badge/Dynamic_Island-100%2B_FPS_Spring_UI-FF9F0A?style=flat-square)

<br>

![Acoustic Dynamic Island HUD Showcase](assets/hud_showcase.png)

</div>

---

## Why Wable?

Most gesture systems force you to buy dedicated infrared hardware or leave a webcam pointed at your face all day. **Wable** turns the audio hardware already inside your laptop into an active ultrasonic radar, paired with a native, non-focus-stealing Win32 Dynamic Island overlay at the top of your screen.

Wave your hand through the air to flip browser tabs, skip tracks, scroll articles, cycle `Alt+Tab` windows, or sculpt pentatonic synth notes — all while your hands stay off the keyboard and your privacy stays intact.

---

## Key Features

### 1. Interactive 5-Page Dynamic Island HUD
Hover or click the resting capsule at the top-center of your screen to spring it open at **100+ FPS** with dt-invariant spring physics (`WM_MOUSEACTIVATE` non-focus-stealing):

| Page | Module | What It Does |
| :---: | :--- | :--- |
| **01** | **Media Controller** | Live Windows GSMTC Now Playing card with album-tinted ambient glow, source app badge, timeline scrubber, waveform bars, and **Previous / Play-Pause / Next** controls — plus a quick-toggle gesture pill. |
| **02** | **Hardware & Radar Monitor** | Real-time tiles for **CPU %**, **RAM usage**, **Carrier SNR (dB)**, **Doppler CFAR**, active **Mode**, and **Finger-Snap counter**. |
| **03** | **Calendar Widget** | Clean monthly view with highlighted active date and live day/month card. |
| **04** | **3D Hand Gesture Deck** | Interactive draggable **21-landmark 3D wireframe hand**, master **Gestures ON/OFF** toggle, mode switcher, **Sensitivity** slider, and **18.6 / 19.0 / 19.5 kHz** carrier selector. |
| **05** | **Acoustic Range & Auto-Tune** | Live **Acoustic Scope** visualizer, **Close / Normal / Room** environment presets, **Reach (Distance)** gate, **Return Lockout** timer, **Min Speed (Hz)** cutoff, plus **Re-Test** and **Reset Base** controls. |

> **Tip:** Scroll your mouse wheel anywhere over the expanded Dynamic Island (or click the vertical page dots) to flip between all 5 pages. Right-click to collapse immediately.

---

### 2. Automatic First-Run Environment Calibration
Every room, speaker, and microphone behaves differently. On first launch, Wable automatically sweeps **19.5 kHz**, **19.0 kHz**, and **18.6 kHz** in WASAPI Exclusive mode, measures real transducer SNR and room acoustic noise/leakage floors, calibrates sensitivity & velocity thresholds empirically, saves your **Base** profile to `radar_settings.json`, and lets you customize freely—with one-click **Reset Base** or **Re-Test** anytime on Page 4.

---

### 3. Contactless Controls & Context-Aware Auto Mode
In **Auto (Context-Aware)** mode, Wable reads your active foreground window and adapts automatically:

| Gesture | Browser (Chrome / Edge / Zen) | Media (Spotify / YouTube) | Desktop (`Alt+Tab`) | Reader / Editor | Presentation |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Wave Toward Screen** (`+Δf`) | Next Tab (`Ctrl+Tab`) | Next Track | Step Next App | Scroll Down | Next Slide |
| **Wave Away From Screen** (`-Δf`) | Previous Tab (`Ctrl+Shift+Tab`) | Previous Track | Step Prev App | Scroll Up | Previous Slide |
| **1 Finger Snap** | Play / Pause Global Media | Play / Pause | Select Highlighted App | Play / Pause | Play / Pause |
| **2 Quick Finger Snaps** | Open `Alt+Tab` Switcher | Open `Alt+Tab` Switcher | Confirm / Close | Open `Alt+Tab` | Open `Alt+Tab` |

Plus **Air Theremin** mode: wave your hand above the keyboard to sculpt live **C-Minor Pentatonic** synth chords in mid-air.

---

## DSP & Acoustic Pipeline

```text
  Speaker (18.5–19.5 kHz continuous carrier)
        │
        ▼  Doppler reflection from moving hand (±25 to ±140 Hz)
  Mic Capture (WASAPI Exclusive · 48 kHz · Bypasses Windows APO / ANC)
        │
        ▼  2048-pt Hanning FFT + 20th-Percentile Adaptive Noise Floor
  CFAR Detector + Anti-Typing Impulse Blanking + Return Lockout
        │
        ├──▶  Win32 Input Worker (Ctrl+Tab / PageUp / Alt+Tab)
        ├──▶  Windows GSMTC Session Controller (Play/Pause/Next/Prev)
        └──▶  100+ FPS Layered Win32 Dynamic Island HUD
```

- **Return Lockout:** Prevents your hand moving *back* to its resting position on your desk or chair from triggering a reverse command.
- **Anti-Typing Gate:** Distinguishes sharp broadband mechanical keystrokes from narrowband ultrasonic Doppler shifts and finger snaps.
- **Dead-Carrier Auto-Rescue:** Automatically steps down from higher ultrasonic carriers if a microphone rolls off high frequencies.

---

## Quick Start

### 1. Install Dependencies
```bash
git clone https://github.com/tejassachdeva2710/Wable-Wave-Bubble-.git
cd Wable-Wave-Bubble-
pip install -r requirements.txt
```

### 2. Launch the App
Double-click **`Acoustic Radar.bat`**, or run:
```bash
python radar_app.py
```
- The floating **Dynamic Island HUD** appears immediately at the top-center of your screen.
- The **Web Telemetry & Spectrum Dashboard** is available at `http://127.0.0.1:8421`.

### 3. Requirements & Tips
- **OS:** Windows 11 / Windows 10 (64-bit) with built-in or external speakers & microphone.
- **Browser Switching:** Ensure at least 2 tabs are open (browsers ignore `Ctrl+Tab` on a single tab).
- **Audio Routing:** Uses WASAPI Exclusive capture on default speaker/mic to bypass driver noise suppression. If you switch headphones/speakers, click **Re-Test** on Page 4 or change devices in the Web Dashboard settings drawer (`⚙`).

---

## Verification & Diagnostics

Run the automated DSP, noise-rejection, preset, and snap test suite:
```bash
python tests/test_radar_suite.py
```

Hardware diagnostic utilities are organized under [`diagnostics/`](diagnostics/):
- `diagnostics/check_devices.py` — Enumerate valid WASAPI input/output audio pairs.
- `diagnostics/test_engine_run.py` — Live 2-second engine carrier SNR & noise floor check.
- `diagnostics/sample_state.py` — Poll `/api/state` JSON telemetry from a running instance.

---

## Project Layout

```text
├── Acoustic Radar.bat        # One-click Windows launcher
├── radar_app.py              # Core DSP engine, GSMTC media tracker, Win32 HUD & HTTP server
├── requirements.txt          # Python runtime dependencies
├── assets/
│   └── hud_showcase.png      # Dynamic Island 5-page visual showcase
├── diagnostics/              # Hardware audio probes & low-level acoustic benchmarks
└── tests/
    └── test_radar_suite.py   # Automated DSP, CFAR, snap, & preset verification suite
```

---

## License

*Pending selection before public/commercial distribution — add your chosen `LICENSE` (e.g., proprietary commercial EULA, dual-license, or MIT) prior to release.*
