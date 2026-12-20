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
import base64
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
