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
from PIL import Image, ImageDraw, ImageFont
from google import genai
import subprocess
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
      "image_prompt": "Precise English description matching the specific event and location, strictly no human faces or prophets, cinematic 4k style, nature, architecture, desert, mosques, light",
      "biome": "desert",
      "mood": "calm"
    }}
  ]
}}
ملاحظة هامة: حقل "biome" يجب أن يكون إحدى القيم التالية حصراً لكل مشهد: desert, sea, mountains, mosque_night, cave, dawn. وحقل "mood" يجب أن يكون إحدى القيم التالية حصراً لكل مشهد: calm, awe, tension, hope, mercy. مع الالتزام التام بعدم وجود أي وجوه بشرية أو أنبياء.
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
pollinations_image_count = 0
width, height = (1080, 1920) if VIDEO_TYPE == "short" else (1920, 1080)

ARABIC_FONTS = {}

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
    return f"\u202B{text}\u202C"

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

def render_parallax_scene(biome, mood, width, height, duration, output_path):
    fps = 24
    total_frames = int(duration * fps)
    
    if biome == "desert":
        sky_top = (20, 10, 40)
        sky_bottom = (200, 120, 50)
        sun_moon_color = (255, 220, 100)
        bg_hills_color = (140, 80, 40)
        mid_color = (180, 100, 50)
    elif biome == "sea":
        sky_top = (10, 20, 50)
        sky_bottom = (70, 130, 180)
        sun_moon_color = (240, 240, 200)
        bg_hills_color = (30, 60, 90)
        mid_color = (40, 90, 140)
    elif biome == "mountains":
        sky_top = (15, 20, 35)
        sky_bottom = (110, 130, 160)
        sun_moon_color = (250, 240, 200)
        bg_hills_color = (60, 70, 90)
        mid_color = (80, 90, 110)
    elif biome == "mosque_night":
        sky_top = (5, 5, 20)
        sky_bottom = (30, 30, 70)
        sun_moon_color = (240, 240, 220)
        bg_hills_color = (20, 20, 40)
        mid_color = (45, 45, 75)
    elif biome == "cave":
        sky_top = (5, 5, 10)
        sky_bottom = (30, 20, 15)
        sun_moon_color = (180, 200, 220)
        bg_hills_color = (15, 10, 10)
        mid_color = (35, 25, 20)
    else: # dawn
        sky_top = (30, 20, 60)
        sky_bottom = (235, 150, 100)
        sun_moon_color = (255, 240, 150)
        bg_hills_color = (90, 60, 80)
        mid_color = (140, 90, 100)

    # Adjust colors and speeds based on mood
    speed_mult = 1.0
    if mood == "calm":
        speed_mult = 0.6
        sky_top = tuple(max(0, min(255, c + 5)) for c in sky_top)
    elif mood == "awe":
        speed_mult = 0.8
        sky_top = tuple(max(0, min(255, c + 15)) for c in sky_top)
        sun_moon_color = tuple(max(0, min(255, c + 30)) for c in sun_moon_color)
    elif mood == "tension":
        speed_mult = 1.6
        sky_top = tuple(max(0, min(255, c - 10)) for c in sky_top)
        sky_bottom = tuple(max(0, min(255, c - 20)) for c in sky_bottom)
        bg_hills_color = tuple(max(0, min(255, c - 15)) for c in bg_hills_color)
    elif mood == "hope":
        speed_mult = 1.2
        sky_bottom = tuple(max(0, min(255, c + 25)) for c in sky_bottom)
        sun_moon_color = tuple(max(0, min(255, c + 25)) for c in sun_moon_color)
    elif mood == "mercy":
        speed_mult = 0.7
        sky_bottom = tuple(max(0, min(255, c + 15)) for c in sky_bottom)
        mid_color = tuple(max(0, min(255, c + 15)) for c in mid_color)
        
    cmd = [
        "ffmpeg", "-y",
        "-f", "rawvideo",
        "-vcodec", "rawvideo",
        "-s", f"{width}x{height}",
        "-pix_fmt", "rgb24",
        "-r", str(fps),
        "-i", "-",
        "-c:v", "libx264",
        "-pix_fmt", "yuv420p",
        "-r", str(fps),
        output_path
    ]
    
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    
    try:
        for f in range(total_frames):
            img = Image.new("RGB", (width, height))
            draw = ImageDraw.Draw(img)
            
            # Layer 1: Gradient sky and stars/glow
            for y in range(height):
                r = int(sky_top[0] + (sky_bottom[0] - sky_top[0]) * (y / height))
                g = int(sky_top[1] + (sky_bottom[1] - sky_top[1]) * (y / height))
                b = int(sky_top[2] + (sky_bottom[2] - sky_top[2]) * (y / height))
                draw.line([(0, y), (width, y)], fill=(r, g, b))
                
            np.random.seed(42)
            star_offset = int((f * 0.1 * speed_mult) % width)
            for _ in range(50):
                sx = (np.random.randint(0, width) - star_offset) % width
                sy = np.random.randint(0, int(height * 0.6))
                brightness = int(150 + 100 * np.sin(f * 0.1 + sx))
                draw.point((sx, sy), fill=(brightness, brightness, brightness))
                
            # Layer 2: Moon or sun with light rays
            obj_x = int(width * 0.75 - (f * 0.2) % (width * 0.1))
            obj_y = int(height * 0.25)
            obj_r = int(min(width, height) * 0.08)
            draw.ellipse([obj_x - obj_r, obj_y - obj_r, obj_x + obj_r, obj_y + obj_r], fill=sun_moon_color)
            
            # Layer 3: Distant mountains or sand dunes
            l3_offset = int((f * 0.5 * speed_mult) % width)
            pts = [(0, int(height * 0.65))]
            for x in range(0, width + 100, 50):
                hx = (x - l3_offset)
                hy = int(height * 0.55 + 40 * np.sin(x * 0.01 + 1))
                pts.append((hx, hy))
            pts.extend([(width, height), (0, height)])
            draw.polygon(pts, fill=bg_hills_color)
            
            # Layer 4: Middle layer according to biome
            l4_offset = int((f * 1.0 * speed_mult) % width)
            pts4 = [(0, int(height * 0.8))]
            if biome == "sea":
                for x in range(0, width + 100, 30):
                    wx = (x - l4_offset)
                    wy = int(height * 0.75 + 25 * np.sin(x * 0.03 + f * 0.2))
                    pts4.append((wx, wy))
            elif biome == "mosque_night":
                for x in range(0, width + 150, 80):
                    mx = (x - l4_offset)
                    my = int(height * 0.68)
                    draw.rectangle([mx, my, mx + 40, height], fill=mid_color)
                    draw.arc([mx - 10, my - 20, mx + 50, my + 20], 0, 180, fill=mid_color, width=5)
            elif biome == "cave":
                draw.rectangle([0, 0, width, height], outline=(10, 5, 5), width=40)
            else:
                for x in range(0, width + 100, 40):
                    mx = (x - l4_offset)
                    my = int(height * 0.7 + 30 * np.cos(x * 0.02))
                    pts4.append((mx, my))
            pts4.extend([(width, height), (0, height)])
            if biome != "cave":
                draw.polygon(pts4, fill=mid_color)
                
            # Layer 5: Weather and atmospheric particles based on biome and mood
            np.random.seed(100 + f)
            particle_count = 30 if mood != "tension" else 60
            particle_speed = 2.5 * speed_mult
            if mood == "tension":
                particle_speed *= 1.8
            
            for _ in range(particle_count):
                px = int((np.random.randint(0, width) - f * particle_speed) % width)
                py = int(height * 0.4 + np.random.randint(0, int(height * 0.6)))
                pr = np.random.randint(2, 6)
                
                if biome == "desert":
                    p_color = (230, 200, 140) if mood != "tension" else (180, 120, 80)
                elif biome == "sea":
                    p_color = (150, 200, 255) if mood != "tension" else (100, 150, 200)
                elif biome == "mountains":
                    p_color = (200, 210, 230)
                elif biome == "mosque_night":
                    p_color = (255, 240, 180) if mood in ["hope", "mercy", "awe"] else (180, 180, 200)
                elif biome == "cave":
                    p_color = (180, 220, 200) if mood == "hope" else (120, 140, 150)
                else: # dawn
                    p_color = (255, 220, 180)
                    
                draw.ellipse([px - pr, py - pr, px + pr, py + pr], fill=p_color)
                
            if biome in ["sea", "mosque_night", "dawn"]:
                arr = np.array(img)
                half_h = height // 2
                for dst_y in range(half_h, height):
                    src_y = 2 * half_h - dst_y
                    if src_y < 0:
                        src_y = 0
                    if src_y >= half_h:
                        src_y = half_h - 1
                    x_indices = np.arange(width)
                    wave = (4.0 * np.sin(dst_y * 0.08 + f * 0.15 + x_indices * 0.02)).astype(int)
                    src_x = np.clip(x_indices + wave, 0, width - 1)
                    arr[dst_y, :, :] = arr[src_y, src_x, :]
                img = Image.fromarray(arr)
                
            proc.stdin.write(img.tobytes())
            
        proc.stdin.close()
        proc.wait()
        if proc.returncode != 0:
            raise Exception(f"FFmpeg rawvideo failed with exit code {proc.returncode}")
    except Exception as e:
        if proc.stdin:
            try:
                proc.stdin.close()
            except:
                pass
        if proc.poll() is None:
            proc.terminate()
        raise e

