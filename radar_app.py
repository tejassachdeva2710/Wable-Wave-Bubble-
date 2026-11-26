from __future__ import annotations
import asyncio
import ctypes
from ctypes import wintypes
import io
import json
import math
import queue
import sys
import threading
import time
import webbrowser
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

if sys.platform == 'win32':
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        pass

import numpy as np
import sounddevice as sd
from PIL import Image, ImageDraw, ImageFont, ImageFilter

try:
    from winsdk.windows.media.control import GlobalSystemMediaTransportControlsSessionManager as MediaManager
    from winsdk.windows.storage.streams import DataReader
    HAS_WINSDK = True
except Exception:
    HAS_WINSDK = False

RATE = 48000
BLOCK = 1024
DEFAULT_CARRIER = 19500.0
MODES = ['Auto (Context-Aware)', 'Browser tabs', 'Windows Apps (Alt+Tab)', 'Spotify', 'Page scroll', 'Presentation', 'Air Theremin']

# Cosmic C-Minor Pentatonic scale for contactless Air Theremin mode
THEREMIN_SCALE = [
    (130.81, 'C3'), (155.56, 'Eb3'), (174.61, 'F3'), (196.00, 'G3'), (233.08, 'Bb3'),
    (261.63, 'C4'), (311.13, 'Eb4'), (349.23, 'F4'), (392.00, 'G4'), (466.16, 'Bb4'),
    (523.25, 'C5'), (622.25, 'Eb5'), (698.46, 'F5'), (783.99, 'G5'), (1046.50, 'C6'),
]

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


def _hex_to_rgb(hex_color: str) -> tuple[int, int, int]:
    h = hex_color.lstrip('#')
    if len(h) != 6:
        return (10, 132, 255)
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


