"""
╔══════════════════════════════════════════════════════════════╗
║           ReelForge — Auto Video Editor v2.0                ║
║   Paste your tutorial → script edits the video for you      ║
╚══════════════════════════════════════════════════════════════╝
"""

import os
import re
import sys
import math
import textwrap
import random

# ── Try importing moviepy (v1 and v2 compatible) ──────────────────────────────
try:
    from moviepy.editor import (
        VideoFileClip, TextClip, CompositeVideoClip,
        ColorClip, concatenate_videoclips
    )
    MOVIEPY_V2 = False
except ImportError:
    try:
        import moviepy as mp
        VideoFileClip          = mp.VideoFileClip
        TextClip               = mp.TextClip
        CompositeVideoClip     = mp.CompositeVideoClip
        ColorClip              = mp.ColorClip
        concatenate_videoclips = mp.concatenate_videoclips
        MOVIEPY_V2 = True
    except Exception as e:
        print(f"[ERROR] Could not import moviepy: {e}")
        sys.exit(1)

try:
    from PIL import Image, ImageDraw, ImageFont, ImageEnhance, ImageFilter
    import numpy as np
except ImportError:
    print("[ERROR] Missing Pillow or numpy. Run: pip install Pillow numpy")
    sys.exit(1)


# ════════════════════════════════════════════════════════════════
#  TUTORIAL PARSER
# ════════════════════════════════════════════════════════════════