for i, scene in enumerate(data["scenes"]):
    audio_file = f"audio_{i}.mp3"
    raw_image_file = f"raw_image_{i}.jpg"
    clean_image_file = f"image_{i}.jpg"
    raw_video_file = f"scene_video_{i}.mp4"
    
    asyncio.run(generate_audio_with_fallback(scene["narration"], audio_file))

    audio_clip = AudioFileClip(audio_file)
    dur = audio_clip.duration + 0.3

    biome = scene.get("biome", "desert")
    mood = scene.get("mood", "calm")
    rendered_parallax = False
    try:
        render_parallax_scene(biome, mood, width, height, dur, raw_video_file)
        rendered_parallax = True
    except Exception as e:
        print(f"تعذر توليد مشهد 2D Parallax للمشهد {i}: {e}. استخدام الصورة السابقة كخطة بديلة.")
        img_prompt = quote(scene.get("image_prompt", "Islamic historical landscape architecture, cinematic 4k"))
        img_url = f"https://image.pollinations.ai/prompt/{img_prompt}?width={width}&height={height}&nologo=true"
        try:
            res = requests.get(img_url, timeout=30)
            if res.status_code == 200 and len(res.content) > 1000:
                with open(raw_image_file, "wb") as handler:
                    handler.write(res.content)
                with Image.open(raw_image_file) as im:
                    im = im.convert("RGB")
                    w, h = im.size
                    cropped = im.crop((int(w * 0.06), int(h * 0.06), int(w * 0.94), int(h * 0.94)))
                    resized = cropped.resize((width, height), Image.Resampling.LANCZOS)
                    resized.save(clean_image_file)
                pollinations_image_count += 1
            else:
                raise requests.RequestException("Pollinations failed")
        except Exception:
            Image.new("RGB", (width, height), color=(20, 35, 30)).save(clean_image_file)

        fps = 24
        total_frames = int(dur * fps)
        x_expr = "(iw-iw/zoom)*on/max(1,d-1)" if i % 2 == 0 else "(iw-iw/zoom)*(1-on/max(1,d-1))"
        cmd = [
            "ffmpeg", "-y",
            "-loop", "1",
            "-i", clean_image_file,
            "-t", str(dur),
            "-vf", f"zoompan=z='min(zoom+0.002,1.22)':x='{x_expr}':y='(ih-ih/zoom)/2':d={total_frames}:s={width}x{height}:fps={fps},setsar=1",
            "-c:v", "libx264",
            "-pix_fmt", "yuv420p",
            "-r", str(fps),
            raw_video_file
        ]
        subprocess.run(cmd, check=True)

    scene_visual = VideoFileClip(raw_video_file).set_duration(dur)
    subtitle_layers = make_subtitle_clips(scene["narration"], audio_clip.duration)
    scene_clip = CompositeVideoClip(
        [scene_visual, *subtitle_layers], size=(width, height)
    ).set_duration(dur).set_audio(audio_clip)
    clips.append(scene_clip)

