"""
مولّد فيديوهات يوتيوب الآلي (نسخة محسّنة).

الاستخدام:  python main.py [short|long]

متغيرات بيئة اختيارية:
  VISUAL_MODE     parallax (الافتراضي) | ai   -> مصدر الخلفيات
  PARALLAX_SCALE  دقة رسم المشهد الداخلية (0.5 افتراضياً، 1.0 = جودة أعلى وبطء أكبر)
  X264_PRESET     سرعة الترميز النهائي (fast افتراضياً)
  X264_CRF        جودة الترميز النهائي (20 افتراضياً، الأقل = جودة أعلى)
  GEMINI_MODELS   قائمة نماذج مفصولة بفواصل
  DRY_RUN=true    إنشاء الفيديو دون رفعه
  KEEP_WORK=1     الإبقاء على الملفات المؤقتة في مجلد work/
"""
import asyncio
import glob
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
from io import BytesIO
from urllib.parse import quote

import numpy as np
import requests
from PIL import Image, ImageDraw, ImageFont, ImageOps, features

# --------------------------------------------------------------------------
# الإعدادات
# --------------------------------------------------------------------------
VIDEO_TYPE = sys.argv[1] if len(sys.argv) > 1 else "short"
IS_SHORT = VIDEO_TYPE == "short"
WIDTH, HEIGHT = (1080, 1920) if IS_SHORT else (1920, 1080)
FPS = 24
TRANSITION = 0.3          # مدة التلاشي بين المشاهد
TAIL_PAD = 0.3            # صمت قصير بعد نهاية التعليق الصوتي
WORK = "work"
OUTPUT = "final_output.mp4"

VISUAL_MODE = os.environ.get("VISUAL_MODE", "parallax").lower()
PARALLAX_SCALE = float(os.environ.get("PARALLAX_SCALE", "0.5"))
X264_PRESET = os.environ.get("X264_PRESET", "fast")
X264_CRF = os.environ.get("X264_CRF", "20")

BT709 = ["-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709"]

duration_prompt = (
    "55 ثانية مقسمة إلى 6 مشاهد" if IS_SHORT else "3 دقائق مقسمة إلى 14 مشهداً"
)
PROMPT = f"""
أنت صانع محتوى ديني إسلامي موثوق. اكتب سيناريو لفيديو مدته {duration_prompt} حول قصة من السيرة النبوية، أو قصص الأنبياء في القرآن، أو قصص من التوراة والإنجيل بشرط أن تكون موافقة تماماً للعقيدة الإسلامية الصحيحة.
أعد النتيجة بصيغة JSON فقط بهذا الهيكل الدقيق بدون أي نص إضافي:
{{
  "title": "عنوان جذاب للفيديو",
  "description": "وصف مختصر للفيديو مع هاشتاغات دينية",
  "scenes": [
    {{
      "narration": "النص الصوتي الذي سيقرأه المعلق في هذا المشهد باللغة العربية الفصحى المشكولة جزئياً لضبط النطق",
      "image_prompt": "Precise English description matching the specific event and location, strictly no human faces or prophets, cinematic 4k style, nature, architecture, desert, mosques, light",
      "biome": "desert",
      "mood": "calm"
    }}
  ]
}}
ملاحظة هامة: حقل "biome" يجب أن يكون إحدى القيم التالية حصراً لكل مشهد: desert, sea, mountains, mosque_night, cave, dawn. وحقل "mood" يجب أن يكون إحدى القيم التالية حصراً لكل مشهد: calm, awe, tension, hope, mercy. مع الالتزام التام بعدم وجود أي وجوه بشرية أو أنبياء.
"""


# --------------------------------------------------------------------------
# أدوات عامة
# --------------------------------------------------------------------------
def run(cmd):
    result = subprocess.run(
        cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, errors="replace"
    )
    if result.returncode != 0:
        raise RuntimeError(f"{cmd[0]} failed ({result.returncode}):\n{result.stderr[-2000:]}")
    return result


def media_duration(path):
    out = run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=nw=1:nk=1", path]
    ).stdout
    return float(out.strip())


# --------------------------------------------------------------------------
# السيناريو (Gemini)
# --------------------------------------------------------------------------
def parse_script(text):
    if not text:
        raise ValueError("رد فارغ")
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("لا يوجد JSON في الرد")
    data = json.loads(text[start:end + 1])
    if not data.get("title"):
        raise ValueError("لا يوجد عنوان")
    scenes = []
    for s in data.get("scenes") or []:
        narration = str(s.get("narration", "")).strip()
        if not narration:
            continue
        biome = s.get("biome") if s.get("biome") in BIOMES else "desert"
        mood = s.get("mood") if s.get("mood") in MOODS else "calm"
        scenes.append({
            "narration": narration,
            "image_prompt": str(s.get("image_prompt") or "Islamic historical landscape, cinematic"),
            "biome": biome,
            "mood": mood,
        })
    if not scenes:
        raise ValueError("لا توجد مشاهد صالحة")
    data["scenes"] = scenes
    data["description"] = str(data.get("description", ""))
    return data