def parse_tutorial(text: str) -> dict:
    t = text.lower()
    settings = get_default_settings()

    # ── BUG FIX: Hard-reset ALL text/state fields every parse ──
    # These must NEVER bleed from a previous job/parse
    settings['hook_text']        = ''
    settings['stat_text']        = ''
    settings['handle']           = ''
    settings['end_card_text']    = ''
    settings['hook_enabled']     = False
    settings['stat_enabled']     = False
    settings['end_card_enabled'] = False
    settings['handle_enabled']   = False
    settings['subtitles_enabled']= False
    settings['slowmo_enabled']   = False
    settings['scene_detection']  = False
    settings['dynamic_zoom']     = False
    settings['audio_enhanced']   = False
    settings['audio_denoise']    = False
    settings['audio_normalize']  = False
    settings['audio_pitch_var']  = False
    settings['handle_moving']    = False
    settings['tracking_mode']    = 'center'
    settings['caption_style']    = 'standard'
    # subtitle_lines is always freshly built per job — never reused
    settings['subtitle_lines']   = []

    # ── ZOOM / CROP ────────────────────────────────────────────
    zoom_match = re.search(r'zoom.{0,20}?(\d{2,3})\s*%', t)
    if zoom_match:
        settings['crop_zoom'] = int(zoom_match.group(1)) / 100.0

    if any(x in t for x in ['crop out watermark', 'remove watermark', 'push.*logo', 'ky.*watermark']):
        settings['crop_watermark'] = True

    if any(x in t for x in ['remove.*border', 'letterbox', 'dark.*bar', 'border bar']):
        settings['remove_borders'] = True

    # ── SMART TRACKING ─────────────────────────────────────────
    if re.search(r'smart\s*track|enable.*track|tracking_mode\s*=\s*dynamic', t):
        settings['tracking_mode'] = 'dynamic'

    # ── DYNAMIC ZOOM ──────────────────────────────────────────
    if re.search(r'dynamic\s*zoom\s*(on|enabled|yes)?|dynamic_zoom\s*=\s*on', t):
        settings['dynamic_zoom'] = True

    # ── HOOK TEXT ──────────────────────────────────────────────
    hook_patterns = [
        r'₹200[\.,]?\s*15 days of work',
        r'she left her infant',
        r'how much does a day',
    ]
    for pat in hook_patterns:
        if re.search(pat, text):
            settings['hook_enabled'] = True
            settings['hook_text']    = '₹200. 15 days of work.'
            break

    contrast_hook = re.search(r'contrast hook.*?["""](.+?)["""]', text, re.IGNORECASE)
    if contrast_hook:
        settings['hook_text']    = contrast_hook.group(1)
        settings['hook_enabled'] = True

    custom_hook = re.search(r'hook.*?["""](.{5,80}?)["""]', text, re.IGNORECASE)
    if custom_hook and not settings['hook_text']:
        settings['hook_text']    = custom_hook.group(1)
        settings['hook_enabled'] = True

    # ── AI HOOK GENERATOR ──────────────────────────────────────
    topic_match = re.search(r'topic\s*[:=]\s*(.{5,60})', text, re.IGNORECASE)
    if topic_match and not settings['hook_text']:
        settings['ai_hook_topic'] = topic_match.group(1).strip()
        settings['hook_text']     = _generate_hook(settings['ai_hook_topic'])
        settings['hook_enabled']  = True

    # ── VIRAL CAPTIONS ─────────────────────────────────────────
    if re.search(r'viral\s*caption|caption_style\s*=\s*viral', t):
        settings['caption_style']     = 'viral'
        settings['subtitles_enabled'] = True

    # ── SUBTITLES ─────────────────────────────────────────────
    if any(x in t for x in ['subtitle', 'caption', 'auto caption', 'lower third']):
        settings['subtitles_enabled'] = True

    if 'white text' in t or 'white bold' in t:
        settings['subtitle_style'] = 'white_dark_bar'

    # ── Parse inline subtitle lines from tutorial text ──────────
    # Format: "time: text" e.g. "0:00 - Leaves her baby behind"
    inline_subs = re.findall(r'(\d+:\d+)\s*[-–]\s*(.{5,80})', text)
    if inline_subs:
        settings['subtitles_enabled'] = True
        built = []
        for i, (ts, txt) in enumerate(inline_subs[:8]):
            parts = ts.split(':')
            sec   = int(parts[0]) * 60 + int(parts[1])
            built.append((float(sec), float(sec + 5), txt.strip()))
        settings['subtitle_lines'] = built

    # ── SLOW MOTION ────────────────────────────────────────────
    slow_match = re.search(r'(0\.\d)\s*x', t)
    if slow_match:
        settings['slowmo_speed']   = float(slow_match.group(1))
        settings['slowmo_enabled'] = True

    time_match = re.search(r'~?(\d+):(\d+)', t)
    if time_match:
        settings['slowmo_start']    = int(time_match.group(1)) * 60 + int(time_match.group(2))
        settings['slowmo_duration'] = 4.0

    # ── COLOR GRADE ────────────────────────────────────────────
    bright_match = re.search(r'brightness[:\s]+([+-]?\d+)', t)
    if bright_match:
        settings['brightness'] = int(bright_match.group(1))

    contrast_match = re.search(r'contrast[:\s]+([+-]?\d+)', t)
    if contrast_match:
        settings['contrast'] = int(contrast_match.group(1))

    sat_match = re.search(r'saturation[:\s]+([+-]?\d+)', t)
    if sat_match:
        settings['saturation'] = int(sat_match.group(1))

    warm_match = re.search(r'warmth?[:\s]+([+-]?\d+)', t)
    if warm_match:
        settings['warmth'] = int(warm_match.group(1))

    if any(x in t for x in ['cinematic', 'documentary']):
        settings['color_preset'] = 'cinematic' if 'cinematic' in t else 'documentary'
        apply_preset(settings, settings['color_preset'])

    # ── STAT GRAPHIC ───────────────────────────────────────────
    stat_match = re.search(r'₹200\s*[÷/]\s*15\s*days?\s*=\s*₹?\d+', text)
    if stat_match:
        settings['stat_enabled'] = True
        settings['stat_text']    = '₹200 ÷ 15 days = ₹13/day'
    elif '₹200' in text and '15 day' in text.lower():
        settings['stat_enabled'] = True
        settings['stat_text']    = '₹200 ÷ 15 days = ₹13/day'

    stat_text_match = re.search(r'type[:\s]+["""]?(.{5,40}₹.{2,30})["""]?', text, re.IGNORECASE)
    if stat_text_match:
        settings['stat_text']    = stat_text_match.group(1).strip()
        settings['stat_enabled'] = True

    # ── HANDLE / WATERMARK ─────────────────────────────────────
    handle_match = re.search(r'@[\w.]+', text)
    if handle_match:
        settings['handle']         = handle_match.group(0)
        settings['handle_enabled'] = True

    # ── MOVING HANDLE ──────────────────────────────────────────
    if re.search(r'moving\s*handle|enable.*moving', t):
        settings['handle_moving'] = True

    # ── HOOK DURATION ──────────────────────────────────────────
    dur_match = re.search(r'duration[:\s]+([\d.]+)\s*s', t)
    if dur_match:
        settings['hook_duration'] = float(dur_match.group(1))

    # ── END CARD ───────────────────────────────────────────────
    if any(x in t for x in ['end card', 'follow for', 'end screen']):
        settings['end_card_enabled'] = True
        settings['end_card_text']    = 'Follow for more real stories'

    endtext_match = re.search(r'follow for[^\n.]{0,40}', text, re.IGNORECASE)
    if endtext_match:
        settings['end_card_text']    = endtext_match.group(0).strip()
        settings['end_card_enabled'] = True

    # ── SCENE DETECTION ────────────────────────────────────────
    if re.search(r'scene\s*detect|enable\s*scene|scene\s*edit', t):
        settings['scene_detection'] = True

    # ── AUDIO ENGINE ───────────────────────────────────────────
    if re.search(r'audio\s*enhanc|enable\s*audio|audio_mode\s*=\s*enhanced', t):
        settings['audio_enhanced']  = True
    if re.search(r'noise\s*clean|noise\s*remov', t):
        settings['audio_denoise']   = True
    if re.search(r'volume\s*normal|normalize', t):
        settings['audio_normalize'] = True
    if re.search(r'pitch\s*vari', t):
        settings['audio_pitch_var'] = True

    # ── RENDER PROFILE ─────────────────────────────────────────
    if re.search(r'render\s*profile\s*[:\-]?\s*fast', t):
        settings['render_profile'] = 'fast'
    elif re.search(r'render\s*profile\s*[:\-]?\s*quality', t):
        settings['render_profile'] = 'quality'
    elif re.search(r'render\s*profile\s*[:\-]?\s*balanced', t):
        settings['render_profile'] = 'balanced'

    # ── PREVIEW MODE ───────────────────────────────────────────
    if re.search(r'preview\s*mode\s*(on|enabled|yes)?', t):
        settings['preview_mode'] = True

    # ── FONT CHOICE ────────────────────────────────────────────
    for f in ['poppins', 'montserrat', 'inter', 'bold', 'minimal', 'modern', 'simple']:
        if f in t:
            settings['font_style'] = f
            break

    return settings


