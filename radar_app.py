from __future__ import annotations
import asyncio
import calendar
from concurrent.futures import ThreadPoolExecutor
import ctypes
from ctypes import wintypes
from datetime import datetime
import gc
import io
import json
import math
import os
import queue
import sys
import threading
import time
import traceback
import webbrowser
from collections import deque
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlparse

try:
    import psutil
    HAS_PSUTIL = True
except Exception:
    HAS_PSUTIL = False

if sys.platform == 'win32':
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        pass

import numpy as np
import sounddevice as sd
from PIL import Image, ImageChops, ImageDraw, ImageFont, ImageFilter

try:
    from winsdk.windows.media.control import GlobalSystemMediaTransportControlsSessionManager as MediaManager
    from winsdk.windows.storage.streams import DataReader
    HAS_WINSDK = True
except Exception:
    HAS_WINSDK = False

RATE = 48000
BLOCK = 1024
CARRIER_LOW = 18562.5    # FFT bin 792 (exact integer bin -> zero spectral leakage)
CARRIER_MID = 19031.25   # FFT bin 812 (exact integer bin -> zero spectral leakage)
CARRIER_HIGH = 19500.0   # FFT bin 832 (exact integer bin -> zero spectral leakage)
DEFAULT_CARRIER = CARRIER_HIGH


def _snap_carrier(freq: float) -> float:
    """Maps user/legacy carrier frequencies cleanly onto exact 2048-pt FFT integer bins."""
    f = float(freq)
    if f >= 19800.0:
        return 19968.75  # Test/edge high carrier bin 852
    return min((CARRIER_LOW, CARRIER_MID, CARRIER_HIGH), key=lambda c: abs(c - f))
SETTINGS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'radar_settings.json')
MODES = ['Auto (Context-Aware)', 'Browser tabs', 'Windows Apps (Alt+Tab)', 'Spotify', 'Page scroll', 'Presentation', 'Air Theremin']

# Cosmic C-Minor Pentatonic scale for contactless Air Theremin mode
THEREMIN_SCALE = [
    (130.81, 'C3'), (155.56, 'Eb3'), (174.61, 'F3'), (196.00, 'G3'), (233.08, 'Bb3'),
    (261.63, 'C4'), (311.13, 'Eb4'), (349.23, 'F4'), (392.00, 'G4'), (466.16, 'Bb4'),
    (523.25, 'C5'), (622.25, 'Eb5'), (698.46, 'F5'), (783.99, 'G5'), (1046.50, 'C6'),
]

# 21-landmark 3D anatomical hand model for Page 3 interactive 3D hand scan
HAND3D_PTS = [
    (0.00,  0.82,  0.00),   # 0: wrist
    (-0.28, 0.54,  0.10),   # 1: thumb CMC
    (-0.48, 0.26,  0.16),   # 2: thumb MCP
    (-0.62, 0.00,  0.20),   # 3: thumb IP
    (-0.74, -0.24, 0.24),   # 4: thumb tip
    (-0.26, 0.14,  0.04),   # 5: index MCP
    (-0.30, -0.24, 0.05),   # 6: index PIP
    (-0.32, -0.52, 0.06),   # 7: index DIP
    (-0.33, -0.76, 0.07),   # 8: index tip
    (-0.07, 0.09,  0.00),   # 9: middle MCP
    (-0.08, -0.32, 0.01),   # 10: middle PIP
    (-0.08, -0.63, 0.02),   # 11: middle DIP
    (-0.08, -0.88, 0.03),   # 12: middle tip
    (0.13,  0.13, -0.02),   # 13: ring MCP
    (0.16,  -0.25, -0.02),  # 14: ring PIP
    (0.18,  -0.54, -0.01),  # 15: ring DIP
    (0.19,  -0.78,  0.00),  # 16: ring tip
    (0.32,  0.22, -0.05),   # 17: pinky MCP
    (0.38,  -0.08, -0.05),  # 18: pinky PIP
    (0.42,  -0.31, -0.04),  # 19: pinky DIP
    (0.45,  -0.52, -0.03),  # 20: pinky tip
]
HAND3D_BONES = [
    (0,1),(1,2),(2,3),(3,4),
    (0,5),(5,6),(6,7),(7,8),
    (0,9),(9,10),(10,11),(11,12),
    (0,13),(13,14),(14,15),(15,16),
    (0,17),(17,18),(18,19),(19,20),
    (5,9),(9,13),(13,17),(1,5),
]
HAND3D_TIPS = {4, 8, 12, 16, 20}

# Windows Virtual Key Codes
VK_TAB = 0x09
VK_SHIFT = 0x10
VK_CONTROL = 0x11
VK_MENU = 0x12  # ALT key
VK_SPACE = 0x20
VK_PRIOR = 0x21  # Page Up
VK_NEXT = 0x22   # Page Down
VK_LEFT = 0x25
VK_UP = 0x26
VK_RIGHT = 0x27
VK_DOWN = 0x28
VK_K = 0x4B
VK_N = 0x4E
VK_P = 0x50
VK_OEM_1 = 0xBA  # Semicolon key (;)
VK_MEDIA_NEXT_TRACK = 0xB0
VK_MEDIA_PREV_TRACK = 0xB1
VK_MEDIA_PLAY_PAUSE = 0xB3
KEYEVENTF_KEYUP = 0x0002
MOUSEEVENTF_WHEEL = 0x0800


if sys.platform == 'win32':
    class _MOUSEINPUT(ctypes.Structure):
        _fields_ = [
            ('dx', wintypes.LONG),
            ('dy', wintypes.LONG),
            ('mouseData', wintypes.DWORD),
            ('dwFlags', wintypes.DWORD),
            ('time', wintypes.DWORD),
            ('dwExtraInfo', ctypes.c_size_t),
        ]

    class _KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ('wVk', wintypes.WORD),
            ('wScan', wintypes.WORD),
            ('dwFlags', wintypes.DWORD),
            ('time', wintypes.DWORD),
            ('dwExtraInfo', ctypes.c_size_t),
        ]

    class _HARDWAREINPUT(ctypes.Structure):
        _fields_ = [
            ('uMsg', wintypes.DWORD),
            ('wParamL', wintypes.WORD),
            ('wParamH', wintypes.WORD),
        ]

    class _INPUT_UNION(ctypes.Union):
        _fields_ = [('mi', _MOUSEINPUT), ('ki', _KEYBDINPUT), ('hi', _HARDWAREINPUT)]

    class _INPUT(ctypes.Structure):
        _fields_ = [('type', wintypes.DWORD), ('u', _INPUT_UNION)]

    def _send_mouse_wheel(delta: int) -> bool:
        U = ctypes.windll.user32
        U.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(_INPUT), ctypes.c_int]
        U.SendInput.restype = wintypes.UINT
        inp = _INPUT()
        inp.type = 0  # INPUT_MOUSE
        inp.u.mi.mouseData = ctypes.c_uint32(int(delta)).value
        inp.u.mi.dwFlags = MOUSEEVENTF_WHEEL
        return U.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT)) > 0

    def _send_vk(vk: int, keyup: bool = False) -> bool:
        U = ctypes.windll.user32
        U.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(_INPUT), ctypes.c_int]
        U.SendInput.restype = wintypes.UINT
        sc = U.MapVirtualKeyW(vk, 0)
        inp = _INPUT()
        inp.type = 1  # INPUT_KEYBOARD
        inp.u.ki.wVk = vk
        inp.u.ki.wScan = sc
        inp.u.ki.dwFlags = KEYEVENTF_KEYUP if keyup else 0
        return U.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT)) > 0


def _hex_to_rgb(hex_color: str) -> tuple[int, int, int]:
    h = hex_color.lstrip('#')
    if len(h) != 6:
        return (10, 132, 255)
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


class MediaMetadataTracker:
    """Polls Windows GSMTC for Now Playing track, album art, timeline scrubber, and system stats."""
    def __init__(self, engine: RadarEngine):
        self.engine = engine
        self.running = True
        self._last_track_key = ('', '')
        self._cached_art: Image.Image | None = None
        self._cached_art_lg: Image.Image | None = None
        self._cached_accent: tuple[int, int, int] = (235, 168, 72)
        self._last_hw_poll = 0.0
        self.thread: threading.Thread | None = None

    def start(self):
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def stop(self):
        self.running = False

    def _make_squircle_art(self, img: Image.Image, size: int = 44, radius: int = 10) -> tuple[Image.Image, tuple[int, int, int]]:
        thumb = img.convert('RGBA').resize((size, size), Image.Resampling.LANCZOS)
        small = img.convert('RGB').resize((16, 16), Image.Resampling.BILINEAR)
        px = np.array(small, dtype=np.float32).reshape(-1, 3)
        sat = px.max(axis=1) - px.min(axis=1)
        bright = px.mean(axis=1)
        scores = sat + (bright * 0.25)
        best = px[int(np.argmax(scores))]
        r, g, b = int(max(90, min(255, best[0]))), int(max(90, min(255, best[1]))), int(max(90, min(255, best[2])))
        if max(r, g, b) < 130:
            r, g, b = 235, 168, 72

        mask = Image.new('L', (size, size), 0)
        mdraw = ImageDraw.Draw(mask)
        mdraw.rounded_rectangle([0, 0, size - 1, size - 1], radius=radius, fill=255)
        out = Image.new('RGBA', (size, size), (0, 0, 0, 0))
        out.paste(thumb, (0, 0), mask)
        return out, (r, g, b)

    def _friendly_source(self, app_id: str) -> str:
        low = (app_id or '').lower()
        if 'spotify' in low:
            return 'Spotify'
        if 'zen' in low:
            return 'Zen Browser'
        if 'chrome' in low:
            return 'Chrome'
        if 'msedge' in low or 'edge' in low:
            return 'Edge'
        if 'firefox' in low:
            return 'Firefox'
        if 'vlc' in low:
            return 'VLC'
        if 'apple' in low or 'itunes' in low:
            return 'Apple Music'
        clean = (app_id or '').split('!')[0].replace('.exe', '').strip()
        return clean.title() if clean else 'Media'

    def _poll_hardware(self):
        now = time.monotonic()
        if (now - self._last_hw_poll) < 0.85:
            return
        self._last_hw_poll = now
        if HAS_PSUTIL:
            try:
                cpu = float(psutil.cpu_percent(interval=None))
                vm = psutil.virtual_memory()
                self.engine.hw_telemetry = {
                    'cpu_pct': round(cpu, 1),
                    'ram_used_gb': round(vm.used / (1024 ** 3), 1),
                    'ram_total_gb': round(vm.total / (1024 ** 3), 1),
                    'ram_pct': round(vm.percent, 1),
                }
            except Exception:
                pass

    async def _poll_once(self, mgr):
        cur = mgr.get_current_session()
        if not cur:
            self.engine.media_now_playing = {'has_session': False, 'playing': False}
            return
        pb = cur.get_playback_info()
        status_int = int(pb.playback_status) if pb is not None else 0
        is_playing = (status_int == 4)
        # Keep active OR paused sessions visible on controller; hide stopped/closed (0..3 except paused=5)
        if status_int not in (4, 5):
            self.engine.media_now_playing = {'has_session': False, 'playing': False}
            return

        props = await cur.try_get_media_properties_async()
        if not props:
            self.engine.media_now_playing = {'has_session': False, 'playing': False}
            return

        title = (props.title or '').strip()
        artist = (props.artist or '').strip()
        album = (props.album_title or '').strip()
        if not title:
            self.engine.media_now_playing = {'has_session': False, 'playing': False}
            return

        pos_s = 0.0
        dur_s = 0.0
        try:
            tl = cur.get_timeline_properties()
            if tl:
                dur_s = max(0.0, float(tl.end_time.total_seconds()) - float(tl.start_time.total_seconds()))
                pos_s = max(0.0, float(tl.position.total_seconds()) - float(tl.start_time.total_seconds()))
        except Exception:
            pass

        source_name = self._friendly_source(getattr(cur, 'source_app_user_model_id', '') or '')

        key = (title, artist)
        if key != self._last_track_key:
            self._last_track_key = key
            self._cached_art = None
            self._cached_art_lg = None
            self._cached_accent = (235, 168, 72)
            if props.thumbnail:
                try:
                    stream = await props.thumbnail.open_read_async()
                    sz = stream.size
                    if sz > 0:
                        reader = DataReader(stream.get_input_stream_at(0))
                        await reader.load_async(sz)
                        buf = bytearray(sz)
                        reader.read_bytes(buf)
                        raw_img = Image.open(io.BytesIO(bytes(buf)))
                        self._cached_art, self._cached_accent = self._make_squircle_art(raw_img, 42, 10)
                        self._cached_art_lg, _ = self._make_squircle_art(raw_img, 112, 26)
                except Exception:
                    pass

        self.engine.media_now_playing = {
            'has_session': True,
            'playing': is_playing,
            'title': title,
            'artist': artist or source_name,
            'album': album,
            'source': source_name,
            'art': self._cached_art,
            'art_lg': self._cached_art_lg,
            'accent': self._cached_accent,
            'pos_s': pos_s,
            'dur_s': dur_s,
            'fetched_mono': time.monotonic(),
        }

    def _run(self):
        async def loop():
            mgr = None
            if HAS_WINSDK:
                try:
                    mgr = await MediaManager.request_async()
                except Exception:
                    mgr = None
            while self.running:
                self._poll_hardware()
                if mgr is not None:
                    try:
                        await self._poll_once(mgr)
                    except Exception:
                        pass
                await asyncio.sleep(0.55)

        try:
            asyncio.run(loop())
        except Exception:
            pass


