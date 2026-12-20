import ast
import json
from pathlib import Path

p = Path("main.py")
lines = p.read_text(encoding="utf-8").splitlines(keepends=True)


def replace_fn(src_lines, name, new_code):
    t = ast.parse("".join(src_lines))
    node = next(
        (n for n in t.body if isinstance(n, ast.FunctionDef) and n.name == name),
        None,
    )
    if node is None:
        raise RuntimeError(f"لم يُعثر على الدالة {name}")
    return src_lines[: node.lineno - 1] + new_code + src_lines[node.end_lineno :]


new_fetch = [
    "def fetch_ai_image(prompt, out_path, seed, biome='desert'):\n",
    "    safe_queries = {\n",
    '        "desert": "desert sand dunes aerial",\n',
    '        "sea": "calm ocean waves aerial",\n',
    '        "mountains": "mountains clouds landscape",\n',
    '        "mosque_night": "mosque dome architecture night",\n',
    '        "cave": "rock cave sunlight nature",\n',
    '        "dawn": "golden sunrise sky clouds",\n',
    "    }\n",
    "    banned_tags = {\n",
    '        "person", "people", "man", "men", "woman", "women", "human",\n',
    '        "face", "faces", "walk", "walking", "runner", "running",\n',
    '        "silhouette", "crowd", "child", "children", "boy", "girl",\n',
    '        "portrait", "couple", "family", "traveler", "hiker", "hand", "hands"\n',
    "    }\n",
    '    pb_key = os.environ.get("PIXABAY_API_KEY", "").strip()\n',
    "    if pb_key and seed % 2 == 0:\n",
    "        try:\n",
    '            q = safe_queries.get(biome, "desert sand dunes aerial")\n',
    '            pb_url = "https://" + "pixabay.com" + "/api/videos/"\n',
    '            r = requests.get(pb_url, params={"key": pb_key, "q": q, "safesearch": "true", "per_page": 10}, timeout=20)\n',
    "            if r.status_code == 200:\n",
    '                for hit in (r.json().get("hits") or []):\n',
    '                    tags_raw = str(hit.get("tags") or "").lower()\n',
    '                    words = {w.strip() for part in tags_raw.split(",") for w in part.split()}\n',
    "                    if words & banned_tags:\n",
    "                        continue\n",
    '                    vids = hit.get("videos") or {}\n',
    '                    chosen = vids.get("medium") or vids.get("large") or vids.get("small") or {}\n',
    '                    vlink = chosen.get("url")\n',
    "                    if vlink:\n",
    '                        raw_mp4 = out_path + ".mp4"\n',
    "                        with requests.get(vlink, stream=True, timeout=60) as vr:\n",
    "                            if vr.status_code == 200:\n",
    '                                with open(raw_mp4, "wb") as f:\n',
    "                                    for ch in vr.iter_content(65536):\n",
    "                                        f.write(ch)\n",
    "                                if os.path.exists(raw_mp4) and os.path.getsize(raw_mp4) > 20000:\n",
    "                                    return raw_mp4\n",
    "        except Exception:\n",
    "            pass\n",
    '    full_prompt = f"{prompt}, empty uninhabited landscape, strictly no people, no human figure, no silhouette, no body, no faces, no text, cinematic lighting, highly detailed"\n',
    '    account_id = os.environ.get("CF_ACCOUNT_ID", "").strip()\n',
    '    api_token = os.environ.get("CF_API_TOKEN", "").strip()\n',
    "    if account_id and api_token:\n",
    '        cf_url = "https://" + "api." + "cloudflare.com" + f"/client/v4/accounts/{account_id}/ai/run/@cf/black-forest-labs/flux-1-schnell"\n',
    '        headers = {"Authorization": f"Bearer {api_token}"}\n',
    '        payload = {"prompt": full_prompt, "steps": 4}\n',
    "        for _ in range(2):\n",
    "            try:\n",
    "                res = requests.post(cf_url, headers=headers, json=payload, timeout=60)\n",
    "                if res.status_code == 200:\n",
    '                    b64 = (res.json().get("result") or {}).get("image")\n',
    "                    if b64:\n",
    "                        im = Image.open(BytesIO(base64.b64decode(b64))).convert('RGB')\n",
    "                        ImageOps.fit(im, (WIDTH, HEIGHT), Image.Resampling.LANCZOS).save(out_path, quality=95)\n",
    "                        return out_path\n",
    "            except Exception:\n",
    "                pass\n",
    "            time.sleep(2)\n",
    '    url = "https://" + "image." + "pollinations.ai" + f"/prompt/{quote(full_prompt)}?width={WIDTH}&height={HEIGHT}&nologo=true&seed={seed}"\n',
    "    for _ in range(3):\n",
    "        try:\n",
    "            res = requests.get(url, timeout=90)\n",
    "            if res.status_code == 200 and len(res.content) > 5000:\n",
    "                im = Image.open(BytesIO(res.content)).convert('RGB')\n",
    "                ImageOps.fit(im, (WIDTH, HEIGHT), Image.Resampling.LANCZOS).save(out_path, quality=95)\n",
    "                return out_path\n",
    "        except Exception:\n",
    "            pass\n",
    "        time.sleep(3)\n",
    "    return False\n",
]

lines = replace_fn(lines, "fetch_ai_image", new_fetch)

