# Acoustic Doppler Radar

A local Windows desktop application that uses your laptop's built-in speaker and microphone as an acoustic Doppler radar to control browser tabs, Spotify, slides, and page scrolling with a simple hand wave.

No camera, no external sensors, and no cloud connectivity are used. All processing runs locally with sub-25ms latency.

---

## How It Works

1. **Acoustic Carrier Wave:** The speaker plays an inaudible continuous tone (default **19.5 kHz**, with selectable 19.0 kHz and 20.0 kHz options).
2. **Doppler Reflection:** When you move your hand across or toward the laptop, sound waves reflecting off your hand shift in frequency:
   - **Hand Approaching / Toward:** Positive Doppler shift ($+25$ to $+140$ Hz).
   - **Hand Receding / Away:** Negative Doppler shift ($-140$ to $-25$ Hz).
3. **WASAPI Exclusive Capture:** Bypasses Windows driver Audio Processing Objects (APO / Intel Smart Sound Technology noise cancellation), preserving the ultrasonic carrier with ~45 dB SNR.
4. **Instant Action Injection:**
   - **Browser Tabs:** Wave Toward $\rightarrow$ Next Tab (`Ctrl+Tab`), Wave Away $\rightarrow$ Previous Tab (`Ctrl+Shift+Tab`).
   - **Spotify:** Wave Toward $\rightarrow$ Next Track, Wave Away $\rightarrow$ Previous Track.
   - **Page Scroll:** Wave Toward $\rightarrow$ Scroll Down (`PageDown`), Wave Away $\rightarrow$ Scroll Up (`PageUp`).
   - **Presentation:** Wave Toward $\rightarrow$ Next Slide, Wave Away $\rightarrow$ Previous Slide.

---

## Quick Start

1. Ensure Python 3.10+ and dependencies are installed:
   ```bash
   pip install -r requirements.txt
   ```
2. Double-click `Acoustic Radar.bat` or run:
   ```bash
   python radar_app.py
   ```
3. The dashboard opens at `http://127.0.0.1:8421`.
4. Click **Start Acoustic Radar**.
5. Switch to your web browser with several open tabs, and wave your hand 15–30 cm across the laptop screen/keyboard.
