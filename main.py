import os
import sys
import json
import time
import asyncio
import requests
import edge_tts
from gtts import gTTS
from PIL import Image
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
      "video_query": "2-5 English words for a Pixabay video search, e.g. desert night stars or mosque sunrise",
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
width, height = (1080, 1920) if VIDEO_TYPE == "short" else (1920, 1080)

def download_pixabay_video(query, filename):
    api_key = os.environ.get("PIXABAY_API_KEY")
    if not api_key or not query:
        return False

    try:
        response = requests.get(
            "https://pixabay.com/api/videos/",
            params={
                "key": api_key,
                "q": query,
                "per_page": 10,
                "safesearch": "true",
            },
            timeout=30,
        )
        response.raise_for_status()
        hits = response.json().get("hits", [])

        candidates = []
        for hit in hits:
            for quality in ("large", "medium"):
                video = hit.get("videos", {}).get(quality)
                if video and max(video.get("width", 0), video.get("height", 0)) >= 720:
                    candidates.append(video)
        if not candidates:
            return False

        video = max(
            candidates,
            key=lambda item: item.get("width", 0) * item.get("height", 0),
        )
        video_response = requests.get(video["url"], timeout=60)
        video_response.raise_for_status()
        with open(filename, "wb") as handler:
            handler.write(video_response.content)
        return os.path.getsize(filename) > 0
    except (requests.RequestException, ValueError, KeyError):
        print("تعذر تحميل فيديو من Pixabay؛ سيتم استخدام الصورة الاحتياطية.")
        return False

for i, scene in enumerate(data["scenes"]):
    audio_file = f"audio_{i}.mp3"
    raw_video_file = f"raw_video_{i}.mp4"
    raw_image_file = f"raw_image_{i}.jpg"
    clean_image_file = f"image_{i}.jpg"
    
    asyncio.run(generate_audio_with_fallback(scene["narration"], audio_file))

    audio_clip = AudioFileClip(audio_file)
    dur = audio_clip.duration + 0.2

    video_clip = None
    video_query = str(scene.get("video_query", "")).strip()
    if download_pixabay_video(video_query, raw_video_file):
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
            video_clip = fitted_clip.set_duration(dur).set_audio(audio_clip)
        except Exception:
            print("تعذرت معالجة فيديو Pixabay؛ سيتم استخدام الصورة الاحتياطية.")

    if video_clip is None:
        img_prompt = requests.utils.quote(scene["image_prompt"])
        img_url = f"https://image.pollinations.ai/prompt/{img_prompt}?width={width}&height={height}&nologo=true"

        try:
            res = requests.get(img_url, timeout=30)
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
            else:
                raise requests.RequestException("فشل تحميل الصورة")
        except (requests.RequestException, OSError):
            print("تعذر تحميل الصورة الاحتياطية؛ سيتم استخدام خلفية بسيطة.")
            Image.new("RGB", (width, height), color=(20, 35, 30)).save(clean_image_file)

        base_clip = ImageClip(clean_image_file).set_duration(dur)
        if i % 2 == 0:
            zoomed_clip = base_clip.resize(lambda t: 1.0 + 0.12 * (t / dur))
        else:
            zoomed_clip = base_clip.resize(lambda t: 1.12 - 0.12 * (t / dur))
        moving_clip = CompositeVideoClip(
            [zoomed_clip.set_position("center")], size=(width, height)
        ).set_duration(dur)
        video_clip = moving_clip.set_audio(audio_clip)

    clips.append(video_clip)

final_video = concatenate_videoclips(clips, method="compose")
output_filename = "final_output.mp4"
final_video.write_videofile(output_filename, fps=24, codec="libx264", audio_codec="aac")

creds = Credentials(
    None,
    refresh_token=os.environ["YT_REFRESH_TOKEN"],
    token_uri="https://oauth2.googleapis.com/token",
    client_id=os.environ["YT_CLIENT_ID"],
    client_secret=os.environ["YT_CLIENT_SECRET"]
)

youtube = build("youtube", "v3", credentials=creds)

title = data["title"]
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
