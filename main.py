import os
import sys
import json
import time
import asyncio
import glob
import html
import re
import requests
import edge_tts
from gtts import gTTS
import numpy as np
import arabic_reshaper
from bidi.algorithm import get_display
from PIL import Image, ImageDraw, ImageFont
from google import genai
from moviepy.editor import (
    AudioFileClip,
    CompositeVideoClip,
    ImageClip,
    VideoFileClip,
    concatenate_videoclips,
    vfx,
)
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload
from urllib.parse import urlsplit

VIDEO_TYPE = sys.argv[1] if len(sys.argv) > 1 else "short"

client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])

duration_prompt = "55 ثانية مقسمة إلى 6 مشاهد" if VIDEO_TYPE == "short" else "3 دقائق مقسمة إلى 14 مشهداً"
prompt = f"""
أنت صانع محتوى ديني إسلامي موثوق. اكتب سيناريو لفيديو مدته {duration_prompt} حول قصة من السيرة النبوية، أو قصص الأنبياء في القرآن، أو قصص من التوراة والإنجيل بشرط أن تكون موافقة تماماً للعقيدة الإسلامية الصحيحة.
أعد النتيجة بصيغة JSON فقط بهذا الهيكل الدقيق بدون أي نص إضافي:
{{
  "title": "عنوان جذاب للفيديو",
  "description": "وصف مختصر للفيديو مع هاشتاغات دينية",
  "scenes": [
    {{
      "narration": "النص الصوتي الذي سيقرأه المعلق في هذا المشهد باللغة العربية الفصحى المشكولة جزئياً لضبط النطق",
      "video_query": "2-5 English words for searching free Wikimedia Commons video, e.g. desert sunset or mosque sunrise",
      "image_prompt": "وصف دقيق باللغة الإنجليزية لصورة طبيعية أو تاريخية أو معمارية إسلامية تعبر عن المشهد، ممنوع منعاً باتاً رسم وجوه بشر أو أنبياء، ركز على الطبيعة والصحراء والمساجد والضوء، بأسلوب سينمائي واقعي 4k"
    }}
  ]
}}
"""

models_to_try = ['gemini-3.5-flash', 'gemini-3.5-flash-lite', 'gemini-2.0-flash']
response = None

for model_name in models_to_try:
    for attempt in range(3):
        try:
            response = client.models.generate_content(model=model_name, contents=prompt)
            if response and response.text:
                break
        except Exception:
            time.sleep(5)
    if response and response.text:
        break

if not response or not response.text:
    raise Exception("جميع نماذج Gemini مزدحمة حالياً.")

raw_text = response.text.replace("```json", "").replace("```", "").strip()
data = json.loads(raw_text)

async def generate_audio_with_fallback(text, filename):
    voices = ["ar-SA-HamedNeural", "ar-EG-ShakirNeural", "ar-AE-HamdanNeural"]
    for voice in voices:
        for attempt in range(2):
            try:
                communicate = edge_tts.Communicate(text, voice, rate="-5%")
                await communicate.save(filename)
                if os.path.exists(filename) and os.path.getsize(filename) > 0:
                    return
            except Exception:
                await asyncio.sleep(2)
    tts = gTTS(text=text, lang='ar', slow=False)
    tts.save(filename)

clips = []
commons_credits = []
commons_video_count = 0
pollinations_image_count = 0
width, height = (1080, 1920) if VIDEO_TYPE == "short" else (1920, 1080)

COMMONS_API_URL = "https://commons.wikimedia.org/w/api.php"
COMMONS_HEADERS = {
    "User-Agent": "YouTubeAutoReligious/1.0 (https://github.com/hichem1980/youtube-auto-religious)"
}
VIDEO_EXTENSIONS = {".mp4", ".webm", ".ogv", ".ogg", ".mov", ".mkv"}
ARABIC_FONTS = {}

