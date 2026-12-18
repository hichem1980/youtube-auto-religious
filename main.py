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
from requests.utils import quote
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
media_credits = []
commons_video_count = 0
archive_video_count = 0
fal_image_count = 0
commons_image_count = 0
pollinations_image_count = 0
width, height = (1080, 1920) if VIDEO_TYPE == "short" else (1920, 1080)

COMMONS_API_URL = "https://commons.wikimedia.org/w/api.php"
ARCHIVE_SEARCH_URL = "https://archive.org/advancedsearch.php"
ARCHIVE_METADATA_URL = "https://archive.org/metadata/"
COMMONS_HEADERS = {
    "User-Agent": "YouTubeAutoReligious/1.0 (https://github.com/hichem1980/youtube-auto-religious)"
}
VIDEO_EXTENSIONS = {".mp4", ".webm", ".ogv", ".ogg", ".mov", ".mkv"}
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}
ARABIC_FONTS = {}
FAL_MODEL_URL = "https://queue.fal.run/fal-ai/flux/schnell"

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

def download_archive_video(query, filename_prefix):
    try:
        search_terms = re.findall(r"[A-Za-z0-9]+", query)[:8]
        if not search_terms:
            return None
        title_query = " OR ".join(f'"{term}"' for term in search_terms)
        search = requests.get(
            ARCHIVE_SEARCH_URL,
            params={
                "q": f"title:({title_query}) AND mediatype:movies",
                "fl[]": ["identifier", "title", "creator", "licenseurl"],
                "rows": 8,
                "output": "json",
            },
            timeout=30,
            headers=COMMONS_HEADERS,
        )
        search.raise_for_status()
        docs = search.json().get("response", {}).get("docs", [])
        for item in docs:
            identifier = item.get("identifier")
            if not identifier:
                continue
            metadata_response = requests.get(
                f"{ARCHIVE_METADATA_URL}{quote(identifier, safe='')}",
                timeout=30,
                headers=COMMONS_HEADERS,
            )
            metadata_response.raise_for_status()
            metadata = metadata_response.json()
            license_url = str(
                metadata.get("metadata", {}).get("licenseurl")
                or item.get("licenseurl", "")
            ).lower()
            if not any(
                license_name in license_url
                for license_name in (
                    "creativecommons.org/publicdomain/zero/",
                    "creativecommons.org/licenses/by/",
                    "creativecommons.org/licenses/by-sa/",
                    "creativecommons.org/publicdomain/mark/",
                )
            ):
                continue

            files = metadata.get("files", [])
            candidates = [
                file_info
                for file_info in files
                if os.path.splitext(file_info.get("name", ""))[1].lower()
                in VIDEO_EXTENSIONS
                and 0 < int(file_info.get("size", 0) or 0) <= 250 * 1024 * 1024
            ]
            if not candidates:
                continue
            selected = max(
                candidates,
                key=lambda file_info: (
                    os.path.splitext(file_info["name"])[1].lower() == ".mp4",
                    int(file_info.get("size", 0) or 0),
                ),
            )
            extension = os.path.splitext(selected["name"])[1].lower()
            filename = f"{filename_prefix}{extension}"
            video_url = (
                f"https://archive.org/download/{quote(identifier, safe='')}/"
                f"{quote(selected['name'], safe='/')}"
            )
            with requests.get(
                video_url, stream=True, timeout=(15, 120), headers=COMMONS_HEADERS
            ) as response:
                response.raise_for_status()
                with open(filename, "wb") as handler:
                    for chunk in response.iter_content(chunk_size=1024 * 1024):
                        if chunk:
                            handler.write(chunk)
            if os.path.getsize(filename) == 0:
                continue

            title = item.get("title", identifier)
            author = item.get("creator", "Unknown author")
            credit = (
                f"{title} — {author}, {license_url}; "
                f"https://archive.org/details/{quote(identifier, safe='')}"
            )
            print(f"استخدام فيديو Internet Archive: {title}")
            return filename, credit
    except (requests.RequestException, ValueError, KeyError, TypeError):
        print("تعذر جلب فيديو من Internet Archive.")
    return None