transition_duration = 0.3
transitioned_clips = [
    clip.crossfadein(transition_duration) if index else clip
    for index, clip in enumerate(clips)
]

final_video = concatenate_videoclips(
    transitioned_clips, method="compose", padding=-transition_duration
)
output_filename = "final_output.mp4"
total_duration = final_video.duration
temp_output = "temp_final_output.mp4"
final_video.write_videofile(temp_output, fps=24, codec="libx264", audio_codec="aac")

ambient_cmd = [
    "ffmpeg", "-y",
    "-i", temp_output,
    "-f", "lavfi", "-i", f"anoisesrc=color=pink:duration={total_duration}",
    "-filter_complex",
    f"[1:a]lowpass=350,bandpass=f=900:width_type=h:w=400,tremolo=f=2.5:d=0.3,volume=0.13[amb];[0:a][amb]amix=inputs=2:duration=first:normalize=0[aout]",
    "-map", "0:v",
    "-map", "[aout]",
    "-c:v", "copy",
    "-c:a", "aac",
    output_filename
]
subprocess.run(ambient_cmd, check=True)
if os.path.exists(temp_output):
    os.remove(temp_output)

title = data["title"]
description = data["description"]
with open("history.txt", "a", encoding="utf-8") as f:
    f.write(f"Title: {title}\nDescription: {description}\n---\n")

if os.environ.get("DRY_RUN", "").lower() == "true":
    print(f"تم إنشاء {output_filename} بنجاح عبر مولّد 2D Parallax وحركة FFmpeg.")
    sys.exit(0)

creds = Credentials(
    None,
    refresh_token=os.environ["YT_REFRESH_TOKEN"],
    token_uri="https://oauth2.googleapis.com/token",
    client_id=os.environ["YT_CLIENT_ID"],
    client_secret=os.environ["YT_CLIENT_SECRET"]
)

youtube = build("youtube", "v3", credentials=creds)

if VIDEO_TYPE == "short" and "#Shorts" not in title:
    title += " #Shorts"

request_body = {
    "snippet": {
        "title": title[:100],
        "description": description,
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