def load_history(limit=30):
    try:
        with open("history.txt", encoding="utf-8") as f:
            return re.findall(r"^Title: (.+)$", f.read(), re.M)[-limit:]
    except FileNotFoundError:
        return []


def generate_script():
    from google import genai

    prompt = PROMPT
    titles = load_history()
    if titles:
        prompt += ("\nتجنّب تكرار القصص التالية التي نُشرت سابقاً، واختر قصة مختلفة تماماً:\n"
                   + "\n".join(f"- {t}" for t in titles) + "\n")

    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    models = os.environ.get(
        "GEMINI_MODELS", "gemini-3.5-flash,gemini-3.5-flash-lite,gemini-2.0-flash"
    ).split(",")
    last_error = None
    for model_name in models:
        for _ in range(3):
            try:
                response = client.models.generate_content(model=model_name.strip(), contents=prompt)
                return parse_script(response.text)
            except Exception as e:  # noqa: BLE001
                last_error = e
                time.sleep(5)
    raise RuntimeError(f"فشلت جميع نماذج Gemini: {last_error}")


# --------------------------------------------------------------------------
# الصوت
# --------------------------------------------------------------------------
async def generate_audio_with_fallback(text, filename):
    import edge_tts

    voices = ["ar-SA-HamedNeural", "ar-EG-ShakirNeural", "ar-AE-HamdanNeural"]
    for voice in voices:
        for _ in range(2):
            try:
                communicate = edge_tts.Communicate(text, voice, rate="-5%")
                await communicate.save(filename)
                if os.path.exists(filename) and os.path.getsize(filename) > 0:
                    return
            except Exception:  # noqa: BLE001
                await asyncio.sleep(2)
    from gtts import gTTS

    gTTS(text=text, lang="ar", slow=False).save(filename)


# --------------------------------------------------------------------------
# النص العربي (خطوط + تشكيل الحروف + صندوق الترجمة)
# --------------------------------------------------------------------------
HAS_RAQM = features.check("raqm")
try:
    import arabic_reshaper
    try:
        from bidi import get_display
    except ImportError:
        from bidi.algorithm import get_display
except ImportError:
    arabic_reshaper = None

_FONTS = {}


def get_arabic_font(size):
    if size in _FONTS:
        return _FONTS[size]
    patterns = [
        "fonts/*.ttf", "fonts/*.otf",                       # ضع خطك الخاص هنا (مثل Cairo أو Tajawal)
        "/usr/share/fonts/**/NotoSansArabic*.ttf",
        "/usr/share/fonts/**/NotoNaskhArabic*.ttf",
    ]
    candidates = []
    for pattern in patterns:
        found = glob.glob(pattern, recursive=True)
        candidates += sorted(found, key=lambda p: ("Bold" not in p, p))
    candidates += [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ]
    for path in candidates:
        if not os.path.isfile(path):
            continue
        try:
            font = ImageFont.truetype(path, size)
        except OSError:
            continue
        try:                                                 # الخطوط المتغيرة (variable)
            font.set_variation_by_name("Bold")
        except Exception:  # noqa: BLE001
            pass
        _FONTS[size] = font
        return font
    raise FileNotFoundError("لم يُعثر على خط عربي؛ ثبّت fonts-noto-core أو ضع خطاً في مجلد fonts/")


def shape(text):
    """يجهّز النص العربي للرسم: Raqm يشكّل الحروف بنفسه، وإلا نستخدم arabic_reshaper."""
    if HAS_RAQM:
        return text
    if arabic_reshaper is not None:
        return get_display(arabic_reshaper.reshape(text))
    return f"\u202B{text}\u202C"


def _text_kwargs():
    return {"direction": "rtl", "language": "ar"} if HAS_RAQM else {}