quran_block = """
DEFAULT_SURAHS = [
    (32, "سورة السجدة", 415, 417),
    (55, "سورة الرحمن", 531, 534),
    (56, "سورة الواقعة", 534, 537),
    (67, "سورة الملك", 562, 564),
    (73, "سورة المزمل", 574, 575),
    (76, "سورة الإنسان", 578, 580),
]

if os.path.exists("surahs.json"):
    with open("surahs.json", "r", encoding="utf-8") as _sf:
        MEDIUM_SURAHS = [tuple(item) for item in json.load(_sf)]
else:
    MEDIUM_SURAHS = DEFAULT_SURAHS

def pick_reciter_and_riwaya(surah_num):
    run_num = int(os.environ.get("GITHUB_RUN_NUMBER", "0"))
    api_url = "https://" + "mp3quran.net" + "/api/v3/reciters"
    data = requests.get(api_url, params={"language": "ar"}, timeout=30).json()
    target_riwayat = [
        "ورش عن نافع",
        "قالون عن نافع",
        "حفص عن عاصم",
        "شعبة عن عاصم",
        "الدوري عن أبي عمرو",
        "السوسي عن أبي عمرو",
        "خلف عن حمزة",
        "ابن كثير",
    ]
    buckets = {r: [] for r in target_riwayat}
    for reciter in data.get("reciters", []):
        r_name = reciter.get("name", "").strip()
        for moshaf in reciter.get("moshaf", []):
            m_name = str(moshaf.get("name", ""))
            surahs = {int(x) for x in str(moshaf.get("surah_list", "")).split(",") if x.strip().isdigit()}
            server = str(moshaf.get("server", "")).strip()
            if surah_num not in surahs or not server:
                continue
            for key in target_riwayat:
                if key in m_name:
                    buckets[key].append({
                        "reciter": r_name,
                        "riwaya": m_name.strip(),
                        "audio_url": f"{server.rstrip('/')}/{surah_num:03d}.mp3",
                    })
                    break
    available = [k for k in target_riwayat if buckets[k]]
    chosen_riwaya = available[run_num % len(available)]
    pool = buckets[chosen_riwaya]
    return pool[(run_num // len(available)) % len(pool)]

def build_quran_surah_video():
    run_num = int(os.environ.get("GITHUB_RUN_NUMBER", "0"))
    surah_num, surah_name, p_start, p_end = MEDIUM_SURAHS[run_num % len(MEDIUM_SURAHS)]
    pick = pick_reciter_and_riwaya(surah_num)
    audio_path = os.path.join(WORK, "surah.mp3")
    with requests.get(pick["audio_url"], stream=True, timeout=120) as r:
        r.raise_for_status()
        with open(audio_path, "wb") as f:
            for ch in r.iter_content(65536):
                f.write(ch)
    total_dur = media_duration(audio_path)
    pages = list(range(p_start, p_end + 1))
    per_page = total_dur / max(1, len(pages))
    banner = render_text_box(
        f"{surah_name} | {pick['reciter']} ({pick['riwaya']})",
        int(WIDTH * 0.88), 38, max_lines=1, min_font=24, bg=(12, 24, 18, 210)
    )
    seg_files = []
    for idx, pg in enumerate(pages):
        pg_url = "https://" + "cdn.islamic.network" + f"/quran/images/high-resolution/page-{pg:03d}.png"
        bg = Image.new("RGB", (WIDTH, HEIGHT), (18, 28, 24))
        try:
            pr = requests.get(pg_url, timeout=45)
            if pr.status_code == 200 and len(pr.content) > 5000:
                page_im = Image.open(BytesIO(pr.content)).convert("RGBA")
                page_im.thumbnail((int(WIDTH * 0.86), int(HEIGHT * 0.80)), Image.Resampling.LANCZOS)
                bg_rgba = bg.convert("RGBA")
                px = (WIDTH - page_im.width) // 2
                py_pos = (HEIGHT - page_im.height) // 2 + 24
                bg_rgba.alpha_composite(page_im, (px, py_pos))
                bg = bg_rgba.convert("RGB")
        except Exception:
            pass
        bg_rgba = bg.convert("RGBA")
        bx = (WIDTH - banner.width) // 2
        bg_rgba.alpha_composite(banner, (bx, 24))
        frame_path = os.path.join(WORK, f"qpage_{idx:02d}.png")
        bg_rgba.convert("RGB").save(frame_path)
        seg_path = os.path.join(WORK, f"qseg_{idx:02d}.mp4")
        subprocess.run([
            "ffmpeg", "-y", "-loop", "1", "-i", frame_path,
            "-t", f"{per_page:.3f}", "-r", "30",
            "-c:v", "libx264", "-pix_fmt", "yuv420p",
            "-vf", f"scale={WIDTH}:{HEIGHT}", seg_path,
        ], check=True)
        seg_files.append(seg_path)
    concat_txt = os.path.join(WORK, "qconcat.txt")
    with open(concat_txt, "w", encoding="utf-8") as cf:
        for sf in seg_files:
            cf.write(f"file '{sf}'\\n")
    out_video = "final_output.mp4"
    subprocess.run([
        "ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", concat_txt,
        "-i", audio_path, "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
        "-shortest", out_video,
    ], check=True)
    return out_video
"""

p.write_text("".join(lines) + "\n" + quran_block.lstrip(), encoding="utf-8")