class MediaMetadataTracker:
    """Polls Windows GSMTC for live Now Playing song title, artist, and rounded album art."""
    def __init__(self, engine: RadarEngine):
        self.engine = engine
        self.running = True
        self._last_track_key = ('', '')
        self._cached_art: Image.Image | None = None
        self._cached_accent: tuple[int, int, int] = (191, 90, 242)
        self.thread: threading.Thread | None = None

    def start(self):
        if not HAS_WINSDK:
            return
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def stop(self):
        self.running = False

    def _make_squircle_art(self, img: Image.Image, size: int = 44) -> tuple[Image.Image, tuple[int, int, int]]:
        thumb = img.convert('RGBA').resize((size, size), Image.Resampling.LANCZOS)
        # Extract vibrant accent color from center/average pixels
        small = img.convert('RGB').resize((16, 16), Image.Resampling.BILINEAR)
        px = np.array(small, dtype=np.float32).reshape(-1, 3)
        # Prefer saturated colors over pure dark/white
        sat = px.max(axis=1) - px.min(axis=1)
        bright = px.mean(axis=1)
        scores = sat + (bright * 0.25)
        best = px[int(np.argmax(scores))]
        r, g, b = int(max(80, min(255, best[0]))), int(max(80, min(255, best[1]))), int(max(80, min(255, best[2])))
        if max(r, g, b) < 120:
            r, g, b = 191, 90, 242

        mask = Image.new('L', (size, size), 0)
        mdraw = ImageDraw.Draw(mask)
        mdraw.rounded_rectangle([0, 0, size - 1, size - 1], radius=10, fill=255)
        out = Image.new('RGBA', (size, size), (0, 0, 0, 0))
        out.paste(thumb, (0, 0), mask)
        return out, (r, g, b)

    async def _poll_once(self, mgr):
        cur = mgr.get_current_session()
        if not cur:
            self.engine.media_now_playing = {'playing': False}
            return
        pb = cur.get_playback_info()
        # 4 == Playing
        is_playing = (pb is not None and int(pb.playback_status) == 4)
        if not is_playing:
            self.engine.media_now_playing = {'playing': False}
            return

        props = await cur.try_get_media_properties_async()
        if not props:
            self.engine.media_now_playing = {'playing': False}
            return

        title = (props.title or '').strip()
        artist = (props.artist or '').strip()
        if not title:
            self.engine.media_now_playing = {'playing': False}
            return

        key = (title, artist)
        if key != self._last_track_key:
            self._last_track_key = key
            self._cached_art = None
            self._cached_accent = (191, 90, 242)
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
                        self._cached_art, self._cached_accent = self._make_squircle_art(raw_img, 44)
                except Exception:
                    pass

        self.engine.media_now_playing = {
            'playing': True,
            'title': title,
            'artist': artist,
            'art': self._cached_art,
            'accent': self._cached_accent,
        }

    def _run(self):
        async def loop():
            try:
                mgr = await MediaManager.request_async()
            except Exception:
                return
            while self.running:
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
    """Authentic Apple-style spring-animated expanding Dynamic Island overlay."""
    def __init__(self, engine: RadarEngine):
        self.engine = engine
        self.hwnd: int = 0
        self.thread: threading.Thread | None = None
        self.running = True
        self.visible = True
        self._applied_visible = True

        # Underdamped Apple spring physics state
        self.cur_w = 138.0
        self.target_w = 138.0
        self.w_vel = 0.0
        self.cur_h = 30.0
        self.target_h = 30.0
        self.h_vel = 0.0
        self.y = 8
        self.sw = 1920
        self.pad = 18  # generous shadow/overshoot halo margin

        # Action & expanded Live Activity card state
        self.action_until = 0.0
        self.expand_until = 0.0
        self.action_text = ''
        self.action_subtitle = ''
        self.action_color = '#0a84ff'
        self._last_media_key = ('', '')
        self._last_render_key = None
        self._font = None
        self._font_sub = None
        self._font_small = None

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
            self.expand_until = now + min(duration, 1.35)

    def set_visible(self, visible: bool):
        self.visible = visible

    def stop(self):
        self.running = False

    def _load_fonts(self):
        for path in (r'C:\Windows\Fonts\seguisb.ttf', r'C:\Windows\Fonts\segoeui.ttf', r'C:\Windows\Fonts\arial.ttf'):
            try:
                self._font = ImageFont.truetype(path, 14 * 2)
                self._font_sub = ImageFont.truetype(path, 11 * 2)
                self._font_small = ImageFont.truetype(path, 11 * 2)
                return
            except Exception:
                pass
        self._font = ImageFont.load_default()
        self._font_sub = self._font
        self._font_small = self._font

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
            proc = WNDPROC(lambda h, m, w, l: U.DefWindowProcW(h, m, w, l))
            hinst = K.GetModuleHandleW(None)
            cls_name = f'AppleRadarIsland_{id(self)}'
            wc = WNDCLASSEXW()
            wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
            wc.lpfnWndProc = proc
            wc.hInstance = hinst
            wc.lpszClassName = cls_name
            U.RegisterClassExW(ctypes.byref(wc))

            WS_EX_LAYERED = 0x00080000
            WS_EX_TRANSPARENT = 0x00000020
            WS_EX_TOOLWINDOW = 0x00000080
            WS_EX_TOPMOST = 0x00000008
            WS_EX_NOACTIVATE = 0x08000000
            WS_POPUP = 0x80000000

            self.hwnd = U.CreateWindowExW(
                WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_TOPMOST | WS_EX_NOACTIVATE,
                cls_name, '', WS_POPUP, 0, 0, 200, 60, None, None, hinst, None
            )
            U.ShowWindow(self.hwnd, 8)  # SW_SHOWNA

            msg = MSG()
            while self.running:
                while U.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
                    U.TranslateMessage(ctypes.byref(msg))
                    U.DispatchMessageW(ctypes.byref(msg))

                if self.visible != self._applied_visible:
                    self._applied_visible = self.visible
                    U.ShowWindow(self.hwnd, 8 if self.visible else 0)

                if self.visible:
                    self._render_frame(U, G, POINT, SIZE, BLENDFUNCTION, BITMAPINFOHEADER)

                time.sleep(0.020)

            if self.hwnd:
                U.DestroyWindow(self.hwnd)
        except Exception as e:
            print(f'DynamicIslandHUD error: {e}')

    def _render_frame(self, U, G, POINT, SIZE, BLENDFUNCTION, BITMAPINFOHEADER):
        now = time.monotonic()
        mode_state = 'standby'
        art_img = None
        subtitle = ''
        is_expanded = False
        media = getattr(self.engine, 'media_now_playing', None) or {}

        # Automatically trigger Apple track-change expand animation when song changes
        mkey = (media.get('title', ''), media.get('artist', '')) if media.get('playing') else ('', '')
        if mkey[0] and mkey != self._last_media_key:
            self._last_media_key = mkey
            if now >= self.action_until:
                self.action_text = mkey[0]
                self.action_subtitle = mkey[1] or 'Now Playing'
                acc = media.get('accent', (191, 90, 242))
                self.action_color = f'#{acc[0]:02x}{acc[1]:02x}{acc[2]:02x}'
                self.action_until = now + 2.1
                self.expand_until = now + 1.9
        elif not mkey[0]:
            self._last_media_key = ('', '')

        if now < self.action_until:
            cur_text = self.action_text
            subtitle = self.action_subtitle
            accent = _hex_to_rgb(self.action_color)
            if media.get('playing') and (media.get('title') == cur_text or 'Play' in cur_text or 'Track' in cur_text):
                art_img = media.get('art')
            is_expanded = now < self.expand_until
            if is_expanded:
                max_len = max(len(cur_text), len(subtitle))
                self.target_w = max(275.0, min(355.0, 132.0 + max_len * 7.2))
                self.target_h = 62.0
            else:
                self.target_w = max(210.0, min(300.0, 96.0 + len(cur_text) * 7.4))
                self.target_h = 38.0
            mode_state = 'action'
        elif self.engine.alt_tab_active:
            cur_text = 'App Switcher'
            subtitle = 'Wave to cycle · 1 Snap picks'
            accent = (255, 159, 10)  # Apple Orange
            self.target_w = 295.0
            self.target_h = 60.0
            is_expanded = True
            mode_state = 'alttab'
        elif not self.engine.enabled:
            if media.get('playing') and media.get('title'):
                title = media['title']
                cur_text = title[:21] + ('…' if len(title) > 21 else '')
                accent = media.get('accent', (191, 90, 242))
                art_img = media.get('art')
                self.target_w = max(190.0, min(265.0, (102.0 if art_img else 84.0) + len(cur_text) * 7.2))
                self.target_h = 35.0
                mode_state = 'media'
            else:
                cur_text = 'Radar Off'
                accent = (142, 142, 147)
                self.target_w = 138.0
                self.target_h = 30.0
                mode_state = 'standby'
        elif self.engine.mode == 'Air Theremin':
            cur_text = getattr(self.engine, 'theremin_note', 'Air Theremin')
            accent = (100, 210, 255)
            theremin_active = cur_text != 'Air Theremin'
            if theremin_active:
                subtitle = 'Cosmic C-Minor Synth'
                self.target_w = 278.0
                self.target_h = 56.0
                is_expanded = True
            else:
                self.target_w = 225.0
                self.target_h = 36.0
            mode_state = 'theremin'
        elif media.get('playing') and media.get('title') and self.engine.current_context_type in ('media', 'desktop'):
            title = media['title']
            cur_text = title[:22] + ('…' if len(title) > 22 else '')
            accent = media.get('accent', (191, 90, 242))
            art_img = media.get('art')
            self.target_w = max(195.0, min(275.0, (104.0 if art_img else 84.0) + len(cur_text) * 7.3))
            self.target_h = 36.0
            mode_state = 'media'
        else:
            if self.engine.mode == 'Auto (Context-Aware)':
                label = getattr(self.engine, 'current_context_label', 'Active')
            elif self.engine.mode == 'Spotify':
                label = 'Media Control'
            else:
                label = self.engine.mode
            cur_text = label
            locked = bool(self.engine._latest.get('carrier_detected', False))
            accent = (48, 209, 88) if locked else (255, 159, 10)
            self.target_w = max(188.0, min(255.0, 86.0 + len(cur_text) * 7.4))
            self.target_h = 34.0
            mode_state = 'active'

        # Underdamped Apple spring physics (gives crisp overshoot & settle bounce)
        self.w_vel = (self.w_vel + (self.target_w - self.cur_w) * 0.24) * 0.65
        self.h_vel = (self.h_vel + (self.target_h - self.cur_h) * 0.26) * 0.64
        self.cur_w = max(110.0, self.cur_w + self.w_vel)
        self.cur_h = max(28.0, self.cur_h + self.h_vel)
        if abs(self.target_w - self.cur_w) < 0.35 and abs(self.w_vel) < 0.15:
            self.cur_w = self.target_w
            self.w_vel = 0.0
        if abs(self.target_h - self.cur_h) < 0.35 and abs(self.h_vel) < 0.15:
            self.cur_h = self.target_h
            self.h_vel = 0.0

        pw = int(round(self.cur_w))
        ph = int(round(self.cur_h))

        # Organic animated Apple waveform bars (6 bars when expanded, 4 bars when compact)
        n_bars = 6 if ph >= 48 else 4
        if mode_state == 'standby':
            bars = (3, 4, 3, 3)
            wave_color = (99, 99, 102)
        elif mode_state == 'theremin':
            env = min(1.0, getattr(self.engine, '_theremin_env', 0.0) / 0.22)
            t = now * 11.0
            max_bh = 20 if ph >= 48 else 14
            bars = tuple(int(max(4, min(max_bh, 4.0 + env * (max_bh - 4) * abs(math.sin(t + i * 0.95))))) for i in range(n_bars))
            wave_color = (100, 210, 255)
        else:
            snr_boost = min(1.0, max(0.0, (max(self.engine._latest.get('pos_snr', 1.0), self.engine._latest.get('neg_snr', 1.0)) - 1.0) / 1.6))
            t = now * (9.5 if mode_state in ('action', 'alttab', 'media') else 4.5)
            max_bh = 22 if ph >= 48 else 14
            base = (8.0 if ph >= 48 else 5.5) if mode_state in ('action', 'alttab', 'media') else (4.0 + snr_boost * 6.0)
            amp = (9.0 if ph >= 48 else 4.5) + snr_boost * 4.5
            bars = tuple(int(max(3, min(max_bh, base + amp * abs(math.sin(t + i * 0.88))))) for i in range(n_bars))
            wave_color = accent if mode_state in ('action', 'alttab', 'media') else (10, 132, 255)

        render_key = (pw, ph, cur_text, subtitle, accent, bars, mode_state, id(art_img) if art_img else 0)
        if render_key == self._last_render_key:
            return
        self._last_render_key = render_key

        pad = self.pad
        win_w = pw + pad * 2
        win_h = ph + pad * 2
        s = 2  # 2x supersampling for crisp Apple curves

        canvas_img = Image.new('RGBA', (win_w * s, win_h * s), (0, 0, 0, 0))
        shadow_img = Image.new('RGBA', (win_w * s, win_h * s), (0, 0, 0, 0))
        sdraw = ImageDraw.Draw(shadow_img)
        px1, py1 = pad * s, (pad - 3) * s
        px2, py2 = px1 + pw * s, py1 + ph * s
        # Smooth Apple corner radius: full pill when compact, 25px squircle when expanded
        if ph <= 40:
            rad = (ph * s) // 2
        else:
            frac = min(1.0, max(0.0, (ph - 40.0) / 22.0))
            rad = int(round(((ph * s) * 0.5) * (1.0 - frac) + (25 * s) * frac))

        # Subtle colored ambient aura when expanded/active + soft drop shadow
        if ph >= 44 or mode_state in ('action', 'alttab'):
            sdraw.rounded_rectangle([px1 - 2, py1, px2 + 2, py2 + 4], radius=rad + 2, fill=(*accent, 42))
        sdraw.rounded_rectangle([px1, py1 + 6, px2, py2 + 10], radius=rad, fill=(0, 0, 0, 125))
        shadow_img = shadow_img.filter(ImageFilter.GaussianBlur(radius=7))
        canvas_img = Image.alpha_composite(canvas_img, shadow_img)

        draw = ImageDraw.Draw(canvas_img)
        # Matte OLED Apple Dynamic Island body with whisper-thin glass rim & top specular glint
        draw.rounded_rectangle([px1, py1, px2, py2], radius=rad, fill=(7, 7, 9, 252), outline=(255, 255, 255, 36), width=2)
        draw.line([(px1 + rad, py1 + 2), (px2 - rad, py1 + 2)], fill=(255, 255, 255, 42), width=2)

        cy = (py1 + py2) // 2
        expanded_layout = (ph >= 48 and bool(subtitle or art_img is not None))

        if art_img is not None:
            if ph >= 48:
                art_draw = art_img.resize((38 * s, 38 * s), Image.Resampling.LANCZOS)
                aw, ah = art_draw.size
                canvas_img.paste(art_draw, (px1 + 12 * s, cy - ah // 2), art_draw)
                draw = ImageDraw.Draw(canvas_img)
                text_x = px1 + 12 * s + aw + 10 * s
            else:
                aw, ah = art_img.size
                canvas_img.paste(art_img, (px1 + 10 * s, cy - ah // 2), art_img)
                draw = ImageDraw.Draw(canvas_img)
                text_x = px1 + 10 * s + aw + 8 * s
        elif expanded_layout:
            # Glowing circular Apple badge icon on the left
            bx = px1 + 28 * s
            br = 16 * s
            draw.ellipse([bx - br, cy - br, bx + br, cy + br], fill=(*accent, 48), outline=(*accent, 190), width=2)
            ir = 6 * s
            draw.ellipse([bx - ir, cy - ir, bx + ir, cy + ir], fill=(*accent, 255))
            text_x = px1 + 52 * s
        else:
            dot_x = px1 + (17 if mode_state == 'standby' else 19) * s
            dot_r = (3.5 if mode_state == 'standby' else 4.5) * s
            draw.ellipse([dot_x - dot_r, cy - dot_r, dot_x + dot_r, cy + dot_r], fill=(*accent, 255))
            text_x = px1 + 31 * s

        # Crisp Apple-style typography (single line compact, dual line expanded Live Activity)
        font = self._font_small if mode_state == 'standby' else self._font
        text_color = (174, 174, 178, 255) if mode_state == 'standby' else (248, 248, 250, 255)
        if expanded_layout and subtitle:
            t_trim = cur_text[:20] + ('…' if len(cur_text) > 20 else '')
            s_trim = subtitle[:26] + ('…' if len(subtitle) > 26 else '')
            draw.text((text_x, cy - 8 * s), t_trim, fill=text_color, font=self._font, anchor='lm')
            draw.text((text_x, cy + 10 * s), s_trim, fill=(158, 158, 166, 255), font=self._font_sub, anchor='lm')
        else:
            draw.text((text_x, cy), cur_text, fill=text_color, font=font, anchor='lm')

        # Right organic Apple waveform equalizer bars
        if mode_state != 'standby':
            bx0 = px2 - ((12 + n_bars * 5) * s)
            for idx, bh in enumerate(bars):
                bx = bx0 + idx * 5 * s
                bhs = bh * s
                draw.rounded_rectangle([bx, cy - bhs // 2, bx + 2 * s, cy + bhs // 2], radius=s, fill=(*wave_color, 240))

        final = canvas_img.resize((win_w, win_h), Image.Resampling.LANCZOS)
        arr = np.array(final, dtype=np.uint16)
        alpha = arr[:, :, 3:4]
        arr[:, :, :3] = (arr[:, :, :3] * alpha) // 255
        bgra = np.empty_like(arr, dtype=np.uint8)
        bgra[:, :, 0] = arr[:, :, 2]
        bgra[:, :, 1] = arr[:, :, 1]
        bgra[:, :, 2] = arr[:, :, 0]
        bgra[:, :, 3] = arr[:, :, 3]
        raw = bgra.tobytes()

        x_pos = (self.sw - win_w) // 2
        y_pos = max(0, self.y - pad + 2)

        hdc_screen = U.GetDC(None)
        hdc_mem = G.CreateCompatibleDC(hdc_screen)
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
            pt_dst = POINT(x_pos, y_pos)
            sz = SIZE(win_w, win_h)
            pt_src = POINT(0, 0)
            blend = BLENDFUNCTION(0, 0, 255, 1)
            U.UpdateLayeredWindow(self.hwnd, hdc_screen, ctypes.byref(pt_dst), ctypes.byref(sz), hdc_mem, ctypes.byref(pt_src), 0, ctypes.byref(blend), 2)
            G.SelectObject(hdc_mem, old_bmp)
            G.DeleteObject(hbmp)
        G.DeleteDC(hdc_mem)
        U.ReleaseDC(None, hdc_screen)


class RadarEngine:
    def __init__(self):
        self.input_device = None
        self.output_device = None
        self.sensitivity = 70  # Balanced sweet spot (2.11x SNR, 1.85x CFAR, 0.0118 floor)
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
        self._update_bins()
        
        # Adaptive 35th-percentile sliding noise floor (immune to noise-floor lockup)
        self.pos_noise = 0.008
        self.neg_noise = 0.008
        self._pos_hist: deque = deque(maxlen=32)
        self._neg_hist: deque = deque(maxlen=32)
        self.noise_alpha = 0.03
        self.last_trigger = 0.0
        self.last_dir = ''
        self.cooldown = 0.38
        self.rebound_cooldown = 1.00  # ample time for hand to relax back without triggering opposite action
        self.exclusive_mode = True
        
        # Temporal integration & impulse blanking
        # 2 frames (~42ms) for crisp flick responsiveness; keystrokes rejected via _impulse_blank_until + 1.35x asymmetry
        self.pos_consecutive = 0
        self.neg_consecutive = 0
        self._impulse_blank_until = 0.0
        self._dead_carrier_since = 0.0
        self.last_trigger = time.monotonic() + 1.2  # 1.2s acoustic warmup cooldown
        self.frames_needed_quick = 2

        # Live GSMTC Media Now-Playing & Air Theremin state
        self.media_now_playing: dict = {'playing': False}
        self.theremin_note = 'Air Theremin'
        self._theremin_freq = 261.63
        self._theremin_phase = 0.0
        self._theremin_env = 0.0

        # Finger-snap transient & anti-typing detector state
        self.snap_enabled = True
        self.last_snap_time = 0.0
        self.snap_cooldown = 0.65
        self._pending_snap_time = 0.0
        self._typing_events: deque = deque(maxlen=6)
        self._typing_suppress_until = 0.0
        self._snap_bg_rms = 0.002
        self.snap_count = 0
        
        # Alt-Tab state machine
        self.alt_tab_active = False
        self.alt_tab_expire_time = 0.0
        self.alt_tab_timeout = 1.9  # comfortable time to cycle and release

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
            'threshold_snr': 1.9,
            'alt_tab_active': False,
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

    def _update_bins(self):
        f = self._freqs
        self._carrier_bin = np.argmin(np.abs(f - self.carrier_freq))
        # Approaching Doppler (+35 Hz to +150 Hz) — catches comfortable flicks while skipping slow posture drift
        self._pos_bins = (f >= self.carrier_freq + 35) & (f <= self.carrier_freq + 150)
        # Receding Doppler (-150 Hz to -35 Hz)
        self._neg_bins = (f <= self.carrier_freq - 35) & (f >= self.carrier_freq - 150)
        # CFAR out-of-band reference noise
        self._out_bins = ((f >= self.carrier_freq + 220) & (f <= self.carrier_freq + 600)) | \
                         ((f <= self.carrier_freq - 220) & (f >= self.carrier_freq - 600))
        # Display window (+- 220 Hz)
        self._disp_bins = (f >= self.carrier_freq - 220) & (f <= self.carrier_freq + 220)
        # Snap detection spectral bands + exact carrier notch coefficient
        # Expanded _snap_lo_bins (120-1350 Hz) captures keyboard chassis clack & speech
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
        self._impulse_blank_until = 0.0
        self._pending_snap_time = 0.0
        self._typing_events.clear()
        self._typing_suppress_until = 0.0
        self._theremin_env = 0.0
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
        if freq in (18500.0, 19000.0, 19500.0, 20000.0):
            with self._lock:
                self.carrier_freq = float(freq)
                self._update_bins()
                self._pos_hist.clear()
                self._neg_hist.clear()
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
                    self._do_open_alt_tab()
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

    def _do_play_pause(self):
        """Toggles Play/Pause for YouTube, YouTube Music, Spotify, VLC, or any active media."""
        if sys.platform != 'win32':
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

        U = ctypes.windll.user32
        sc_ctrl = U.MapVirtualKeyW(VK_CONTROL, 0)
        sc_tab = U.MapVirtualKeyW(VK_TAB, 0)
        sc_shift = U.MapVirtualKeyW(VK_SHIFT, 0)

        U.keybd_event(VK_CONTROL, sc_ctrl, 0, 0)
        time.sleep(0.015)
        if not forward:
            U.keybd_event(VK_SHIFT, sc_shift, 0, 0)
            time.sleep(0.015)

        U.keybd_event(VK_TAB, sc_tab, 0, 0)
        time.sleep(0.025)
        U.keybd_event(VK_TAB, sc_tab, KEYEVENTF_KEYUP, 0)
        time.sleep(0.015)

        if not forward:
            U.keybd_event(VK_SHIFT, sc_shift, KEYEVENTF_KEYUP, 0)
            time.sleep(0.01)
        U.keybd_event(VK_CONTROL, sc_ctrl, KEYEVENTF_KEYUP, 0)

    def _do_open_alt_tab(self):
        if sys.platform != 'win32':
            return
        U = ctypes.windll.user32
        sc_menu = U.MapVirtualKeyW(VK_MENU, 0)
        sc_tab = U.MapVirtualKeyW(VK_TAB, 0)
        U.keybd_event(VK_MENU, sc_menu, 0, 0)
        time.sleep(0.02)
        U.keybd_event(VK_TAB, sc_tab, 0, 0)
        time.sleep(0.025)
        U.keybd_event(VK_TAB, sc_tab, KEYEVENTF_KEYUP, 0)

    def _do_step_alt_tab(self, forward=True):
        if sys.platform != 'win32':
            return
        U = ctypes.windll.user32
        sc_tab = U.MapVirtualKeyW(VK_TAB, 0)
        sc_shift = U.MapVirtualKeyW(VK_SHIFT, 0)
        if forward:
            U.keybd_event(VK_TAB, sc_tab, 0, 0)
            time.sleep(0.02)
            U.keybd_event(VK_TAB, sc_tab, KEYEVENTF_KEYUP, 0)
        else:
            U.keybd_event(VK_SHIFT, sc_shift, 0, 0)
            time.sleep(0.015)
            U.keybd_event(VK_TAB, sc_tab, 0, 0)
            time.sleep(0.02)
            U.keybd_event(VK_TAB, sc_tab, KEYEVENTF_KEYUP, 0)
            time.sleep(0.015)
            U.keybd_event(VK_SHIFT, sc_shift, KEYEVENTF_KEYUP, 0)

    def _do_release_alt(self):
        if sys.platform != 'win32':
            return
        U = ctypes.windll.user32
        sc_menu = U.MapVirtualKeyW(VK_MENU, 0)
        U.keybd_event(VK_MENU, sc_menu, KEYEVENTF_KEYUP, 0)

    def _do_scroll(self, direction='down'):
        if sys.platform != 'win32':
            return
        U = ctypes.windll.user32
        delta = -280 if direction == 'down' else 280
        U.mouse_event(MOUSEEVENTF_WHEEL, 0, 0, delta, 0)

    def _do_key(self, key, ctrl=False, shift=False, alt=False):
        if sys.platform != 'win32' or not key:
            return
        U = ctypes.windll.user32
        sc_key = U.MapVirtualKeyW(key, 0)
        sc_ctrl = U.MapVirtualKeyW(VK_CONTROL, 0)
        sc_shift = U.MapVirtualKeyW(VK_SHIFT, 0)
        sc_alt = U.MapVirtualKeyW(VK_MENU, 0)

        if ctrl:
            U.keybd_event(VK_CONTROL, sc_ctrl, 0, 0)
            time.sleep(0.015)
        if shift:
            U.keybd_event(VK_SHIFT, sc_shift, 0, 0)
            time.sleep(0.015)
        if alt:
            U.keybd_event(VK_MENU, sc_alt, 0, 0)
            time.sleep(0.015)

        U.keybd_event(key, sc_key, 0, 0)
        time.sleep(0.025)
        U.keybd_event(key, sc_key, KEYEVENTF_KEYUP, 0)
        time.sleep(0.015)

        if alt:
            U.keybd_event(VK_MENU, sc_alt, KEYEVENTF_KEYUP, 0)
        if shift:
            U.keybd_event(VK_SHIFT, sc_shift, KEYEVENTF_KEYUP, 0)
        if ctrl:
            U.keybd_event(VK_CONTROL, sc_ctrl, KEYEVENTF_KEYUP, 0)

    def _callback(self, indata, outdata, frames, timing, status):
        now = time.monotonic()

        # Check Alt-Tab auto-commit timeout (auto-release when hand lowers or idles)
        if self.alt_tab_active and (now > self.alt_tab_expire_time):
            self.alt_tab_active = False
            self._latest['alt_tab_active'] = False
            self._action_queue.put_nowait(('release_alt', {}))
            self._latest['last_action'] = '✔ Selected App Window (Alt Released)'
            self._latest['action_time'] = now
            if self.hud:
                self.hud.show_action('Switched App', '#30d158', 1.1)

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

        # Sideband Doppler energy
        pos_energy = float(np.mean(spec[self._pos_bins])) if np.any(self._pos_bins) else 0.0
        neg_energy = float(np.mean(spec[self._neg_bins])) if np.any(self._neg_bins) else 0.0

        # Out-of-band CFAR reference noise (both median and mean to catch broadband speech/typing)
        out_slice = spec[self._out_bins] if np.any(self._out_bins) else np.array([1e-6])
        ref_noise = float(np.median(out_slice))
        out_mean = float(np.mean(out_slice))
        carrier_snr_db = 20.0 * math.log10(max(carrier_pwr, 1e-7) / max(ref_noise, 1e-7))
        carrier_detected = carrier_snr_db >= 14.0

        # Strict CFAR against both out_mean and median ref_noise
        cfar_base = max(ref_noise, out_mean, 1e-7)
        pos_cfar = pos_energy / cfar_base
        neg_cfar = neg_energy / cfar_base

        # Auto-rescue if mic hardware anti-aliasing filter blocks >= 19.8 kHz (like 20.0 kHz)
        if not carrier_detected and self.carrier_freq >= 19800.0:
            if self._dead_carrier_since == 0.0:
                self._dead_carrier_since = now
            elif (now - self._dead_carrier_since) > 1.2:
                self._dead_carrier_since = 0.0
                self.set_carrier(19000.0)
                self._latest['last_action'] = '⚡ 20 kHz rolled off by mic — auto-switched to 19.0 kHz'
                self._latest['action_time'] = now
                if self.hud:
                    self.hud.show_action('Switched 19.0 kHz', '#0a84ff', 1.6, subtitle='20 kHz Mic Cutoff')
        else:
            self._dead_carrier_since = 0.0

        # Sliding 35th-percentile background floor + instant carrier-leakage proportional floor
        # Immune to Windows WASAPI amp ramp-up and hardware gain shifts
        if now >= self._impulse_blank_until:
            self._pos_hist.append(pos_energy)
            self._neg_hist.append(neg_energy)
        p_hist_floor = float(np.percentile(self._pos_hist, 35)) if len(self._pos_hist) >= 8 else pos_energy
        n_hist_floor = float(np.percentile(self._neg_hist, 35)) if len(self._neg_hist) >= 8 else neg_energy
        carrier_skirt_floor = carrier_pwr * 0.006
        self.pos_noise = max(0.008, p_hist_floor, carrier_skirt_floor)
        self.neg_noise = max(0.008, n_hist_floor, carrier_skirt_floor)

        pos_snr = pos_energy / (self.pos_noise + 1e-8)
        neg_snr = neg_energy / (self.neg_noise + 1e-8)

        # Compute carrier-notched audible transient telemetry early so keystrokes blank Doppler impulses too
        aud_peak = 0.0
        sub_ratio = 1.0
        med_sub = 0.0
        peak_sub = 0.0
        hp_excess = 0.0
        lp_excess = 0.0
        crest = 1.0
        snap_hi = 0.0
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

            aud_rms = float(np.sqrt(np.mean(aud_hp * aud_hp)))
            aud_peak = float(np.max(np.abs(aud_hp)))
            # Measure peak sharpness relative to steady-state sub-block median (works even while music plays!)
            crest = aud_peak / (med_sub + 1e-6)
            snap_hi = float(np.max(spec[self._snap_hi_bins])) if np.any(self._snap_hi_bins) else 0.0

            # Mechanical keystrokes / percussive clacks spike a sharp sub-block transient
            # Blank Doppler detection briefly (0.14s) so one key click cannot occupy both halves of the 2048 FFT buffer!
            if aud_peak >= 0.014 and sub_ratio >= 2.3 and (aud_peak / (aud_rms + 1e-6)) >= 3.8:
                self._impulse_blank_until = max(self._impulse_blank_until, now + 0.14)
                self.pos_consecutive = 0
                self.neg_consecutive = 0

        # Goldilocks balanced curve: effortless 2-frame flicks at 70%, clean rejection of typing & fidgets
        s_norm = max(0.0, min(1.0, (self.sensitivity - 20.0) / 80.0))
        threshold_snr = 2.95 - s_norm * 1.35  # 2.95x @ 20%, 2.11x @ 70%, 1.60x @ 100%
        min_cfar = 2.35 - s_norm * 0.80       # 2.35x @ 20%, 1.85x @ 70%, 1.55x @ 100%
        min_energy = 0.018 - s_norm * 0.010   # 0.018 @ 20%, 0.01175 @ 70%, 0.008 @ 100%

        # Clean, directional hand-wave detection (rejects fidgets, typing, carrier skirts & return-strokes)
        doppler_clean = (now >= self._impulse_blank_until)
        is_approach = (
            doppler_clean and
            pos_snr >= threshold_snr and
            pos_snr > (neg_snr * 1.35) and
            pos_cfar >= min_cfar and
            pos_energy > (neg_energy * 1.35) and
            pos_energy > min_energy
        )
        is_recede = (
            doppler_clean and
            neg_snr >= threshold_snr and
            neg_snr > (pos_snr * 1.35) and
            neg_cfar >= min_cfar and
            neg_energy > (pos_energy * 1.35) and
            neg_energy > min_energy
        )

        # Fast leaky frame integration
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

        # Flush pending single-snap -> Play/Pause if double-snap window (0.34s) expired
        if self._pending_snap_time > 0.0 and now >= self._pending_snap_time:
            self._pending_snap_time = 0.0
            self.snap_count += 1
            if self.alt_tab_active:
                self.alt_tab_active = False
                self._latest['alt_tab_active'] = False
                self._action_queue.put_nowait(('release_alt', {}))
                action_fired = f'🫰 Snap #{self.snap_count}: Confirmed App Window'
                if self.hud:
                    self.hud.show_action('Selected App', '#30d158', 1.35, subtitle='Window Activated')
            else:
                self._action_queue.put_nowait(('play_pause', {}))
                lbl = getattr(self, 'current_context_label', 'Media')
                action_fired = f'🫰 Snap #{self.snap_count}: Play / Pause'
                if self.hud:
                    self.hud.show_action('Play / Pause', '#bf5af2', 1.45, subtitle=lbl)

        # 2b. Finger-Snap Transient Detector with Anti-Typing Chassis Rejection
        if self.enabled and self.snap_enabled and self.mode != 'Air Theremin' and len(raw_in) >= 260:

            # Anti-Typing Chassis Guard: keyboard taps couple strong transient excess into low/mid band (lp_excess)
            is_keyboard_tap = (aud_peak >= 0.010) and (lp_excess * 1.4 >= hp_excess) and (sub_ratio >= 1.9 or lp_excess >= 0.0025)
            if is_keyboard_tap:
                self._typing_events.append(now)
                recent_taps = sum(1 for t_ev in self._typing_events if (now - t_ev) <= 1.1)
                if recent_taps >= 2:
                    self._typing_suppress_until = now + 1.0
                    self._pending_snap_time = 0.0

            # True resonant finger snap: music-immune time-domain HP transient dominating LP thud + 1.8-5.6 kHz FFT crack
            is_snap = (
                aud_peak >= 0.032 and
                crest >= 5.8 and
                sub_ratio >= 2.1 and
                hp_excess >= 0.008 and
                peak_sub >= max(self._snap_bg_rms * 1.6, 0.010) and
                snap_hi >= 0.075 and
                hp_excess > (lp_excess * 1.45)
            )

            if not is_snap and sub_ratio < 2.2:
                alpha_bg = 0.50 if med_sub < self._snap_bg_rms else 0.06
                self._snap_bg_rms = (1.0 - alpha_bg) * self._snap_bg_rms + alpha_bg * med_sub

            if is_snap and now >= self._typing_suppress_until:
                if self.alt_tab_active and (now - self.last_snap_time) > 0.22:
                    # 1 snap inside Alt+Tab confirms selection immediately
                    self._pending_snap_time = 0.0
                    self.last_snap_time = now + 0.35
                    self.snap_count += 1
                    self.alt_tab_active = False
                    self._latest['alt_tab_active'] = False
                    self._action_queue.put_nowait(('release_alt', {}))
                    action_fired = f'🫰 Snap #{self.snap_count}: Confirmed App Window'
                    if self.hud:
                        self.hud.show_action('Selected App', '#30d158', 1.35, subtitle='Window Activated')
                elif self._pending_snap_time > 0.0 and (now - self.last_snap_time) >= 0.09:
                    # 2 Quick Snaps -> Instant Alt+Tab App Switcher from ANY app!
                    self._pending_snap_time = 0.0
                    self.last_snap_time = now + 0.45
                    self.snap_count += 1
                    self.alt_tab_active = True
                    self.alt_tab_expire_time = now + self.alt_tab_timeout
                    self._latest['alt_tab_active'] = True
                    self._action_queue.put_nowait(('open_alt_tab', {}))
                    action_fired = f'🫰🫰 Double-Snap: Task Switcher Opened (Alt+Tab)'
                    direction = 'toward'
                    if self.hud:
                        self.hud.show_action('App Switcher', '#ff9f0a', 1.8, subtitle='Wave to cycle · 1 Snap picks')
                elif self._pending_snap_time == 0.0 and (now - self.last_snap_time) > self.snap_cooldown:
                    # Snap #1 -> wait 0.34s to distinguish single snap (Play/Pause) from double snap (Alt+Tab)
                    self.last_snap_time = now
                    self._pending_snap_time = now + 0.34

        # 2c. Air Theremin Doppler-to-Cosmic Synth Modulation
        if self.mode == 'Air Theremin':
            if carrier_detected and max(pos_snr, neg_snr) >= threshold_snr * 0.85 and max(pos_energy, neg_energy) > 0.0075:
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

        # Hair-Trigger Gesture Evaluation (zero _pos_armed hesitation — fires immediately on frame 2!)
        elapsed = now - self.last_trigger
        can_toward = elapsed > (self.rebound_cooldown if self.last_dir == 'away' else self.cooldown)
        can_away = elapsed > (self.rebound_cooldown if self.last_dir == 'toward' else self.cooldown)

        if carrier_detected and self.mode != 'Air Theremin':
            # 1. While Alt-Tab is active -> cycle open apps rapidly
            if self.alt_tab_active and elapsed > 0.24:
                if self.pos_consecutive >= self.frames_needed_quick:
                    self.alt_tab_expire_time = now + self.alt_tab_timeout
                    self._action_queue.put_nowait(('step_alt_tab', {'forward': True}))
                    action_fired = 'Next App (Tab)'
                    direction = 'toward'
                    self.last_trigger = now
                    self.last_dir = 'toward'
                    self.pos_consecutive = 0
                    if self.hud:
                        self.hud.show_action('Next App', '#ff9f0a', 1.5, subtitle='Tab')
                elif self.neg_consecutive >= self.frames_needed_quick:
                    self.alt_tab_expire_time = now + self.alt_tab_timeout
                    self._action_queue.put_nowait(('step_alt_tab', {'forward': False}))
                    action_fired = 'Previous App (Shift+Tab)'
                    direction = 'away'
                    self.last_trigger = now
                    self.last_dir = 'away'
                    self.neg_consecutive = 0
                    if self.hud:
                        self.hud.show_action('Prev App', '#ff9f0a', 1.5, subtitle='Shift+Tab')

            # 2. Normal modes: immediate dispatch on frame 2 with zero delay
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
            self._action_queue.put_nowait(('open_alt_tab', {}))
            desc = 'Windows Apps: Task Switcher'
            hud_text = 'App Switcher'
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

        if self.hud and (hud_text or desc):
            sub_lbl = getattr(self, 'current_context_label', 'Active')
            if effective_mode == 'Windows Apps (Alt+Tab)':
                sub_lbl = 'Wave to cycle · 1 Snap picks'
            self.hud.show_action(hud_text or desc, color, 1.35, subtitle=sub_lbl)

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
        <button class="freq-pill" data-freq="18500">18.5k</button>
        <button class="freq-pill" data-freq="19000">19.0k</button>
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

setInterval(pollState, 75);
pollState();
</script>
</body>
</html>
'''

def main():
    engine = RadarEngine()
    Handler.engine = engine

    # Standby by default — never auto-starts or does actions unprompted!
    server = ThreadingHTTPServer(('127.0.0.1', 8421), Handler)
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