def render_text_box(text, box_width, font_size, max_lines=2, min_font=28,
                    bg=(0, 0, 0, 178), pad=(32, 22), radius=24):
    text = re.sub(r"[\u064b-\u065f\u0670]", "", text)       # إزالة التشكيل من الترجمة
    meas = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    max_w = box_width - pad[0] * 2
    extra = _text_kwargs()

    def wrap(font):
        lines, current = [], ""
        for word in text.split():
            candidate = f"{current} {word}".strip()
            if current and meas.textbbox((0, 0), shape(candidate), font=font, **extra)[2] > max_w:
                lines.append(current)
                current = word
            else:
                current = candidate
        if current:
            lines.append(current)
        return lines

    size = font_size
    while True:
        font = get_arabic_font(size)
        lines = wrap(font)
        if len(lines) <= max_lines or size <= min_font:
            break
        size -= 2
    words = text.split()
    if len(lines) == 1 and len(words) > 3 and max_lines >= 2:
        mid = (len(words) + 1) // 2
        lines = [" ".join(words[:mid]), " ".join(words[mid:])]

    line_height = int(font.size * 1.55)
    box_height = line_height * len(lines) + pad[1] * 2
    widest = max(meas.textbbox((0, 0), shape(l), font=font, **extra)[2] for l in lines)
    box_width = min(box_width, max(widest + pad[0] * 2 + 24, int(box_width * 0.35)))
    img = Image.new("RGBA", (box_width, box_height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle((0, 0, box_width - 1, box_height - 1), radius=radius,
                           fill=bg, outline=(255, 255, 255, 80), width=2)
    for idx, line in enumerate(lines):
        y = pad[1] + line_height * idx + line_height // 2
        draw.text((box_width // 2, y), shape(line), font=font, fill=(255, 255, 255, 255),
                  anchor="mm", stroke_width=2, stroke_fill=(0, 0, 0, 255), **extra)
    return img


def make_subtitles(narration, audio_duration, scene_idx):
    """يقسّم التعليق إلى مقاطع ويوزّع الزمن حسب عدد الأحرف (أدق من التقسيم المتساوي)."""
    words = narration.split()
    if not words:
        return []
    chunks = [" ".join(words[i:i + 7]) for i in range(0, len(words), 7)]
    weights = [max(1, len(c)) for c in chunks]
    total = float(sum(weights))
    base_font = max(38, int(min(WIDTH, HEIGHT) * 0.048))
    result, t = [], 0.0
    for j, chunk in enumerate(chunks):
        d = audio_duration * weights[j] / total
        path = os.path.join(WORK, f"sub_{scene_idx}_{j}.png")
        render_text_box(chunk, int(WIDTH * 0.8), base_font).save(path)
        result.append((path, t, t + d))
        t += d
    return result


# --------------------------------------------------------------------------
# إعدادات البيئات (biomes) والمزاج (mood)
# --------------------------------------------------------------------------
def _layer(profile, color, haze, speed, base, amp, top=False):
    return dict(profile=profile, color=color, haze=haze, speed=speed, base=base, amp=amp, top=top)


BIOMES = {
    "desert": dict(
        sky=((20, 10, 40), (200, 120, 50)), sun=(255, 220, 100), sun_y=0.30, stars=True,
        reflect=None, water=None, particles=(230, 200, 140),
        layers=[_layer("dunes", (140, 80, 40), 0.55, 0.15, 0.60, 0.10),
                _layer("dunes", (180, 100, 50), 0.30, 0.35, 0.72, 0.11),
                _layer("dunes", (105, 58, 30), 0.00, 0.70, 0.88, 0.09)]),
    "sea": dict(
        sky=((10, 20, 50), (70, 130, 180)), sun=(240, 240, 200), sun_y=0.30, stars=True,
        reflect=0.64, water=(25, 60, 100), particles=(150, 200, 255),
        layers=[_layer("ridged", (30, 60, 90), 0.55, 0.08, 0.64, 0.12),
                _layer("dunes", (40, 90, 140), 0.35, 0.18, 0.64, 0.04)]),
    "mountains": dict(
        sky=((15, 20, 35), (110, 130, 160)), sun=(250, 240, 200), sun_y=0.28, stars=True,
        reflect=None, water=None, particles=(200, 210, 230),
        layers=[_layer("ridged", (60, 70, 90), 0.50, 0.08, 0.66, 0.30),
                _layer("ridged", (45, 55, 75), 0.25, 0.20, 0.78, 0.26),
                _layer("rocks", (26, 32, 46), 0.00, 0.50, 0.93, 0.10)]),
    "mosque_night": dict(
        sky=((5, 5, 20), (30, 30, 70)), sun=(240, 240, 220), sun_y=0.22, stars=True,
        reflect=0.74, water=(14, 14, 34), particles=(255, 240, 180),
        layers=[_layer("dunes", (20, 20, 40), 0.50, 0.10, 0.74, 0.08),
                _layer("skyline", (12, 12, 28), 0.15, 0.22, 0.74, 0.34)]),
    "cave": dict(
        sky=((5, 5, 10), (30, 20, 15)), sun=(180, 200, 220), sun_y=0.40, stars=False, sun_scale=1.6,
        reflect=None, water=None, particles=(120, 140, 150),
        layers=[_layer("rocks", (28, 20, 16), 0.30, 0.10, 0.70, 0.12),
                _layer("rocks", (14, 10, 8), 0.00, 0.30, 0.88, 0.10),
                _layer("stalac", (8, 6, 6), 0.00, 0.20, 0.00, 0.15, top=True)]),
    "dawn": dict(
        sky=((30, 20, 60), (235, 150, 100)), sun=(255, 240, 150), sun_y=0.55, stars=True,
        reflect=0.74, water=(90, 60, 85), particles=(255, 220, 180),
        layers=[_layer("ridged", (90, 60, 80), 0.50, 0.08, 0.74, 0.16),
                _layer("dunes", (140, 90, 100), 0.20, 0.25, 0.74, 0.06)]),
}

MOODS = {
    "calm":    dict(speed=0.6, top=5,   bottom=0,   sun=0,  glow=0.30, layers=0,   particles=1.0),
    "awe":     dict(speed=0.8, top=15,  bottom=0,   sun=30, glow=0.50, layers=0,   particles=1.0),
    "tension": dict(speed=1.6, top=-10, bottom=-20, sun=0,  glow=0.20, layers=-15, particles=2.0),
    "hope":    dict(speed=1.2, top=0,   bottom=25,  sun=25, glow=0.50, layers=0,   particles=1.0),
    "mercy":   dict(speed=0.7, top=0,   bottom=15,  sun=0,  glow=0.45, layers=12,  particles=1.0),
}


def _shift(color, delta):
    return tuple(int(max(0, min(255, round(c + delta)))) for c in color)


def _mix(c1, c2, a):
    return tuple(c1[i] * (1 - a) + c2[i] * a for i in range(3))


# --------------------------------------------------------------------------
# أشكال التضاريس (دورية حتى يتكرر التمرير بلا قطع)
# --------------------------------------------------------------------------
def _norm(a):
    lo, hi = float(a.min()), float(a.max())
    return ((a - lo) / (hi - lo) if hi > lo else np.zeros_like(a)).astype(np.float32)


def _angles(L):
    return np.arange(L, dtype=np.float64) * 2 * np.pi / L


def _profile_dunes(L, U, rng):
    x = _angles(L)
    return _norm(sum(a * np.sin(k * x + rng.uniform(0, 6.28)) for a, k in ((0.55, 2), (0.30, 5), (0.15, 11))))


def _profile_ridged(L, U, rng):
    x = _angles(L)
    return _norm(sum(a * (1 - np.abs(np.sin(k * x + rng.uniform(0, 6.28))))
                     for a, k in ((0.6, 2), (0.3, 5), (0.1, 13))))


def _profile_rocks(L, U, rng):
    x = _angles(L)
    return _norm(sum(a * np.sin(k * x + rng.uniform(0, 6.28))
                     for a, k in ((0.4, 3), (0.3, 8), (0.2, 17), (0.1, 29))))


def _profile_skyline(L, U, rng):
    s = U / 540.0
    h = np.zeros(L, np.float32)

    def put(x0, vals):
        x0 = int(x0)
        x1 = min(L, x0 + len(vals))
        if 0 <= x0 < x1:
            h[x0:x1] = np.maximum(h[x0:x1], vals[:x1 - x0])

    x = int(rng.integers(0, int(60 * s) + 1))
    while x < L:
        kind = rng.choice(["mosque", "minaret", "block", "block"])
        if kind == "mosque":
            w = int(rng.integers(130, 190) * s)
            body, r, c = 70 * s, w * 0.42, w / 2
            xl = np.arange(w, dtype=np.float32)
            vals = body + np.sqrt(np.clip(r * r - (xl - c) ** 2, 0, None)) * 0.9
            vals[max(0, int(c) - 1):int(c) + 2] += 12 * s            # قمة القبة
            put(x, vals)
            mw = max(4, int(14 * s))                                  # مئذنة بجانب المسجد
            put(x + w + int(6 * s), _minaret(mw, rng.integers(115, 150) * s, 30 * s))
            x += w + mw + int(rng.integers(30, 90) * s)
        elif kind == "minaret":
            mw = max(4, int(16 * s))
            put(x, _minaret(mw, rng.integers(105, 150) * s, 30 * s))
            x += mw + int(rng.integers(40, 110) * s)
        else:
            w = int(rng.integers(50, 110) * s)
            put(x, np.full(w, rng.integers(30, 70) * s, np.float32))
            x += w + int(rng.integers(10, 60) * s)
    return _norm(h) if h.max() <= 0 else (h / h.max()).astype(np.float32)


def _minaret(width, tower_h, cap_h):
    xl = np.arange(width, dtype=np.float32)
    c = (width - 1) / 2
    cap = np.clip(1 - np.abs(xl - c) / (width / 2), 0, 1) * cap_h
    return (tower_h + cap).astype(np.float32)


PROFILES = {
    "dunes": _profile_dunes, "ridged": _profile_ridged, "rocks": _profile_rocks,
    "skyline": _profile_skyline, "stalac": _profile_ridged,
}


# --------------------------------------------------------------------------
# مولّد المشاهد (Parallax) — مُتجهّ بالكامل (numpy) بدل الحلقات في بايثون
# --------------------------------------------------------------------------
def _blit(fr, alpha, color, cx, cy):
    h, w = alpha.shape[:2]
    x0, y0 = cx - w // 2, cy - h // 2
    fx0, fy0 = max(0, x0), max(0, y0)
    fx1, fy1 = min(fr.shape[1], x0 + w), min(fr.shape[0], y0 + h)
    if fx0 >= fx1 or fy0 >= fy1:
        return
    a = alpha[fy0 - y0:fy1 - y0, fx0 - x0:fx1 - x0]
    region = fr[fy0:fy1, fx0:fx1].astype(np.float32)
    fr[fy0:fy1, fx0:fx1] = (region * (1 - a) + color * a).astype(np.uint8)


class ParallaxRenderer:
    def __init__(self, biome, mood, width, height, seed=0):
        cfg = BIOMES.get(biome, BIOMES["desert"])
        m = MOODS.get(mood, MOODS["calm"])
        self.W, self.H = width, height
        self.U = min(width, height)
        self.speed = m["speed"]
        rng = np.random.default_rng(seed)

        top = _shift(cfg["sky"][0], m["top"])
        bottom = _shift(cfg["sky"][1], m["bottom"])
        sun = _shift(cfg["sun"], m["sun"])

        t = np.linspace(0.0, 1.0, height, dtype=np.float32)[:, None, None]
        gradient = np.array(top, np.float32) * (1 - t) + np.array(bottom, np.float32) * t
        dither = rng.uniform(-1.5, 1.5, (height, width, 1)).astype(np.float32)   # يمنع تدرّج الألوان المتقطع
        self.sky = np.clip(gradient + dither, 0, 255).astype(np.uint8)

        # الشمس/القمر مع توهج ناعم (تُحسب مرة واحدة)
        R = max(4, int(self.U * 0.07 * cfg.get("sun_scale", 1.0)))
        G = R * 4
        yy, xx = np.mgrid[-G:G + 1, -G:G + 1].astype(np.float32)
        d = np.sqrt(xx ** 2 + yy ** 2)
        disc = np.clip(R - d + 0.5, 0, 1)
        glow = m["glow"] * np.exp(-(d / (R * 1.8)) ** 2)
        self.sun_alpha = np.clip(disc + glow * (1 - disc), 0, 1)[:, :, None].astype(np.float32)
        self.sun_color = np.array(sun, np.float32)
        self.sun_x0, self.sun_y = width * 0.72, int(height * cfg["sun_y"])

        # النجوم
        self.stars = None
        if cfg["stars"]:
            n = 70
            self.stars = dict(
                x=rng.integers(0, width, n), y=rng.integers(0, int(height * 0.45), n),
                ph=rng.uniform(0, 6.28, n))
            self.star_side = max(1, int(round(self.U / 400)))

        # الطبقات
        self.rows = np.arange(height, dtype=np.float32)[:, None]
        self.xcols = np.arange(width, dtype=np.float64)
        self.period = width * 2
        self.xp = np.arange(self.period, dtype=np.float64)
        self.layers = []
        for ly in cfg["layers"]:
            color = np.array(_shift(_mix(ly["color"], bottom, ly["haze"]), m["layers"]), np.uint8)
            self.layers.append(dict(
                color=color, prof=PROFILES[ly["profile"]](self.period, self.U, rng),
                speed=ly["speed"], base=ly["base"] * height, amp=ly["amp"] * self.U, top=ly["top"]))

        # الانعكاس على الماء
        self.hy = int(cfg["reflect"] * height) if cfg["reflect"] else 0
        self.water = np.array(cfg["water"] or (0, 0, 0), np.float32)
        self.xi = np.arange(width, dtype=np.int32)

        # الجسيمات
        n = int(36 * m["particles"])
        self.pt = dict(
            x=rng.uniform(0, width, n), y=rng.uniform(height * 0.35, height * 0.95, n),
            v=rng.uniform(1.0, 2.5, n), ph=rng.uniform(0, 6.28, n),
            a=rng.uniform(0.4, 0.9, n).astype(np.float32))
        self.pt_side = max(2, int(round(self.U / 270)))
        self.pt_color = np.array(cfg["particles"], np.float32)

    def _draw_stars(self, fr, f):
        s = self.stars
        xs = (s["x"] - int(f * 0.05 * self.speed)) % self.W
        twinkle = 0.5 + 0.5 * np.sin(f * 0.1 + s["ph"])
        fade = np.clip(1 - s["y"] / (self.H * 0.45), 0, 1)
        a = (twinkle * fade * 0.9).astype(np.float32)[:, None]
        for dy in range(self.star_side):
            for dx in range(self.star_side):
                yy, xx = s["y"] + dy, np.minimum(xs + dx, self.W - 1)
                cur = fr[yy, xx].astype(np.float32)
                fr[yy, xx] = (cur * (1 - a) + 255.0 * a).astype(np.uint8)

    def _draw_reflection(self, fr, f):
        hy, n = self.hy, self.H - self.hy
        dst = np.arange(n, dtype=np.float32)
        src = np.clip(hy - 1 - dst.astype(np.int32), 0, hy - 1)
        wave = ((1.2 + dst * 0.02)[:, None]
                * np.sin(dst[:, None] * 0.22 + f * 0.12 + self.xcols[None, :] * 0.03)).astype(np.int32)
        src_x = np.clip(self.xi[None, :] + wave, 0, self.W - 1)
        refl = fr[src[:, None], src_x].astype(np.float32)
        fade = (0.72 - 0.35 * dst / n).astype(np.float32)[:, None, None]
        fr[hy:] = (refl * fade + self.water * (1 - fade)).astype(np.uint8)

    def _draw_particles(self, fr, f):
        p = self.pt
        xs = ((p["x"] - f * p["v"] * self.speed * 1.5) % self.W).astype(np.int32)
        ys = (p["y"] + 4 * np.sin(f * 0.05 + p["ph"])).astype(np.int32)
        a = p["a"][:, None]
        for dy in range(self.pt_side):
            for dx in range(self.pt_side):
                yy = np.clip(ys + dy, 0, self.H - 1)
                xx = np.clip(xs + dx, 0, self.W - 1)
                cur = fr[yy, xx].astype(np.float32)
                fr[yy, xx] = (cur * (1 - a) + self.pt_color * a).astype(np.uint8)

    def render(self, f):
        fr = self.sky.copy()
        if self.stars is not None:
            self._draw_stars(fr, f)
        _blit(fr, self.sun_alpha, self.sun_color, int(self.sun_x0 - f * 0.08 * self.speed), self.sun_y)
        for ly in self.layers:
            cols = np.interp(self.xcols + f * ly["speed"] * self.speed, self.xp, ly["prof"],
                             period=self.period)
            if ly["top"]:
                mask = self.rows <= (ly["base"] + ly["amp"] * cols)[None, :]
            else:
                mask = self.rows >= (ly["base"] - ly["amp"] * cols)[None, :]
            np.copyto(fr, ly["color"], where=mask[:, :, None])
        if self.hy:
            self._draw_reflection(fr, f)
        self._draw_particles(fr, f)
        return fr


# --------------------------------------------------------------------------
# صور الذكاء الاصطناعي (اختياري / احتياطي)
# --------------------------------------------------------------------------
def fetch_ai_image(prompt, out_path, seed):
    full_prompt = f"{prompt}, no people, no faces, no text, cinematic lighting, highly detailed"
    url = (f"https://image.pollinations.ai/prompt/{quote(full_prompt)}"
           f"?width={WIDTH}&height={HEIGHT}&nologo=true&seed={seed}")
    for _ in range(3):
        try:
            res = requests.get(url, timeout=90)
            if res.status_code == 200 and len(res.content) > 5000:
                im = Image.open(BytesIO(res.content)).convert("RGB")
                im = ImageOps.fit(im, (WIDTH, HEIGHT), Image.Resampling.LANCZOS)
                im.save(out_path, quality=95)
                return True
        except Exception:  # noqa: BLE001
            pass
        time.sleep(3)
    return False


# --------------------------------------------------------------------------
# ترميز المشهد: (خلفية + ترجمة + صوت) في أمر FFmpeg واحد بدل MoviePy
# --------------------------------------------------------------------------
def encode_scene(out_path, source, audio_path, frames, subtitles, scene_idx):
    dur = frames / FPS
    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error"]
    piped = isinstance(source, ParallaxRenderer)
    if piped:
        cmd += ["-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{source.W}x{source.H}",
                "-framerate", str(FPS), "-i", "-"]
        pre = (f"scale={WIDTH}:{HEIGHT}:flags=bicubic:out_color_matrix=bt709:out_range=tv,"
               f"format=yuv420p,vignette=PI/5,setsar=1")
    else:
        x_expr = (f"on/{frames}" if scene_idx % 2 == 0 else f"(1-on/{frames})")
        cmd += ["-i", source]
        pre = (f"scale={WIDTH * 2}:{HEIGHT * 2}:flags=lanczos,"
               f"zoompan=z='1+0.2*on/{frames}':x='(iw-iw/zoom)*{x_expr}':y='(ih-ih/zoom)/2'"
               f":d={frames}:s={WIDTH}x{HEIGHT}:fps={FPS},"
               f"scale=out_color_matrix=bt709:out_range=tv,format=yuv420p,vignette=PI/5,setsar=1")
    cmd += ["-i", audio_path]
    for path, _, _ in subtitles:
        cmd += ["-i", path]

    cy = int(HEIGHT * (0.70 if IS_SHORT else 0.84))
    parts = [f"[0:v]{pre}[v0]"]
    last = "v0"
    for k, (_, s, e) in enumerate(subtitles, start=1):
        parts.append(f"[{last}][{k + 1}:v]overlay=x=(W-w)/2:y={cy}-h/2:"
                     f"enable='between(t,{s:.3f},{e:.3f})'[v{k}]")
        last = f"v{k}"
    parts.append(f"[{last}]format=yuv420p[vout]")
    parts.append(f"[1:a]aformat=sample_rates=48000:channel_layouts=stereo,"
                 f"apad=whole_dur={dur:.3f}[aout]")
    cmd += ["-filter_complex", ";".join(parts), "-map", "[vout]", "-map", "[aout]",
            "-t", f"{dur:.3f}", "-r", str(FPS),
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "17", "-pix_fmt", "yuv420p", *BT709,
            "-c:a", "aac", "-b:a", "192k", "-ar", "48000", out_path]

    if not piped:
        run(cmd)
        return
    log_path = os.path.join(WORK, f"ffmpeg_scene_{scene_idx}.log")
    with open(log_path, "wb") as log:
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=log)
        try:
            for f in range(frames):
                proc.stdin.write(source.render(f).tobytes())
            proc.stdin.close()
        except BrokenPipeError:
            pass
        except Exception:
            proc.kill()
            raise
        code = proc.wait()
    if code != 0:
        with open(log_path, "rb") as log:
            tail = log.read()[-1500:].decode("utf-8", "replace")
        raise RuntimeError(f"ffmpeg فشل في المشهد {scene_idx}: {tail}")


def build_scene(i, scene, audio_path, audio_dur):
    frames = math.ceil((audio_dur + TAIL_PAD) * FPS)
    subtitles = make_subtitles(scene["narration"], audio_dur, i)
    out_path = os.path.join(WORK, f"scene_{i}.mp4")
    rw = max(2, int(WIDTH * PARALLAX_SCALE) // 2 * 2)
    rh = max(2, int(HEIGHT * PARALLAX_SCALE) // 2 * 2)
    image_path = os.path.join(WORK, f"image_{i}.jpg")

    def source_for(method):
        if method == "parallax":
            return ParallaxRenderer(scene["biome"], scene["mood"], rw, rh, seed=1000 + i)
        if method == "ai":
            if not fetch_ai_image(scene["image_prompt"], image_path, seed=i):
                raise RuntimeError("تعذر جلب صورة الذكاء الاصطناعي")
            return image_path
        Image.new("RGB", (WIDTH, HEIGHT), (20, 35, 30)).save(image_path)
        return image_path

    order = ["ai", "parallax"] if VISUAL_MODE == "ai" else ["parallax", "ai"]
    for method in order + ["solid"]:
        try:
            source = source_for(method)
            encode_scene(out_path, source, audio_path, frames, subtitles, i)
            print(f"المشهد {i}: {method} ✓")
            return out_path, frames / FPS
        except Exception as e:  # noqa: BLE001
            print(f"المشهد {i}: فشل {method}: {e}")
    raise RuntimeError(f"فشل إنتاج المشهد {i} بكل الطرق")


# --------------------------------------------------------------------------
# التجميع النهائي: انتقالات + ضجيج محيطي + ضبط مستوى الصوت (-14 LUFS)
# --------------------------------------------------------------------------
def assemble(scene_files, durations, output):
    n = len(scene_files)
    total = sum(durations) - (n - 1) * TRANSITION
    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error"]
    for path in scene_files:
        cmd += ["-i", path]
    cmd += ["-f", "lavfi", "-t", f"{total:.3f}", "-i", "anoisesrc=color=pink:sample_rate=48000:amplitude=0.5"]

    parts = []
    if n == 1:
        vlast, alast, vmap = "[0:v]", "[0:a]", "0:v"
    else:
        prev_v, prev_a, length = "[0:v]", "[0:a]", durations[0]
        for k in range(1, n):
            offset = length - TRANSITION
            parts.append(f"{prev_v}[{k}:v]xfade=transition=fade:duration={TRANSITION}:offset={offset:.3f}[v{k}]")
            parts.append(f"{prev_a}[{k}:a]acrossfade=d={TRANSITION}:c1=nofade:c2=nofade[a{k}]")
            prev_v, prev_a = f"[v{k}]", f"[a{k}]"
            length += durations[k] - TRANSITION
        vlast, alast, vmap = prev_v, prev_a, prev_v
    parts.append(f"[{n}:a]aformat=channel_layouts=stereo,lowpass=f=600,highpass=f=60,"
                 f"tremolo=f=0.2:d=0.5,volume=0.10[amb]")
    parts.append(f"{alast}[amb]amix=inputs=2:duration=first:normalize=0,"
                 f"loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000[aout]")
    cmd += ["-filter_complex", ";".join(parts), "-map", vmap, "-map", "[aout]",
            "-c:v", "libx264", "-preset", X264_PRESET, "-crf", X264_CRF, "-pix_fmt", "yuv420p",
            "-profile:v", "high", *BT709, "-r", str(FPS), "-t", f"{total:.3f}", "-movflags", "+faststart",
            "-c:a", "aac", "-b:a", "192k", "-ar", "48000", output]
    run(cmd)


# --------------------------------------------------------------------------
# الصورة المصغّرة (للفيديوهات الطويلة فقط)
# --------------------------------------------------------------------------
def make_thumbnail(first_scene, title, out_path):
    tw, th = 1280, 720
    if VISUAL_MODE == "ai" and os.path.exists(os.path.join(WORK, "image_0.jpg")):
        base = Image.open(os.path.join(WORK, "image_0.jpg")).convert("RGB")
        base = ImageOps.fit(base, (tw, th), Image.Resampling.LANCZOS)
    else:
        base = Image.fromarray(
            ParallaxRenderer(first_scene["biome"], first_scene["mood"], tw, th, seed=1000).render(72))
    base = base.convert("RGBA")
    box = render_text_box(title, int(tw * 0.88), 92, max_lines=3, min_font=56, bg=(0, 0, 0, 150))
    base.alpha_composite(box, ((tw - box.width) // 2, (th - box.height) // 2))
    rgb = base.convert("RGB")
    for quality in (92, 85, 75, 65):                          # حد يوتيوب 2MB
        rgb.save(out_path, "JPEG", quality=quality, optimize=True)
        if os.path.getsize(out_path) < 1_900_000:
            break
    return out_path


# --------------------------------------------------------------------------
# الرفع إلى يوتيوب
# --------------------------------------------------------------------------
def upload_to_youtube(title, description, thumbnail_path):
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build
    from googleapiclient.errors import HttpError
    from googleapiclient.http import MediaFileUpload

    creds = Credentials(
        None,
        refresh_token=os.environ["YT_REFRESH_TOKEN"],
        token_uri="https://oauth2.googleapis.com/token",
        client_id=os.environ["YT_CLIENT_ID"],
        client_secret=os.environ["YT_CLIENT_SECRET"],
    )
    youtube = build("youtube", "v3", credentials=creds)

    if IS_SHORT:
        if "#Shorts" not in title:
            title = f"{title[:91].rstrip()} #Shorts"       # نحجز مكاناً للوسم حتى لا يُقصّ
        if "#Shorts" not in description:
            description = f"{description}\n#Shorts"

    body = {
        "snippet": {
            "title": title[:100], "description": description, "categoryId": "27",
            "defaultLanguage": "ar", "defaultAudioLanguage": "ar",
        },
        "status": {"privacyStatus": "public", "selfDeclaredMadeForKids": False},
    }
    media = MediaFileUpload(OUTPUT, mimetype="video/mp4", chunksize=8 * 1024 * 1024, resumable=True)
    request = youtube.videos().insert(part="snippet,status", body=body, media_body=media)

    response, retries = None, 0
    while response is None:
        try:
            status, response = request.next_chunk()
            if status:
                print(f"الرفع: {int(status.progress() * 100)}%")
        except HttpError as e:
            if e.resp.status in (500, 502, 503, 504) and retries < 5:
                retries += 1
                time.sleep(2 ** retries)
                continue
            raise
        except (ConnectionError, TimeoutError):
            if retries >= 5:
                raise
            retries += 1
            time.sleep(2 ** retries)

    print("تم رفع الفيديو بنجاح!")
    if thumbnail_path and os.path.exists(thumbnail_path):
        try:
            youtube.thumbnails().set(
                videoId=response["id"],
                media_body=MediaFileUpload(thumbnail_path, mimetype="image/jpeg"),
            ).execute()
            print("تم رفع الصورة المصغّرة.")
        except Exception as e:  # noqa: BLE001  (يتطلب حساباً موثّقاً)
            print(f"تعذر رفع الصورة المصغّرة: {e}")


# --------------------------------------------------------------------------
# البرنامج الرئيسي
# --------------------------------------------------------------------------
def main():
    os.makedirs(WORK, exist_ok=True)
    try:
        data = generate_script()
        scene_files, durations = [], []
        for i, scene in enumerate(data["scenes"]):
            audio = os.path.join(WORK, f"audio_{i}.mp3")
            asyncio.run(generate_audio_with_fallback(scene["narration"], audio))
            path, dur = build_scene(i, scene, audio, media_duration(audio))
            scene_files.append(path)
            durations.append(dur)

        assemble(scene_files, durations, OUTPUT)

        title, description = data["title"], data["description"]
        thumb = None
        if not IS_SHORT:
            try:
                thumb = make_thumbnail(data["scenes"][0], title, os.path.join(WORK, "thumbnail.jpg"))
            except Exception as e:  # noqa: BLE001
                print(f"تعذر إنشاء الصورة المصغّرة: {e}")

        if os.environ.get("DRY_RUN", "").lower() == "true":
            print(f"تم إنشاء {OUTPUT} بنجاح (وضع التجربة، بدون رفع).")
            return
        upload_to_youtube(title, description, thumb)
        with open("history.txt", "a", encoding="utf-8") as f:
            f.write(f"Title: {title}\nDescription: {description}\n---\n")
    finally:
        if not os.environ.get("KEEP_WORK"):
            shutil.rmtree(WORK, ignore_errors=True)


if __name__ == "__main__":
    main()