# ════════════════════════════════════════════════════════════════
#  AI HOOK GENERATOR (local templates — no cloud API)
# ════════════════════════════════════════════════════════════════

_HOOK_TEMPLATES = [
    "Wait till the ending…",
    "Nobody notices this…",
    "Watch carefully…",
    "95% ignore this about {topic}",
    "Nobody talks about this in {topic}",
    "Why nobody mentions this about {topic}",
    "The hidden truth about {topic}",
    "What they don't tell you about {topic}",
    "Stop ignoring this about {topic}",
    "This changed everything about {topic}",
    "The {topic} secret nobody shares",
    "Everyone gets {topic} wrong",
    "I wish someone told me this about {topic}",
    "They don't want you to know about {topic}",
    "This is why {topic} changed my life",
    "One thing about {topic} nobody says",
]

def _generate_hook(topic: str) -> str:
    random.seed(abs(hash(topic)) % 999)
    templates_with_topic = [t for t in _HOOK_TEMPLATES if '{topic}' in t]
    tpl = random.choice(templates_with_topic)
    return tpl.format(topic=topic.strip())

def generate_hook_suggestions(topic: str, count: int = 6) -> list:
    """Generate multiple hook suggestions for a topic."""
    random.seed(abs(hash(topic)) % 9999)
    result = []
    generic = [t for t in _HOOK_TEMPLATES if '{topic}' not in t]
    specific = [t.format(topic=topic) for t in _HOOK_TEMPLATES if '{topic}' in t]
    all_hooks = generic + specific
    random.shuffle(all_hooks)
    return all_hooks[:count]


def get_default_settings() -> dict:
    return {
        # Crop & zoom
        'crop_zoom':      1.15,
        'crop_watermark': True,
        'remove_borders': True,
        'crop_shift_x':   0.05,
        'crop_shift_y':   0.03,

        # Smart tracking
        'tracking_mode':  'center',

        # Hook
        'hook_enabled':   False,
        'hook_text':      '',
        'hook_duration':  1.5,
        'ai_hook_topic':  '',

        # Subtitles — BUG FIX: empty list by default, never prefilled
        'subtitles_enabled': False,
        'subtitle_style':    'white_dark_bar',
        'caption_style':     'standard',
        'subtitle_lines':    [],     # ← was hardcoded Hindi captions — BUG SOURCE

        # Slow motion
        'slowmo_enabled':  False,
        'slowmo_start':    19,
        'slowmo_duration': 4.0,
        'slowmo_speed':    0.7,

        # Color grade
        'brightness':   5,
        'contrast':    15,
        'saturation': -10,
        'warmth':      10,
        'sharpness':    8,
        'color_preset': 'cinematic',

        # Stat graphic
        'stat_enabled':   False,
        'stat_text':      '',
        'stat_start':    14.0,
        'stat_duration':  2.5,
        'stat_shake':    True,

        # Handle watermark
        'handle':         '',
        'handle_enabled': False,
        'handle_moving':  False,

        # End card
        'end_card_enabled':  False,
        'end_card_text':     '',
        'end_card_duration': 2.0,

        # Scene detection
        'scene_detection': False,

        # Audio
        'audio_enhanced':  False,
        'audio_denoise':   False,
        'audio_normalize': False,
        'audio_pitch_var': False,

        # Font
        'font_style': 'bold',

        # Performance
        'render_profile': 'balanced',
        'preview_mode':   False,
        'dynamic_zoom':   False,
    }


def apply_preset(s: dict, preset: str):
    presets = {
        'cinematic':    dict(brightness=5,  contrast=15, saturation=-10, warmth=10,  sharpness=8),
        'documentary':  dict(brightness=0,  contrast=10, saturation=-20, warmth=5,   sharpness=5),
        'raw':          dict(brightness=0,  contrast=0,  saturation=0,   warmth=0,   sharpness=0),
        'highcontrast': dict(brightness=-5, contrast=30, saturation=-15, warmth=0,   sharpness=12),
    }
    if preset in presets:
        s.update(presets[preset])


# ════════════════════════════════════════════════════════════════
#  FONT HELPER
# ════════════════════════════════════════════════════════════════

_font_cache: dict = {}