def download_commons_video(query, fallback_query, filename_prefix):
    try:
        candidates = []
        for search_query in dict.fromkeys((query, fallback_query)):
            response = requests.get(
                COMMONS_API_URL,
                params={
                    "action": "query",
                    "format": "json",
                    "generator": "search",
                    "gsrsearch": f"filetype:video {search_query}",
                    "gsrnamespace": 6,
                    "gsrlimit": 15,
                    "prop": "imageinfo",
                    "iiprop": "url|size|mime|extmetadata",
                },
                timeout=30,
                headers=COMMONS_HEADERS,
            )
            response.raise_for_status()
            api_data = response.json()
            if "error" in api_data:
                error_code = api_data["error"].get("code", "unknown")
                print(f"Wikimedia Commons API error: {error_code}")
                continue
            pages = api_data.get("query", {}).get("pages", {})
            for page in pages.values():
                image_info = (page.get("imageinfo") or [{}])[0]
                url = image_info.get("url", "")
                extension = os.path.splitext(urlsplit(url).path)[1].lower()
                if (
                    extension in VIDEO_EXTENSIONS
                    and image_info.get("mime", "").startswith("video/")
                    and image_info.get("size", 0) <= 250 * 1024 * 1024
                ):
                    candidates.append(
                        (
                            image_info.get("width", 0) * image_info.get("height", 0),
                            url,
                            extension,
                            page.get("title", "Wikimedia Commons video"),
                            image_info.get("descriptionurl", ""),
                            image_info.get("extmetadata", {}),
                        )
                    )
            if candidates:
                break
        if not candidates:
            print(
                f"لم يعثر Wikimedia Commons على فيديو مناسب لعبارة: {query} "
                f"أو {fallback_query}."
            )
            return None

        _, video_url, extension, title, source_url, metadata = max(
            candidates, key=lambda item: item[0]
        )
        filename = f"{filename_prefix}{extension}"
        with requests.get(
            video_url, stream=True, timeout=(15, 120), headers=COMMONS_HEADERS
        ) as video_response:
            video_response.raise_for_status()
            with open(filename, "wb") as handler:
                for chunk in video_response.iter_content(chunk_size=1024 * 1024):
                    if chunk:
                        handler.write(chunk)
        if os.path.getsize(filename) == 0:
            return None

        def metadata_value(key):
            value = metadata.get(key, {}).get("value", "")
            return html.unescape(re.sub(r"<[^>]*>", "", value)).strip()

        author = metadata_value("Artist") or metadata_value("Credit") or "Unknown author"
        license_name = metadata_value("LicenseShortName") or "See Commons source"
        license_url = metadata_value("LicenseUrl")
        credit = f"{title} — {author}, {license_name}"
        if license_url:
            credit += f" ({license_url})"
        if source_url:
            credit += f"; {source_url}"
        print(f"استخدام فيديو Commons: {title}")
        return filename, credit
    except (requests.RequestException, ValueError, KeyError):
        print("تعذر جلب فيديو من Wikimedia Commons؛ سيتم استخدام الصورة الاحتياطية.")
        return None

def get_arabic_font(size):
    if size in ARABIC_FONTS:
        return ARABIC_FONTS[size]
    font_paths = (
        glob.glob("/usr/share/fonts/**/NotoSansArabic*-Bold.ttf", recursive=True)
        + glob.glob("/usr/share/fonts/**/NotoNaskhArabic*-Bold.ttf", recursive=True)
        + ["/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"]
        + glob.glob("/usr/share/fonts/**/NotoSansArabic*-Regular.ttf", recursive=True)
        + glob.glob("/usr/share/fonts/**/NotoNaskhArabic*-Regular.ttf", recursive=True)
        + ["/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"]
    )
    for path in font_paths:
        if os.path.isfile(path):
            ARABIC_FONTS[size] = ImageFont.truetype(path, size)
            return ARABIC_FONTS[size]
    raise FileNotFoundError("لم يُعثر على خط عربي؛ ثبّت fonts-noto-core على الخادم.")

def shape_arabic(text):
    return get_display(arabic_reshaper.reshape(text))

