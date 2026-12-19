import numpy as np
from PIL import Image, ImageDraw
from io import BytesIO
import os
import sys
import json
import time
import asyncio
import requests
import edge_tts
from google import genai
from moviepy.editor import ImageClip, AudioFileClip, concatenate_videoclips
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

VIDEO_TYPE = sys.argv[1] if len(sys.argv) > 1 else "short"

client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])

duration_prompt = "60 ثانية مقسمة إلى 5 مشاهد" if VIDEO_TYPE == "short" else "3 دقائق مقسمة إلى 12 مشهداً"
prompt = f"""
أنت صانع محتوى ديني إسلامي موثوق. اكتب سيناريو لفيديو مدته {duration_prompt} حول قصة من السيرة النبوية، أو قصص الأنبياء في القرآن، أو قصص من التوراة والإنجيل بشرط أن تكون موافقة تماماً للعقيدة الإسلامية الصحيحة.
أعد النتيجة بصيغة JSON فقط بهذا الهيكل الدقيق بدون أي نص إضافي:
{{
  "title": "عنوان جذاب للفيديو",
  "description": "وصف مختصر للفيديو مع هاشتاغات دينية",
  "scenes": [
    {{
      "narration": "النص الصوتي الذي سيقرأه المعلق في هذا المشهد باللغة العربية الفصحى المشكولة جزئياً لضبط النطق",
      "image_prompt": "وصف دقيق باللغة الإنجليزية لصورة طبيعية أو تاريخية أو معمارية إسلامية تعبر عن المشهد، ممنوع منعاً باتاً رسم وجوه بشر أو أنبياء، ركز على الطبيعة والصحراء والمساجد والضوء، بأسلوب سينمائي واقعي 4k"
    }}
  ]
}}
"""

# قائمة النماذج الاحتياطية لتجنب خطأ الضغط 503
models_to_try = ['gemini-3.5-flash-lite', 'gemini-3.5-flash', 'gemini-2.0-flash']
response = None

for model_name in models_to_try:
    for attempt in range(3):
        try:
            print(f"جاري المحاولة باستخدام النموذج: {model_name} (محاولة {attempt+1})...")
            response = client.models.generate_content(model=model_name, contents=prompt)
            if response and response.text:
                break
        except Exception as e:
            print(f"تعذر الاتصال بالنموذج {model_name}: {e}")
            time.sleep(5)
    if response and response.text:
        break

if not response or not response.text:
    raise Exception("جميع نماذج Gemini مزدحمة حالياً، سيعاد التشغيل في الدورة القادمة.")

raw_text = response.text.replace("```json", "").replace("```", "").strip()
data = json.loads(raw_text)

async def generate_audio(text, filename):
    communicate = edge_tts.Communicate(text, "ar-EG-ShakirNeural", rate="-5%")
    await communicate.save(filename)

clips = []
width, height = (1080, 1920) if VIDEO_TYPE == "short" else (1920, 1080)

for i, scene in enumerate(data["scenes"]):
    audio_file = f"audio_{i}.mp3"
    image_file = f"image_{i}.jpg"
    
    asyncio.run(generate_audio(scene["narration"], audio_file))
    
    img_prompt = requests.utils.quote(scene["image_prompt"])
    base_img_url = "https://" + "image.pollinations.ai/prompt/"
    img_url = f"{base_img_url}{img_prompt}?width={width}&height={height}&nologo=true"
    
    img = None
    try:
        resp = requests.get(img_url, timeout=30)
        if resp.status_code == 200:
            img_data = resp.content
            img = Image.open(BytesIO(img_data))
            img = img.convert("RGB")
            img.save(image_file, "JPEG")
    except Exception as e:
        print(f"تعذر تحميل أو معالجة الصورة للمشهد {i}: {e}")
        img = None

    if img is None:
        # إنشاء خلفية متدرجة بديلة بـ Pillow عند فشل التحميل أو تلف الملف
        img = Image.new("RGB", (width, height))
        draw = ImageDraw.Draw(img)
        for y in range(height):
            factor = y / height
            r = int(15 * (1 - factor) + 5 * factor)
            g = int(23 * (1 - factor) + 8 * factor)
            b = int(42 * (1 - factor) + 15 * factor)
            draw.line([(0, y), (width, y)], fill=(r, g, b))
        img.save(image_file, "JPEG")

    np_img = np.array(img)
    audio_clip = AudioFileClip(audio_file)
    img_clip = ImageClip(np_img).set_duration(audio_clip.duration)
    video_clip = img_clip.set_audio(audio_clip)
    clips.append(video_clip)

final_video = concatenate_videoclips(clips, method="compose")
output_filename = "final_output.mp4"
final_video.write_videofile(output_filename, fps=24, codec="libx264", audio_codec="aac")

token_url = "https://" + "https://googleapis.com"
creds = Credentials(
    None,
    refresh_token=os.environ["YT_REFRESH_TOKEN"],
    token_uri=token_url,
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
print("تم رفع الفيديو بنجاح!")