def _load_font(size: int) -> ImageFont.FreeTypeFont:
    if size in _font_cache:
        return _font_cache[size]
    paths = [
        '/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf',
        '/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf',
        '/usr/share/fonts/truetype/freefont/FreeSansBold.ttf',
        '/usr/share/fonts/truetype/ubuntu/Ubuntu-B.ttf',
        '/System/Library/Fonts/Helvetica.ttc',
        'C:/Windows/Fonts/arialbd.ttf',
        'C:/Windows/Fonts/arial.ttf',
    ]
    font = ImageFont.load_default()
    for fp in paths:
        if os.path.exists(fp):
            try:
                font = ImageFont.truetype(fp, size)
                break
            except Exception:
                continue
    _font_cache[size] = font
    return font


# ════════════════════════════════════════════════════════════════
#  IMAGE / FRAME PROCESSORS
# ════════════════════════════════════════════════════════════════

def make_text_frame(text: str, w: int, h: int,
                    style: str = 'hook',
                    font_size: int = 48,
                    caption_style: str = 'standard') -> np.ndarray:
    img  = Image.new('RGBA', (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    font = _load_font(font_size)

    def text_w(s, f=None):
        f = f or font
        if hasattr(draw, 'textlength'):
            return draw.textlength(s, font=f)
        return len(s) * font_size * 0.58

    if style == 'hook':
        lines   = text.split('\n') if '\n' in text else textwrap.wrap(text, width=20)
        line_h  = font_size + 8
        total_h = len(lines) * line_h + 24
        by      = (h - total_h) // 2
        bx      = w // 2
        max_w   = max(text_w(l) for l in lines)
        draw.rectangle([bx - max_w//2 - 20, by - 8,
                        bx + max_w//2 + 20, by + total_h],
                       fill=(0, 0, 0, 220))
        for i, line in enumerate(lines):
            tw = text_w(line)
            draw.text((bx - tw//2 + 2, by + 12 + i*line_h + 2), line, font=font, fill=(0,0,0,180))
            draw.text((bx - tw//2,     by + 12 + i*line_h),      line, font=font, fill=(255,255,255,255))

    elif style == 'subtitle':
        if caption_style == 'viral':
            lines   = textwrap.wrap(text, width=22)
            big_f   = _load_font(font_size + 10)
            line_h  = font_size + 16
            total_h = len(lines) * line_h + 20
            by      = h - total_h - 60
            for y_px in range(max(0, by - 16), min(h, by + total_h + 16)):
                alpha = int(200 * (1 - abs(y_px - (by + total_h//2)) / (total_h + 50)))
                draw.line([(0, y_px), (w, y_px)], fill=(0, 0, 0, max(0, min(200, alpha))))
            for i, line in enumerate(lines):
                tw = text_w(line, big_f)
                cx = (w - tw) // 2
                cy = by + 8 + i * line_h
                for ox, oy in [(-3,3),(3,3),(0,4),(-2,2),(2,2)]:
                    draw.text((cx+ox, cy+oy), line, font=big_f, fill=(0,0,0,160))
                draw.text((cx, cy), line, font=big_f, fill=(255,255,255,255))
        else:
            lines   = textwrap.wrap(text, width=30)
            line_h  = font_size + 6
            total_h = len(lines) * line_h + 16
            by      = h - total_h - 40
            draw.rectangle([0, by - 8, w, by + total_h + 8], fill=(0, 0, 0, 175))
            for i, line in enumerate(lines):
                tw = text_w(line)
                draw.text(((w - tw) // 2, by + 8 + i*line_h), line, font=font, fill=(255,255,255,255))

    elif style == 'stat':
        parts    = text.split('=') if '=' in text else [text]
        parts    = [p.strip() for p in parts]
        big_font = _load_font(font_size + 16)
        line_h   = font_size + 20
        total_h  = len(parts) * line_h + 20
        by       = (h - total_h) // 2
        for i, part in enumerate(parts):
            tw    = text_w(part, big_font)
            color = (255, 60, 60, 255) if i == 0 else (255, 204, 0, 255)
            draw.text(((w - tw)//2 + 2, by + i*line_h + 2), part, font=big_font, fill=(0,0,0,180))
            draw.text(((w - tw)//2,     by + i*line_h),      part, font=big_font, fill=color)

    elif style == 'handle':
        small_font = _load_font(22)
        draw.text((18, h - 34), text, font=small_font, fill=(0, 0, 0, 160))
        draw.text((16, h - 36), text, font=small_font, fill=(255, 255, 255, 200))

    elif style == 'end_card':
        draw.rectangle([0, 0, w, h], fill=(0, 0, 0, 255))
        lines   = textwrap.wrap(text, width=22)
        line_h  = font_size + 10
        total_h = len(lines) * line_h
        by      = (h - total_h) // 2
        for i, line in enumerate(lines):
            tw = text_w(line)
            draw.text(((w - tw)//2, by + i*line_h), line, font=font, fill=(255,255,255,255))

    return np.array(img)


def overlay_rgba(base: np.ndarray, ovr: np.ndarray) -> np.ndarray:
    if ovr.shape[2] == 4:
        alpha  = ovr[:, :, 3:4] / 255.0
        result = (base * (1 - alpha) + ovr[:, :, :3] * alpha).astype(np.uint8)
        return result
    return base


def crop_and_zoom(frame: np.ndarray, zoom: float,
                  shift_x: float = 0.0, shift_y: float = 0.0) -> np.ndarray:
    fh, fw = frame.shape[:2]
    nw = int(fw / zoom)
    nh = int(fh / zoom)
    x0 = max(0, min(int((fw - nw) * (0.5 + shift_x)), fw - nw))
    y0 = max(0, min(int((fh - nh) * (0.5 + shift_y)), fh - nh))
    cropped = frame[y0:y0+nh, x0:x0+nw]
    img = Image.fromarray(cropped).resize((fw, fh), Image.BILINEAR)
    return np.array(img)


# ════════════════════════════════════════════════════════════════
#  PHASE 0 — GRADE LUT  (fast per-pixel colour transform)
# ════════════════════════════════════════════════════════════════

def _build_grade_lut(s: dict) -> np.ndarray:
    lut = np.arange(256, dtype=np.float32)
    if s.get('brightness', 0) != 0:
        lut = lut + s['brightness'] * 2.55
    if s.get('contrast', 0) != 0:
        factor = 1.0 + s['contrast'] / 100.0
        lut    = (lut - 128) * factor + 128
    return np.clip(lut, 0, 255).astype(np.uint8)

def _apply_grade_lut(frame: np.ndarray, lut: np.ndarray) -> np.ndarray:
    return lut[frame]

def _apply_warmth(frame: np.ndarray, warmth: int) -> np.ndarray:
    if warmth == 0:
        return frame
    arr = frame.astype(np.float32)
    arr[:, :, 0] = np.clip(arr[:, :, 0] + warmth * 0.8, 0, 255)
    arr[:, :, 2] = np.clip(arr[:, :, 2] - warmth * 0.5, 0, 255)
    return arr.astype(np.uint8)

def _apply_saturation(frame: np.ndarray, saturation: int) -> np.ndarray:
    if saturation == 0:
        return frame
    img = Image.fromarray(frame)
    factor = 1.0 + saturation / 100.0
    return np.array(ImageEnhance.Color(img).enhance(max(0.0, factor)))


# ════════════════════════════════════════════════════════════════
#  MOVING HANDLE OVERLAY
# ════════════════════════════════════════════════════════════════

def _moving_handle_pos(t: float, W: int, H: int, text: str) -> tuple:
    font   = _load_font(22)
    dummy  = Image.new('RGBA', (1, 1))
    dd     = ImageDraw.Draw(dummy)
    tw     = dd.textlength(text, font=font) if hasattr(dd, 'textlength') else len(text) * 14
    margin = 20
    positions = [
        (W - tw - margin, margin),
        (W//2 - tw//2, H - 26 - margin),
        (margin, margin),
    ]
    return positions[int(t / 4) % len(positions)]


# ════════════════════════════════════════════════════════════════
#  SCENE DETECTION
# ════════════════════════════════════════════════════════════════

def detect_scenes(clip, max_scenes: int = 3, fast: bool = False) -> list:
    dur      = clip.duration
    n_sample = min(40 if fast else 120, int(dur * (2 if fast else 4)))
    times    = [dur * i / n_sample for i in range(n_sample)]
    prev_lum = None
    cuts     = [0.0]

    for t in times:
        try:
            f   = clip.get_frame(t)
            lum = float(np.mean(f))
            if prev_lum is not None and abs(lum - prev_lum) > 30:
                cuts.append(t)
            prev_lum = lum
        except Exception:
            continue

    cuts.append(dur)
    merged = [cuts[0]]
    for c in cuts[1:]:
        if c - merged[-1] > 1.0:
            merged.append(c)
    if merged[-1] < dur:
        merged.append(dur)

    return [(merged[i], merged[i+1], i)
            for i in range(min(max_scenes, len(merged) - 1))]


# ════════════════════════════════════════════════════════════════
#  AUDIO ENGINE
# ════════════════════════════════════════════════════════════════

def enhance_audio(audio_clip, settings: dict):
    if audio_clip is None:
        return None
    try:
        if settings.get('audio_normalize'):
            audio_clip = audio_clip.with_volume_scaled(1.15)
        if settings.get('audio_pitch_var'):
            random.seed(42)
            factor = 1.0 + random.uniform(-0.015, 0.015)
            audio_clip = audio_clip.with_speed_scaled(factor)
    except Exception:
        pass
    return audio_clip


# ════════════════════════════════════════════════════════════════
#  BUG FIX 1 — FAST MODE: real speed optimisation
# ════════════════════════════════════════════════════════════════

def _apply_fast_mode_settings(settings: dict) -> dict:
    """
    When render_profile='fast' or preview_mode=True:
    - target 480p output (not 720p)
    - drop fps to 15
    - skip expensive per-frame operations
    - disable scene detection (uses many sample frames)
    - skip dynamic zoom computation overhead
    - skip saturation (PIL operation per-frame)
    - skip warmth (array op per-frame)
    - use ultrafast x264
    Returns a copy of settings with fast-mode overrides applied.
    """
    s = dict(settings)
    s['_fast_fps']          = 15
    s['_fast_scale']        = 0.45      # ~480p from 1080p
    s['_fast_preset']       = 'ultrafast'
    s['_skip_saturation']   = True      # skip PIL saturation per frame
    s['_skip_warmth']       = True      # skip warmth array op per frame
    s['scene_detection']    = False     # too slow in fast mode
    s['dynamic_zoom']       = False     # random-zoom schedule overhead
    s['tracking_mode']      = 'center'  # skip interpolation math
    s['audio_enhanced']     = False     # skip audio processing
    s['audio_pitch_var']    = False
    return s


# ════════════════════════════════════════════════════════════════
#  MAIN EDITOR
# ════════════════════════════════════════════════════════════════

def edit_video(input_path: str, settings: dict,
               output_path: str = 'reelforge_output.mp4') -> str:

    # ── Normalise fast/preview mode ────────────────────────────
    is_fast = (settings.get('render_profile') == 'fast' or
               settings.get('preview_mode', False))
    if is_fast:
        settings = _apply_fast_mode_settings(settings)

    PROFILES = {
        'fast':     {'fps': settings.get('_fast_fps', 15),
                     'scale': settings.get('_fast_scale', 0.45),
                     'preset': settings.get('_fast_preset', 'ultrafast'),
                     'label': '480p/15fps FAST'},
        'balanced': {'fps': 30, 'scale': 1.0,  'preset': 'fast',   'label': '1080p/30fps'},
        'quality':  {'fps': 30, 'scale': 1.0,  'preset': 'medium', 'label': '1080p/30fps HQ'},
    }
    profile_key = 'fast' if is_fast else settings.get('render_profile', 'balanced')
    profile     = PROFILES.get(profile_key, PROFILES['balanced'])

    print(f"\n{'═'*55}")
    print(f"  ReelForge v2.0 — {os.path.basename(input_path)}")
    print(f"  Profile: {profile['label']}  preset={profile['preset']}")
    print(f"{'═'*55}\n")

    # ── [1/8] Load ─────────────────────────────────────────────
    print("[1/8] Loading video...")
    clip     = VideoFileClip(input_path)
    W, H     = clip.size
    fps_src  = clip.fps
    duration = clip.duration
    print(f"      {W}x{H} @ {fps_src:.1f}fps — {duration:.2f}s")

    scale = profile['scale']
    if scale < 1.0:
        TW   = max(2, int(W * scale) // 2 * 2)
        TH   = max(2, int(H * scale) // 2 * 2)
        clip = clip.resized((TW, TH))
        W, H = TW, TH
        print(f"      Scaled to {W}x{H}")

    out_fps = profile['fps']

    # ── [2/8] Slow motion ─────────────────────────────────────
    if settings.get('slowmo_enabled'):
        s_start = min(settings['slowmo_start'],
                      duration - settings['slowmo_duration'] - 0.1)
        s_end   = min(s_start + settings['slowmo_duration'], duration)
        print(f"[2/8] Slow motion ({settings['slowmo_speed']}x)  {s_start:.1f}–{s_end:.1f}s")
        before   = clip.subclipped(0, s_start) if s_start > 0 else None
        slowpart = clip.subclipped(s_start, s_end).with_speed_scaled(settings['slowmo_speed'])
        after    = clip.subclipped(s_end)       if s_end < duration else None
        parts    = [p for p in [before, slowpart, after] if p is not None]
        clip     = concatenate_videoclips(parts)
        print(f"      New duration: {clip.duration:.2f}s")
    else:
        print("[2/8] Slow motion: skipped")

    new_duration = clip.duration

    # ── Scene detection (skipped in fast mode) ─────────────────
    _scene_list = []
    if settings.get('scene_detection'):
        print("      [SCENE] Detecting scenes…")
        _scene_list = detect_scenes(clip, max_scenes=3,
                                     fast=is_fast)
        print(f"      [SCENE] Found {len(_scene_list)} scenes")

    # ── [3/8] Pre-render overlays (cached per job) ─────────────
    print("[3/8] Pre-rendering overlays (cached)...")

    _handle_overlay = None
    if settings.get('handle_enabled') and settings.get('handle') \
       and not settings.get('handle_moving'):
        _handle_overlay = make_text_frame(
            settings['handle'], W, H, style='handle', font_size=22)

    # BUG FIX 2: subtitle cache is always built fresh per call
    # subtitle_lines is [] by default — no cross-job contamination
    _subtitle_cache: dict = {}
    _sub_ranges = []
    if settings.get('subtitles_enabled') and settings.get('subtitle_lines'):
        for (_, _, sub_text) in settings['subtitle_lines']:
            if sub_text not in _subtitle_cache:
                _subtitle_cache[sub_text] = make_text_frame(
                    sub_text, W, H, style='subtitle', font_size=30,
                    caption_style=settings.get('caption_style', 'standard'))
        _sub_ranges = settings['subtitle_lines']
        print(f"      Cached {len(_subtitle_cache)} subtitle(s)")
    else:
        print("      Subtitles: disabled or no lines defined")

    _stat_overlay = None
    if settings.get('stat_enabled') and settings.get('stat_text'):
        _stat_overlay = make_text_frame(
            settings['stat_text'], W, H, style='stat', font_size=40)

    _stat_start = settings.get('stat_start',    14.0)
    _stat_end   = _stat_start + settings.get('stat_duration', 2.5)
    _stat_shake = settings.get('stat_shake',    True)

    _grade_lut   = _build_grade_lut(settings)
    _warmth      = settings.get('warmth', 0)
    _saturation  = settings.get('saturation', 0)
    _skip_sat    = settings.get('_skip_saturation', False)
    _skip_warmth = settings.get('_skip_warmth',     False)

    # Dynamic zoom schedule
    _zoom_schedule = None
    _zoom_seg_len  = 2.0
    if settings.get('dynamic_zoom'):
        random.seed(42)
        zoom_vals      = [1.08, 1.10, 1.11, 1.13]
        _zoom_seg_len  = random.uniform(2.0, 4.0)
        segs           = int(new_duration / _zoom_seg_len) + 1
        _zoom_schedule = [random.choice(zoom_vals) for _ in range(segs)]
        print(f"      Dynamic zoom: {len(_zoom_schedule)} segs @ {_zoom_seg_len:.1f}s")

    _tracking_mode = settings.get('tracking_mode', 'center')
    _crop_sx       = settings.get('crop_shift_x', 0.05)
    _crop_sy       = settings.get('crop_shift_y', 0.03)
    _do_crop       = settings.get('crop_watermark') or settings.get('remove_borders')
    _crop_zoom_val = settings.get('crop_zoom', 1.15)

    def _get_crop_shift(t):
        if _tracking_mode == 'dynamic':
            if t < 3.0:
                return 0.0, 0.0
            elif t < 7.0:
                prog = (t - 3.0) / 4.0
                return -0.15 * prog, 0.0
            elif t < 12.0:
                prog = (t - 7.0) / 5.0
                return -0.15 + 0.30 * prog, 0.0
            else:
                return 0.0, 0.0
        return _crop_sx, _crop_sy

    print("      All overlays pre-rendered")

    # ── [4/8] Frame processing ────────────────────────────────
    print("[4/8] Applying color grade + crop + overlays...")

    def process_frame(get_frame, t):
        frame = get_frame(t)

        # Scene index
        scene_idx = 0
        for (sc_s, sc_e, sc_i) in _scene_list:
            if sc_s <= t < sc_e:
                scene_idx = sc_i
                break

        # Crop & zoom
        if _do_crop:
            z = _crop_zoom_val
            if _zoom_schedule is not None:
                seg_idx = min(int(t / _zoom_seg_len), len(_zoom_schedule) - 1)
                z       = _zoom_schedule[seg_idx]
            if scene_idx == 2 and _scene_list:
                z = min(z * 1.03, 1.30)
            sx, sy = _get_crop_shift(t)
            frame  = crop_and_zoom(frame, z, sx, sy)

        # Grade LUT (brightness + contrast) — always fast
        frame = _apply_grade_lut(frame, _grade_lut)

        # Scene 2 brightness boost
        if scene_idx == 1 and _scene_list:
            frame = _apply_grade_lut(frame, _build_grade_lut({'brightness': 8, 'contrast': 0}))

        # Warmth (skipped in fast mode)
        if not _skip_warmth and _warmth != 0:
            frame = _apply_warmth(frame, _warmth)

        # Saturation (skipped in fast mode)
        if not _skip_sat and _saturation != 0:
            frame = _apply_saturation(frame, _saturation)

        # Subtitle overlay
        for (t_start, t_end, sub_text) in _sub_ranges:
            if t_start <= t < t_end:
                frame = overlay_rgba(frame, _subtitle_cache[sub_text])
                break
            if t < t_start:
                break

        # Stat graphic + shake
        if _stat_overlay is not None and _stat_start <= t < _stat_end:
            if _stat_shake:
                shake_x = int(3 * math.sin(t * 30))
                ovr     = np.roll(_stat_overlay, shake_x, axis=1) if shake_x else _stat_overlay
            else:
                ovr = _stat_overlay
            frame = overlay_rgba(frame, ovr)

        # Handle overlay
        if settings.get('handle_enabled') and settings.get('handle'):
            if settings.get('handle_moving'):
                h_img  = Image.new('RGBA', (W, H), (0, 0, 0, 0))
                h_draw = ImageDraw.Draw(h_img)
                font   = _load_font(22)
                hx, hy = _moving_handle_pos(t, W, H, settings['handle'])
                h_draw.text((hx+2, hy+2), settings['handle'], font=font, fill=(0,0,0,160))
                h_draw.text((hx,   hy),   settings['handle'], font=font, fill=(255,255,255,200))
                frame  = overlay_rgba(frame, np.array(h_img))
            elif _handle_overlay is not None:
                frame = overlay_rgba(frame, _handle_overlay)

        return frame

    processed = clip.transform(process_frame)

    # ── [5/8] Hook screen ─────────────────────────────────────
    print("[5/8] Building hook screen...")
    segments = []

    if settings.get('hook_enabled') and settings.get('hook_text'):
        hook_dur      = settings.get('hook_duration', 1.5)
        _hook_overlay = make_text_frame(
            settings['hook_text'], W, H, style='hook', font_size=52)

        def make_hook_frame(get_frame, t):
            return overlay_rgba(np.zeros((H, W, 3), dtype=np.uint8), _hook_overlay)

        hook_clip = ColorClip(size=(W, H), color=[0, 0, 0], duration=hook_dur)
        hook_clip = hook_clip.transform(make_hook_frame)
        segments.append(hook_clip)
        print(f"      Hook: '{settings['hook_text'][:40]}' ({hook_dur}s)")
    else:
        print("      Hook: disabled")

    segments.append(processed)

    # ── [6/8] End card ────────────────────────────────────────
    if settings.get('end_card_enabled') and settings.get('end_card_text'):
        print("[6/8] Adding end card...")
        end_text = settings['end_card_text']
        if settings.get('handle_enabled') and settings.get('handle'):
            end_text += f"\n{settings['handle']}"
        _end_overlay = make_text_frame(end_text, W, H, style='end_card', font_size=42)

        def make_end_frame(get_frame, t):
            return overlay_rgba(np.zeros((H, W, 3), dtype=np.uint8), _end_overlay)

        end_clip = ColorClip(size=(W, H), color=[0, 0, 0],
                             duration=settings.get('end_card_duration', 2.0))
        end_clip = end_clip.transform(make_end_frame)
        segments.append(end_clip)
        print(f"      End card: '{end_text[:40]}'")
    else:
        print("[6/8] End card: skipped")

    # ── [7/8] Concatenate ─────────────────────────────────────
    print("[7/8] Concatenating segments...")
    final_clip = concatenate_videoclips(segments) if len(segments) > 1 else segments[0]

    # Audio
    audio = clip.audio if hasattr(clip, 'audio') and clip.audio is not None else None
    if audio and settings.get('audio_enhanced'):
        audio = enhance_audio(audio, settings)
    if audio:
        try:
            final_clip = final_clip.with_audio(audio)
        except Exception:
            pass

    # ── [8/8] Export ──────────────────────────────────────────
    print(f"[8/8] Exporting → {output_path}")
    print(f"      Profile: {profile['label']} | preset={profile['preset']} | threads=4\n")

    final_clip.write_videofile(
        output_path,
        fps=out_fps,
        codec='libx264',
        audio_codec='aac',
        preset=profile['preset'],
        threads=4,
        logger='bar',
    )

    print(f"\n{'═'*55}")
    print(f"  ✓ Done — {output_path}")
    print(f"  Duration: {final_clip.duration:.2f}s  |  {profile['label']}")
    print(f"{'═'*55}\n")

    log_path = output_path.replace('.mp4', '_settings.txt')
    with open(log_path, 'w', encoding='utf-8') as fh:
        fh.write("ReelForge v2.0 — Applied Settings\n" + "="*40 + "\n\n")
        for k, v in settings.items():
            if k != 'subtitle_lines' and not k.startswith('_'):
                fh.write(f"{k:<28}: {v}\n")
    return output_path


# ════════════════════════════════════════════════════════════════
#  REELFORGE DEFAULT TUTORIAL
# ════════════════════════════════════════════════════════════════

REELFORGE_TUTORIAL = """
STEP 1 - Import & Crop
Zoom scale to about 115% — removes border bars
Drag frame slightly left and down

STEP 2 - Hook
Black screen → bold white text: ₹200. 15 days of work.
Duration: 1.5 seconds.

STEP 3 - Subtitles
Enable captions. White text, dark bar.
0:00 - Leaves her baby behind…
0:04 - Just to earn this
0:09 - ₹200 for 15 days
0:16 - Less than ₹14/day

STEP 4 - Slow Motion
Find moment she says aise kaise jeevan chalega (~0:21)
Speed: 0.7x

STEP 5 - Color Grading
Brightness: +5, Contrast: +15, Saturation: -10, Warmth: +10

STEP 6 - Stat Graphic
₹200 ÷ 15 days = ₹13/day — bold red, shake animation

STEP 7 - Handle
Add your handle @yourhandle

STEP 8 - End Card
Follow for more real stories
"""

def main():
    print("ReelForge v2.0 — CLI mode. Use app.py for web interface.")

if __name__ == '__main__':
    main()