def download_commons_image(query, fallback_query, filename):
    try:
        for search_query in dict.fromkeys((query, fallback_query)):
            response = requests.get(
                COMMONS_API_URL,
                params={
                    "action": "query",
                    "format": "json",
                    "generator": "search",
                    "gsrsearch": f"filetype:bitmap {search_query}",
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
                continue
            candidates = []
            for page in api_data.get("query", {}).get("pages", {}).values():
                image_info = (page.get("imageinfo") or [{}])[0]
                url = image_info.get("url", "")
                extension = os.path.splitext(urlsplit(url).path)[1].lower()
                if (
                    extension in IMAGE_EXTENSIONS
                    and image_info.get("size", 0) <= 30 * 1024 * 1024
                ):
                    candidates.append(
                        (
                            image_info.get("width", 0) * image_info.get("height", 0),
                            url,
                            page,
                            image_info,
                        )
                    )
            if not candidates:
                continue
            _, image_url, page, image_info = max(candidates, key=lambda candidate: candidate[0])
            with requests.get(
                image_url, stream=True, timeout=(15, 60), headers=COMMONS_HEADERS
            ) as image_response:
                image_response.raise_for_status()
                with open(filename, "wb") as handler:
                    for chunk in image_response.iter_content(chunk_size=512 * 1024):
                        if chunk:
                            handler.write(chunk)
            with Image.open(filename) as image:
                image.verify()
            metadata = image_info.get("extmetadata", {})

            def metadata_value(key):
                value = metadata.get(key, {}).get("value", "")
                return html.unescape(re.sub(r"<[^>]*>", "", value)).strip()

            title = page.get("title", "Wikimedia Commons image")
            author = metadata_value("Artist") or metadata_value("Credit") or "Unknown author"
            license_name = metadata_value("LicenseShortName") or "See Commons source"
            source_url = image_info.get("descriptionurl", "")
            credit = f"{title} — {author}, {license_name}; {source_url}"
            print(f"استخدام صورة Wikimedia Commons: {title}")
            return credit
    except (requests.RequestException, ValueError, KeyError, OSError):
        print("تعذر جلب صورة من Wikimedia Commons.")
    return None

def download_fal_image(prompt, filename):
    api_key = os.environ.get("FAL_KEY")
    if not api_key:
        return False

    headers = {"Authorization": f"Key {api_key}"}
    try:
        response = requests.post(
            FAL_MODEL_URL,
            headers=headers,
            json={
                "prompt": prompt,
                "image_size": "portrait_16_9" if VIDEO_TYPE == "short" else "landscape_16_9",
                "num_inference_steps": 4,
                "num_images": 1,
                "output_format": "jpeg",
                "enable_safety_checker": True,
            },
            timeout=30,
        )
        response.raise_for_status()
        job = response.json()
        status_url = job.get("status_url")
        result_url = job.get("response_url")
        if not status_url or not result_url:
            print("استجابة fal.ai لا تحتوي على روابط حالة ونتيجة صالحة.")
            return False

        deadline = time.monotonic() + 300
        while time.monotonic() < deadline:
            status_response = requests.get(
                status_url, headers=headers, params={"logs": "1"}, timeout=30
            )
            status_response.raise_for_status()
            status = status_response.json().get("status")
            if status == "COMPLETED":
                break
            if status in ("FAILED", "CANCELLED"):
                print(f"فشل توليد صورة fal.ai: {status}")
                return False
            time.sleep(2)
        else:
            print("انتهت مهلة انتظار توليد صورة fal.ai.")
            return False

        result_response = requests.get(result_url, headers=headers, timeout=30)
        result_response.raise_for_status()
        image_url = result_response.json().get("images", [{}])[0].get("url")
        if not image_url:
            print("لم يُرجع fal.ai رابطاً للصورة.")
            return False

        with requests.get(image_url, stream=True, timeout=(15, 60)) as image_response:
            image_response.raise_for_status()
            with open(filename, "wb") as handler:
                for chunk in image_response.iter_content(chunk_size=512 * 1024):
                    if chunk:
                        handler.write(chunk)
        with Image.open(filename) as image:
            image.verify()
        print("تم توليد صورة المشهد عبر FLUX من fal.ai.")
        return True
    except (requests.RequestException, ValueError, KeyError, TypeError, OSError) as error:
        print(f"تعذر توليد صورة عبر fal.ai؛ سيتم تجربة المصادر المجانية: {error}")
        return False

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
    shaped_text = arabic_reshaper.reshape(text)
    return get_display(shaped_text, base_dir="R")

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
    media_video = commons_video
    if media_video is None:
        media_video = download_archive_video(
            commons_query or commons_fallback_query, raw_video_prefix
        )
    scene_visual = None
    if media_video:
        raw_video_file, media_credit = media_video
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
            if commons_video:
                commons_video_count += 1
            else:
                archive_video_count += 1
            if media_credit not in media_credits:
                media_credits.append(media_credit)
        except Exception:
            print("تعذرت معالجة الفيديو؛ سيتم تجربة الصور المجانية.")

    if scene_visual is None:
        image_ready = download_fal_image(scene["image_prompt"], raw_image_file)
        if image_ready:
            try:
                with Image.open(raw_image_file) as im:
                    im = im.convert("RGB")
                    w, h = im.size
                    cropped = im.crop(
                        (int(w * 0.04), int(h * 0.04), int(w * 0.96), int(h * 0.92))
                    )
                    resized = cropped.resize((width, height), Image.Resampling.LANCZOS)
                    resized.save(clean_image_file)
            except OSError:
                print("تعذرت معالجة صورة fal.ai؛ سيتم تجربة المصادر المجانية.")
                image_ready = False
            else:
                fal_image_count += 1

        if not image_ready:
            image_credit = download_commons_image(
                commons_query, commons_fallback_query, raw_image_file
            )
            if image_credit:
                try:
                    with Image.open(raw_image_file) as im:
                        im = im.convert("RGB")
                        w, h = im.size
                        cropped = im.crop(
                            (int(w * 0.04), int(h * 0.04), int(w * 0.96), int(h * 0.92))
                        )
                        resized = cropped.resize((width, height), Image.Resampling.LANCZOS)
                        resized.save(clean_image_file)
                    commons_image_count += 1
                    if image_credit not in media_credits:
                        media_credits.append(image_credit)
                    image_ready = True
                except OSError:
                    image_ready = False

        if not image_ready:
            img_prompt = quote(scene["image_prompt"])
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

if not (
    commons_video_count
    or archive_video_count
    or fal_image_count
    or commons_image_count
    or pollinations_image_count
):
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
        f"المصادر: {commons_video_count} فيديو Commons، "
        f"{archive_video_count} فيديو Internet Archive، "
        f"{fal_image_count} صورة FLUX، "
        f"{commons_image_count} صورة Commons، "
        f"{pollinations_image_count} صورة Pollinations."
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
if media_credits:
    data["description"] = (
        data["description"]
        + "\n\n"
        + "مصادر الوسائط وتراخيصها:\n"
        + "\n".join(f"- {credit}" for credit in media_credits)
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