class DynamicIslandHUD:
    """Interactive Apple-style expanding Dynamic Island overlay matching dark squircle media, hardware & calendar cards."""
    def __init__(self, engine: RadarEngine):
        self.engine = engine
        self.hwnd: int = 0
        self.thread: threading.Thread | None = None
        self.running = True
        self.visible = True
        self._applied_visible = True

        # Underdamped Apple spring physics state
        self.cur_w = 212.0
        self.target_w = 212.0
        self.w_vel = 0.0
        self.cur_h = 34.0
        self.target_h = 34.0
        self.h_vel = 0.0
        self.y = 8
        self.sw = 1920
        self.pad = 22  # shadow/overshoot halo margin
        self._win_w = 436  # Constant DWM layered window canvas (avoids surface realloc during morph)
        self._win_h = 230
        self._last_anim_t = time.perf_counter()

        # Interactive hover / pin / page state (0=Media, 1=Hardware, 2=Calendar, 3=3D Hand & Gestures, 4=Range & Room)
        self.active_page = 0
        self.num_pages = 5
        self.hovered = False
        self.pinned_expand = False
        self._hover_exit_time = 0.0
        self._pill_bounds = (0, 0, 0, 0)
        self._btn_rects: dict[str, tuple[int, int, int, int]] = {}

        # Interactive 3D hand rotation & slider drag state
        self.hand_yaw = 0.45
        self.hand_pitch = -0.18
        self._drag_mode = ''
        self._drag_last = (0, 0)

        # Action & expanded Live Activity card state
        self.action_until = 0.0
        self.expand_until = 0.0
        self.action_text = ''
        self.action_subtitle = ''
        self.action_color = '#0a84ff'
        self._last_media_key = ('', '')
        self._last_render_key = None
        self._plate_cache: tuple | None = None
        self._morph_cards: dict[int, Image.Image] = {}
        self._glow_sprites: dict[tuple, Image.Image] = {}
        self._dib_screen_dc = 0
        self._dib_hdc = 0
        self._dib_hbmp = 0
        self._dib_old_bmp = 0
        self._dib_ppv = 0
        self._last_err_print = 0.0
        self._font = None
        self._font_title = None
        self._font_sub = None
        self._font_small = None
        self._font_big = None
        self._font_1x = None
        self._font_title_1x = None
        self._font_sub_1x = None
        self._font_small_1x = None

    def start(self):
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def show_action(self, text: str, color: str = '#0a84ff', duration: float = 1.45, subtitle: str = '', expand: bool = True):
        now = time.monotonic()
        self.action_text = text
        self.action_subtitle = subtitle
        self.action_color = color
        self.action_until = now + duration
        if expand:
            self.expand_until = now + min(duration, 1.4)

    def set_visible(self, visible: bool):
        self.visible = visible

    def stop(self):
        self.running = False

    def _load_fonts(self):
        for path in (r'C:\Windows\Fonts\seguisb.ttf', r'C:\Windows\Fonts\segoeui.ttf', r'C:\Windows\Fonts\arial.ttf'):
            try:
                self._font_title = ImageFont.truetype(path, 15 * 2)
                self._font = ImageFont.truetype(path, 13 * 2)
                self._font_sub = ImageFont.truetype(path, 11 * 2)
                self._font_small = ImageFont.truetype(path, 10 * 2)
                self._font_big = ImageFont.truetype(path, 42 * 2)
                self._font_title_1x = ImageFont.truetype(path, 15)
                self._font_1x = ImageFont.truetype(path, 13)
                self._font_sub_1x = ImageFont.truetype(path, 11)
                self._font_small_1x = ImageFont.truetype(path, 10)
                return
            except Exception:
                pass
        self._font = ImageFont.load_default()
        self._font_title = self._font
        self._font_sub = self._font
        self._font_small = self._font
        self._font_big = self._font
        self._font_1x = self._font
        self._font_title_1x = self._font
        self._font_sub_1x = self._font
        self._font_small_1x = self._font

    def _toggle_gestures(self):
        if self.engine.enabled:
            self.engine.stop()
        else:
            self.engine.start()

    def _update_slider_from_x(self, key: str, lx: int):
        rect = self._btn_rects.get(key)
        if not rect:
            return
        x1, _, x2, _ = rect
        if x2 <= x1:
            return
        frac = max(0.0, min(1.0, (lx - x1) / float(x2 - x1)))
        if key == 'sens_slider':
            self.engine.sensitivity = int(round(20 + frac * 80))
        elif key == 'range_slider':
            self.engine.range_pct = int(round(15 + frac * 85))
        elif key == 'rebound_slider':
            self.engine.rebound_cooldown = round(0.5 + frac * 1.7, 2)
        elif key == 'speed_slider':
            new_spd = int(round(32 + frac * 42))
            if new_spd != self.engine.min_speed_hz:
                self.engine.min_speed_hz = new_spd
                with self.engine._lock:
                    self.engine._update_bins()

    def _handle_click(self, lx: int, ly: int):
        # 1. Check interactive widget buttons & drag regions
        for name, (x1, y1, x2, y2) in list(self._btn_rects.items()):
            if x1 <= lx <= x2 and y1 <= ly <= y2:
                if name == 'prev':
                    self.engine._action_queue.put_nowait(('media_step', {'forward': False}))
                    return
                elif name == 'play_pause':
                    self.engine._action_queue.put_nowait(('play_pause', {}))
                    return
                elif name == 'next':
                    self.engine._action_queue.put_nowait(('media_step', {'forward': True}))
                    return
                elif name == 'toggle_gestures':
                    self._toggle_gestures()
                    return
                elif name == 'open_settings':
                    self.active_page = 3
                    self.pinned_expand = True
                    return
                elif name == 'hand_viewport':
                    self._drag_mode = 'hand'
                    self._drag_last = (lx, ly)
                    self.pinned_expand = True
                    return
                elif name in ('sens_slider', 'range_slider', 'rebound_slider', 'speed_slider'):
                    self._drag_mode = name
                    self._update_slider_from_x(name, lx)
                    return
                elif name in ('retest_env', 'calibrate_room'):
                    self.engine.start_auto_tune()
                    return
                elif name == 'restore_base':
                    self.engine.restore_baseline()
                    return
                elif name.startswith('preset_'):
                    self.engine.apply_preset(name.split('_')[1])
                    self.engine.save_settings()
                    return
                elif name == 'mode_prev':
                    idx = MODES.index(self.engine.mode) if self.engine.mode in MODES else 0
                    self.engine.mode = MODES[(idx - 1) % len(MODES)]
                    self.engine._latest['mode'] = self.engine.mode
                    self.engine.save_settings()
                    return
                elif name == 'mode_next':
                    idx = MODES.index(self.engine.mode) if self.engine.mode in MODES else 0
                    self.engine.mode = MODES[(idx + 1) % len(MODES)]
                    self.engine._latest['mode'] = self.engine.mode
                    self.engine.save_settings()
                    return
                elif name.startswith('freq_'):
                    f = float(name.split('_')[1])
                    self.engine.set_carrier(f)
                    self.engine.save_settings()
                    return
                elif name.startswith('dot_'):
                    idx = int(name.split('_')[1])
                    self.active_page = idx % self.num_pages
                    self.pinned_expand = True
                    return
        # Clicking compact pill opens expanded view
        if self.cur_h < 90:
            self.pinned_expand = True

    def _handle_mouse_move(self, lx: int, ly: int):
        if self._drag_mode == 'hand':
            dx = lx - self._drag_last[0]
            dy = ly - self._drag_last[1]
            self._drag_last = (lx, ly)
            self.hand_yaw += dx * 0.035
            self.hand_pitch = max(-1.1, min(1.1, self.hand_pitch + dy * 0.030))
        elif self._drag_mode in ('sens_slider', 'range_slider', 'rebound_slider', 'speed_slider'):
            self._update_slider_from_x(self._drag_mode, lx)

    def _run(self):
        if sys.platform != 'win32':
            return
        try:
            U = ctypes.windll.user32
            G = ctypes.windll.gdi32
            K = ctypes.windll.kernel32

            desk = U.OpenInputDesktop(0, False, 0x01FF)
            if desk:
                U.SetThreadDesktop(desk)
                U.CloseDesktop(desk)

            self._load_fonts()
            self.sw = U.GetSystemMetrics(0)

            class POINT(ctypes.Structure):
                _fields_ = [('x', ctypes.c_long), ('y', ctypes.c_long)]
            class SIZE(ctypes.Structure):
                _fields_ = [('cx', ctypes.c_long), ('cy', ctypes.c_long)]
            class BLENDFUNCTION(ctypes.Structure):
                _fields_ = [('BlendOp', ctypes.c_byte), ('BlendFlags', ctypes.c_byte), ('SourceConstantAlpha', ctypes.c_byte), ('AlphaFormat', ctypes.c_byte)]
            class BITMAPINFOHEADER(ctypes.Structure):
                _fields_ = [
                    ('biSize', wintypes.DWORD), ('biWidth', ctypes.c_long), ('biHeight', ctypes.c_long),
                    ('biPlanes', wintypes.WORD), ('biBitCount', wintypes.WORD), ('biCompression', wintypes.DWORD),
                    ('biSizeImage', wintypes.DWORD), ('biXPelsPerMeter', ctypes.c_long), ('biYPelsPerMeter', ctypes.c_long),
                    ('biClrUsed', wintypes.DWORD), ('biClrImportant', wintypes.DWORD)
                ]
            class MSG(ctypes.Structure):
                _fields_ = [
                    ('hwnd', wintypes.HWND), ('message', wintypes.UINT), ('wParam', wintypes.WPARAM),
                    ('lParam', wintypes.LPARAM), ('time', wintypes.DWORD), ('pt', POINT)
                ]

            WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_longlong, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
            class WNDCLASSEXW(ctypes.Structure):
                _fields_ = [
                    ('cbSize', wintypes.UINT), ('style', wintypes.UINT), ('lpfnWndProc', WNDPROC),
                    ('cbClsExtra', ctypes.c_int), ('cbWndExtra', ctypes.c_int), ('hInstance', wintypes.HINSTANCE),
                    ('hIcon', wintypes.HICON), ('hCursor', wintypes.HANDLE), ('hbrBackground', wintypes.HBRUSH),
                    ('lpszMenuName', wintypes.LPCWSTR), ('lpszClassName', wintypes.LPCWSTR), ('hIconSm', wintypes.HICON)
                ]

            U.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
            U.DefWindowProcW.restype = ctypes.c_longlong
            U.GetDC.argtypes = [wintypes.HWND]
            U.GetDC.restype = wintypes.HDC
            U.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
            U.ReleaseDC.restype = ctypes.c_int
            U.GetCursorPos.argtypes = [ctypes.POINTER(POINT)]
            U.GetCursorPos.restype = wintypes.BOOL
            U.UpdateLayeredWindow.argtypes = [
                wintypes.HWND, wintypes.HDC, ctypes.POINTER(POINT), ctypes.POINTER(SIZE),
                wintypes.HDC, ctypes.POINTER(POINT), wintypes.COLORREF, ctypes.POINTER(BLENDFUNCTION), wintypes.DWORD
            ]
            U.UpdateLayeredWindow.restype = wintypes.BOOL
            G.CreateCompatibleDC.argtypes = [wintypes.HDC]
            G.CreateCompatibleDC.restype = wintypes.HDC
            G.DeleteDC.argtypes = [wintypes.HDC]
            G.DeleteDC.restype = wintypes.BOOL
            G.CreateDIBSection.argtypes = [
                wintypes.HDC, ctypes.POINTER(BITMAPINFOHEADER), wintypes.UINT,
                ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD
            ]
            G.CreateDIBSection.restype = wintypes.HBITMAP
            G.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
            G.SelectObject.restype = wintypes.HGDIOBJ
            G.DeleteObject.argtypes = [wintypes.HGDIOBJ]
            G.DeleteObject.restype = wintypes.BOOL

            def wnd_proc(h, m, w, l):
                if m == 0x0021:  # WM_MOUSEACTIVATE -> MA_NOACTIVATE (never steal focus!)
                    return 3
                if m == 0x0201:  # WM_LBUTTONDOWN
                    lx = ctypes.c_short(l & 0xFFFF).value
                    ly = ctypes.c_short((l >> 16) & 0xFFFF).value
                    self._handle_click(lx, ly)
                    return 0
                if m == 0x0200 and self._drag_mode:  # WM_MOUSEMOVE while dragging 3D hand or slider
                    lx = ctypes.c_short(l & 0xFFFF).value
                    ly = ctypes.c_short((l >> 16) & 0xFFFF).value
                    self._handle_mouse_move(lx, ly)
                    return 0
                if m == 0x0202:  # WM_LBUTTONUP
                    if self._drag_mode in ('sens_slider', 'range_slider', 'rebound_slider', 'speed_slider'):
                        self.engine.save_settings()
                    self._drag_mode = ''
                    return 0
                if m == 0x0204:  # WM_RBUTTONDOWN -> collapse/unpin cleanly
                    self._drag_mode = ''
                    self.pinned_expand = False
                    self.hovered = False
                    return 0
                if m == 0x020A:  # WM_MOUSEWHEEL -> flip pages
                    delta = ctypes.c_short((w >> 16) & 0xFFFF).value
                    self.active_page = (self.active_page + (-1 if delta > 0 else 1)) % self.num_pages
                    return 0
                return U.DefWindowProcW(h, m, w, l)

            proc = WNDPROC(wnd_proc)
            hinst = K.GetModuleHandleW(None)
            cls_name = f'AppleRadarIsland_{id(self)}'
            wc = WNDCLASSEXW()
            wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
            wc.lpfnWndProc = proc
            wc.hInstance = hinst
            wc.lpszClassName = cls_name
            U.RegisterClassExW(ctypes.byref(wc))

            WS_EX_LAYERED = 0x00080000
            WS_EX_TOOLWINDOW = 0x00000080
            WS_EX_TOPMOST = 0x00000008
            WS_EX_NOACTIVATE = 0x08000000
            WS_POPUP = 0x80000000

            self.hwnd = U.CreateWindowExW(
                WS_EX_LAYERED | WS_EX_TOOLWINDOW | WS_EX_TOPMOST | WS_EX_NOACTIVATE,
                cls_name, '', WS_POPUP, 0, 0, self._win_w, self._win_h, None, None, hinst, None
            )
            U.ShowWindow(self.hwnd, 8)  # SW_SHOWNA

            # Enable 1 ms Windows multimedia timer resolution & allocate persistent DIB buffer
            timer_set = False
            try:
                ctypes.windll.winmm.timeBeginPeriod(1)
                timer_set = True
            except Exception:
                pass

            self._dib_screen_dc = U.GetDC(None)
            if self._dib_screen_dc:
                self._dib_hdc = G.CreateCompatibleDC(self._dib_screen_dc)
                if self._dib_hdc:
                    bmi_init = BITMAPINFOHEADER()
                    bmi_init.biSize = ctypes.sizeof(BITMAPINFOHEADER)
                    bmi_init.biWidth = self._win_w
                    bmi_init.biHeight = -self._win_h
                    bmi_init.biPlanes = 1
                    bmi_init.biBitCount = 32
                    bmi_init.biCompression = 0
                    ppv_init = ctypes.c_void_p()
                    self._dib_hbmp = G.CreateDIBSection(self._dib_hdc, ctypes.byref(bmi_init), 0, ctypes.byref(ppv_init), None, 0)
                    if self._dib_hbmp and ppv_init.value:
                        self._dib_old_bmp = G.SelectObject(self._dib_hdc, self._dib_hbmp)
                        self._dib_ppv = ppv_init.value

            self._last_anim_t = time.perf_counter()
            msg = MSG()
            cur_pt = POINT()
            try:
                while self.running:
                    loop_t0 = time.perf_counter()
                    while U.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
                        U.TranslateMessage(ctypes.byref(msg))
                        U.DispatchMessageW(ctypes.byref(msg))

                    if self.visible != self._applied_visible:
                        self._applied_visible = self.visible
                        U.ShowWindow(self.hwnd, 8 if self.visible else 0)

                    if self.visible:
                        try:
                            # Smooth hover tracking against active pill bounds
                            now_loop = time.monotonic()
                            if U.GetCursorPos(ctypes.byref(cur_pt)):
                                x1, y1, x2, y2 = self._pill_bounds
                                inside = (x1 - 8 <= cur_pt.x <= x2 + 8) and (y1 - 6 <= cur_pt.y <= y2 + 12)
                                if inside:
                                    self.hovered = True
                                    self._hover_exit_time = 0.0
                                elif self.hovered:
                                    if self._hover_exit_time == 0.0:
                                        self._hover_exit_time = now_loop
                                    elif (now_loop - self._hover_exit_time) > 0.36 and not self._drag_mode:
                                        self.hovered = False
                                        self.pinned_expand = False
                                        self._hover_exit_time = 0.0
                            self._render_frame(U, G, POINT, SIZE, BLENDFUNCTION, BITMAPINFOHEADER)
                        except MemoryError:
                            self._plate_cache = None
                            self._morph_cards.clear()
                            self._glow_sprites.clear()
                            gc.collect()
                        except Exception:
                            t_now = time.monotonic()
                            if (t_now - self._last_err_print) > 5.0:
                                self._last_err_print = t_now
                                traceback.print_exc()

                    fast_cadence = (
                        abs(self.w_vel) > 0.25 or abs(self.h_vel) > 0.25 or
                        abs(self.target_w - self.cur_w) > 0.5 or abs(self.target_h - self.cur_h) > 0.5 or
                        (self.hovered and self.active_page == 3) or bool(self._drag_mode)
                    )
                    frame_budget = 0.0085 if fast_cadence else 0.024
                    rem_sleep = frame_budget - (time.perf_counter() - loop_t0)
                    if rem_sleep > 0.0015:
                        time.sleep(rem_sleep)
            finally:
                if self._dib_hdc and self._dib_old_bmp:
                    G.SelectObject(self._dib_hdc, self._dib_old_bmp)
                    self._dib_old_bmp = 0
                if self._dib_hbmp:
                    G.DeleteObject(self._dib_hbmp)
                    self._dib_hbmp = 0
                if self._dib_hdc:
                    G.DeleteDC(self._dib_hdc)
                    self._dib_hdc = 0
                if self._dib_screen_dc:
                    U.ReleaseDC(None, self._dib_screen_dc)
                    self._dib_screen_dc = 0
                self._dib_ppv = 0
                if timer_set:
                    try:
                        ctypes.windll.winmm.timeEndPeriod(1)
                    except Exception:
                        pass

            if self.hwnd:
                U.DestroyWindow(self.hwnd)
        except Exception:
            traceback.print_exc()

    def _fmt_mmss(self, sec: float, negative: bool = False) -> str:
        s_int = max(0, int(round(sec)))
        m, s = divmod(s_int, 60)
        return f'-{m}:{s:02d}' if negative else f'{m}:{s:02d}'

    def _draw_ambient_glow(self, base_img: Image.Image, px1: int, py1: int, px2: int, py2: int, rad: int, accent: tuple[int, int, int], strength: int = 72):
        """Composites a pre-blurred radial glow sprite clipped cleanly to the rounded box."""
        key = (accent, strength)
        sprite = self._glow_sprites.get(key)
        if sprite is None:
            if len(self._glow_sprites) > 8:
                self._glow_sprites.clear()
            sw_g, sh_g = 112, 64
            g_small = Image.new('RGBA', (sw_g, sh_g), (0, 0, 0, 0))
            gd = ImageDraw.Draw(g_small)
            gd.ellipse([-14, -18, 76, 48], fill=(*accent, strength))
            sprite = g_small.filter(ImageFilter.GaussianBlur(radius=18))
            self._glow_sprites[key] = sprite

        pw_box = max(1, px2 - px1)
        ph_box = max(1, py2 - py1)
        scaled = sprite.resize((pw_box, ph_box), Image.Resampling.BILINEAR)
        mask = Image.new('L', (pw_box, ph_box), 0)
        ImageDraw.Draw(mask).rounded_rectangle([0, 0, pw_box - 1, ph_box - 1], radius=rad, fill=255)
        r_c, g_c, b_c, a_c = scaled.split()
        scaled = Image.merge('RGBA', (r_c, g_c, b_c, ImageChops.darker(a_c, mask)))
        base_img.alpha_composite(scaled, (px1, py1))
        return base_img

    def _render_frame(self, U, G, POINT, SIZE, BLENDFUNCTION, BITMAPINFOHEADER, capture_page: int | None = None):
        now = time.monotonic()
        is_capture = (capture_page is not None)
        mode_state = 'compact'
        media = getattr(self.engine, 'media_now_playing', None) or {}
        has_media = bool(media.get('has_session') and media.get('title'))
        is_playing = bool(media.get('playing'))
        accent = media.get('accent', (235, 168, 72)) if has_media else (48, 209, 88)

        if not is_capture:
            # Trigger subtle expand pulse on new song change
            mkey = (media.get('title', ''), media.get('artist', '')) if is_playing else ('', '')
            if mkey[0] and mkey != self._last_media_key:
                self._last_media_key = mkey
                self._morph_cards.pop(0, None)
                if now >= self.action_until:
                    self.action_text = mkey[0]
                    self.action_subtitle = mkey[1] or 'Now Playing'
                    acc = media.get('accent', (235, 168, 72))
                    self.action_color = f'#{acc[0]:02x}{acc[1]:02x}{acc[2]:02x}'
                    self.action_until = now + 1.8
                    self.expand_until = now + 1.5
            elif not mkey[0]:
                self._last_media_key = ('', '')

        full_widget = True if is_capture else (self.hovered or self.pinned_expand)
        if full_widget:
            target_w, target_h = 388.0, 182.0
            mode_state = 'widget'
        elif self.engine.alt_tab_active:
            cur_text = getattr(self.engine, 'alt_tab_target_name', '') or 'App Switcher'
            subtitle = getattr(self.engine, 'alt_tab_target_sub', '') or 'Wave to cycle · 1 Snap picks'
            accent = (255, 159, 10)
            max_len = max(len(cur_text), len(subtitle))
            target_w, target_h = max(292.0, min(368.0, 128.0 + max_len * 6.8)), 60.0
            mode_state = 'toast'
        elif now < self.action_until:
            cur_text = self.action_text
            subtitle = self.action_subtitle
            accent = _hex_to_rgb(self.action_color)
            if now < self.expand_until:
                max_len = max(len(cur_text), len(subtitle))
                target_w, target_h = max(272.0, min(350.0, 128.0 + max_len * 7.2)), 60.0
                mode_state = 'toast'
            else:
                target_w, target_h = max(205.0, min(285.0, 94.0 + len(cur_text) * 7.4)), 36.0
                mode_state = 'compact_action'
        elif self.engine.enabled and self.engine.mode == 'Air Theremin' and getattr(self.engine, 'theremin_note', 'Air Theremin') != 'Air Theremin':
            cur_text = getattr(self.engine, 'theremin_note', 'Air Theremin')
            subtitle = 'Cosmic C-Minor Synth'
            accent = (100, 210, 255)
            target_w, target_h = 280.0, 56.0
            mode_state = 'toast'
        else:
            # Compact obsidian pill matching Screenshot 3 bottom-right (Time/Art | Status Dot + Wave)
            target_w = 236.0 if has_media else 196.0
            target_h = 35.0
            mode_state = 'compact'

        if is_capture:
            pw, ph = 388, 182
            is_animating = False
            active_pg = capture_page
        else:
            self.target_w, self.target_h = target_w, target_h
            # dt-invariant sub-stepped Apple spring physics (silky 100+ FPS independent of OS jitter)
            now_p = time.perf_counter()
            dt = max(0.001, min(0.05, now_p - self._last_anim_t))
            self._last_anim_t = now_p
            stiffness = 340.0
            damping = 30.0
            steps = max(1, int(math.ceil(dt / 0.005)))
            h_dt = dt / steps
            for _ in range(steps):
                aw = (self.target_w - self.cur_w) * stiffness - self.w_vel * damping
                ah = (self.target_h - self.cur_h) * stiffness - self.h_vel * damping
                self.w_vel += aw * h_dt
                self.h_vel += ah * h_dt
                self.cur_w = max(120.0, self.cur_w + self.w_vel * h_dt)
                self.cur_h = max(30.0, self.cur_h + self.h_vel * h_dt)

            if abs(self.target_w - self.cur_w) < 0.35 and abs(self.w_vel) < 4.0:
                self.cur_w = self.target_w
                self.w_vel = 0.0
            if abs(self.target_h - self.cur_h) < 0.35 and abs(self.h_vel) < 4.0:
                self.cur_h = self.target_h
                self.h_vel = 0.0

            pw = int(round(self.cur_w))
            ph = int(round(self.cur_h))
            active_pg = self.active_page
            is_animating = (
                abs(self.w_vel) > 3.0 or abs(self.h_vel) > 3.0 or
                abs(self.target_w - self.cur_w) > 0.8 or abs(self.target_h - self.cur_h) > 0.8
            )

        # Live timeline & clock ticks in render key
        pos_s = float(media.get('pos_s', 0.0))
        dur_s = float(media.get('dur_s', 0.0))
        if is_playing and dur_s > 0.0:
            pos_s = min(dur_s, pos_s + max(0.0, now - float(media.get('fetched_mono', now))))
        pos_sec_int = int(pos_s)
        dur_sec_int = int(dur_s)

        now_dt = datetime.now()
        time_str = now_dt.strftime('%I:%M %p').lstrip('0')
        hw = getattr(self.engine, 'hw_telemetry', {}) or {}
        locked = bool(self.engine._latest.get('carrier_detected', False))

        # Organic 6-bar waveform heights
        n_bars = 6
        if not self.engine.enabled and not is_playing:
            bars = (3, 5, 4, 6, 4, 3)
        elif mode_state == 'toast' and self.engine.mode == 'Air Theremin':
            env = min(1.0, getattr(self.engine, '_theremin_env', 0.0) / 0.22)
            t = now * 11.0
            bars = tuple(int(max(4, min(20, 4.0 + env * 16.0 * abs(math.sin(t + i * 0.95))))) for i in range(n_bars))
        else:
            snr_boost = min(1.0, max(0.0, (max(self.engine._latest.get('pos_snr', 1.0), self.engine._latest.get('neg_snr', 1.0)) - 1.0) / 1.6))
            speed = 8.5 if (is_playing or mode_state in ('toast', 'widget')) else 4.0
            t = now * speed
            base = 6.0 if (is_playing or mode_state == 'toast') else (4.0 + snr_boost * 5.0)
            amp = (9.0 if is_playing else 5.0) + snr_boost * 4.0
            bars = tuple(int(max(3, min(18, base + amp * abs(math.sin(t + i * 0.92))))) for i in range(n_bars))

        # Gentle frame-rate-independent 3D hand auto-spin when viewing Page 3 idle
        if not is_capture and full_widget and active_pg == 3 and self._drag_mode != 'hand':
            self.hand_yaw = (self.hand_yaw + dt * 2.1) % (2.0 * math.pi)

        if not is_capture:
            render_key = (
                pw, ph, is_animating, mode_state, active_pg, has_media, is_playing,
                media.get('title', ''), pos_sec_int, dur_sec_int, time_str,
                self.engine.enabled, locked, self.engine.mode, self.engine.snap_count,
                self.engine.sensitivity, self.engine.range_pct, self.engine.rebound_cooldown,
                self.engine.min_speed_hz, int(self.engine.carrier_freq),
                self.engine.has_baseline, self.engine.is_customized() if active_pg == 4 else False,
                round(max(self.engine._latest.get('pos_energy', 0.0), self.engine._latest.get('neg_energy', 0.0)), 4) if active_pg == 4 else 0,
                int((max(self.engine.calibrating_until, self.engine._auto_tune_until) - now) * 4) if max(self.engine.calibrating_until, self.engine._auto_tune_until) > now else 0,
                round(self.hand_yaw, 2) if active_pg == 3 else 0,
                round(self.hand_pitch, 2) if active_pg == 3 else 0,
                round(float(hw.get('cpu_pct', 0.0)), 0), round(float(hw.get('ram_used_gb', 0.0)), 1),
                bars, self.engine.alt_tab_active, getattr(self.engine, 'alt_tab_target_sub', '') if self.engine.alt_tab_active else '',
                self.action_text if mode_state in ('toast', 'compact_action') else ''
            )
            if render_key == self._last_render_key:
                return
            self._last_render_key = render_key

        pad = self.pad
        win_w = self._win_w
        win_h = self._win_h
        s = 1 if (is_animating and not is_capture) else 2

        x_pos = (self.sw - win_w) // 2
        y_pos = max(0, self.y - pad + 4)
        pill_off_x = (win_w - pw) // 2
        pill_off_y = pad - 4
        if not is_capture:
            self._pill_bounds = (x_pos + pill_off_x, y_pos + pill_off_y, x_pos + pill_off_x + pw, y_pos + pill_off_y + ph)

        px1, py1 = pill_off_x * s, pill_off_y * s
        px2, py2 = px1 + pw * s, py1 + ph * s

        # Smooth corner radius morph: full capsule when compact -> 30px Apple squircle when expanded
        if ph <= 40:
            rad = (ph * s) // 2
        else:
            frac = min(1.0, max(0.0, (ph - 40.0) / 110.0))
            rad = int(round(((ph * s) * 0.5) * (1.0 - frac) + (30 * s) * frac))

        use_glow = (ph >= 145 and pw >= 320 and active_pg in (0, 3, 4)) or (mode_state == 'toast')
        glow_col_plate = (
            (accent if has_media else ((48, 209, 88) if locked else (10, 132, 255)))
            if (ph >= 145 and active_pg == 0)
            else ((56, 189, 248) if (ph >= 145 and active_pg in (3, 4)) else accent)
        )
        plate_key = (win_w, win_h, pw, ph, rad, glow_col_plate if use_glow else None, is_animating, s)
        if self._plate_cache is not None and self._plate_cache[0] == plate_key:
            canvas_img = self._plate_cache[1].copy()
        elif is_animating:
            # Fast 1x spring transition path (<1.5ms/frame total!)
            canvas_img = Image.new('RGBA', (win_w * s, win_h * s), (0, 0, 0, 0))
            pdraw = ImageDraw.Draw(canvas_img)
            pdraw.rounded_rectangle([px1 - 2, py1 + 3, px2 + 2, py2 + 8], radius=rad + 2, fill=(0, 0, 0, 52))
            pdraw.rounded_rectangle([px1 - 1, py1 + 2, px2 + 1, py2 + 5], radius=rad + 1, fill=(0, 0, 0, 82))
            pdraw.rounded_rectangle([px1, py1, px2, py2], radius=rad, fill=(10, 10, 13, 248), outline=(255, 255, 255, 34), width=1)
        else:
            canvas_img = Image.new('RGBA', (win_w * s, win_h * s), (0, 0, 0, 0))
            shadow_img = Image.new('RGBA', (win_w * s, win_h * s), (0, 0, 0, 0))
            sdraw = ImageDraw.Draw(shadow_img)
            sdraw.rounded_rectangle([px1, py1 + 8, px2, py2 + 16], radius=rad, fill=(0, 0, 0, 145))
            shadow_img = shadow_img.filter(ImageFilter.GaussianBlur(radius=9))
            canvas_img = Image.alpha_composite(canvas_img, shadow_img)

            pdraw = ImageDraw.Draw(canvas_img)
            pdraw.rounded_rectangle([px1, py1, px2, py2], radius=rad, fill=(10, 10, 13, 248), outline=(255, 255, 255, 32), width=2)
            if use_glow:
                strength = 72 if ph >= 145 else 70
                canvas_img = self._draw_ambient_glow(canvas_img, px1, py1, px2, py2, rad, glow_col_plate, strength=strength)
                pdraw = ImageDraw.Draw(canvas_img)
                pdraw.rounded_rectangle([px1, py1, px2, py2], radius=rad, outline=(255, 255, 255, 34), width=2)
            self._plate_cache = (plate_key, canvas_img)
            canvas_img = canvas_img.copy()

        draw = ImageDraw.Draw(canvas_img)
        new_btns: dict[str, tuple[int, int, int, int]] = {}
        morphing_widget = (not is_capture) and is_animating and (full_widget or self.target_h > 100 or (ph > 66 and mode_state != 'toast'))

        if morphing_widget:
            # Seamless 100+ FPS crossfade & clipped squircle zoom (zero abrupt pop-in at ph==145!)
            open_t = max(0.0, min(1.0, (ph - 36.0) / 142.0))
            if open_t < 0.34:
                c_alpha = max(0.0, min(1.0, 1.0 - (open_t / 0.34)))
                cy = (py1 + py2) // 2
                art = media.get('art') if has_media else None
                if art is not None:
                    a_sm = art.resize((22, 22), Image.Resampling.BILINEAR)
                    if c_alpha < 0.99:
                        r_a, g_a, b_a, al_a = a_sm.split()
                        a_sm = Image.merge('RGBA', (r_a, g_a, b_a, al_a.point(lambda v: int(v * c_alpha))))
                    canvas_img.paste(a_sm, (px1 + 10, cy - 11), a_sm)
                    tx = px1 + 38
                else:
                    tx = px1 + 16
                left_txt = (media['title'][:15] + ('…' if len(media['title']) > 15 else '')) if has_media else time_str
                a_i = int(245 * c_alpha)
                f_sub_cur = self._font_sub_1x or self._font_sub
                draw = ImageDraw.Draw(canvas_img)
                draw.text((tx, cy), left_txt, fill=(242, 242, 247, a_i), font=f_sub_cur, anchor='lm')
                dot_col = (48, 209, 88) if (self.engine.enabled and locked) else ((255, 159, 10) if self.engine.enabled else (130, 130, 138))
                dot_x = px2 - 30
                draw.ellipse([dot_x - 4, cy - 4, dot_x + 4, cy + 4], fill=(*dot_col, a_i))
                for bi in range(3):
                    bh_m = min(11, bars[bi] if (self.engine.enabled or is_playing) else (4, 6, 4)[bi])
                    bx_m = px2 - 20 + bi * 4
                    draw.rounded_rectangle([bx_m, cy - bh_m // 2, bx_m + 2, cy + bh_m // 2], radius=1, fill=(*(accent if is_playing else dot_col), int(225 * c_alpha)))

            if open_t >= 0.12:
                card = self._morph_cards.get(active_pg)
                if card is None:
                    self._render_frame(U, G, POINT, SIZE, BLENDFUNCTION, BITMAPINFOHEADER, capture_page=active_pg)
                    card = self._morph_cards.get(active_pg)
                if card is not None:
                    card_alpha = max(0.0, min(1.0, (open_t - 0.12) / 0.62))
                    scaled_card = card.resize((pw, ph), Image.Resampling.BILINEAR)
                    mask = Image.new('L', (pw, ph), 0)
                    ImageDraw.Draw(mask).rounded_rectangle([0, 0, pw - 1, ph - 1], radius=rad, fill=int(255 * card_alpha))
                    r_c, g_c, b_c, a_c = scaled_card.split()
                    scaled_card = Image.merge('RGBA', (r_c, g_c, b_c, ImageChops.darker(a_c, mask)))
                    canvas_img.alpha_composite(scaled_card, (px1, py1))
                    # Re-draw crisp hairline border on top
                    ImageDraw.Draw(canvas_img).rounded_rectangle([px1, py1, px2, py2], radius=rad, outline=(255, 255, 255, 34), width=1)

        elif ph >= 145 and pw >= 320:
            # ══ FULL INTERACTIVE EXPANDED WIDGET (388x182) ══
            if active_pg == 0:
                glow_col = accent if has_media else ((48, 209, 88) if locked else (10, 132, 255))

                # Top-left 58x58 rounded album art + tiny bottom-right source badge
                ax, ay, asz = px1 + 22 * s, py1 + 20 * s, 56 * s
                art_lg = media.get('art_lg') if has_media else None
                if art_lg is not None:
                    art_fit = art_lg.resize((asz, asz), Image.Resampling.LANCZOS)
                    canvas_img.paste(art_fit, (ax, ay), art_fit)
                    draw = ImageDraw.Draw(canvas_img)
                else:
                    # Sleek Radar dark squircle artwork fallback
                    draw.rounded_rectangle([ax, ay, ax + asz, ay + asz], radius=14 * s, fill=(22, 24, 30, 255), outline=(*glow_col, 140), width=2)
                    cx_a, cy_a = ax + asz // 2, ay + asz // 2
                    for rr, al in ((18 * s, 80), (11 * s, 150), (5 * s, 255)):
                        draw.ellipse([cx_a - rr, cy_a - rr, cx_a + rr, cy_a + rr], outline=(*glow_col, al) if rr > 6 * s else None, fill=(*glow_col, al) if rr <= 6 * s else None, width=2)

                # Tiny overlapping app source badge at bottom-right of album art
                src_name = media.get('source', 'Radar') if has_media else 'Radar'
                badge_col = (30, 215, 96) if 'Spotify' in src_name else ((255, 69, 58) if 'YouTube' in src_name else ((56, 189, 248) if has_media else glow_col))
                bx_s, by_s, br_s = ax + asz - 4 * s, ay + asz - 4 * s, 9 * s
                draw.ellipse([bx_s - br_s - 2, by_s - br_s - 2, bx_s + br_s + 2, by_s + br_s + 2], fill=(10, 10, 13, 255))
                draw.ellipse([bx_s - br_s, by_s - br_s, bx_s + br_s, by_s + br_s], fill=(*badge_col, 255))
                draw.text((bx_s, by_s), src_name[0].upper(), fill=(10, 10, 13, 255), font=self._font_small, anchor='mm')

                # Track Metadata (Title, Artist, Playing from Source)
                tx = ax + asz + 14 * s
                if has_media:
                    t_str = media['title'][:22] + ('…' if len(media['title']) > 22 else '')
                    a_str = media['artist'][:26] + ('…' if len(media['artist']) > 26 else '')
                    s_str = f"Playing from {src_name}"
                else:
                    t_str = self.engine.current_context_label if self.engine.enabled else 'Acoustic Radar'
                    a_str = f"{self.engine.mode}" if self.engine.enabled else 'Standby · Click Web UI to start'
                    s_str = f"Carrier {int(self.engine.carrier_freq)} Hz · {'Locked' if locked else 'Idle'}"
                draw.text((tx, ay + 11 * s), t_str, fill=(248, 248, 250, 255), font=self._font_title, anchor='lm')
                draw.text((tx, ay + 30 * s), a_str, fill=(195, 195, 204, 255), font=self._font_sub, anchor='lm')
                draw.text((tx, ay + 47 * s), s_str, fill=(148, 148, 158, 255), font=self._font_small, anchor='lm')

                # Top-right album-tinted waveform bars (exact Midnight City / Raya layout)
                wx0 = px2 - 58 * s
                wy_c = ay + 24 * s
                for idx, bh in enumerate(bars):
                    bx = wx0 + idx * 5 * s
                    bhs = max(4, min(18, bh)) * s
                    draw.rounded_rectangle([bx, wy_c - bhs // 2, bx + 2 * s, wy_c + bhs // 2], radius=s, fill=(*glow_col, 240))

                # Scrubber Progress Bar Row
                bar_y = py1 + 104 * s
                bar_x1 = px1 + 54 * s
                bar_x2 = px2 - 68 * s
                if has_media and dur_s > 0.0:
                    l_tm = self._fmt_mmss(pos_s)
                    r_tm = self._fmt_mmss(max(0.0, dur_s - pos_s), negative=True)
                    frac_p = min(1.0, max(0.0, pos_s / dur_s))
                else:
                    l_tm = '19.5k' if self.engine.carrier_freq == 19500 else f"{self.engine.carrier_freq / 1000:.1f}k"
                    snr_db = float(self.engine._latest.get('carrier_snr_db', 0.0))
                    r_tm = f"{snr_db:.0f} dB" if self.engine.enabled else 'OFF'
                    frac_p = min(1.0, max(0.08, snr_db / 55.0)) if self.engine.enabled else 0.0

                draw.text((px1 + 22 * s, bar_y), l_tm, fill=(160, 160, 168, 255), font=self._font_small, anchor='lm')
                draw.text((px2 - 26 * s, bar_y), r_tm, fill=(160, 160, 168, 255), font=self._font_small, anchor='rm')
                draw.rounded_rectangle([bar_x1, bar_y - 2 * s, bar_x2, bar_y + 2 * s], radius=2 * s, fill=(255, 255, 255, 42))
                fill_x = int(bar_x1 + (bar_x2 - bar_x1) * frac_p)
                if fill_x > bar_x1 + 2 * s:
                    draw.rounded_rectangle([bar_x1, bar_y - 2 * s, fill_x, bar_y + 2 * s], radius=2 * s, fill=(*glow_col, 255))
                kr = 5 * s
                draw.ellipse([fill_x - kr, bar_y - kr, fill_x + kr, bar_y + kr], fill=(*glow_col, 255))
                draw.ellipse([fill_x - 3 * s, bar_y - 3 * s, fill_x + 3 * s, bar_y + 3 * s], fill=(255, 255, 255, 255))

                # Bottom Transport Row: Left compact Gesture Toggle shortcut + Centered Prev / Play-Pause / Next
                ctrl_y = py1 + 146 * s
                # Tiny clickable shortcut button to enable/disable gesture controls directly from Page 0
                rx_b = px1 + 34 * s
                g_ring = (48, 209, 88) if (self.engine.enabled and locked) else ((255, 159, 10) if self.engine.enabled else (95, 95, 104))
                draw.ellipse([rx_b - 13 * s, ctrl_y - 13 * s, rx_b + 13 * s, ctrl_y + 13 * s], fill=(24, 26, 32, 255), outline=(*g_ring, 210), width=2)
                # Mini radar wave/hand glyph inside circle
                draw.ellipse([rx_b - 3 * s, ctrl_y - 3 * s, rx_b + 3 * s, ctrl_y + 3 * s], fill=(*g_ring, 255))
                draw.arc([rx_b - 7 * s, ctrl_y - 7 * s, rx_b + 7 * s, ctrl_y + 7 * s], start=210, end=330, fill=(*g_ring, 220), width=2)
                draw.arc([rx_b - 10 * s, ctrl_y - 10 * s, rx_b + 10 * s, ctrl_y + 10 * s], start=215, end=325, fill=(*g_ring, 150), width=2)
                dot_c = (48, 209, 88) if self.engine.enabled else (110, 110, 118)
                draw.ellipse([rx_b + 6 * s, ctrl_y + 6 * s, rx_b + 13 * s, ctrl_y + 13 * s], fill=(*dot_c, 255), outline=(10, 10, 13, 255), width=2)
                new_btns['toggle_gestures'] = ((rx_b - 16 * s) // s, (ctrl_y - 16 * s) // s, (rx_b + 16 * s) // s, (ctrl_y + 16 * s) // s)

                # Vector Transport Buttons (centered)
                cx_ctrl = (px1 + px2 - 14 * s) // 2
                prev_x = cx_ctrl - 58 * s
                next_x = cx_ctrl + 58 * s

                # Previous (|◀◀)
                draw.rectangle([prev_x - 9 * s, ctrl_y - 7 * s, prev_x - 6 * s, ctrl_y + 7 * s], fill=(*glow_col, 220))
                draw.polygon([(prev_x - 5 * s, ctrl_y), (prev_x + 3 * s, ctrl_y - 7 * s), (prev_x + 3 * s, ctrl_y + 7 * s)], fill=(*glow_col, 220))
                draw.polygon([(prev_x + 2 * s, ctrl_y), (prev_x + 10 * s, ctrl_y - 7 * s), (prev_x + 10 * s, ctrl_y + 7 * s)], fill=(*glow_col, 220))
                new_btns['prev'] = ((prev_x - 20 * s) // s, (ctrl_y - 20 * s) // s, (prev_x + 20 * s) // s, (ctrl_y + 20 * s) // s)

                # Center Play / Pause Tinted Circle
                p_r = 21 * s
                draw.ellipse([cx_ctrl - p_r, ctrl_y - p_r, cx_ctrl + p_r, ctrl_y + p_r], fill=(*glow_col, 52))
                if is_playing:
                    draw.rounded_rectangle([cx_ctrl - 6 * s, ctrl_y - 8 * s, cx_ctrl - 2 * s, ctrl_y + 8 * s], radius=2, fill=(*glow_col, 255))
                    draw.rounded_rectangle([cx_ctrl + 2 * s, ctrl_y - 8 * s, cx_ctrl + 6 * s, ctrl_y + 8 * s], radius=2, fill=(*glow_col, 255))
                else:
                    draw.polygon([(cx_ctrl - 5 * s, ctrl_y - 9 * s), (cx_ctrl - 5 * s, ctrl_y + 9 * s), (cx_ctrl + 9 * s, ctrl_y)], fill=(*glow_col, 255))
                new_btns['play_pause'] = ((cx_ctrl - p_r) // s, (ctrl_y - p_r) // s, (cx_ctrl + p_r) // s, (ctrl_y + p_r) // s)

                # Next (▶▶|)
                draw.polygon([(next_x - 10 * s, ctrl_y - 7 * s), (next_x - 10 * s, ctrl_y + 7 * s), (next_x - 2 * s, ctrl_y)], fill=(*glow_col, 220))
                draw.polygon([(next_x - 3 * s, ctrl_y - 7 * s), (next_x - 3 * s, ctrl_y + 7 * s), (next_x + 5 * s, ctrl_y)], fill=(*glow_col, 220))
                draw.rectangle([next_x + 6 * s, ctrl_y - 7 * s, next_x + 9 * s, ctrl_y + 7 * s], fill=(*glow_col, 220))
                new_btns['next'] = ((next_x - 20 * s) // s, (ctrl_y - 20 * s) // s, (next_x + 20 * s) // s, (ctrl_y + 20 * s) // s)

            elif active_pg == 1:
                # ══ PAGE 1: HARDWARE & RADAR MONITOR (Screenshot 3 top-right match!) ══
                draw.text((px1 + 22 * s, py1 + 22 * s), 'Hardware Monitor', fill=(245, 245, 247, 255), font=self._font, anchor='lm')
                cpu_pct = float(hw.get('cpu_pct', 0.0))
                ram_u = float(hw.get('ram_used_gb', 0.0))
                ram_t = float(hw.get('ram_total_gb', 16.0))
                ram_p = float(hw.get('ram_pct', 0.0))
                c_snr = float(self.engine._latest.get('carrier_snr_db', 0.0))
                d_cfar = max(float(self.engine._latest.get('pos_cfar', 1.0)), float(self.engine._latest.get('neg_cfar', 1.0)))
                mode_short = 'Auto' if 'Auto' in self.engine.mode else self.engine.mode[:10]

                tiles = [
                    ('CPU', f"{cpu_pct:.0f}%", min(1.0, cpu_pct / 100.0), (50, 173, 230)),
                    ('CARRIER', f"{c_snr:.1f} dB" if self.engine.enabled else 'OFF', min(1.0, c_snr / 55.0) if self.engine.enabled else 0.0, (48, 209, 88) if locked else (255, 159, 10)),
                    ('RAM', f"{ram_u:.1f}/{ram_t:.0f}G", min(1.0, ram_p / 100.0), (255, 159, 10)),
                    ('DOPPLER', f"{d_cfar:.1f}x", min(1.0, d_cfar / 5.0), (56, 189, 248)),
                    ('MODE', mode_short, 1.0 if self.engine.enabled else 0.25, (10, 132, 255)),
                    ('SNAPS', f"{self.engine.snap_count} armed", min(1.0, 0.35 + (self.engine.snap_count % 5) * 0.15), (191, 90, 242)),
                ]
                col_w = 160 * s
                row_h = 41 * s
                gx0 = px1 + 20 * s
                gy0 = py1 + 40 * s
                for idx, (lbl, val, pct, col) in enumerate(tiles):
                    c = idx % 2
                    r = idx // 2
                    tx1 = gx0 + c * (col_w + 10 * s)
                    ty1 = gy0 + r * (row_h + 7 * s)
                    tx2 = tx1 + col_w
                    ty2 = ty1 + row_h
                    draw.rounded_rectangle([tx1, ty1, tx2, ty2], radius=10 * s, fill=(24, 25, 30, 255), outline=(255, 255, 255, 18), width=1)
                    # Mini colored icon square on left
                    ix, iy = tx1 + 14 * s, (ty1 + ty2) // 2
                    draw.rounded_rectangle([ix - 6 * s, iy - 6 * s, ix + 6 * s, iy + 6 * s], radius=3 * s, fill=(*col, 55), outline=(*col, 220), width=1)
                    draw.text((tx1 + 26 * s, ty1 + 11 * s), lbl, fill=(142, 142, 147, 255), font=self._font_small, anchor='lm')
                    draw.text((tx1 + 26 * s, ty1 + 26 * s), val, fill=(245, 245, 247, 255), font=self._font_sub, anchor='lm')
                    # Bottom progress hairline
                    bx1, bx2 = tx1 + 10 * s, tx2 - 10 * s
                    by_l = ty2 - 4 * s
                    draw.rounded_rectangle([bx1, by_l, bx2, by_l + 2 * s], radius=s, fill=(255, 255, 255, 24))
                    if pct > 0.02:
                        draw.rounded_rectangle([bx1, by_l, int(bx1 + (bx2 - bx1) * pct), by_l + 2 * s], radius=s, fill=(*col, 245))

            elif active_pg == 2:
                # ══ PAGE 2: CALENDAR WIDGET (Screenshot 1 bottom match!) ══
                cx1, cy1, cx2, cy2 = px1 + 20 * s, py1 + 18 * s, px1 + 124 * s, py2 - 18 * s
                draw.rounded_rectangle([cx1, cy1, cx2, cy2], radius=18 * s, fill=(24, 25, 30, 255), outline=(255, 255, 255, 18), width=1)
                cm_x = (cx1 + cx2) // 2
                draw.text((cm_x, cy1 + 18 * s), now_dt.strftime('%B'), fill=(56, 189, 248, 255), font=self._font_sub, anchor='mm')
                draw.text((cm_x, cy1 + 33 * s), str(now_dt.year), fill=(150, 150, 158, 255), font=self._font_small, anchor='mm')
                draw.text((cm_x, cy1 + 76 * s), str(now_dt.day), fill=(250, 250, 252, 255), font=self._font_big, anchor='mm')
                draw.text((cm_x, cy2 - 18 * s), now_dt.strftime('%A'), fill=(170, 170, 178, 255), font=self._font_sub, anchor='mm')

                # Right 7-column month grid
                calendar.setfirstweekday(calendar.SUNDAY)
                weeks = calendar.monthcalendar(now_dt.year, now_dt.month)
                gx_start = cx2 + 24 * s
                col_step = 30 * s
                gy_hdr = py1 + 28 * s
                for di, dname in enumerate(('S', 'M', 'T', 'W', 'T', 'F', 'S')):
                    draw.text((gx_start + di * col_step, gy_hdr), dname, fill=(142, 142, 147, 255), font=self._font_small, anchor='mm')
                row_step = 21 * s
                for ri, wk in enumerate(weeks[:6]):
                    ry = gy_hdr + 22 * s + ri * row_step
                    for ci, day_num in enumerate(wk):
                        if day_num == 0:
                            continue
                        dx = gx_start + ci * col_step
                        if day_num == now_dt.day:
                            hr = 10 * s
                            draw.ellipse([dx - hr, ry - hr, dx + hr, ry + hr], fill=(56, 189, 248, 255))
                            draw.text((dx, ry), str(day_num), fill=(10, 10, 13, 255), font=self._font_small, anchor='mm')
                        else:
                            is_past = day_num < now_dt.day
                            fg = (120, 120, 128, 255) if is_past else (240, 240, 244, 255)
                            draw.text((dx, ry), str(day_num), fill=fg, font=self._font_small, anchor='mm')

            elif active_pg == 3:
                # ══ PAGE 3: INTERACTIVE 3D HAND SCAN & GESTURE CONTROL STUDIO ══
                vx1, vy1, vx2, vy2 = px1 + 18 * s, py1 + 18 * s, px1 + 162 * s, py2 - 18 * s
                draw.rounded_rectangle([vx1, vy1, vx2, vy2], radius=16 * s, fill=(17, 19, 26, 255), outline=(56, 189, 248, 45), width=2)
                new_btns['hand_viewport'] = (vx1 // s, vy1 // s, vx2 // s, vy2 // s)

                # Ultrasonic holographic radar rings inside 3D scan bay
                hcx, hcy = (vx1 + vx2) // 2, (vy1 + vy2) // 2 + 4 * s
                scan_col = (48, 209, 88) if (self.engine.enabled and locked) else ((56, 189, 248) if self.engine.enabled else (110, 120, 136))
                for rr, op in ((56 * s, 32), (38 * s, 44), (20 * s, 56)):
                    draw.ellipse([hcx - rr, hcy - rr, hcx + rr, hcy + rr], outline=(*scan_col, op), width=1)

                # Project 21-landmark 3D hand with live yaw/pitch rotation & Doppler Z-pulse
                cyaw, syaw = math.cos(self.hand_yaw), math.sin(self.hand_yaw)
                cpit, spit = math.cos(self.hand_pitch), math.sin(self.hand_pitch)
                snr_peak = max(float(self.engine._latest.get('pos_snr', 1.0)), float(self.engine._latest.get('neg_snr', 1.0)))
                z_boost = min(0.22, max(0.0, (snr_peak - 1.2) * 0.08)) if self.engine.enabled else 0.0
                scale_3d = 66.0 * s * (1.0 + z_boost)

                proj = []
                for hx, hy, hz in HAND3D_PTS:
                    # Rotate around Y (yaw) then X (pitch)
                    x1r = hx * cyaw + hz * syaw
                    z1r = -hx * syaw + hz * cyaw
                    y2r = hy * cpit - z1r * spit
                    z2r = hy * spit + z1r * cpit
                    persp = 2.6 / max(1.0, 2.6 - z2r)
                    sx = hcx + int(round(x1r * scale_3d * persp))
                    sy = hcy + int(round(y2r * scale_3d * persp))
                    proj.append((sx, sy, z2r))

                # Depth-sort bones back-to-front so front fingers render cleanly over palm
                bones_sorted = sorted(HAND3D_BONES, key=lambda b: (proj[b[0]][2] + proj[b[1]][2]) * 0.5)
                for a, b in bones_sorted:
                    x_a, y_a, z_a = proj[a]
                    x_b, y_b, z_b = proj[b]
                    depth_f = max(0.35, min(1.0, 0.72 + (z_a + z_b) * 0.35))
                    alpha_l = int(195 * depth_f)
                    draw.line([(x_a, y_a), (x_b, y_b)], fill=(*scan_col, alpha_l), width=3)

                for j_idx, (jx, jy, jz) in sorted(enumerate(proj), key=lambda t: t[1][2]):
                    depth_f = max(0.4, min(1.0, 0.75 + jz * 0.4))
                    jr = (3.8 if j_idx in HAND3D_TIPS else 2.5) * s
                    j_col = (240, 252, 255) if j_idx in HAND3D_TIPS else scan_col
                    draw.ellipse([jx - jr, jy - jr, jx + jr, jy + jr], fill=(*j_col, int(245 * depth_f)))

                draw.text((vx1 + 10 * s, vy1 + 10 * s), '3D HAND · DRAG', fill=(135, 148, 165, 220), font=self._font_small, anchor='lm')

                # ── Right Panel: Complete Gesture Controls Studio ──
                rx1, rx2 = vx2 + 12 * s, px2 - 22 * s
                # 1. Gestures ON / OFF Power Pill
                py_tog1, py_tog2 = py1 + 18 * s, py1 + 46 * s
                tog_bg = (30, 145, 70, 230) if self.engine.enabled else (30, 32, 40, 255)
                tog_out = (48, 209, 88, 220) if self.engine.enabled else (255, 255, 255, 30)
                draw.rounded_rectangle([rx1, py_tog1, rx2, py_tog2], radius=12 * s, fill=tog_bg, outline=tog_out, width=2)
                tog_lbl = 'Gestures: ON' if self.engine.enabled else 'Gestures: OFF'
                draw.text((rx1 + 12 * s, (py_tog1 + py_tog2) // 2), tog_lbl, fill=(248, 248, 250, 255), font=self._font_sub, anchor='lm')
                sw_x = (rx2 - 14 * s) if self.engine.enabled else (rx2 - 24 * s)
                draw.rounded_rectangle([rx2 - 32 * s, py_tog1 + 6 * s, rx2 - 8 * s, py_tog2 - 6 * s], radius=8 * s, fill=(10, 12, 16, 180))
                draw.ellipse([sw_x - 5 * s, (py_tog1 + py_tog2) // 2 - 5 * s, sw_x + 5 * s, (py_tog1 + py_tog2) // 2 + 5 * s], fill=(248, 250, 252, 255))
                new_btns['toggle_gestures'] = (rx1 // s, py_tog1 // s, rx2 // s, py_tog2 // s)

                # 2. Mode Selector Row (< Mode >)
                my1, my2 = py1 + 54 * s, py1 + 82 * s
                draw.rounded_rectangle([rx1, my1, rx2, my2], radius=10 * s, fill=(24, 25, 32, 255), outline=(255, 255, 255, 24), width=1)
                m_disp = 'Auto (Context)' if 'Auto' in self.engine.mode else ('Media Control' if self.engine.mode == 'Spotify' else self.engine.mode[:15])
                mc_y = (my1 + my2) // 2
                draw.text((rx1 + 11 * s, mc_y), '‹', fill=(180, 184, 194, 255), font=self._font, anchor='mm')
                draw.text(((rx1 + rx2) // 2, mc_y), m_disp, fill=(242, 244, 248, 255), font=self._font_small, anchor='mm')
                draw.text((rx2 - 11 * s, mc_y), '›', fill=(180, 184, 194, 255), font=self._font, anchor='mm')
                m_mid = (rx1 + rx2) // 2
                new_btns['mode_prev'] = (rx1 // s, my1 // s, m_mid // s, my2 // s)
                new_btns['mode_next'] = ((m_mid + 1) // s, my1 // s, rx2 // s, my2 // s)

                # 3. Interactive Sensitivity Slider (20% - 100%)
                sy1, sy2 = py1 + 90 * s, py1 + 124 * s
                draw.text((rx1 + 2 * s, sy1 + 7 * s), 'SENSITIVITY', fill=(142, 145, 155, 255), font=self._font_small, anchor='lm')
                draw.text((rx2 - 2 * s, sy1 + 7 * s), f"{self.engine.sensitivity}%", fill=(56, 189, 248, 255), font=self._font_small, anchor='rm')
                tr_y = sy1 + 24 * s
                draw.rounded_rectangle([rx1 + 2 * s, tr_y - 3 * s, rx2 - 2 * s, tr_y + 3 * s], radius=3 * s, fill=(255, 255, 255, 34))
                s_frac = max(0.0, min(1.0, (self.engine.sensitivity - 20.0) / 80.0))
                s_fill = int(rx1 + 2 * s + ((rx2 - rx1 - 4 * s) * s_frac))
                draw.rounded_rectangle([rx1 + 2 * s, tr_y - 3 * s, max(rx1 + 6 * s, s_fill), tr_y + 3 * s], radius=3 * s, fill=(56, 189, 248, 255))
                draw.ellipse([s_fill - 6 * s, tr_y - 6 * s, s_fill + 6 * s, tr_y + 6 * s], fill=(248, 250, 255, 255), outline=(56, 189, 248, 255), width=2)
                new_btns['sens_slider'] = (rx1 // s, sy1 // s, rx2 // s, sy2 // s)

                # 4. Carrier Frequency Pills (18.6k | 19.0k | 19.5k)
                fy1, fy2 = py1 + 132 * s, py1 + 158 * s
                pill_w = (rx2 - rx1 - 8 * s) // 3
                for fi, (f_val, f_lbl) in enumerate(((CARRIER_LOW, '18.6k'), (CARRIER_MID, '19.0k'), (CARRIER_HIGH, '19.5k'))):
                    fx1 = rx1 + fi * (pill_w + 4 * s)
                    fx2 = fx1 + pill_w
                    is_f = (abs(self.engine.carrier_freq - f_val) < 120.0)
                    f_bg = (56, 189, 248, 52) if is_f else (24, 25, 32, 255)
                    f_ol = (56, 189, 248, 220) if is_f else (255, 255, 255, 22)
                    draw.rounded_rectangle([fx1, fy1, fx2, fy2], radius=8 * s, fill=f_bg, outline=f_ol, width=1)
                    draw.text(((fx1 + fx2) // 2, (fy1 + fy2) // 2), f_lbl, fill=(245, 248, 252, 255) if is_f else (150, 154, 165, 255), font=self._font_small, anchor='mm')
                    new_btns[f'freq_{int(round(f_val))}'] = (fx1 // s, fy1 // s, fx2 // s, fy2 // s)

            else:
                # ══ PAGE 4: ACOUSTIC RANGE, RETURN LOCK & ROOM CALIBRATION ══
                vx1, vy1, vx2, vy2 = px1 + 18 * s, py1 + 18 * s, px1 + 162 * s, py2 - 18 * s
                draw.rounded_rectangle([vx1, vy1, vx2, vy2], radius=16 * s, fill=(17, 19, 26, 255), outline=(56, 189, 248, 45), width=2)

                # Live Ultrasonic Reach Scope (shows active zone radius vs live room/chair echo ping)
                sc_cx = (vx1 + vx2) // 2
                sc_cy = vy1 + 65 * s
                max_r = 40 * s
                r_frac = max(0.0, min(1.0, (self.engine.range_pct - 15.0) / 85.0))
                reach_r = int(14 * s + r_frac * (max_r - 14 * s))
                # Outer room zone (ignored faint rings)
                for rr in (max_r, int(max_r * 0.66), int(max_r * 0.33)):
                    draw.ellipse([sc_cx - rr, sc_cy - rr, sc_cx + rr, sc_cy + rr], outline=(100, 110, 128, 48), width=1)
                # Active detection bubble matching Reach slider
                draw.ellipse([sc_cx - reach_r, sc_cy - reach_r, sc_cx + reach_r, sc_cy + reach_r], fill=(56, 189, 248, 36), outline=(56, 189, 248, 200), width=2)

                # Live room/hand echo ring mapped onto scope (0..0.065)
                live_e = max(float(self.engine._latest.get('pos_energy', 0.0)), float(self.engine._latest.get('neg_energy', 0.0)))
                _, _, e_gate, _ = self.engine.get_thresholds(float(self.engine._latest.get('carrier_pwr', 0.25)))
                # Echo pulse: close strong wave maps near center (inside active bubble), weak chair move maps far out
                ping_r = int(max(6 * s, min(max_r, max_r - min(1.0, live_e / 0.065) * (max_r - 8 * s))))
                hits_zone = (live_e >= e_gate) and self.engine.enabled
                ping_col = (48, 209, 88) if hits_zone else (255, 159, 10)
                if self.engine.enabled:
                    draw.ellipse([sc_cx - ping_r, sc_cy - ping_r, sc_cx + ping_r, sc_cy + ping_r], outline=(*ping_col, 220), width=2)
                draw.ellipse([sc_cx - 4 * s, sc_cy - 4 * s, sc_cx + 4 * s, sc_cy + 4 * s], fill=(240, 248, 255, 255))

                is_tuning = self.engine._auto_tune_active and (self.engine._auto_tune_until > now)
                is_cal = is_tuning or (self.engine.calibrating_until > now)
                zone_cm = int(15 + r_frac * 55)
                has_base = self.engine.has_baseline
                is_custom = has_base and self.engine.is_customized()
                if is_tuning:
                    rem = max(0.0, self.engine._auto_tune_until - now)
                    status_txt = f"Scan {self.engine.carrier_freq / 1000.0:.1f}k ({rem:.1f}s)"
                    status_col = (56, 189, 248, 255)
                elif is_cal:
                    status_txt = f"Listening {max(0.0, self.engine.calibrating_until - now):.1f}s"
                    status_col = (56, 189, 248, 255)
                elif is_custom:
                    status_txt = f"Custom • ~{zone_cm} cm"
                    status_col = (255, 179, 64, 255)
                elif has_base:
                    status_txt = f"Base • ~{zone_cm} cm"
                    status_col = (120, 224, 155, 255)
                else:
                    status_txt = f"Auto 1st • ~{zone_cm} cm"
                    status_col = (142, 148, 162, 255)
                draw.text((sc_cx, vy1 + 11 * s), status_txt, fill=status_col, font=self._font_small, anchor='mm')

                # Bottom of left bay: Redo Env Test button + Restore Base Settings shortcut
                gap_b = 5 * s
                bw_tot = (vx2 - 8 * s) - (vx1 + 8 * s) - gap_b
                bw_l = bw_tot // 2
                cb1, cb2 = vx1 + 8 * s, vx1 + 8 * s + bw_l
                rb1, rb2 = cb2 + gap_b, vx2 - 8 * s
                cby1, cby2 = vy2 - 30 * s, vy2 - 8 * s

                c_bg = (56, 189, 248, 65) if is_cal else (28, 32, 42, 255)
                c_ol = (56, 189, 248, 230) if is_cal else (255, 255, 255, 34)
                draw.rounded_rectangle([cb1, cby1, cb2, cby2], radius=8 * s, fill=c_bg, outline=c_ol, width=1)
                c_lbl = 'Testing...' if is_cal else 'Re-Test'
                draw.text(((cb1 + cb2) // 2, (cby1 + cby2) // 2), c_lbl, fill=(245, 248, 252, 255), font=self._font_small, anchor='mm')
                new_btns['retest_env'] = (cb1 // s, cby1 // s, cb2 // s, cby2 // s)

                if is_custom:
                    b_bg, b_ol = (255, 159, 10, 48), (255, 159, 10, 225)
                    b_lbl, b_tcol = 'Reset Base', (255, 214, 145, 255)
                elif has_base:
                    b_bg, b_ol = (48, 209, 88, 28), (48, 209, 88, 130)
                    b_lbl, b_tcol = 'On Base', (168, 240, 190, 255)
                else:
                    b_bg, b_ol = (24, 26, 33, 255), (255, 255, 255, 22)
                    b_lbl, b_tcol = 'Base', (120, 126, 138, 255)
                draw.rounded_rectangle([rb1, cby1, rb2, cby2], radius=8 * s, fill=b_bg, outline=b_ol, width=1)
                draw.text(((rb1 + rb2) // 2, (cby1 + cby2) // 2), b_lbl, fill=b_tcol, font=self._font_small, anchor='mm')
                new_btns['restore_base'] = (rb1 // s, cby1 // s, rb2 // s, cby2 // s)

                # ── Right Panel: Environment Presets + 3 Precision Sliders ──
                rx1, rx2 = vx2 + 12 * s, px2 - 22 * s
                # 1. Environment Presets (Close | Normal | Room)
                py1_p, py2_p = py1 + 18 * s, py1 + 42 * s
                pw_p = (rx2 - rx1 - 8 * s) // 3
                presets = (('close', 'Close', 45), ('normal', 'Normal', 76), ('room', 'Room', 96))
                for pi, (p_key, p_lbl, p_target_r) in enumerate(presets):
                    px_a = rx1 + pi * (pw_p + 4 * s)
                    px_b = px_a + pw_p
                    is_p = (abs(self.engine.range_pct - p_target_r) <= 4)
                    draw.rounded_rectangle([px_a, py1_p, px_b, py2_p], radius=8 * s, fill=(56, 189, 248, 52) if is_p else (24, 25, 32, 255), outline=(56, 189, 248, 220) if is_p else (255, 255, 255, 24), width=1)
                    draw.text(((px_a + px_b) // 2, (py1_p + py2_p) // 2), p_lbl, fill=(245, 248, 252, 255) if is_p else (155, 160, 170, 255), font=self._font_small, anchor='mm')
                    new_btns[f'preset_{p_key}'] = (px_a // s, py1_p // s, px_b // s, py2_p // s)

                # 2. Three Precision Sliders: REACH, RETURN LOCK, MIN SPEED
                sliders = [
                    ('range_slider', 'REACH (DISTANCE)', f"{self.engine.range_pct}%", r_frac, (48, 209, 88)),
                    ('rebound_slider', 'RETURN LOCK', f"{self.engine.rebound_cooldown:.2f}s", max(0.0, min(1.0, (self.engine.rebound_cooldown - 0.5) / 1.7)), (255, 159, 10)),
                    ('speed_slider', 'MIN SPEED', f"{self.engine.min_speed_hz} Hz", max(0.0, min(1.0, (self.engine.min_speed_hz - 32.0) / 42.0)), (191, 90, 242)),
                ]
                for si, (s_key, s_lbl, s_val, s_fr, s_col) in enumerate(sliders):
                    sy_a = py1 + (50 + si * 38) * s
                    sy_b = sy_a + 32 * s
                    draw.text((rx1 + 2 * s, sy_a + 7 * s), s_lbl, fill=(142, 145, 155, 255), font=self._font_small, anchor='lm')
                    draw.text((rx2 - 2 * s, sy_a + 7 * s), s_val, fill=(*s_col, 255), font=self._font_small, anchor='rm')
                    ty_s = sy_a + 22 * s
                    draw.rounded_rectangle([rx1 + 2 * s, ty_s - 2 * s, rx2 - 2 * s, ty_s + 2 * s], radius=2 * s, fill=(255, 255, 255, 34))
                    sf_x = int(rx1 + 2 * s + ((rx2 - rx1 - 4 * s) * s_fr))
                    draw.rounded_rectangle([rx1 + 2 * s, ty_s - 2 * s, max(rx1 + 6 * s, sf_x), ty_s + 2 * s], radius=2 * s, fill=(*s_col, 255))
                    draw.ellipse([sf_x - 5 * s, ty_s - 5 * s, sf_x + 5 * s, ty_s + 5 * s], fill=(248, 250, 255, 255), outline=(*s_col, 255), width=2)
                    new_btns[s_key] = (rx1 // s, sy_a // s, rx2 // s, sy_b // s)

            # Far-right 5 vertical page dots (dots 0..4 jump directly to Pages 0..4)
            dot_rx = px2 - 14 * s
            dot_cy = (py1 + py2) // 2
            for di in range(5):
                dy = dot_cy + (di - 2) * 9 * s
                active = (di == active_pg)
                dr = (3 * s) if active else (2 * s)
                dcol = (248, 248, 250, 255) if active else (105, 105, 112, 200)
                draw.ellipse([dot_rx - dr, dy - dr, dot_rx + dr, dy + dr], fill=dcol)
                if di < self.num_pages:
                    new_btns[f'dot_{di}'] = ((dot_rx - 10 * s) // s, (dy - 5 * s) // s, (dot_rx + 10 * s) // s, (dy + 5 * s) // s)

        elif mode_state == 'toast':
            # ══ COMPACT NOTIFICATION / ACTION MORPH CARD ══
            cy = (py1 + py2) // 2
            art = media.get('art') if has_media else None
            f_main_cur = (self._font_1x or self._font) if s == 1 else self._font
            f_sub_cur = (self._font_sub_1x or self._font_sub) if s == 1 else self._font_sub
            if art is not None and (cur_text == media.get('title') or 'Play' in cur_text or 'Track' in cur_text):
                art_t = art if s == 2 else art.resize((21, 21), Image.Resampling.BILINEAR)
                canvas_img.paste(art_t, (px1 + 12 * s, cy - art_t.size[1] // 2), art_t)
                draw = ImageDraw.Draw(canvas_img)
                tx = px1 + 12 * s + art_t.size[0] + 10 * s
            else:
                bx, br = px1 + 28 * s, 15 * s
                draw.ellipse([bx - br, cy - br, bx + br, cy + br], fill=(*accent, 48), outline=(*accent, 210), width=max(1, s))
                draw.ellipse([bx - 5 * s, cy - 5 * s, bx + 5 * s, cy + 5 * s], fill=(*accent, 255))
                tx = px1 + 52 * s
            t_trim = cur_text[:20] + ('…' if len(cur_text) > 20 else '')
            s_trim = (subtitle or '')[:26] + ('…' if len(subtitle or '') > 26 else '')
            draw.text((tx, cy - 8 * s), t_trim, fill=(248, 248, 250, 255), font=f_main_cur, anchor='lm')
            draw.text((tx, cy + 9 * s), s_trim, fill=(160, 160, 168, 255), font=f_sub_cur, anchor='lm')
            bx0 = px2 - 44 * s
            for idx, bh in enumerate(bars):
                bx = bx0 + idx * 5 * s
                bhs = max(4, min(18, bh)) * s
                draw.rounded_rectangle([bx, cy - bhs // 2, bx + 2 * s, cy + bhs // 2], radius=s, fill=(*accent, 240))

        else:
            # ══ COMPACT RESTING CAPSULE (Screenshot 3 bottom-right style!) ══
            cy = (py1 + py2) // 2
            art = media.get('art') if has_media else None
            f_sub_cur = (self._font_sub_1x or self._font_sub) if s == 1 else self._font_sub
            if mode_state == 'compact_action':
                left_txt = cur_text[:15] + ('…' if len(cur_text) > 15 else '')
            elif has_media:
                t_raw = media['title']
                left_txt = t_raw[:15] + ('…' if len(t_raw) > 15 else '')
            else:
                left_txt = time_str

            if art is not None:
                a_sm = art.resize((22 * s, 22 * s), Image.Resampling.BILINEAR if is_animating else Image.Resampling.LANCZOS)
                canvas_img.paste(a_sm, (px1 + 10 * s, cy - 11 * s), a_sm)
                draw = ImageDraw.Draw(canvas_img)
                tx = px1 + 38 * s
            else:
                tx = px1 + 16 * s

            draw.text((tx, cy), left_txt, fill=(242, 242, 247, 255), font=f_sub_cur, anchor='lm')

            # Hairline vertical separator + right status badge/dot
            sep_x = px2 - 46 * s
            draw.line([(sep_x, cy - 8 * s), (sep_x, cy + 8 * s)], fill=(255, 255, 255, 36), width=max(1, s))
            dot_col = (48, 209, 88) if (self.engine.enabled and locked) else ((255, 159, 10) if self.engine.enabled else (130, 130, 138))
            dot_x = px2 - 30 * s
            draw.ellipse([dot_x - 4 * s, cy - 4 * s, dot_x + 4 * s, cy + 4 * s], fill=(*dot_col, 255))
            # Mini 3-bar status wave on right
            for bi in range(3):
                bh_m = (bars[bi] if self.engine.enabled or is_playing else (4, 6, 4)[bi]) * s
                bh_m = min(11 * s, bh_m)
                bx_m = px2 - 20 * s + bi * 4 * s
                draw.rounded_rectangle([bx_m, cy - bh_m // 2, bx_m + 2 * s, cy + bh_m // 2], radius=s, fill=(*(accent if is_playing else dot_col), 225))

        if not is_capture:
            if new_btns or not morphing_widget:
                self._btn_rects = new_btns

        if s == 1:
            final = canvas_img
        else:
            resample_mode = Image.Resampling.BILINEAR if (is_animating or self._drag_mode == 'hand') else Image.Resampling.LANCZOS
            final = canvas_img.resize((win_w, win_h), resample_mode)

        if is_capture or (ph >= 145 and pw >= 320 and not is_animating):
            self._morph_cards[active_pg] = final.crop((pill_off_x, pill_off_y, pill_off_x + pw, pill_off_y + ph)).copy()
            if is_capture:
                return

        # C-speed RGBa premultiplication -> BGRa bytes (0.16ms vs 2.6ms NumPy!)
        raw = final.convert('RGBa').tobytes('raw', 'BGRa')

        if self._dib_ppv and self._dib_hdc and self._dib_screen_dc:
            ctypes.memmove(self._dib_ppv, raw, len(raw))
            pt_dst = POINT(x_pos, y_pos)
            sz = SIZE(win_w, win_h)
            pt_src = POINT(0, 0)
            blend = BLENDFUNCTION(0, 0, 255, 1)
            U.UpdateLayeredWindow(self.hwnd, self._dib_screen_dc, ctypes.byref(pt_dst), ctypes.byref(sz), self._dib_hdc, ctypes.byref(pt_src), 0, ctypes.byref(blend), 2)
            return

        hdc_screen = U.GetDC(None)
        if not hdc_screen:
            return
        hdc_mem = 0
        hbmp = 0
        try:
            hdc_mem = G.CreateCompatibleDC(hdc_screen)
            if not hdc_mem:
                return
            bmi = BITMAPINFOHEADER()
            bmi.biSize = ctypes.sizeof(BITMAPINFOHEADER)
            bmi.biWidth = win_w
            bmi.biHeight = -win_h
            bmi.biPlanes = 1
            bmi.biBitCount = 32
            bmi.biCompression = 0

            ppv = ctypes.c_void_p()
            hbmp = G.CreateDIBSection(hdc_mem, ctypes.byref(bmi), 0, ctypes.byref(ppv), None, 0)
            if hbmp and ppv.value:
                ctypes.memmove(ppv.value, raw, len(raw))
                old_bmp = G.SelectObject(hdc_mem, hbmp)
                try:
                    pt_dst = POINT(x_pos, y_pos)
                    sz = SIZE(win_w, win_h)
                    pt_src = POINT(0, 0)
                    blend = BLENDFUNCTION(0, 0, 255, 1)
                    U.UpdateLayeredWindow(self.hwnd, hdc_screen, ctypes.byref(pt_dst), ctypes.byref(sz), hdc_mem, ctypes.byref(pt_src), 0, ctypes.byref(blend), 2)
                finally:
                    G.SelectObject(hdc_mem, old_bmp)
        finally:
            if hbmp:
                G.DeleteObject(hbmp)
            if hdc_mem:
                G.DeleteDC(hdc_mem)
            U.ReleaseDC(None, hdc_screen)


class RadarEngine:
    def __init__(self):
        self.input_device = None
        self.output_device = None
        self.sensitivity = 62  # Calibrated SNR/CFAR sharpness (Page 3)
        self.range_pct = 76    # Reach / Distance energy gate 15-100% (Page 4)
        self.min_speed_hz = 50 # Minimum hand velocity cutoff 32-74 Hz (Page 4)
        self._calibrated_floor = 0.014
        self._calibrated_cfar = 3.2
        self._calibrated_mod = 0.085
        self._calibrated_snap_hi = 0.24
        self.calibrating_until = 0.0
        self._cal_peak = 0.0
        self.base_settings: dict | None = None
        self.has_baseline: bool = False
        self.env_label: str = 'Default'
        self._auto_tune_active: bool = False
        self._auto_tune_start: float = 0.0
        self._auto_tune_until: float = 0.0
        self._auto_tune_stage_dur: float = 0.72
        self._auto_tune_warmup: float = 0.24
        self._auto_tune_freqs: tuple[float, ...] = (CARRIER_HIGH, CARRIER_MID, CARRIER_LOW)
        self._auto_tune_stats: dict = {}
        self.enabled = False
        self.mode = 'Auto (Context-Aware)'
        self.current_context_type = 'browser'
        self.current_context_label = 'Zen Browser'
        self.hud: DynamicIslandHUD | None = None
        self.carrier_freq = DEFAULT_CARRIER
        self.level = 0.15
        self._phase = 0
        self._stream = None
        self._lock = threading.Lock()
        
        # Audio processing buffers
        self.window_size = 2048
        self._buffer = np.zeros(self.window_size, dtype=np.float32)
        self._window = np.hanning(self.window_size)
        self._freqs = np.fft.rfftfreq(self.window_size, 1.0 / RATE)
        self.noise_alpha = 0.03
        self.last_trigger = 0.0
        self.last_dir = ''
        self.cooldown = 0.44
        self.rebound_cooldown = 1.25  # Return Lockout: ignores moving hand back to chair/lap
        self.exclusive_mode = True
        self._load_settings()
        self._update_bins()
        
        # Adaptive 40th-percentile sliding noise floor (tracks steady room acoustics without locking low)
        self.pos_noise = 0.006
        self.neg_noise = 0.006
        self._out_noise = 0.002
        self._pos_hist: deque = deque(maxlen=72)
        self._neg_hist: deque = deque(maxlen=72)
        self._out_hist: deque = deque(maxlen=72)
        
        # Temporal integration & impulse/voice blanking
        # 3 overlapping frames (~64ms) ignores 1-block noise spikes while remaining instant on normal hand waves
        self.pos_consecutive = 0
        self.neg_consecutive = 0
        self._impulse_blank_until = 0.0
        self._voice_frames = 0
        self._dead_carrier_since = 0.0
        self.last_trigger = time.monotonic() + 1.2  # 1.2s acoustic warmup cooldown
        self.frames_needed_quick = 3

        # Live GSMTC Media Now-Playing, System Hardware & Air Theremin state
        self.media_now_playing: dict = {'has_session': False, 'playing': False}
        self.hw_telemetry: dict = {'cpu_pct': 0.0, 'ram_used_gb': 0.0, 'ram_total_gb': 16.0, 'ram_pct': 0.0}
        self.theremin_note = 'Air Theremin'
        self._theremin_freq = 261.63
        self._theremin_phase = 0.0
        self._theremin_env = 0.0

        # Finger-snap transient & anti-typing detector state
        self.snap_enabled = True
        self.last_snap_time = 0.0
        self.snap_cooldown = 0.65
        self._pending_snap_time = 0.0
        self._typing_events: deque = deque(maxlen=8)
        self._typing_suppress_until = 0.0
        self._snap_bg_rms = 0.002
        self.snap_count = 0
        
        # Windows App Switcher carousel state (EnumWindows + SetForegroundWindow, UIPI-proof)
        self.alt_tab_active = False
        self.alt_tab_expire_time = 0.0
        self.alt_tab_timeout = 1.75
        self._switcher_apps: list[tuple[int, str, str]] = []
        self._switcher_idx: int = 0
        self.alt_tab_target_name: str = ''
        self.alt_tab_target_sub: str = ''

        # Asynchronous action dispatch queue & main-thread audio control queue
        self._action_queue: queue.Queue = queue.Queue()
        self._audio_ctrl_queue: queue.Queue = queue.Queue()
        self._action_worker_running = True
        self._action_thread = threading.Thread(target=self._action_worker_loop, daemon=True)
        self._action_thread.start()
        
        # State published to web UI
        self._latest = {
            'enabled': False,
            'carrier_freq': self.carrier_freq,
            'carrier_pwr': 0.0,
            'carrier_snr_db': 0.0,
            'carrier_detected': False,
            'mic_rms_db': -60.0,
            'pos_energy': 0.0,
            'neg_energy': 0.0,
            'pos_snr': 1.0,
            'neg_snr': 1.0,
            'pos_cfar': 1.0,
            'neg_cfar': 1.0,
            'threshold_snr': 2.4,
            'alt_tab_active': False,
            'alt_tab_target': '',
            'last_action': '',
            'action_time': 0.0,
            'spectrum': [],
            'spectrum_center': self.carrier_freq,
            'error': '',
            'mode': self.mode,
            'context_label': self.current_context_label,
            'island_visible': True,
            'snap_state': 'armed',
            'snaps': 0,
            'calibration': 'auto-cfar'
        }

    def get_thresholds(self, carrier_pwr: float = 0.25) -> tuple[float, float, float, float]:
        """Returns (threshold_snr, min_cfar, min_energy, min_peak_mod) synced between DSP and HUD."""
        s_norm = max(0.0, min(1.0, (self.sensitivity - 20.0) / 80.0))
        r_norm = max(0.0, min(1.0, (self.range_pct - 15.0) / 85.0))
        threshold_snr = max(1.65, 3.05 - s_norm * 1.35)
        min_cfar = max(self._calibrated_cfar, 4.20 - s_norm * 1.65)
        min_energy = max(self._calibrated_floor, 0.048 - r_norm * 0.032)
        min_peak_mod = max(self._calibrated_mod, 0.125 - r_norm * 0.060)
        return threshold_snr, min_cfar, min_energy, min_peak_mod

    def _load_settings(self):
        try:
            if os.path.exists(SETTINGS_FILE):
                with open(SETTINGS_FILE, 'r', encoding='utf-8') as f:
                    d = json.load(f)
                if 'sensitivity' in d:
                    self.sensitivity = max(20, min(100, int(d['sensitivity'])))
                if 'range_pct' in d:
                    self.range_pct = max(15, min(100, int(d['range_pct'])))
                if 'rebound_cooldown' in d:
                    self.rebound_cooldown = max(0.5, min(2.2, float(d['rebound_cooldown'])))
                if 'min_speed_hz' in d:
                    self.min_speed_hz = max(32, min(74, int(d['min_speed_hz'])))
                if d.get('carrier_freq') is not None:
                    self.carrier_freq = _snap_carrier(float(d['carrier_freq']))
                if d.get('mode') in MODES:
                    self.mode = d['mode']
                if 'calibrated_floor' in d:
                    self._calibrated_floor = max(0.008, min(0.065, float(d['calibrated_floor'])))
                if 'calibrated_cfar' in d:
                    self._calibrated_cfar = max(2.2, min(8.0, float(d['calibrated_cfar'])))
                if 'calibrated_mod' in d:
                    self._calibrated_mod = max(0.04, min(0.22, float(d['calibrated_mod'])))
                if 'calibrated_snap_hi' in d:
                    self._calibrated_snap_hi = max(0.18, min(0.80, float(d['calibrated_snap_hi'])))
                if isinstance(d.get('env_label'), str) and d['env_label']:
                    self.env_label = d['env_label'][:32]
                b = d.get('baseline')
                if isinstance(b, dict) and ('range_pct' in b or 'sensitivity' in b):
                    self.base_settings = {
                        'sensitivity': max(20, min(100, int(b.get('sensitivity', 62)))),
                        'range_pct': max(15, min(100, int(b.get('range_pct', 76)))),
                        'rebound_cooldown': round(max(0.5, min(2.2, float(b.get('rebound_cooldown', 1.25)))), 2),
                        'min_speed_hz': max(32, min(74, int(b.get('min_speed_hz', 50)))),
                        'carrier_freq': _snap_carrier(float(b.get('carrier_freq', DEFAULT_CARRIER))),
                        'calibrated_floor': round(max(0.008, min(0.065, float(b.get('calibrated_floor', 0.014)))), 5),
                        'calibrated_cfar': round(max(2.2, min(8.0, float(b.get('calibrated_cfar', 3.2)))), 2),
                        'calibrated_mod': round(max(0.04, min(0.22, float(b.get('calibrated_mod', 0.085)))), 4),
                        'calibrated_snap_hi': round(max(0.18, min(0.80, float(b.get('calibrated_snap_hi', 0.24)))), 3),
                        'env_label': str(b.get('env_label', 'Auto-Tuned'))[:32],
                        'carrier_snr_db': round(float(b.get('carrier_snr_db', 0.0)), 1),
                    }
                    self.has_baseline = True
        except Exception:
            pass

    def save_settings(self):
        try:
            payload = {
                'sensitivity': self.sensitivity,
                'range_pct': self.range_pct,
                'rebound_cooldown': round(self.rebound_cooldown, 2),
                'min_speed_hz': self.min_speed_hz,
                'carrier_freq': self.carrier_freq,
                'mode': self.mode,
                'calibrated_floor': round(self._calibrated_floor, 5),
                'calibrated_cfar': round(self._calibrated_cfar, 2),
                'calibrated_mod': round(self._calibrated_mod, 4),
                'calibrated_snap_hi': round(self._calibrated_snap_hi, 3),
                'env_label': self.env_label,
            }
            if self.base_settings is not None:
                payload['baseline'] = self.base_settings
            with open(SETTINGS_FILE, 'w', encoding='utf-8') as f:
                json.dump(payload, f, indent=2)
        except Exception:
            pass

    def is_customized(self) -> bool:
        b = self.base_settings
        if not b:
            return False
        return (
            int(self.sensitivity) != int(b['sensitivity']) or
            int(self.range_pct) != int(b['range_pct']) or
            abs(float(self.rebound_cooldown) - float(b['rebound_cooldown'])) > 0.02 or
            int(self.min_speed_hz) != int(b['min_speed_hz']) or
            abs(float(self.carrier_freq) - float(b['carrier_freq'])) > 50.0 or
            abs(float(self._calibrated_floor) - float(b['calibrated_floor'])) > 0.0008
        )

    def restore_baseline(self) -> bool:
        b = self.base_settings
        if not b:
            self.start_auto_tune()
            return False
        self.sensitivity = int(b['sensitivity'])
        self.range_pct = int(b['range_pct'])
        self.rebound_cooldown = float(b['rebound_cooldown'])
        self.min_speed_hz = int(b['min_speed_hz'])
        self._calibrated_floor = float(b['calibrated_floor'])
        self._calibrated_cfar = float(b.get('calibrated_cfar', 3.2))
        self._calibrated_mod = float(b.get('calibrated_mod', 0.085))
        self._calibrated_snap_hi = float(b.get('calibrated_snap_hi', 0.24))
        self.env_label = str(b.get('env_label', 'Auto-Tuned'))
        self.calibrating_until = 0.0
        self._auto_tune_active = False
        self.set_carrier(float(b.get('carrier_freq', DEFAULT_CARRIER)))
        self.save_settings()
        with self._lock:
            self._latest.update({
                'range_pct': self.range_pct,
                'rebound_cooldown': self.rebound_cooldown,
                'min_speed_hz': self.min_speed_hz,
                'has_baseline': True,
                'is_customized': False,
                'last_action': f"↺ Restored Base ({self.env_label})",
                'action_time': time.monotonic(),
            })
        return True

    def apply_preset(self, name: str):
        if name == 'close':
            self.range_pct = 45
            self.rebound_cooldown = 1.45
            self.min_speed_hz = 58
            self._calibrated_floor = 0.016
            self._calibrated_mod = 0.095
            self._calibrated_cfar = 3.4
        elif name == 'room':
            self.range_pct = 96
            self.rebound_cooldown = 0.95
            self.min_speed_hz = 42
            self._calibrated_floor = 0.010
            self._calibrated_mod = 0.065
            self._calibrated_cfar = 2.8
        else:  # 'normal'
            self.range_pct = 76
            self.rebound_cooldown = 1.25
            self.min_speed_hz = 50
            self._calibrated_floor = 0.014
            self._calibrated_mod = 0.085
            self._calibrated_cfar = 3.2
        with self._lock:
            self._update_bins()

    def _set_probe_carrier(self, freq: float):
        snapped = _snap_carrier(freq)
        self.carrier_freq = snapped
        self._update_bins()
        self._pos_hist.clear()
        self._neg_hist.clear()
        self._out_hist.clear()
        self._latest['carrier_freq'] = self.carrier_freq
        self._latest['spectrum_center'] = self.carrier_freq

    def _begin_auto_tune(self, now: float | None = None, stage_duration: float = 0.72):
        t0 = time.monotonic() if now is None else now
        self._auto_tune_stats = {
            f: {'snr': [], 'pwr': [], 'noise': [], 'peaks': [], 'pmods': [], 'cfars': [], 'snaps': []}
            for f in self._auto_tune_freqs
        }
        self._auto_tune_stage_dur = max(0.18, float(stage_duration))
        self._auto_tune_start = t0 + self._auto_tune_warmup
        self._auto_tune_until = self._auto_tune_start + len(self._auto_tune_freqs) * self._auto_tune_stage_dur
        self._auto_tune_active = True
        self.calibrating_until = self._auto_tune_until
        self._cal_peak = 0.0
        # Sweep in clean default speed band so empirical floor reflects real operational band
        self.min_speed_hz = 50
        self._set_probe_carrier(self._auto_tune_freqs[0])
        self._latest['calibrating'] = True
        self._latest['last_action'] = '⚙ Scanning room acoustics...'
        self._latest['action_time'] = t0

    def start_auto_tune(self, stage_duration: float = 0.72):
        if not self.enabled:
            self.start()
        self._begin_auto_tune(stage_duration=stage_duration)

    def _finish_auto_tune(self, now: float):
        self._auto_tune_active = False
        self.calibrating_until = 0.0
        metrics = {}
        for f in self._auto_tune_freqs:
            st = self._auto_tune_stats.get(f, {})
            snrs = st.get('snr') or []
            pwrs = st.get('pwr') or []
            noises = st.get('noise') or []
            pks = st.get('peaks') or []
            pmods = st.get('pmods') or []
            cfars = st.get('cfars') or []
            snaps = st.get('snaps') or []
            metrics[f] = {
                'med_snr': float(np.median(snrs)) if snrs else 0.0,
                'med_pwr': float(np.median(pwrs)) if pwrs else 0.20,
                'med_noise': float(np.median(noises)) if noises else 0.005,
                'p90_e': float(np.percentile(pks, 90)) if pks else 0.009,
                'p95_e': float(np.percentile(pks, 95)) if pks else 0.011,
                'p85_pmod': float(np.percentile(pmods, 85)) if pmods else 0.045,
                'p90_cfar': float(np.percentile(cfars, 90)) if cfars else 2.5,
                'med_snap': float(np.median(snaps)) if snaps else 0.09,
            }

        # Pick cleanest inaudible carrier (prefers 19.5k when SNR >= 18 dB and idle leakage is low)
        viable = [f for f in self._auto_tune_freqs if metrics[f]['med_snr'] >= 15.0]
        if viable:
            # Score balances high SNR, low idle leakage, and ultrasonic inaudibility
            def _carrier_score(cf: float) -> float:
                m = metrics[cf]
                stealth_bonus = 2.5 if cf >= 19400.0 else (1.0 if cf >= 19000.0 else 0.0)
                return min(48.0, m['med_snr']) * 0.35 + stealth_bonus - m['p95_e'] * 220.0
            best_freq = max(viable, key=_carrier_score)
        else:
            best_freq = max(self._auto_tune_freqs, key=lambda f: metrics[f]['med_snr'])
            if metrics[best_freq]['med_snr'] <= 1.0:
                best_freq = CARRIER_MID

        win = metrics[best_freq]
        snr = win['med_snr']
        noise = win['med_noise']
        p90_e = win['p90_e']
        p95_e = win['p95_e']
        p85_pmod = win['p85_pmod']
        p90_cfar = win['p90_cfar']
        med_snap = win['med_snap']

        # Empirical room safety margins above quiet room baseline without over-tightening real waves
        target_floor = round(max(0.014, min(0.038, max(p95_e * 1.45, p90_e * 1.65))), 5)
        target_mod = round(max(0.065, min(0.110, p85_pmod * 1.30)), 4)
        target_cfar = round(max(2.6, min(4.2, p90_cfar * 1.15)), 2)
        target_snap = round(max(0.20, min(0.32, med_snap * 1.65)), 3)

        if snr >= 36.0 or noise >= 0.011:
            env_label = 'Close / Laptop'
            base_range, base_rebound, base_speed, base_sens = 74, 1.25, 50, 65
        elif snr >= 24.0:
            env_label = 'Desk / Balanced'
            base_range, base_rebound, base_speed, base_sens = 80, 1.20, 48, 66
        else:
            env_label = 'Room / Extended'
            base_range, base_rebound, base_speed, base_sens = 90, 1.05, 44, 72

        # Align range slider cleanly with empirical floor so HUD scope matches reality
        floor_range = int(round(15 + max(0.0, min(1.0, (0.048 - target_floor) / 0.032)) * 85))
        final_range = max(50, min(95, int(round(0.55 * base_range + 0.45 * floor_range))))

        self.sensitivity = int(max(20, min(100, base_sens)))
        self.range_pct = int(max(15, min(100, final_range)))
        self.rebound_cooldown = float(round(max(0.50, min(2.20, base_rebound)), 2))
        self.min_speed_hz = int(max(32, min(74, base_speed)))
        self._calibrated_floor = target_floor
        self._calibrated_cfar = target_cfar
        self._calibrated_mod = target_mod
        self._calibrated_snap_hi = target_snap
        self.env_label = env_label
        self._set_probe_carrier(best_freq)

        # Pre-seed history buffers with real measured idle noise so post-scan trigger is steady immediately
        seed_e = max(0.004, noise)
        seed_out = max(0.0012, seed_e / max(1.5, p90_cfar))
        for _ in range(28):
            self._pos_hist.append(seed_e)
            self._neg_hist.append(seed_e)
            self._out_hist.append(seed_out)
        self.pos_noise = max(0.004, seed_e, win['med_pwr'] * 0.012)
        self.neg_noise = self.pos_noise
        self._out_noise = seed_out
        self.pos_consecutive = 0
        self.neg_consecutive = 0

        self.base_settings = {
            'sensitivity': self.sensitivity,
            'range_pct': self.range_pct,
            'rebound_cooldown': self.rebound_cooldown,
            'min_speed_hz': self.min_speed_hz,
            'carrier_freq': self.carrier_freq,
            'calibrated_floor': self._calibrated_floor,
            'calibrated_cfar': self._calibrated_cfar,
            'calibrated_mod': self._calibrated_mod,
            'calibrated_snap_hi': self._calibrated_snap_hi,
            'env_label': self.env_label,
            'carrier_snr_db': round(snr, 1),
        }
        self.has_baseline = True
        self.last_trigger = now + 0.35
        self.last_snap_time = now + 0.35
        self.save_settings()
        self._latest['last_action'] = f"✔ Auto-Tuned ({env_label} • {best_freq / 1000.0:.1f}k)"
        self._latest['action_time'] = now
        if self.hud:
            self.hud.show_action('Auto-Tuned', '#30d158', 1.6, subtitle=f"{env_label} • {best_freq / 1000.0:.1f}k")

    def start_calibration(self, duration: float = 1.5):
        if not self.enabled:
            self.start()
        self._cal_peak = 0.0
        self.calibrating_until = time.monotonic() + duration

    def _update_bins(self):
        f = self._freqs
        self._carrier_bin = np.argmin(np.abs(f - self.carrier_freq))
        lo_df = max(32, min(74, int(getattr(self, 'min_speed_hz', 50))))
        # Approaching & Receding Doppler bands cleanly outside carrier main lobe
        self._pos_bins = (f >= self.carrier_freq + lo_df) & (f <= self.carrier_freq + 185)
        self._neg_bins = (f <= self.carrier_freq - lo_df) & (f >= self.carrier_freq - 185)
        # CFAR out-of-band reference noise
        self._out_bins = ((f >= self.carrier_freq + 240) & (f <= self.carrier_freq + 640)) | \
                         ((f <= self.carrier_freq - 240) & (f >= self.carrier_freq - 640))
        # Display window (+- 220 Hz)
        self._disp_bins = (f >= self.carrier_freq - 220) & (f <= self.carrier_freq + 220)
        # Snap detection spectral bands + exact carrier notch coefficient
        self._snap_hi_bins = (f >= 1800) & (f <= 5600)
        self._snap_lo_bins = (f >= 120) & (f <= 1350)
        self._snap_notch_c = -2.0 * math.cos(2.0 * math.pi * self.carrier_freq / RATE)

    def devices(self):
        ins, outs = [], []
        for i, d in enumerate(sd.query_devices()):
            name = f"{i} · {sd.query_hostapis(d['hostapi'])['name']} · {d['name']}"
            if d['max_input_channels'] > 0:
                try:
                    sd.check_input_settings(device=i, samplerate=RATE, channels=1)
                    ins.append([name, i])
                except Exception:
                    pass
            if d['max_output_channels'] > 0:
                try:
                    sd.check_output_settings(device=i, samplerate=RATE, channels=1)
                    outs.append([name, i])
                except Exception:
                    pass
        return ins, outs

    def _select_default_devices(self):
        ins, outs = self.devices()
        if not ins or not outs:
            return False
            
        if self.input_device is None:
            self.input_device = next(
                (i for name, i in ins if 'Microphone' in name and 'WASAPI' in name),
                next((i for name, i in ins if 'WASAPI' in name), ins[0][1])
            )
            
        if self.output_device is None:
            self.output_device = next(
                (i for name, i in outs if 'Speakers' in name and 'WASAPI' in name),
                next((i for name, i in outs if 'WASAPI' in name), outs[0][1])
            )
        return True

    def _run_audio_ctrl(self, cmd: str, args: dict | None = None):
        if threading.current_thread() is threading.main_thread():
            self._exec_audio_ctrl(cmd, args or {})
            return
        done = threading.Event()
        self._audio_ctrl_queue.put((cmd, args or {}, done))
        done.wait(timeout=4.0)

    def _exec_audio_ctrl(self, cmd: str, args: dict):
        if cmd == 'start':
            self._start_sync()
        elif cmd == 'stop':
            self._stop_sync()
        elif cmd == 'devices':
            was = self.enabled
            self._stop_sync()
            if 'input' in args:
                self.input_device = int(args['input'])
            if 'output' in args:
                self.output_device = int(args['output'])
            if was:
                self._start_sync()

    def start(self):
        self._run_audio_ctrl('start')

    def stop(self):
        self._run_audio_ctrl('stop')

    def set_devices(self, input_dev=None, output_dev=None):
        args = {}
        if input_dev is not None:
            args['input'] = input_dev
        if output_dev is not None:
            args['output'] = output_dev
        self._run_audio_ctrl('devices', args)

    def _start_sync(self):
        if self.enabled:
            return
        if not self._select_default_devices():
            self._latest['error'] = 'No audio input/output devices supporting 48 kHz found.'
            return
            
        self._buffer.fill(0)
        self._phase = 0
        self._latest['error'] = ''
        self.pos_consecutive = 0
        self.neg_consecutive = 0
        self._pos_hist.clear()
        self._neg_hist.clear()
        self._out_hist.clear()
        self._impulse_blank_until = 0.0
        self._voice_frames = 0
        self._pending_snap_time = 0.0
        self._typing_events.clear()
        self._typing_suppress_until = 0.0
        self._theremin_env = 0.0
        self.alt_tab_active = False
        self.alt_tab_target_name = ''
        self.alt_tab_target_sub = ''
        self.last_dir = ''
        self.last_trigger = time.monotonic() + 1.2  # 1.2s acoustic warmup cooldown
        self.last_snap_time = time.monotonic() + 1.2
        
        wasapi_in = None
        if self.exclusive_mode:
            try:
                wasapi_in = sd.WasapiSettings(exclusive=True)
            except Exception:
                wasapi_in = None

        try:
            self._stream = sd.Stream(
                device=(self.input_device, self.output_device),
                samplerate=RATE,
                blocksize=BLOCK,
                channels=(1, 1),
                dtype='float32',
                callback=self._callback,
                extra_settings=(wasapi_in, None) if wasapi_in else None
            )
            self._stream.start()
            self.enabled = True
            self.snap_enabled = True
            self._latest['enabled'] = True
            self._latest['snap_state'] = 'armed'
            self._latest['error'] = ''
            if not self.has_baseline:
                self._begin_auto_tune(now=time.monotonic(), stage_duration=0.72)
        except Exception:
            try:
                self._stream = sd.Stream(
                    device=(self.input_device, self.output_device),
                    samplerate=RATE,
                    blocksize=BLOCK,
                    channels=(1, 1),
                    dtype='float32',
                    callback=self._callback
                )
                self._stream.start()
                self.enabled = True
                self.snap_enabled = True
                self._latest['enabled'] = True
                self._latest['snap_state'] = 'armed'
                self._latest['error'] = ''
                if not self.has_baseline:
                    self._begin_auto_tune(now=time.monotonic(), stage_duration=0.72)
            except Exception as e2:
                self._latest['error'] = f'Audio failed to start: {e2}'
                self._stream = None
                self.enabled = False

    def _stop_sync(self):
        if self.alt_tab_active:
            self.alt_tab_active = False
            self._latest['alt_tab_active'] = False
            self._action_queue.put_nowait(('release_alt', {}))
        self.enabled = False
        self._theremin_env = 0.0
        stream = self._stream
        self._stream = None
        if stream:
            try:
                stream.stop()
                stream.close()
            except Exception:
                pass
        self._latest.update(
            enabled=False,
            carrier_pwr=0.0,
            pos_energy=0.0,
            neg_energy=0.0,
            pos_snr=1.0,
            neg_snr=1.0,
            alt_tab_active=False,
            last_action='',
            snap_state='idle'
        )

    def set_carrier(self, freq: float):
        snapped = _snap_carrier(freq)
        with self._lock:
            self.carrier_freq = snapped
            self._update_bins()
            self._pos_hist.clear()
            self._neg_hist.clear()
            self._out_hist.clear()
            self._latest['carrier_freq'] = self.carrier_freq
            self._latest['spectrum_center'] = self.carrier_freq

    def _attach_input_desktop(self):
        if sys.platform != 'win32':
            return
        try:
            U = ctypes.windll.user32
            desk = U.OpenInputDesktop(0, False, 0x01FF)
            if desk:
                U.SetThreadDesktop(desk)
                U.CloseDesktop(desk)
        except Exception:
            pass

    def _action_worker_loop(self):
        """Dedicated background thread for polling active context and dispatching key/mouse actions."""
        self._attach_input_desktop()

        last_ctx_check = 0.0
        while self._action_worker_running:
            now = time.monotonic()
            if now - last_ctx_check > 0.15:
                last_ctx_check = now
                self._attach_input_desktop()
                ctx, lbl = self._get_current_context()
                self.current_context_type = ctx
                self.current_context_label = lbl
                self._latest['context_label'] = lbl

            try:
                item = self._action_queue.get(timeout=0.05)
            except queue.Empty:
                continue

            action_type, args = item
            try:
                self._attach_input_desktop()
                if action_type == 'browser_tab':
                    self._do_browser_tab(args.get('forward', True))
                elif action_type == 'media_step':
                    self._do_media_action(args.get('forward', True))
                elif action_type == 'play_pause':
                    self._do_play_pause()
                elif action_type == 'open_alt_tab':
                    self._do_open_alt_tab(args.get('forward', True))
                elif action_type == 'step_alt_tab':
                    self._do_step_alt_tab(args.get('forward', True))
                elif action_type == 'release_alt':
                    self._do_release_alt()
                elif action_type == 'scroll':
                    self._do_scroll(args.get('direction', 'down'))
                elif action_type == 'key':
                    self._do_key(
                        args.get('key'),
                        ctrl=args.get('ctrl', False),
                        shift=args.get('shift', False),
                        alt=args.get('alt', False)
                    )
            except Exception:
                pass
            finally:
                self._action_queue.task_done()

    def _gsmtc_action(self, action: str) -> bool:
        """Controls active Windows GSMTC media session directly (works on YT Music/Spotify even from Desktop)."""
        if not HAS_WINSDK:
            return False
        async def _send() -> bool:
            try:
                mgr = await MediaManager.request_async()
                cur = mgr.get_current_session()
                if not cur:
                    return False
                if action == 'play_pause':
                    pb = cur.get_playback_info()
                    if pb is not None and int(pb.playback_status) == 4:
                        ok = await cur.try_pause_async()
                        if ok:
                            return True
                    elif pb is not None and int(pb.playback_status) in (3, 5):
                        ok = await cur.try_play_async()
                        if ok:
                            return True
                    return bool(await cur.try_toggle_play_pause_async())
                elif action == 'next':
                    return bool(await cur.try_skip_next_async())
                elif action == 'prev':
                    return bool(await cur.try_skip_previous_async())
            except Exception:
                return False
            return False

        try:
            return bool(asyncio.run(_send()))
        except Exception:
            return False

    def _do_play_pause(self):
        """Toggles Play/Pause for YouTube, YouTube Music, Spotify, VLC, or any active media."""
        if sys.platform != 'win32':
            return
        if self._gsmtc_action('play_pause'):
            return
        exe, raw_title = self._get_foreground_exe_and_title()
        title = raw_title.lower()
        browser_exes = ('zen.exe', 'chrome.exe', 'msedge.exe', 'firefox.exe', 'brave.exe', 'opera.exe', 'vivaldi.exe', 'chrome_proxy.exe', 'msedge_proxy.exe')
        in_browser = (exe in browser_exes) or any(b in title for b in ('zen browser', 'chrome', 'edge', 'firefox', 'brave'))
        if in_browser and 'youtube music' in title:
            self._do_key(VK_OEM_1)  # Official YouTube Music play/pause (;) — never scrolls page
        elif in_browser and 'youtube' in title:
            self._do_key(VK_K)      # Official YouTube play/pause (K) — works anywhere on page
        else:
            self._do_key(VK_MEDIA_PLAY_PAUSE)

    def _do_media_action(self, forward: bool = True):
        """Dispatches Next/Prev track to YouTube/YT Music web/PWA or system media (Spotify, VLC, Apple Music)."""
        if sys.platform != 'win32':
            return
        exe, raw_title = self._get_foreground_exe_and_title()
        title = raw_title.lower()
        browser_exes = ('zen.exe', 'chrome.exe', 'msedge.exe', 'firefox.exe', 'brave.exe', 'opera.exe', 'vivaldi.exe', 'chrome_proxy.exe', 'msedge_proxy.exe')
        if (exe in browser_exes or any(b in title for b in ('zen browser', 'chrome', 'edge', 'firefox', 'brave'))) and 'youtube' in title:
            # Official YouTube & YouTube Music web shortcut: Shift+N (Next) / Shift+P (Prev)
            self._do_key(VK_N if forward else VK_P, shift=True)
        elif self._gsmtc_action('next' if forward else 'prev'):
            return
        else:
            # Global Windows SMTC hardware media key (Spotify, VLC, Apple Music, Tidal, YouTube Music desktop, etc.)
            self._do_key(VK_MEDIA_NEXT_TRACK if forward else VK_MEDIA_PREV_TRACK)

    def _get_foreground_exe_and_title(self) -> tuple[str, str]:
        if sys.platform != 'win32':
            return '', ''
        try:
            U = ctypes.windll.user32
            K = ctypes.windll.kernel32
            hwnd = U.GetForegroundWindow()
            if not hwnd:
                return '', ''

            length = U.GetWindowTextLengthW(hwnd)
            buf = ctypes.create_unicode_buffer(length + 1)
            U.GetWindowTextW(hwnd, buf, length + 1)
            title = buf.value

            pid = wintypes.DWORD()
            U.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            exe = ''
            if pid.value:
                h_proc = K.OpenProcess(0x1000, False, pid.value)
                if h_proc:
                    exe_buf = ctypes.create_unicode_buffer(1024)
                    size = wintypes.DWORD(1024)
                    if K.QueryFullProcessImageNameW(h_proc, 0, exe_buf, ctypes.byref(size)):
                        exe = exe_buf.value.split('\\')[-1].lower()
                    K.CloseHandle(h_proc)
            return exe, title
        except Exception:
            return '', ''

    def _get_current_context(self) -> tuple[str, str]:
        """Inspects foreground window to determine context for Auto-Mode."""
        if sys.platform != 'win32':
            return 'browser', 'Web Browser'
        exe, raw_title = self._get_foreground_exe_and_title()
        title = raw_title.lower()

        if not exe and not title:
            return 'desktop', 'Desktop'

        # 1. Dedicated Media Apps (Spotify, YouTube Music desktop/PWA, VLC, Apple Music, etc.)
        if exe in ('spotify.exe', 'vlc.exe', 'wmplayer.exe', 'itunes.exe', 'tidal.exe', 'musicbee.exe', 'aimp.exe', 'applemusic.exe', 'ytmdesktop.exe', 'youtube music.exe'):
            label = 'Spotify' if 'spotify' in exe else ('YouTube Music' if 'ytm' in exe or 'youtube' in exe else exe.replace('.exe', '').title())
            return 'media', label

        # 2. Dedicated Presentation & PDF Readers
        if exe in ('powerpnt.exe', 'acrobat.exe', 'acrord32.exe', 'foxitreader.exe', 'foxitpdfreader.exe', 'sumatrapdf.exe'):
            return 'presentation', 'Slides / PDF'

        # 3. Web Browsers & PWAs (YouTube / YouTube Music / Spotify Web / SoundCloud -> Media; Slides/PDF -> Slides; Else -> Tabs)
        if exe in ('zen.exe', 'chrome.exe', 'msedge.exe', 'firefox.exe', 'brave.exe', 'opera.exe', 'vivaldi.exe', 'chrome_proxy.exe', 'msedge_proxy.exe'):
            if 'youtube music' in title:
                return 'media', 'YouTube Music'
            if 'youtube' in title:
                return 'media', 'YouTube'
            if any(m in title for m in ('spotify', 'soundcloud', 'apple music', 'tidal', 'deezer')):
                return 'media', 'Web Media'
            if any(p in title for p in ('google slides', 'powerpoint', '.pdf')):
                return 'presentation', 'Slides / PDF'
            name = 'Zen Browser' if 'zen' in exe else ('Chrome' if 'chrome' in exe else ('Edge' if 'edge' in exe else exe.replace('.exe', '').title()))
            return 'browser', name

        # 4. Title-based fallback when exe query is restricted
        if 'youtube music' in title:
            return 'media', 'YouTube Music'
        if 'youtube' in title:
            return 'media', 'YouTube'
        if any(m in title for m in ('spotify', 'soundcloud', 'apple music')):
            return 'media', 'Media'
        if any(b in title for b in ('zen browser', 'google chrome', 'microsoft edge', 'mozilla firefox', 'brave')):
            return 'browser', 'Browser'
        if any(p in title for p in ('powerpoint', 'google slides', '.pdf')):
            return 'presentation', 'Slides'

        # 5. Scrollable Editors / Docs / Terminals
        if exe in ('winword.exe', 'code.exe', 'cursor.exe', 'antigravity.exe', 'notion.exe', 'obsidian.exe', 'notepad.exe', 'windowsterminal.exe'):
            return 'scroll', exe.replace('.exe', '').title()

        disp = raw_title[:18].strip() if raw_title.strip() else (exe.replace('.exe', '').title() or 'Desktop')
        return 'desktop', disp

    def _is_browser_focused(self) -> bool:
        """Returns True ONLY if an open web browser is the active foreground window. Never steals focus."""
        if sys.platform != 'win32':
            return True
        exe, raw_title = self._get_foreground_exe_and_title()
        if exe in ('zen.exe', 'chrome.exe', 'msedge.exe', 'firefox.exe', 'brave.exe', 'opera.exe', 'vivaldi.exe'):
            return True
        title = raw_title.lower()
        return any(b in title for b in ('zen browser', 'chrome', 'edge', 'firefox', 'brave', 'opera'))

    def _do_browser_tab(self, forward=True):
        if sys.platform != 'win32':
            return
        if not self._is_browser_focused():
            return

        _send_vk(VK_CONTROL, False)
        time.sleep(0.012)
        if not forward:
            _send_vk(VK_SHIFT, False)
            time.sleep(0.012)

        _send_vk(VK_TAB, False)
        time.sleep(0.022)
        _send_vk(VK_TAB, True)
        time.sleep(0.012)

        if not forward:
            _send_vk(VK_SHIFT, True)
            time.sleep(0.01)
        _send_vk(VK_CONTROL, True)

    def _enumerate_app_windows(self) -> list[tuple[int, str, str]]:
        """Enumerates real visible, non-cloaked Alt+Tab windows in exact Win32 Z-order."""
        if sys.platform != 'win32':
            return []
        U = ctypes.windll.user32
        K = ctypes.windll.kernel32
        dwm = ctypes.windll.dwmapi
        WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        U.EnumWindows.argtypes = [WNDENUMPROC, wintypes.LPARAM]
        U.EnumWindows.restype = wintypes.BOOL
        GWL_EXSTYLE = -20
        WS_EX_TOOLWINDOW = 0x00000080
        WS_EX_APPWINDOW = 0x00040000
        DWMWA_CLOAKED = 14
        GW_OWNER = 4

        apps: list[tuple[int, str, str]] = []
        skip_titles = ('Program Manager', 'Windows Input Experience', 'Windows Default Lock Screen')

        def _cb(hwnd, _):
            try:
                if not U.IsWindowVisible(hwnd):
                    return True
                ln = U.GetWindowTextLengthW(hwnd)
                if ln <= 0:
                    return True
                ex = U.GetWindowLongW(hwnd, GWL_EXSTYLE)
                if (ex & WS_EX_TOOLWINDOW) and not (ex & WS_EX_APPWINDOW):
                    return True
                if U.GetWindow(hwnd, GW_OWNER) and not (ex & WS_EX_APPWINDOW):
                    return True
                cloaked = wintypes.DWORD(0)
                if dwm.DwmGetWindowAttribute(hwnd, DWMWA_CLOAKED, ctypes.byref(cloaked), ctypes.sizeof(cloaked)) == 0 and cloaked.value != 0:
                    return True
                buf = ctypes.create_unicode_buffer(ln + 1)
                U.GetWindowTextW(hwnd, buf, ln + 1)
                title = buf.value.strip()
                if not title or title in skip_titles or title.startswith('AppleRadarIsland'):
                    return True
                pid = wintypes.DWORD()
                U.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                exe_lbl = ''
                if pid.value:
                    hp = K.OpenProcess(0x1000, False, pid.value)
                    if hp:
                        eb = ctypes.create_unicode_buffer(1024)
                        sz = wintypes.DWORD(1024)
                        if K.QueryFullProcessImageNameW(hp, 0, eb, ctypes.byref(sz)):
                            raw_exe = eb.value.split('\\')[-1].lower().replace('.exe', '')
                            exe_lbl = {'zen': 'Zen Browser', 'chrome': 'Chrome', 'msedge': 'Edge', 'firefox': 'Firefox',
                                       'windowsterminal': 'Terminal', 'code': 'VS Code', 'explorer': 'Explorer',
                                       'applicationframehost': title.split(' ')[0]}.get(raw_exe, raw_exe.title())
                        K.CloseHandle(hp)
                apps.append((int(hwnd), exe_lbl or title[:18], title))
            except Exception:
                pass
            return True

        U.EnumWindows(WNDENUMPROC(_cb), 0)
        return apps

    def _activate_window(self, hwnd: int) -> bool:
        """Reliably switches foreground focus to hwnd on Windows 11 (bypasses Alt+Tab UIPI limits cleanly)."""
        if sys.platform != 'win32' or not hwnd:
            return False
        U = ctypes.windll.user32
        K = ctypes.windll.kernel32
        try:
            if not U.IsWindow(hwnd):
                return False
            if U.IsIconic(hwnd):
                U.ShowWindow(hwnd, 9)  # SW_RESTORE
            U.AllowSetForegroundWindow(-1)  # ASFW_ANY
            fg = U.GetForegroundWindow()
            fg_tid = U.GetWindowThreadProcessId(fg, None) if fg else 0
            cur_tid = K.GetCurrentThreadId()
            attached = False
            if fg_tid and fg_tid != cur_tid:
                attached = bool(U.AttachThreadInput(cur_tid, fg_tid, True))
            try:
                U.BringWindowToTop(hwnd)
                ok = bool(U.SetForegroundWindow(hwnd))
                if not ok:
                    _send_vk(VK_MENU, True)
                    ok = bool(U.SetForegroundWindow(hwnd))
                return ok
            finally:
                if attached:
                    U.AttachThreadInput(cur_tid, fg_tid, False)
        except Exception:
            return False

    def _sync_switcher_label(self):
        if not self._switcher_apps:
            self.alt_tab_target_name = 'App Switcher'
            self.alt_tab_target_sub = 'No other windows open'
            return
        idx = self._switcher_idx % len(self._switcher_apps)
        _, exe_lbl, title = self._switcher_apps[idx]
        self.alt_tab_target_name = f"Switch → {exe_lbl}"
        self.alt_tab_target_sub = f"[{idx + 1}/{len(self._switcher_apps)}] {title[:26]}"
        self._latest['alt_tab_target'] = self.alt_tab_target_name

    def _do_open_alt_tab(self, forward: bool = True):
        if sys.platform != 'win32':
            return
        apps = self._enumerate_app_windows()
        self._switcher_apps = apps
        if len(apps) >= 2:
            self._switcher_idx = 1 if forward else (len(apps) - 1)
        elif len(apps) == 1:
            self._switcher_idx = 0
        else:
            self.alt_tab_active = False
            self._latest['alt_tab_active'] = False
            self.alt_tab_target_name = ''
            self.alt_tab_target_sub = ''
            return
        self._sync_switcher_label()

    def _do_step_alt_tab(self, forward=True):
        if sys.platform != 'win32':
            return
        if not self._switcher_apps:
            self._do_open_alt_tab(forward=forward)
            return
        step = 1 if forward else -1
        self._switcher_idx = (self._switcher_idx + step) % len(self._switcher_apps)
        self._sync_switcher_label()

    def _do_release_alt(self):
        if sys.platform != 'win32':
            return
        apps = self._switcher_apps
        idx = self._switcher_idx
        self._switcher_apps = []
        self._switcher_idx = 0
        self.alt_tab_target_name = ''
        self.alt_tab_target_sub = ''
        self._latest['alt_tab_target'] = ''
        if apps:
            hwnd, exe_lbl, _ = apps[idx % len(apps)]
            if self._activate_window(hwnd):
                self._latest['last_action'] = f'✔ Switched to {exe_lbl}'
                self._latest['action_time'] = time.monotonic()
                if self.hud:
                    self.hud.show_action(exe_lbl, '#30d158', 1.25, subtitle='Window Activated')

    def _do_scroll(self, direction='down'):
        if sys.platform != 'win32':
            return
        U = ctypes.windll.user32
        step_delta = -300 if direction == 'down' else 300
        fg = U.GetForegroundWindow()
        pt = wintypes.POINT()
        rc = wintypes.RECT()
        moved = False
        old_x, old_y = 0, 0
        try:
            if fg and U.GetWindowRect(fg, ctypes.byref(rc)) and U.GetCursorPos(ctypes.byref(pt)):
                old_x, old_y = pt.x, pt.y
                # If cursor is sitting over Dynamic Island / Chrome tab strip / outside window body, hop into content center briefly
                under = U.WindowFromPoint(pt)
                under_root = U.GetAncestor(under, 2) if under else 0  # GA_ROOT = 2
                in_content = (
                    (under_root == fg) and
                    (rc.left + 80 <= pt.x <= rc.right - 30) and
                    (rc.top + 145 <= pt.y <= rc.bottom - 30)
                )
                if not in_content and (rc.right - rc.left) > 200 and (rc.bottom - rc.top) > 220:
                    cx = (rc.left + rc.right) // 2
                    cy = min(rc.bottom - 50, max(rc.top + 180, (rc.top + rc.bottom) // 2))
                    U.SetCursorPos(cx, cy)
                    moved = True
                    time.sleep(0.008)
            _send_mouse_wheel(step_delta)
            time.sleep(0.012)
            _send_mouse_wheel(step_delta)
        except Exception:
            vk = VK_NEXT if direction == 'down' else VK_PRIOR
            _send_vk(vk, False)
            time.sleep(0.02)
            _send_vk(vk, True)
        finally:
            if moved:
                time.sleep(0.008)
                U.SetCursorPos(old_x, old_y)

    def _do_key(self, key, ctrl=False, shift=False, alt=False):
        if sys.platform != 'win32' or not key:
            return
        if ctrl:
            _send_vk(VK_CONTROL, False)
            time.sleep(0.012)
        if shift:
            _send_vk(VK_SHIFT, False)
            time.sleep(0.012)
        if alt:
            _send_vk(VK_MENU, False)
            time.sleep(0.012)

        _send_vk(key, False)
        time.sleep(0.022)
        _send_vk(key, True)
        time.sleep(0.012)

        if alt:
            _send_vk(VK_MENU, True)
        if shift:
            _send_vk(VK_SHIFT, True)
        if ctrl:
            _send_vk(VK_CONTROL, True)

    def _callback(self, indata, outdata, frames, timing, status):
        now = time.monotonic()

        # Check App Switcher auto-commit timeout (activates target window cleanly on pause)
        if self.alt_tab_active and (now > self.alt_tab_expire_time):
            self.alt_tab_active = False
            self._latest['alt_tab_active'] = False
            self._action_queue.put_nowait(('release_alt', {}))
            self._latest['last_action'] = '✔ Selected App Window'
            self._latest['action_time'] = now

        # 1. Continuous carrier generation (+ Air Theremin synth well below 2.5 kHz)
        if self.enabled:
            idx = self._phase + np.arange(frames, dtype=np.float64)
            out_sig = self.level * np.sin(2.0 * np.pi * self.carrier_freq * idx / RATE)
            if self.mode == 'Air Theremin' and self._theremin_env > 0.005:
                inc = 2.0 * np.pi * self._theremin_freq / RATE
                ph = self._theremin_phase + inc * np.arange(frames, dtype=np.float64)
                synth = 0.16 * self._theremin_env * (np.sin(ph) + 0.32 * np.sin(2.0 * ph))
                out_sig = out_sig + synth
                self._theremin_phase = float((self._theremin_phase + frames * inc) % (2.0 * np.pi))
            else:
                self._theremin_env = 0.0
            outdata[:, 0] = out_sig.astype(np.float32)
            self._phase = (self._phase + frames) % RATE
        else:
            self._theremin_env = 0.0
            outdata.fill(0)

        raw_in = indata[:, 0].copy()
        mic_rms = float(np.sqrt(np.mean(raw_in * raw_in)))
        mic_rms_db = 20.0 * math.log10(max(mic_rms, 1e-7))

        if not self.enabled:
            return

        # 2. Acoustic Radar Processing
        self._buffer = np.roll(self._buffer, -frames)
        self._buffer[-frames:] = raw_in

        # Windowed FFT (2048 samples)
        windowed = self._buffer * self._window
        spec = np.abs(np.fft.rfft(windowed))

        # Dynamic carrier tracking (+- 20 Hz)
        local_carrier_band = spec[max(0, self._carrier_bin - 2): self._carrier_bin + 3]
        carrier_pwr = float(np.max(local_carrier_band)) if len(local_carrier_band) else 0.0

        # Sideband Doppler energy (coherent top-2 weighted so clean hand-wave peaks aren't diluted across empty bins)
        pos_slice = spec[self._pos_bins] if np.any(self._pos_bins) else np.array([0.0])
        neg_slice = spec[self._neg_bins] if np.any(self._neg_bins) else np.array([0.0])
        pos_mean = float(np.mean(pos_slice))
        neg_mean = float(np.mean(neg_slice))
        pos_peak = float(np.max(pos_slice))
        neg_peak = float(np.max(neg_slice))
        pos_top2 = float(np.mean(np.sort(pos_slice)[-2:])) if len(pos_slice) >= 2 else pos_peak
        neg_top2 = float(np.mean(np.sort(neg_slice)[-2:])) if len(neg_slice) >= 2 else neg_peak
        pos_energy = 0.55 * pos_top2 + 0.45 * pos_mean
        neg_energy = 0.55 * neg_top2 + 0.45 * neg_mean
        c_denom = max(carrier_pwr, 0.06)
        pos_peak_mod = pos_peak / c_denom
        neg_peak_mod = neg_peak / c_denom

        # Out-of-band CFAR reference noise (median is immune to single-bin sidelobes, mean catches broadband hiss)
        out_slice = spec[self._out_bins] if np.any(self._out_bins) else np.array([1e-6])
        ref_noise = float(np.median(out_slice))
        out_mean = float(np.mean(out_slice))
        carrier_snr_db = 20.0 * math.log10(max(carrier_pwr, 1e-7) / max(ref_noise, 1e-7))
        carrier_detected = carrier_snr_db >= 14.0

        # CFAR ratios against robust out-of-band noise
        cfar_base = max(ref_noise, min(out_mean, ref_noise * 1.65), 1e-7)
        pos_cfar = pos_energy / cfar_base
        neg_cfar = neg_energy / cfar_base

        # Auto-rescue if mic hardware anti-aliasing filter blocks >= 19.8 kHz (like 20.0 kHz)
        if not carrier_detected and self.carrier_freq >= 19800.0:
            if self._dead_carrier_since == 0.0:
                self._dead_carrier_since = now
            elif (now - self._dead_carrier_since) > 1.2:
                self._dead_carrier_since = 0.0
                self.set_carrier(CARRIER_MID)
                self._latest['last_action'] = f'⚡ 20 kHz rolled off by mic — auto-switched to {CARRIER_MID / 1000.0:.1f} kHz'
                self._latest['action_time'] = now
                if self.hud:
                    self.hud.show_action('Switched 19.0 kHz', '#0a84ff', 1.6, subtitle='20 kHz Mic Cutoff')
        else:
            self._dead_carrier_since = 0.0

        # Adaptive 40th-percentile sliding noise floor + carrier skirt floor (prevents locking low in micro-troughs)
        if now >= self._impulse_blank_until:
            self._pos_hist.append(pos_energy)
            self._neg_hist.append(neg_energy)
            self._out_hist.append(out_mean)
        p_hist_floor = float(np.percentile(self._pos_hist, 40)) if len(self._pos_hist) >= 12 else min(self.pos_noise, pos_energy)
        n_hist_floor = float(np.percentile(self._neg_hist, 40)) if len(self._neg_hist) >= 12 else min(self.neg_noise, neg_energy)
        out_floor = float(np.percentile(self._out_hist, 40)) if len(self._out_hist) >= 12 else out_mean
        self._out_noise = max(0.0012, out_floor)
        carrier_skirt_floor = carrier_pwr * 0.012
        self.pos_noise = max(0.004, p_hist_floor, carrier_skirt_floor)
        self.neg_noise = max(0.004, n_hist_floor, carrier_skirt_floor)

        pos_snr = pos_energy / (self.pos_noise + 1e-8)
        neg_snr = neg_energy / (self.neg_noise + 1e-8)

        # Compute carrier-notched audible & speech telemetry early so keystrokes & speech guard Doppler cleanly
        aud_peak = 0.0
        sub_ratio = 1.0
        med_sub = 0.0
        peak_sub = 0.0
        hp_excess = 0.0
        lp_excess = 0.0
        crest = 1.0
        snap_hi = 0.0
        snap_lo = 0.0
        snap_lo_mean = 0.0
        if len(raw_in) >= 260:
            c_notch = self._snap_notch_c
            aud = (raw_in[:-2] + c_notch * raw_in[1:-1] + raw_in[2:]) / max(0.25, 2.0 + c_notch)
            aud_hp = 2.5 * (aud[1:] - 0.85 * aud[:-1])
            n_sub = 4
            usable = (len(aud_hp) // n_sub) * n_sub
            sub_blocks = aud_hp[-usable:].reshape(n_sub, -1)
            sub_rms = np.sqrt(np.mean(sub_blocks * sub_blocks, axis=1))
            peak_sub = float(np.max(sub_rms))
            med_sub = float(np.median(sub_rms))
            hp_excess = max(0.0, peak_sub - med_sub)
            sub_ratio = peak_sub / (med_sub + 1e-6)

            # True <1.5 kHz low-pass via 12-sample decimation to isolate chassis thuds from 2-5 kHz snaps
            n_lp = (len(aud) // 12) * 12
            if n_lp >= 48:
                aud_lp = aud[-n_lp:].reshape(-1, 12).mean(axis=1)
                usable_lp = (len(aud_lp) // n_sub) * n_sub
                lp_blocks = aud_lp[-usable_lp:].reshape(n_sub, -1)
                lp_rms = np.sqrt(np.mean(lp_blocks * lp_blocks, axis=1))
                lp_excess = max(0.0, float(np.max(lp_rms) - np.median(lp_rms)))

            aud_peak = float(np.max(np.abs(aud_hp)))
            # Measure peak sharpness relative to steady-state sub-block median (works even while music plays!)
            crest = aud_peak / (med_sub + 1e-6)
            snap_hi = float(np.max(spec[self._snap_hi_bins])) if np.any(self._snap_hi_bins) else 0.0
            if np.any(self._snap_lo_bins):
                lo_sl = spec[self._snap_lo_bins]
                snap_lo = float(np.max(lo_sl))
                snap_lo_mean = float(np.mean(lo_sl))

            # Blank Doppler ONLY on genuine mechanical keyboard/chassis clicks (low-band lp_excess thud),
            # never on quiet air waves near the mic
            if aud_peak >= 0.015 and sub_ratio >= 2.3 and lp_excess >= 0.003 and (lp_excess * 1.25 >= hp_excess):
                self._impulse_blank_until = max(self._impulse_blank_until, now + 0.14)
                self.pos_consecutive = 0
                self.neg_consecutive = 0

        # Auto-Tune 3-Carrier Environment Probe OR single-carrier Room Calibration
        is_calibrating = (self._auto_tune_active or (self.calibrating_until > 0.0))
        if self._auto_tune_active:
            if now < self._auto_tune_until:
                if now >= self._auto_tune_start:
                    elapsed = max(0.0, now - self._auto_tune_start)
                    st_idx = min(len(self._auto_tune_freqs) - 1, int(elapsed / self._auto_tune_stage_dur))
                    target_f = self._auto_tune_freqs[st_idx]
                    if abs(self.carrier_freq - target_f) > 40.0:
                        self._set_probe_carrier(target_f)
                    st_elapsed = elapsed - st_idx * self._auto_tune_stage_dur
                    settle_s = max(0.10, min(0.20, self._auto_tune_stage_dur * 0.28))
                    if st_elapsed >= settle_s:
                        st = self._auto_tune_stats.get(target_f)
                        if st is not None:
                            st['snr'].append(carrier_snr_db)
                            st['pwr'].append(carrier_pwr)
                            st['noise'].append((pos_energy + neg_energy) * 0.5)
                            st['peaks'].append(max(pos_energy, neg_energy))
                            st['pmods'].append(max(pos_peak_mod, neg_peak_mod))
                            st['cfars'].append(max(pos_cfar, neg_cfar))
                            st['snaps'].append(snap_hi)
            else:
                self._finish_auto_tune(now)
        elif self.calibrating_until > 0.0:
            if now < self.calibrating_until:
                self._cal_peak = max(self._cal_peak, pos_energy, neg_energy)
            else:
                self.calibrating_until = 0.0
                target_floor = max(0.012, min(0.045, self._cal_peak * 1.45))
                self._calibrated_floor = target_floor
                r_fit = max(0.0, min(1.0, (0.048 - target_floor) / 0.032))
                self.range_pct = int(round(15 + r_fit * 85))
                self.save_settings()
                self._latest['last_action'] = f'✔ Calibrated Room Floor ({self.range_pct}% Reach)'
                self._latest['action_time'] = now
                if self.hud:
                    self.hud.show_action('Room Calibrated', '#30d158', 1.4, subtitle=f"Reach {self.range_pct}%")

        # Continuous close speech / breath sibilance guard (protects video recording without blocking silent waves)
        out_ratio = out_mean / max(self._out_noise, 0.0012)
        if snap_lo_mean >= 0.035 or out_ratio >= 2.6:
            self._voice_frames = min(10, self._voice_frames + 1)
        else:
            self._voice_frames = max(0, self._voice_frames - 1)
        voice_active = (self._voice_frames >= 3)

        # Unified Thresholds (SNR + CFAR + Absolute Reach Floor + Carrier-Normalized Peak Modulation)
        threshold_snr, min_cfar, min_energy, min_peak_mod = self.get_thresholds(carrier_pwr)
        if voice_active:
            threshold_snr *= 1.25
            min_energy *= 1.40
            min_peak_mod *= 1.30

        doppler_clean = (not is_calibrating) and (now >= self._impulse_blank_until)
        is_approach = (
            doppler_clean and
            pos_snr >= threshold_snr and
            pos_cfar >= min_cfar and
            pos_energy > (neg_energy * 1.55) and
            pos_energy > min_energy and
            pos_peak_mod >= min_peak_mod
        )
        is_recede = (
            doppler_clean and
            neg_snr >= threshold_snr and
            neg_cfar >= min_cfar and
            neg_energy > (pos_energy * 1.55) and
            neg_energy > min_energy and
            neg_peak_mod >= min_peak_mod
        )

        # Sustained 3-frame temporal integration (~64ms eliminates single-block glitches, keeps normal wave instant)
        if is_approach:
            self.pos_consecutive = min(10, self.pos_consecutive + 1)
            self.neg_consecutive = max(0, self.neg_consecutive - 1)
        elif is_recede:
            self.neg_consecutive = min(10, self.neg_consecutive + 1)
            self.pos_consecutive = max(0, self.pos_consecutive - 1)
        else:
            self.pos_consecutive = max(0, self.pos_consecutive - 1)
            self.neg_consecutive = max(0, self.neg_consecutive - 1)

        action_fired = ''
        direction = 'idle'

        # Flush pending single-snap -> Play/Pause if double-snap window (0.45s) expired
        if self._pending_snap_time > 0.0 and now >= self._pending_snap_time:
            self._pending_snap_time = 0.0
            self.snap_count += 1
            if self.alt_tab_active:
                self.alt_tab_active = False
                self._latest['alt_tab_active'] = False
                self._action_queue.put_nowait(('release_alt', {}))
                action_fired = f'🫰 Snap #{self.snap_count}: Confirmed App Window'
            else:
                self._action_queue.put_nowait(('play_pause', {}))
                lbl = getattr(self, 'current_context_label', 'Media')
                action_fired = f'🫰 Snap #{self.snap_count}: Play / Pause'
                if self.hud:
                    self.hud.show_action('Play / Pause', '#bf5af2', 1.45, subtitle=lbl)

        # 2b. Finger-Snap Transient Detector with Anti-Typing & Speech Rejection
        if self.enabled and self.snap_enabled and self.mode != 'Air Theremin' and len(raw_in) >= 260:
            # Count keyboard taps ONLY outside an active snap/double-snap window so Snap #1 room echo never kills Snap #2
            in_snap_grace = (self._pending_snap_time > 0.0) or ((now - self.last_snap_time) < 0.45)
            is_keyboard_tap = (not in_snap_grace) and (aud_peak >= 0.014) and (lp_excess * 1.4 >= hp_excess) and (sub_ratio >= 2.0 or lp_excess >= 0.003) and (snap_hi <= snap_lo * 1.2)
            if is_keyboard_tap:
                self._typing_events.append(now)
                recent_taps = sum(1 for t_ev in self._typing_events if (now - t_ev) <= 1.2)
                if recent_taps >= 3:
                    self._typing_suppress_until = now + 1.0
                    self._pending_snap_time = 0.0

            # True crisp finger snap: strong 1.8-5.6 kHz crack dominating <1.35 kHz speech/thuds
            snap_hi_gate = max(0.18, float(getattr(self, '_calibrated_snap_hi', 0.24)))
            is_snap = (
                aud_peak >= 0.062 and
                crest >= 6.5 and
                sub_ratio >= 2.4 and
                hp_excess >= 0.014 and
                peak_sub >= max(self._snap_bg_rms * 1.8, 0.015) and
                snap_hi >= snap_hi_gate and
                snap_hi > (snap_lo * 1.30) and
                hp_excess > (lp_excess * 1.65)
            )

            if not is_snap and sub_ratio < 2.2:
                alpha_bg = 0.50 if med_sub < self._snap_bg_rms else 0.06
                self._snap_bg_rms = (1.0 - alpha_bg) * self._snap_bg_rms + alpha_bg * med_sub

            if is_snap and now >= self._typing_suppress_until:
                self._impulse_blank_until = max(self._impulse_blank_until, now + 0.22)
                self.pos_consecutive = 0
                self.neg_consecutive = 0
                if self.alt_tab_active and (now - self.last_snap_time) > 0.22:
                    # 1 snap inside App Switcher confirms selection immediately
                    self._pending_snap_time = 0.0
                    self.last_snap_time = now + 0.35
                    self.snap_count += 1
                    self.alt_tab_active = False
                    self._latest['alt_tab_active'] = False
                    self._action_queue.put_nowait(('release_alt', {}))
                    action_fired = f'🫰 Snap #{self.snap_count}: Confirmed App Window'
                elif self._pending_snap_time > 0.0 and (now - self.last_snap_time) >= 0.09:
                    # 2 Quick Snaps -> Instant UIPI-proof App Switcher carousel from ANY app!
                    self._pending_snap_time = 0.0
                    self.last_snap_time = now + 0.45
                    self.snap_count += 1
                    self.alt_tab_active = True
                    self.alt_tab_expire_time = now + self.alt_tab_timeout
                    self._latest['alt_tab_active'] = True
                    self._action_queue.put_nowait(('open_alt_tab', {'forward': True}))
                    action_fired = f'🫰🫰 Double-Snap: App Switcher Opened'
                    direction = 'toward'
                elif self._pending_snap_time == 0.0 and (now - self.last_snap_time) > self.snap_cooldown:
                    # Snap #1 -> wait 0.45s to cleanly catch a human double-snap without rushing
                    self.last_snap_time = now
                    self._pending_snap_time = now + 0.45

        # 2c. Air Theremin Doppler-to-Cosmic Synth Modulation
        if self.mode == 'Air Theremin':
            if carrier_detected and max(pos_snr, neg_snr) >= threshold_snr * 0.85 and max(pos_energy, neg_energy) > 0.009:
                signed = (pos_energy - neg_energy) / (pos_energy + neg_energy + 1e-6)
                energy_mag = min(1.0, (pos_energy + neg_energy) / 0.12)
                v_norm = max(0.0, min(1.0, 0.5 + 0.35 * signed + 0.15 * energy_mag))
                scale_idx = int(max(0, min(len(THEREMIN_SCALE) - 1, round(v_norm * (len(THEREMIN_SCALE) - 1)))))
                target_freq, note_name = THEREMIN_SCALE[scale_idx]
                e_norm = min(1.0, max(0.25, (pos_energy + neg_energy) / 0.085))
                self._theremin_freq += (target_freq - self._theremin_freq) * 0.35
                self._theremin_env += (e_norm - self._theremin_env) * 0.40
                self.theremin_note = f'♪ {note_name} ({int(round(self._theremin_freq))} Hz)'
                direction = 'toward' if pos_energy >= neg_energy else 'away'
            else:
                self._theremin_env *= 0.88
                if self._theremin_env < 0.02:
                    self._theremin_env = 0.0
                    self.theremin_note = 'Air Theremin'
        else:
            self._theremin_env = 0.0
            self.theremin_note = 'Air Theremin'

        # Sustained 3-frame Gesture Evaluation + Return Lockout
        elapsed = now - self.last_trigger
        can_toward = elapsed > (self.rebound_cooldown if self.last_dir == 'away' else self.cooldown)
        can_away = elapsed > (self.rebound_cooldown if self.last_dir == 'toward' else self.cooldown)

        if carrier_detected and self.mode != 'Air Theremin':
            # 1. While App Switcher is active -> cycle open windows smoothly
            if self.alt_tab_active and elapsed > 0.30:
                if self.pos_consecutive >= self.frames_needed_quick:
                    self.alt_tab_expire_time = now + self.alt_tab_timeout
                    self._action_queue.put_nowait(('step_alt_tab', {'forward': True}))
                    action_fired = 'Next App (Switcher)'
                    direction = 'toward'
                    self.last_trigger = now
                    self.last_dir = 'toward'
                    self.pos_consecutive = 0
                    self.neg_consecutive = 0
                elif self.neg_consecutive >= self.frames_needed_quick:
                    self.alt_tab_expire_time = now + self.alt_tab_timeout
                    self._action_queue.put_nowait(('step_alt_tab', {'forward': False}))
                    action_fired = 'Previous App (Switcher)'
                    direction = 'away'
                    self.last_trigger = now
                    self.last_dir = 'away'
                    self.neg_consecutive = 0
                    self.pos_consecutive = 0

            # 2. Normal modes: dispatch after 3 sustained directional frames (~64ms)
            elif not self.alt_tab_active:
                if self.pos_consecutive >= self.frames_needed_quick and can_toward:
                    action_fired = self._dispatch_action(direction='toward')
                    direction = 'toward'
                    self.last_trigger = now
                    self.last_dir = 'toward'
                    self.pos_consecutive = 0
                    self.neg_consecutive = 0
                elif self.neg_consecutive >= self.frames_needed_quick and can_away:
                    action_fired = self._dispatch_action(direction='away')
                    direction = 'away'
                    self.last_trigger = now
                    self.last_dir = 'away'
                    self.neg_consecutive = 0
                    self.pos_consecutive = 0

        # Display spectrum slice
        disp_spec = spec[self._disp_bins]
        subsampled_spec = np.interp(
            np.linspace(0, len(disp_spec) - 1, 120),
            np.arange(len(disp_spec)),
            disp_spec
        ).tolist() if len(disp_spec) else []

        with self._lock:
            self._latest.update({
                'enabled': True,
                'carrier_pwr': carrier_pwr,
                'carrier_snr_db': round(carrier_snr_db, 1),
                'carrier_detected': carrier_detected,
                'mic_rms_db': round(mic_rms_db, 1),
                'pos_energy': pos_energy,
                'neg_energy': neg_energy,
                'pos_snr': round(pos_snr, 2),
                'neg_snr': round(neg_snr, 2),
                'pos_cfar': round(pos_cfar, 2),
                'neg_cfar': round(neg_cfar, 2),
                'threshold_snr': round(threshold_snr, 2),
                'alt_tab_active': self.alt_tab_active,
                'snaps': self.snap_count,
                'theremin_note': self.theremin_note,
                'range_pct': self.range_pct,
                'rebound_cooldown': self.rebound_cooldown,
                'min_speed_hz': self.min_speed_hz,
                'calibrating': self._auto_tune_active or (self.calibrating_until > now),
                'has_baseline': self.has_baseline,
                'is_customized': self.is_customized(),
                'env_label': self.env_label,
                'spectrum': subsampled_spec,
                'spectrum_center': self.carrier_freq,
                'direction': direction,
                'context_label': getattr(self, 'current_context_label', 'Active')
            })
            if action_fired:
                self._latest['last_action'] = action_fired
                self._latest['action_time'] = now

    def _dispatch_action(self, direction: str) -> str:
        desc = ''
        hud_text = ''
        color = '#0a84ff'
        effective_mode = self.mode

        if effective_mode == 'Auto (Context-Aware)':
            ctx = getattr(self, 'current_context_type', 'desktop')
            if ctx == 'media':
                effective_mode = 'Spotify'
            elif ctx == 'presentation':
                effective_mode = 'Presentation'
            elif ctx == 'scroll':
                effective_mode = 'Page scroll'
            elif ctx == 'browser':
                effective_mode = 'Browser tabs'
            else:
                effective_mode = 'Windows Apps (Alt+Tab)'

        if effective_mode == 'Browser tabs':
            if direction == 'toward':
                self._action_queue.put_nowait(('browser_tab', {'forward': True}))
                desc = 'Next Tab (Ctrl+Tab)'
                hud_text = 'Next Tab'
                color = '#0a84ff'
            else:
                self._action_queue.put_nowait(('browser_tab', {'forward': False}))
                desc = 'Previous Tab (Ctrl+Shift+Tab)'
                hud_text = 'Prev Tab'
                color = '#5e5ce6'

        elif effective_mode == 'Windows Apps (Alt+Tab)':
            self.alt_tab_active = True
            self.alt_tab_expire_time = time.monotonic() + self.alt_tab_timeout
            self._latest['alt_tab_active'] = True
            self._action_queue.put_nowait(('open_alt_tab', {'forward': (direction == 'toward')}))
            desc = 'Windows Apps: Task Switcher'
            hud_text = ''  # Dynamic Island live switcher banner renders target window name
            color = '#ff9f0a'

        elif effective_mode == 'Spotify':
            lbl = getattr(self, 'current_context_label', 'Media')
            target_lbl = lbl if lbl in ('Spotify', 'YouTube', 'YouTube Music', 'Web Media', 'Vlc') else 'Media'
            if direction == 'toward':
                self._action_queue.put_nowait(('media_step', {'forward': True}))
                desc = f'{target_lbl}: Next Track'
                hud_text = 'Next Track'
                color = '#bf5af2'
            elif direction == 'away':
                self._action_queue.put_nowait(('media_step', {'forward': False}))
                desc = f'{target_lbl}: Previous Track'
                hud_text = 'Prev Track'
                color = '#bf5af2'
            else:
                self._action_queue.put_nowait(('key', {'key': VK_MEDIA_PLAY_PAUSE}))
                desc = f'{target_lbl}: Play/Pause'
                hud_text = 'Play / Pause'
                color = '#bf5af2'

        elif effective_mode == 'Page scroll':
            if direction == 'toward':
                self._action_queue.put_nowait(('scroll', {'direction': 'down'}))
                desc = 'Scroll Down'
                hud_text = 'Scroll Down'
                color = '#0a84ff'
            elif direction == 'away':
                self._action_queue.put_nowait(('scroll', {'direction': 'up'}))
                desc = 'Scroll Up'
                hud_text = 'Scroll Up'
                color = '#5e5ce6'
            else:
                self._action_queue.put_nowait(('key', {'key': VK_SPACE}))
                desc = 'Scroll (Space)'
                hud_text = 'Scroll'
                color = '#0a84ff'

        elif effective_mode == 'Presentation':
            if direction == 'toward':
                self._action_queue.put_nowait(('key', {'key': VK_RIGHT}))
                desc = 'Next Slide (Right Arrow)'
                hud_text = 'Next Slide'
                color = '#ffd60a'
            else:
                self._action_queue.put_nowait(('key', {'key': VK_LEFT}))
                desc = 'Previous Slide (Left Arrow)'
                hud_text = 'Prev Slide'
                color = '#ffd60a'

        if self.hud and hud_text:
            sub_lbl = getattr(self, 'current_context_label', 'Active')
            self.hud.show_action(hud_text, color, 1.35, subtitle=sub_lbl)

        return desc


class Handler(BaseHTTPRequestHandler):
    engine: RadarEngine = None

    def log_message(self, *a):
        pass

    def _json(self, obj, status=200):
        b = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Access-Control-Allow-Origin', '*')
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        path = urlparse(self.path).path
        if path == '/api/state':
            with self.engine._lock:
                st = dict(
                    self.engine._latest,
                    mode=self.engine.mode,
                    sensitivity=self.engine.sensitivity,
                    island_visible=self.engine.hud.visible if self.engine.hud else True,
                    context_label=getattr(self.engine, 'current_context_label', 'Active')
                )
            self._json(st)
            return
        if path == '/api/devices':
            i, o = self.engine.devices()
            self._json({'inputs': i, 'outputs': o, 'selected_input': self.engine.input_device, 'selected_output': self.engine.output_device})
            return
            
        b = HTML_DASHBOARD.encode('utf-8')
        self.send_response(200)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.end_headers()
        self.wfile.write(b)

    def do_POST(self):
        n = int(self.headers.get('Content-Length', 0))
        d = json.loads(self.rfile.read(n) or b'{}')
        p = urlparse(self.path).path
        
        if p == '/api/start':
            self.engine.start()
            if self.engine.hud:
                self.engine.hud.show_action('Radar Active', '#30d158', 1.0)
        elif p == '/api/stop':
            self.engine.stop()
            if self.engine.hud:
                self.engine.hud.show_action('Radar Off', '#8e8c84', 1.0)
        elif p == '/api/island_toggle':
            if self.engine.hud:
                self.engine.hud.set_visible(not self.engine.hud.visible)
                self.engine._latest['island_visible'] = self.engine.hud.visible
        elif p == '/api/mode' and d.get('mode') in MODES:
            with self.engine._lock:
                if self.engine.alt_tab_active:
                    self.engine.alt_tab_active = False
                    self.engine._latest['alt_tab_active'] = False
                    self.engine._action_queue.put_nowait(('release_alt', {}))
                self.engine.mode = d['mode']
                self.engine.pos_consecutive = 0
                self.engine.neg_consecutive = 0
                self.engine._pending_snap_time = 0.0
                self.engine._theremin_env = 0.0
                self.engine.theremin_note = 'Air Theremin'
                self.engine.last_trigger = 0.0
                self.engine.last_dir = ''
                self.engine._latest['mode'] = self.engine.mode
            if self.engine.hud:
                short_name = (
                    'Media Control' if self.engine.mode == 'Spotify'
                    else ('Auto Mode' if self.engine.mode == 'Auto (Context-Aware)' else self.engine.mode)
                )
                hud_color = '#64d2ff' if self.engine.mode == 'Air Theremin' else '#0a84ff'
                self.engine.hud.show_action(short_name, hud_color, 1.35, subtitle='Mode Activated')
        elif p == '/api/test_action':
            direction = d.get('direction', 'toward')
            action = self.engine._dispatch_action(direction)
            self.engine._latest['last_action'] = f'Fired: {action}'
            self.engine._latest['action_time'] = time.monotonic()
        elif p == '/api/carrier':
            f = float(d.get('freq', DEFAULT_CARRIER))
            self.engine.set_carrier(f)
        elif p == '/api/sensitivity':
            self.engine.sensitivity = max(20, min(100, int(d.get('value', 75))))
        elif p == '/api/devices':
            self.engine.set_devices(d.get('input'), d.get('output'))
            
        self.send_response(204)
        self.end_headers()


HTML_DASHBOARD = r'''<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Acoustic Doppler Radar · Gesture Control</title>
<style>
@import url('https://fonts.googleapis.com/css2?family=DM+Mono:wght@400;500;700&family=DM+Sans:wght@400;500;600;700&family=Manrope:wght@600;700;800&display=swap');
:root {
  --paper: #f4f2ec;
  --ink: #1f201c;
  --muted: #7c7a72;
  --line: #e3ded4;
  --card: #faf8f3;
  --accent: #d85738;
  --accent-light: #fbeee9;
  --green: #2e7d32;
  --green-bg: #e8f5e9;
  --blue: #1976d2;
  --amber: #f57c00;
  --amber-bg: #fff3e0;
}
* { box-sizing: border-box; }
body {
  margin: 0;
  background: var(--paper);
  color: var(--ink);
  font: 14px 'DM Sans', -apple-system, BlinkMacSystemFont, sans-serif;
  -webkit-font-smoothing: antialiased;
  transition: box-shadow .2s ease;
}
body.gesture-flash {
  box-shadow: inset 0 0 0 4px var(--accent);
}
.shell { max-width: 1080px; margin: auto; padding: 22px 32px 36px; }
.top { display: flex; align-items: center; justify-content: space-between; border-bottom: 1px solid var(--line); padding-bottom: 14px; }
.brand { display: flex; gap: 14px; align-items: center; }
.brand-icon {
  width: 42px; height: 42px; border-radius: 12px; background: var(--accent); color: #fff;
  display: flex; align-items: center; justify-content: center; font-size: 22px; font-weight: bold;
}
.brand strong { font: 700 13px 'DM Mono'; letter-spacing: 1.5px; text-transform: uppercase; color: var(--ink); }
.brand small { display: block; color: var(--muted); font-size: 12px; margin-top: 2px; }

.status-cluster { display: flex; align-items: center; gap: 10px; }
.pill {
  border-radius: 99px; padding: 7px 14px; font: 700 10px 'DM Mono'; letter-spacing: 1px;
  background: #e2ded5; color: #69665d; text-transform: uppercase; transition: all .2s;
}
.pill.live { background: var(--green-bg); color: var(--green); box-shadow: 0 0 10px rgba(46,125,50,.15); }
.pill.alttab { background: var(--amber-bg); color: var(--amber); box-shadow: 0 0 12px rgba(245,124,0,.25); animation: pulse 0.9s infinite alternate; }
.pill.error { background: #ffebee; color: #c62828; }
@keyframes pulse { from { opacity: 0.8; } to { opacity: 1.0; } }

.btn-icon {
  border: 1px solid var(--line); background: var(--card); border-radius: 10px; width: 36px; height: 36px;
  display: flex; align-items: center; justify-content: center; cursor: pointer; color: var(--muted); font-size: 16px;
}
.btn-icon:hover { border-color: var(--accent); color: var(--accent); }

.hero { display: grid; grid-template-columns: 1.15fr 0.85fr; gap: 20px; margin: 18px 0; align-items: stretch; }
.hero-card {
  background: var(--card); border: 1px solid var(--line); border-radius: 18px; padding: 22px 24px;
  display: flex; flex-direction: column; justify-content: space-between; box-shadow: 0 4px 14px rgba(0,0,0,.02);
}
.eyebrow { font: 700 10px 'DM Mono'; letter-spacing: 1.8px; color: var(--accent); text-transform: uppercase; margin-bottom: 4px; }
.hero-card h1 { font: 700 32px/1.1 'Manrope', sans-serif; letter-spacing: -1.2px; margin: 4px 0 8px; }
.hero-card p { color: var(--muted); line-height: 1.5; margin: 0 0 14px; font-size: 13px; }

.control-group { display: flex; gap: 10px; }
.btn-primary {
  flex: 1; background: var(--accent); color: #fff; border: 0; border-radius: 12px; padding: 13px 18px;
  font: 700 13px 'DM Sans'; cursor: pointer; transition: background .15s;
  display: flex; align-items: center; justify-content: center; gap: 8px;
}
.btn-primary:hover { background: #c24628; }
.btn-primary.active { background: #2f332c; }
.btn-stop {
  background: #f1ede4; border: 1px solid #ddd7ca; color: #9c3f2b; border-radius: 12px; padding: 0 18px;
  font: 700 13px 'DM Sans'; cursor: pointer;
}
.btn-stop:hover { background: #e8e2d6; }

.action-banner {
  margin-top: 12px; padding: 12px 16px; border-radius: 12px; background: #ede9df;
  border-left: 4px solid var(--accent); font: 500 12px 'DM Mono'; color: var(--ink);
  min-height: 44px; display: flex; align-items: center; justify-content: space-between;
}
.action-banner.flash { background: #fff3e0; border-left-color: #ff9800; animation: flash-anim 0.5s ease; }
.action-banner.alttab-flash { background: #fff8e1; border-left-color: #f57c00; font-weight: 700; color: #e65100; }
@keyframes flash-anim { 0%{ transform: scale(1.02); } 100%{ transform: scale(1.0); } }

.telemetry-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; margin-top: 8px; }
.stat-box { background: #f2efe7; border: 1px solid #e5dfd4; border-radius: 10px; padding: 10px 14px; }
.stat-box small { display: block; font: 700 9px 'DM Mono'; color: var(--muted); letter-spacing: 1px; }
.stat-box strong { font: 700 16px 'DM Mono'; color: var(--ink); display: block; margin-top: 2px; }

.tip-banner {
  background: #eef2eb; border: 1px solid #d5dfd1; border-radius: 10px; padding: 10px 14px;
  margin-top: 12px; font-size: 11px; color: #3b5336; line-height: 1.45;
}

.mode-badge-bar {
  display: flex; align-items: center; justify-content: space-between; background: #e9e4d9; border-radius: 10px;
  padding: 8px 14px; margin: 18px 0 10px; font: 700 11px 'DM Mono';
}
.mode-badge-bar b { color: var(--accent); }
.test-btn {
  background: var(--card); border: 1px solid #d4cdc1; border-radius: 6px; padding: 5px 12px;
  font: 700 11px 'DM Mono'; cursor: pointer; color: var(--ink);
}
.test-btn:hover { border-color: var(--accent); color: var(--accent); }

.modes { display: grid; grid-template-columns: repeat(auto-fit, minmax(135px, 1fr)); gap: 10px; }
.mode-card {
  background: var(--card); border: 1.5px solid var(--line); border-radius: 14px; padding: 12px 14px;
  cursor: pointer; transition: all .15s ease;
}
.mode-card:hover { border-color: #d89e8f; transform: translateY(-1px); }
.mode-card.selected { background: var(--accent-light); border-color: var(--accent); }
.mode-card .icon { font-size: 19px; color: var(--accent); margin-bottom: 4px; }
.mode-card b { display: block; font-size: 12px; font-weight: 700; color: var(--ink); }
.mode-card small { display: block; font-size: 10px; color: var(--muted); margin-top: 3px; line-height: 1.3; }

.radar-view {
  background: var(--card); border: 1px solid var(--line); border-radius: 18px; padding: 20px 22px 16px; margin-top: 18px;
}
.meters { display: grid; grid-template-columns: 1fr 1fr; gap: 18px; margin-bottom: 16px; }
.meter-label { display: flex; justify-content: space-between; font: 700 10px 'DM Mono'; margin-bottom: 6px; color: var(--muted); }
.bar-track { height: 14px; background: #ebe6dc; border-radius: 99px; overflow: hidden; position: relative; }
.bar-fill { height: 100%; border-radius: 99px; transition: width .08s linear; }
.bar-fill.toward { background: linear-gradient(90deg, #4caf50, #2e7d32); }
.bar-fill.away { background: linear-gradient(90deg, #2196f3, #1565c0); }
.bar-threshold { position: absolute; top: 0; bottom: 0; width: 2px; background: #e53935; z-index: 2; }

.chart-wrap { height: 150px; background: #fdfcf9; border: 1px solid #e7e2d7; border-radius: 12px; position: relative; overflow: hidden; }
.chart-wrap canvas { width: 100%; height: 100%; display: block; }
.chart-labels {
  position: absolute; bottom: 6px; left: 16px; right: 16px; display: flex; justify-content: space-between;
  font: 10px 'DM Mono'; color: var(--muted); pointer-events: none;
}

.controls-bar {
  display: flex; align-items: center; gap: 18px; margin-top: 14px; padding-top: 14px; border-top: 1px solid var(--line);
}
.controls-bar label { font: 700 10px 'DM Mono'; letter-spacing: 1px; color: var(--muted); }
.slider-wrap { display: flex; align-items: center; gap: 10px; }
.slider-wrap input[type=range] { accent-color: var(--accent); width: 130px; }

.freq-pills { display: flex; gap: 6px; }
.freq-pill {
  background: #ebe6dc; border: 0; border-radius: 8px; padding: 5px 10px; font: 700 10px 'DM Mono';
  color: var(--muted); cursor: pointer;
}
.freq-pill.active { background: var(--ink); color: #fff; }

.settings-drawer {
  display: none; background: #eae5db; border: 1px solid #ded8cc; border-radius: 14px; padding: 18px;
  margin-top: 18px; grid-template-columns: 1fr 1fr; gap: 16px;
}
.settings-drawer.open { display: grid; }
.settings-drawer label { font: 700 10px 'DM Mono'; color: var(--muted); letter-spacing: 1.2px; display: block; margin-bottom: 6px; }
.settings-drawer select {
  width: 100%; padding: 10px; border-radius: 10px; border: 1px solid #d4cdc1; background: #fff; font-size: 13px;
}

@media (max-width: 820px) {
  .shell { padding: 16px; }
  .hero { grid-template-columns: 1fr; }
  .modes { grid-template-columns: repeat(2, 1fr); }
  .meters { grid-template-columns: 1fr; }
  .settings-drawer { grid-template-columns: 1fr; }
}
</style>
</head>
<body>
<div class="shell">
  <header class="top">
    <div class="brand">
      <div class="brand-icon">◉</div>
      <div>
        <strong>Acoustic Doppler Radar</strong>
        <small>Gesture tab navigation & Alt+Tab window switching</small>
      </div>
    </div>
    <div class="status-cluster">
      <button id="islandToggleBtn" class="pill live" title="Toggle Floating Dynamic Island HUD" style="cursor:pointer;border:0;">🏝 ISLAND: ON</button>
      <div id="statusPill" class="pill">● STANDBY</div>
      <button class="btn-icon" id="gearBtn" title="Audio device settings">⚙</button>
    </div>
  </header>

  <div class="hero">
    <div class="hero-card">
      <div>
        <div class="eyebrow">Acoustic Radar Engine v2</div>
        <h1>Control tabs & apps<br>with hand gestures.</h1>
        <p>• <b>Flick Toward Screen:</b> Next Tab, Next Track, Scroll Down, or Next App.<br>
           • <b>Flick Away:</b> Previous Tab, Previous Track, Scroll Up, or Prev App.<br>
           • <b>1 Finger Snap:</b> Play / Pause Spotify, YouTube & YT Music <i>(or select window in Alt+Tab)</i>.<br>
           • <b>2 Quick Snaps</b> <i>(or click Windows Apps)</i>: Pops <b>Alt+Tab</b> switcher from any app!</p>
      </div>
      <div>
        <div class="control-group">
          <button class="btn-primary active" id="startBtn">■ Radar Running</button>
          <button class="btn-stop" id="stopBtn" title="Silence tone">■ Stop</button>
        </div>
        <div class="action-banner" id="actionBanner">
          <span id="actionText">Radar active. Wave your hand to switch tabs.</span>
          <span id="carrierBadge" style="font-size:11px; color:var(--muted)">19.5 kHz</span>
        </div>
      </div>
    </div>

    <div class="hero-card" style="justify-content: flex-start;">
      <div class="eyebrow">Hardware Telemetry</div>
      <div class="telemetry-grid">
        <div class="stat-box">
          <small>CARRIER LOCK</small>
          <strong id="carrierLock">--</strong>
        </div>
        <div class="stat-box">
          <small>CARRIER SNR</small>
          <strong id="carrierSnr">-- dB</strong>
        </div>
        <div class="stat-box">
          <small>DOPPLER CFAR</small>
          <strong id="dopplerCfar">--x</strong>
        </div>
        <div class="stat-box">
          <small>TRIGGER THRESHOLD</small>
          <strong id="triggerThreshold">--x</strong>
        </div>
      </div>
      <div class="tip-banner">
        💡 <b>Browser Tip:</b> Ensure your browser window has at least <b>2 or 3 open tabs</b>. Chrome ignores `Ctrl+Tab` when only 1 tab exists.
      </div>
    </div>
  </div>

  <div class="mode-badge-bar">
    <span>ACTIVE MODE: <b id="activeModeText">Auto (Context)</b></span>
    <div style="display:flex; gap:8px;">
      <button class="test-btn" id="testNextBtn">Test Forward ➔</button>
      <button class="test-btn" id="testPrevBtn">Test Backward ⬅</button>
    </div>
  </div>

  <div class="modes" id="modesContainer"></div>

  <div class="radar-view">
    <div class="meters">
      <div>
        <div class="meter-label">
          <span>PUSH / FLICK TOWARD ➔ (NEXT)</span>
          <span id="posVal">1.0x</span>
        </div>
        <div class="bar-track">
          <div class="bar-fill toward" id="posBar" style="width: 0%;"></div>
          <div class="bar-threshold" id="posThresholdMark" style="left: 50%;"></div>
        </div>
      </div>
      <div>
        <div class="meter-label">
          <span>PULL / FLICK AWAY ⬅ (PREVIOUS)</span>
          <span id="negVal">1.0x</span>
        </div>
        <div class="bar-track">
          <div class="bar-fill away" id="negBar" style="width: 0%;"></div>
          <div class="bar-threshold" id="negThresholdMark" style="left: 50%;"></div>
        </div>
      </div>
    </div>

    <div class="chart-wrap">
      <canvas id="spectrumCanvas"></canvas>
      <div class="chart-labels">
        <span>−200 Hz</span>
        <span id="chartCenterFreq">19,500 Hz Carrier</span>
        <span>+200 Hz</span>
      </div>
    </div>

    <div class="controls-bar">
      <label>SENSITIVITY</label>
      <div class="slider-wrap">
        <input type="range" id="sensitivitySlider" min="20" max="100" value="70">
        <span id="sensValue" style="font: 700 11px 'DM Mono'; width: 30px;">70%</span>
      </div>

      <div style="flex: 1;"></div>

      <label>CARRIER</label>
      <div class="freq-pills">
        <button class="freq-pill" data-freq="18562.5">18.6k</button>
        <button class="freq-pill" data-freq="19031.25">19.0k</button>
        <button class="freq-pill active" data-freq="19500">19.5k</button>
      </div>
    </div>
  </div>

  <div class="settings-drawer" id="settingsDrawer">
    <div>
      <label>MICROPHONE (INPUT)</label>
      <select id="inputSelect"></select>
    </div>
    <div>
      <label>SPEAKER (OUTPUT)</label>
      <select id="outputSelect"></select>
    </div>
  </div>
</div>

<script>
// Web Audio Feedback (synthesize a quiet 40ms tick on gesture detection)
let audioCtx = null;
function playTick(freq = 900) {
  try {
    if (!audioCtx) audioCtx = new (window.AudioContext || window.webkitAudioContext)();
    const osc = audioCtx.createOscillator();
    const gain = audioCtx.createGain();
    osc.frequency.value = freq;
    gain.gain.setValueAtTime(0.04, audioCtx.currentTime);
    gain.gain.exponentialRampToValueAtTime(0.0001, audioCtx.currentTime + 0.04);
    osc.connect(gain);
    gain.connect(audioCtx.destination);
    osc.start();
    osc.stop(audioCtx.currentTime + 0.04);
  } catch(e) {}
}

const MODES_DATA = [
  ['Auto (Context-Aware)', '⚡', 'Auto (Context)', 'Adapts to Browser, Media, Slides & Desktop Alt+Tab', 'Auto-adapts to active foreground app'],
  ['Browser tabs', '▱', 'Browser Tabs', 'Next / Prev Browser Tab', 'Toward: Next Tab · Away: Prev Tab · 2 Snaps: Alt+Tab'],
  ['Windows Apps (Alt+Tab)', '⧉', 'Windows Apps', 'Switch apps via Alt+Tab', 'Wave: Cycle apps · Pause or 1 Snap: Select'],
  ['Spotify', '♫', 'Media Control', 'YouTube, YT Music, Spotify & Apps', 'Toward: Next · Away: Prev · 1 Snap: Play/Pause'],
  ['Page scroll', '↕', 'Page Scroll', 'Hands-free reading', 'Toward: Scroll Down · Away: Scroll Up'],
  ['Presentation', '▻', 'Slide Deck', 'Navigate presentations', 'Toward: Next slide · Away: Prev slide'],
  ['Air Theremin', '🎻', 'Air Theremin', 'Play cosmic synth in mid-air', 'Wave your hand above laptop to sculpt live synth chords']
];

let currentMode = 'Auto (Context-Aware)';
let serverState = {};
let lastActionTimestamp = 0;
let modeSyncSuppressUntil = 0;
let sensDragging = false;

const container = document.getElementById('modesContainer');
MODES_DATA.forEach(([mode, icon, title, desc, hint]) => {
  const card = document.createElement('div');
  card.className = 'mode-card' + (mode === currentMode ? ' selected' : '');
  card.innerHTML = `<div class="icon">${icon}</div><b>${title}</b><small>${desc}</small>`;
  card.onclick = async () => {
    currentMode = mode;
    modeSyncSuppressUntil = Date.now() + 700;
    document.querySelectorAll('.mode-card').forEach(c => c.classList.remove('selected'));
    card.classList.add('selected');
    document.getElementById('activeModeText').textContent = title;
    await apiPost('/api/mode', { mode });
  };
  container.appendChild(card);
});

async function apiPost(url, data = {}) {
  try {
    return await fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(data)
    });
  } catch(e) {}
}

document.getElementById('startBtn').onclick = () => apiPost('/api/start');
document.getElementById('stopBtn').onclick = () => apiPost('/api/stop');
const islandBtn = document.getElementById('islandToggleBtn');
if (islandBtn) {
  islandBtn.onclick = async () => {
    await apiPost('/api/island_toggle');
    pollState();
  };
}
document.getElementById('testNextBtn').onclick = () => apiPost('/api/test_action', { direction: 'toward' });
document.getElementById('testPrevBtn').onclick = () => apiPost('/api/test_action', { direction: 'away' });

const sensSlider = document.getElementById('sensitivitySlider');
sensSlider.onmousedown = () => { sensDragging = true; };
sensSlider.onmouseup = () => { sensDragging = false; };
sensSlider.ontouchstart = () => { sensDragging = true; };
sensSlider.ontouchend = () => { sensDragging = false; };
sensSlider.oninput = (e) => {
  const val = Number(e.target.value);
  document.getElementById('sensValue').textContent = val + '%';
  apiPost('/api/sensitivity', { value: val });
};

document.querySelectorAll('.freq-pill').forEach(btn => {
  btn.onclick = () => {
    document.querySelectorAll('.freq-pill').forEach(b => b.classList.remove('active'));
    btn.classList.add('active');
    const f = Number(btn.dataset.freq);
    apiPost('/api/carrier', { freq: f });
  };
});

const gearBtn = document.getElementById('gearBtn');
const drawer = document.getElementById('settingsDrawer');
gearBtn.onclick = async () => {
  drawer.classList.toggle('open');
  if (drawer.classList.contains('open')) {
    const res = await fetch('/api/devices').then(r => r.json());
    const inSel = document.getElementById('inputSelect');
    const outSel = document.getElementById('outputSelect');
    inSel.innerHTML = '';
    outSel.innerHTML = '';
    
    res.inputs.forEach(([name, id]) => {
      const o = document.createElement('option');
      o.value = id;
      o.textContent = name;
      if (id === res.selected_input) o.selected = true;
      inSel.appendChild(o);
    });
    res.outputs.forEach(([name, id]) => {
      const o = document.createElement('option');
      o.value = id;
      o.textContent = name;
      if (id === res.selected_output) o.selected = true;
      outSel.appendChild(o);
    });
    
    inSel.onchange = () => apiPost('/api/devices', { input: inSel.value });
    outSel.onchange = () => apiPost('/api/devices', { output: outSel.value });
  }
};

const canvas = document.getElementById('spectrumCanvas');
const ctx = canvas.getContext('2d');

function renderSpectrum() {
  const rect = canvas.getBoundingClientRect();
  const dpr = window.devicePixelRatio || 1;
  if (canvas.width !== rect.width * dpr || canvas.height !== rect.height * dpr) {
    canvas.width = rect.width * dpr;
    canvas.height = rect.height * dpr;
  }
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  const w = rect.width, h = rect.height;
  ctx.clearRect(0, 0, w, h);

  ctx.strokeStyle = '#eae6dc';
  ctx.setLineDash([3, 4]);
  for (let i = 1; i <= 3; i++) {
    ctx.beginPath();
    ctx.moveTo(14, h * i / 4);
    ctx.lineTo(w - 14, h * i / 4);
    ctx.stroke();
  }
  ctx.setLineDash([]);

  ctx.strokeStyle = '#d7cfc0';
  ctx.beginPath();
  ctx.moveTo(w / 2, 10);
  ctx.lineTo(w / 2, h - 22);
  ctx.stroke();

  ctx.fillStyle = 'rgba(76, 175, 80, 0.08)';
  ctx.fillRect(w / 2 + 8, 10, (w / 2 - 22) * 0.65, h - 32);
  ctx.fillStyle = 'rgba(33, 150, 243, 0.08)';
  ctx.fillRect(w / 2 - 8 - (w / 2 - 22) * 0.65, 10, (w / 2 - 22) * 0.65, h - 32);

  const arr = serverState.spectrum || [];
  if (arr.length > 1) {
    ctx.beginPath();
    arr.forEach((v, i) => {
      const x = 14 + (w - 28) * (i / (arr.length - 1));
      const norm = Math.min(1.0, Math.log10(1 + v * 300) / 2.5);
      const y = h - 22 - norm * (h - 38);
      if (i === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    });
    ctx.strokeStyle = serverState.alt_tab_active ? '#f57c00' : '#d85738';
    ctx.lineWidth = 2.2;
    ctx.stroke();
  }
  ctx.setTransform(1, 0, 0, 1, 0, 0);
}

async function pollState() {
  try {
    const res = await fetch('/api/state');
    serverState = await res.json();
    
    // Sync mode with server (skip briefly right after user clicks a mode card)
    if (Date.now() > modeSyncSuppressUntil && serverState.mode && serverState.mode !== currentMode) {
      currentMode = serverState.mode;
      document.querySelectorAll('.mode-card').forEach((c, idx) => {
        const m = MODES_DATA[idx][0];
        c.classList.toggle('selected', m === currentMode);
        if (m === currentMode) {
          document.getElementById('activeModeText').textContent = MODES_DATA[idx][2];
        }
      });
    }

    if (!sensDragging && serverState.sensitivity !== undefined) {
      sensSlider.value = serverState.sensitivity;
      document.getElementById('sensValue').textContent = serverState.sensitivity + '%';
    }
    if (serverState.carrier_freq !== undefined) {
      document.querySelectorAll('.freq-pill').forEach(b => {
        b.classList.toggle('active', Math.abs(Number(b.dataset.freq) - serverState.carrier_freq) < 120);
      });
    }

    const isLive = serverState.enabled && serverState.carrier_detected;
    const pill = document.getElementById('statusPill');
    if (serverState.error) {
      pill.textContent = '● AUDIO ERROR';
      pill.className = 'pill error';
    } else if (serverState.alt_tab_active) {
      pill.textContent = '⚡ ALT+TAB ACTIVE';
      pill.className = 'pill alttab';
    } else if (isLive) {
      pill.textContent = '● RADAR ACTIVE';
      pill.className = 'pill live';
    } else if (serverState.enabled) {
      pill.textContent = '● LOCKING TONE';
      pill.className = 'pill';
    } else {
      pill.textContent = '● STANDBY';
      pill.className = 'pill';
    }

    const startBtn = document.getElementById('startBtn');
    startBtn.textContent = serverState.enabled ? '■ Radar Running' : '▶ Start Acoustic Radar';
    startBtn.classList.toggle('active', serverState.enabled);

    const islandBtnEl = document.getElementById('islandToggleBtn');
    if (islandBtnEl && serverState.island_visible !== undefined) {
      islandBtnEl.textContent = serverState.island_visible ? '🏝 ISLAND: ON' : '🏝 ISLAND: OFF';
      islandBtnEl.className = 'pill' + (serverState.island_visible ? ' live' : '');
    }

    if (serverState.context_label) {
      document.getElementById('carrierBadge').textContent = serverState.context_label + ' · ' + (serverState.carrier_freq / 1000).toFixed(1) + ' kHz';
      if (currentMode === 'Auto (Context-Aware)') {
        document.getElementById('activeModeText').textContent = 'Auto (' + serverState.context_label + ')';
      }
    } else {
      document.getElementById('carrierBadge').textContent = (serverState.carrier_freq / 1000).toFixed(1) + ' kHz';
    }
    document.getElementById('chartCenterFreq').textContent = Math.round(serverState.carrier_freq) + ' Hz Carrier';

    document.getElementById('carrierLock').textContent = serverState.carrier_detected ? 'LOCKED' : (serverState.enabled ? 'SEARCHING' : 'OFF');
    document.getElementById('carrierSnr').textContent = (serverState.carrier_snr_db || 0).toFixed(1) + ' dB';
    document.getElementById('dopplerCfar').textContent = Math.max(serverState.pos_cfar || 1, serverState.neg_cfar || 1).toFixed(1) + 'x';
    document.getElementById('triggerThreshold').textContent = (serverState.threshold_snr || 1.9).toFixed(1) + 'x';

    // Meters update
    const maxScale = 4.0;
    const posPct = Math.min(100, (serverState.pos_snr / maxScale) * 100);
    const negPct = Math.min(100, (serverState.neg_snr / maxScale) * 100);
    const threshPct = Math.min(100, (serverState.threshold_snr / maxScale) * 100);

    document.getElementById('posBar').style.width = posPct + '%';
    document.getElementById('negBar').style.width = negPct + '%';
    document.getElementById('posVal').textContent = (serverState.pos_snr || 1.0).toFixed(2) + 'x';
    document.getElementById('negVal').textContent = (serverState.neg_snr || 1.0).toFixed(2) + 'x';
    document.getElementById('posThresholdMark').style.left = threshPct + '%';
    document.getElementById('negThresholdMark').style.left = threshPct + '%';

    // Action banner & Tick sound
    const banner = document.getElementById('actionBanner');
    if (serverState.alt_tab_active) {
      banner.className = 'action-banner alttab-flash';
      document.getElementById('actionText').textContent = '⚡ TASK SWITCHER ACTIVE: Wave toward/away to cycle apps · Snap or drop hand to land';
    } else if (serverState.mode === 'Air Theremin' && serverState.enabled) {
      banner.className = 'action-banner';
      document.getElementById('actionText').textContent = serverState.theremin_note && serverState.theremin_note !== 'Air Theremin'
        ? '🎻 Cosmic Synth: ' + serverState.theremin_note
        : '🎻 Air Theremin active. Wave above laptop to sculpt cosmic notes.';
    } else if (serverState.last_action && serverState.action_time !== lastActionTimestamp) {
      lastActionTimestamp = serverState.action_time;
      document.getElementById('actionText').textContent = '➔ ' + serverState.last_action;
      banner.className = 'action-banner flash';
      document.body.classList.add('gesture-flash');
      playTick(serverState.last_action.includes('Next') ? 1100 : 750);
      setTimeout(() => {
        banner.className = 'action-banner';
        document.body.classList.remove('gesture-flash');
      }, 400);
    } else if (!serverState.last_action) {
      document.getElementById('actionText').textContent = serverState.enabled
        ? 'Radar active. Wave your hand to switch tabs.'
        : 'Radar ready. Click Start to begin.';
    }

  } catch(e) {}
  renderSpectrum();
}

setInterval(pollState, 120);
pollState();
</script>
</body>
</html>
'''


class PooledHTTPServer(HTTPServer):
    """Fixed thread-pool HTTP server preventing OS thread exhaustion during rapid UI polling."""
    allow_reuse_address = True

    def __init__(self, server_address, RequestHandlerClass):
        self._pool = ThreadPoolExecutor(max_workers=6, thread_name_prefix='RadarHTTP')
        super().__init__(server_address, RequestHandlerClass)

    def process_request(self, request, client_address):
        self._pool.submit(self.process_request_thread, request, client_address)

    def process_request_thread(self, request, client_address):
        try:
            self.finish_request(request, client_address)
        except Exception:
            self.handle_error(request, client_address)
        finally:
            self.shutdown_request(request)

    def server_close(self):
        super().server_close()
        self._pool.shutdown(wait=False)


def main():
    engine = RadarEngine()
    Handler.engine = engine

    # Standby by default — never auto-starts or does actions unprompted!
    server = PooledHTTPServer(('127.0.0.1', 8421), Handler)
    url = f'http://127.0.0.1:{server.server_address[1]}/'
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print(f"Acoustic Doppler Radar Dashboard ready at {url} (Standby mode)")
    print("Floating Dynamic Island HUD active at top-center of screen.")

    # Launch Floating Dynamic Island HUD & GSMTC Now-Playing tracker in clean threads
    hud = DynamicIslandHUD(engine)
    engine.hud = hud
    hud.start()
    media_tracker = MediaMetadataTracker(engine)
    engine.media_tracker = media_tracker
    media_tracker.start()

    try:
        while True:
            try:
                cmd, args, done = engine._audio_ctrl_queue.get(timeout=0.05)
                try:
                    engine._exec_audio_ctrl(cmd, args)
                finally:
                    done.set()
            except queue.Empty:
                pass
    except KeyboardInterrupt:
        pass
    finally:
        media_tracker.stop()
        hud.stop()
        engine._stop_sync()
        server.shutdown()

if __name__ == '__main__':
    main()