def make_subtitle_image(text):
    text = re.sub(r"[\u064b-\u065f\u0670]", "", text)
    font = get_arabic_font(max(38, int(min(width, height) * 0.048)))
    draw = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    box_width = int(width * 0.8)
    padding_x, padding_y = 32, 22
    max_text_width = box_width - padding_x * 2

    def wrap_lines(current_font):
        lines = []
        current_line = ""
        for word in text.split():
            candidate = f"{current_line} {word}".strip()
            if current_line and draw.textbbox(
                (0, 0), shape_arabic(candidate), font=current_font
            )[2] > max_text_width:
                lines.append(current_line)
                current_line = word
            else:
                current_line = candidate
        if current_line:
            lines.append(current_line)
        return lines

    while True:
        lines = wrap_lines(font)
        if len(lines) <= 2 or font.size <= 28:
            break
        font = get_arabic_font(max(28, font.size - 2))
    if len(lines) == 1 and len(text.split()) > 3:
        words = text.split()
        midpoint = (len(words) + 1) // 2
        lines = [" ".join(words[:midpoint]), " ".join(words[midpoint:])]
    line_height = int(font.size * 1.55)
    box_height = line_height * len(lines) + padding_y * 2
    overlay = Image.new("RGBA", (box_width, box_height), (0, 0, 0, 0))
    overlay_draw = ImageDraw.Draw(overlay)
    overlay_draw.rounded_rectangle(
        (0, 0, box_width - 1, box_height - 1),
        radius=24,
        fill=(0, 0, 0, 178),
        outline=(255, 255, 255, 80),
        width=2,
    )
    for line_index, line in enumerate(lines):
        y = padding_y + line_height * line_index + line_height // 2
        overlay_draw.text(
            (box_width // 2, y),
            shape_arabic(line),
            font=font,
            fill=(255, 255, 255, 255),
            anchor="mm",
            stroke_width=2,
            stroke_fill=(0, 0, 0, 255),
        )
    return np.array(overlay)

def make_subtitle_clips(narration, audio_duration):
    words = narration.split()
    if not words:
        return []
    chunks = [" ".join(words[index:index + 7]) for index in range(0, len(words), 7)]
    subtitle_clips = []
    chunk_duration = audio_duration / len(chunks)
    for index, chunk in enumerate(chunks):
        start = index * chunk_duration
        subtitle_clips.append(
            ImageClip(make_subtitle_image(chunk), transparent=True)
            .set_start(start)
            .set_duration(chunk_duration)
            .set_position("center")
        )
    return subtitle_clips

def apply_camera_motion(clip, duration, scene_index):
    motion_type = scene_index % 3
    if motion_type == 0:
        moving_clip = clip.resize(lambda t: 1.0 + 0.10 * (t / duration))
        position = "center"
    elif motion_type == 1:
        moving_clip = clip.resize(lambda t: 1.10 - 0.10 * (t / duration))
        position = "center"
    else:
        moving_clip = clip.resize(1.12)
        position = lambda t: (
            -0.04 * width + 0.08 * width * (t / duration),
            -0.06 * height,
        )
    return CompositeVideoClip(
        [moving_clip.set_position(position)], size=(width, height)
    ).set_duration(duration)

for i, scene in enumerate(data["scenes"]):
    audio_file = f"audio_{i}.mp3"
    raw_video_prefix = f"raw_video_{i}"
    raw_image_file = f"raw_image_{i}.jpg"
    clean_image_file = f"image_{i}.jpg"
    
    asyncio.run(generate_audio_with_fallback(scene["narration"], audio_file))

    audio_clip = AudioFileClip(audio_file)
    dur = audio_clip.duration + 0.3

    commons_query = str(scene.get("video_query", "")).strip() or "desert nature sky mosque"
    commons_fallback_query = (
        "nature landscape", "desert", "sky clouds", "mosque exterior"
    )[i % 4]
    commons_video = download_commons_video(
        commons_query, commons_fallback_query, raw_video_prefix
    )
    scene_visual = None
    if commons_video:
        raw_video_file, commons_credit = commons_video
        try:
            source_clip = VideoFileClip(raw_video_file)
            if source_clip.duration < dur:
                source_clip = source_clip.fx(vfx.loop, duration=dur)
            else:
                source_clip = source_clip.subclip(0, dur)

            resized_clip = source_clip.resize(height=height)
            if resized_clip.w < width:
                resized_clip = source_clip.resize(width=width)
            fitted_clip = resized_clip.crop(
                x_center=resized_clip.w / 2,
                y_center=resized_clip.h / 2,
                width=width,
                height=height,
            )
            scene_visual = fitted_clip.set_duration(dur)
            commons_video_count += 1
            if commons_credit not in commons_credits:
                commons_credits.append(commons_credit)
        except Exception:
            print("تعذرت معالجة فيديو Commons؛ سيتم استخدام الصورة الاحتياطية.")

    if scene_visual is None:
        img_prompt = requests.utils.quote(scene["image_prompt"])
        img_url = f"https://image.pollinations.ai/prompt/{img_prompt}?width={width}&height={height}&nologo=true"
        image_status = None

        try:
            res = requests.get(img_url, timeout=30)
            image_status = res.status_code
            if res.status_code == 200 and len(res.content) > 1000:
                with open(raw_image_file, "wb") as handler:
                    handler.write(res.content)
                with Image.open(raw_image_file) as im:
                    im = im.convert("RGB")
                    w, h = im.size
                    cropped = im.crop(
                        (int(w * 0.04), int(h * 0.04), int(w * 0.96), int(h * 0.92))
                    )
                    resized = cropped.resize((width, height), Image.Resampling.LANCZOS)
                    resized.save(clean_image_file)
                pollinations_image_count += 1
            else:
                raise requests.RequestException("فشل تحميل الصورة")
        except requests.RequestException:
            print(
                f"تعذر تحميل صورة Pollinations (HTTP {image_status or 'network error'})."
            )
            Image.new("RGB", (width, height), color=(20, 35, 30)).save(clean_image_file)
        except OSError:
            print("ملف Pollinations المستلم ليس صورة صالحة؛ سيتم استخدام خلفية بسيطة.")
            Image.new("RGB", (width, height), color=(20, 35, 30)).save(clean_image_file)

        scene_visual = ImageClip(clean_image_file).set_duration(dur)

    moving_scene = apply_camera_motion(scene_visual, dur, i)
    subtitle_layers = make_subtitle_clips(scene["narration"], audio_clip.duration)
    scene_clip = CompositeVideoClip(
        [moving_scene, *subtitle_layers], size=(width, height)
    ).set_duration(dur).set_audio(audio_clip)
    clips.append(scene_clip)

if commons_video_count == 0 and pollinations_image_count == 0:
    raise RuntimeError(
        "تعذر جلب أي فيديو أو صورة؛ أُلغي الإنشاء لتجنب نشر فيديو بخلفيات فارغة."
    )

transition_duration = 0.3
transitioned_clips = [
    clip.crossfadein(transition_duration) if index else clip
    for index, clip in enumerate(clips)
]

final_video = concatenate_videoclips(
    transitioned_clips, method="compose", padding=-transition_duration
)
output_filename = "final_output.mp4"
final_video.write_videofile(output_filename, fps=24, codec="libx264", audio_codec="aac")

if os.environ.get("DRY_RUN", "").lower() == "true":
    print(
        f"تم إنشاء {output_filename} بنجاح؛ "
        f"استخدمت {commons_video_count} مقطعاً من Wikimedia Commons "
        f"و{pollinations_image_count} صورة من Pollinations."
    )
    print("تشغيل تجريبي: تم تجاوز رفع الفيديو إلى YouTube.")
    sys.exit(0)

creds = Credentials(
    None,
    refresh_token=os.environ["YT_REFRESH_TOKEN"],
    token_uri="https://oauth2.googleapis.com/token",
    client_id=os.environ["YT_CLIENT_ID"],
    client_secret=os.environ["YT_CLIENT_SECRET"]
)

youtube = build("youtube", "v3", credentials=creds)

title = data["title"]
if commons_credits:
    data["description"] = (
        data["description"]
        + "\n\n"
        + "مواد Wikimedia Commons المستخدمة:\n"
        + "\n".join(f"- {credit}" for credit in commons_credits)
    )
if VIDEO_TYPE == "short" and "#Shorts" not in title:
    title += " #Shorts"

request_body = {
    "snippet": {
        "title": title[:100],
        "description": data["description"],
        "categoryId": "27"
    },
    "status": {
        "privacyStatus": "public",
        "selfDeclaredMadeForKids": False
    }
}

media = MediaFileUpload(output_filename, chunksize=-1, resumable=True)
request = youtube.videos().insert(part="snippet,status", body=request_body, media_body=media)
request.execute()
print("تم رفع الفيديو المتحرك بنجاح!")
