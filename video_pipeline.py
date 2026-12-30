import base64
import io
import json
import logging
import math
import os
import random
import re
import shutil
import subprocess
import textwrap
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Optional

import imageio_ffmpeg
import numpy as np
import requests
from deep_translator import MyMemoryTranslator
from PIL import Image, ImageDraw, ImageFilter, ImageFont

logger = logging.getLogger("video_pipeline")

STYLE_PRESETS = {
    "cinematic": "Cinematic photorealistic 8k movie still, dramatic volumetric lighting, shallow depth of field, ultra detailed, no text, no watermark",
    "documentary": "National Geographic and Netflix historical documentary style photography, moody atmospheric lighting, hyper-realistic, 8k, no text",
    "scifi": "Futuristic cyberpunk sci-fi concept art, neon accents, Unreal Engine 5 render, cinematic composition, 8k, no text",
    "anime": "High quality anime feature film background and character art, Makoto Shinkai style lighting, vibrant colors, detailed, no text",
    "3d_animation": "Pixar and DreamWorks 3D animated movie style, soft global illumination, expressive, rich textures, 8k render, no text",
    "dark_mystery": "Dark mystery thriller atmosphere, chiaroscuro lighting, cinematic shadows, moody and suspenseful photography, no text",
    "illustration": "Modern digital editorial illustration, dramatic composition, concept art, no text",
    "3d_blender": "Photorealistic 3D engineering cutaway diorama render, Blender Eevee Next studio lighting, exploded view mechanical model, metallic materials, high precision, octane render look, 8k, no text",
    "sketch_bw": "Hand-drawn black ink line art sketch on a pure white background, minimalist stick figure / pencil-sketch look, no color, no text, no watermark",
    "none": "",
    "custom_only": "",
}


def format_srt_time(seconds: float) -> str:
    ms = int(round((seconds - int(seconds)) * 1000))
    total_sec = int(seconds)
    hrs = total_sec // 3600
    mins = (total_sec % 3600) // 60
    secs = total_sec % 60
    return f"{hrs:02d}:{mins:02d}:{secs:02d},{ms:03d}"


def format_mm_ss(seconds: float) -> str:
    mins = int(seconds) // 60
    secs = seconds % 60
    return f"{mins:02d}:{secs:05.2f}"


def translate_es_to_en(text: str) -> str:
    """Traduce el texto hablado de un timestamp al inglés para que FLUX.1 comprenda
    con precisión cada objeto, acción, lugar y emoción mencionada en ese instante."""
    clean = text.strip()
    if not clean:
        return ""
    # 1. Google Translate API directa y veloz
    try:
        from urllib.parse import quote
        url = f"https://translate.googleapis.com/translate_a/single?client=gtx&sl=es&tl=en&dt=t&q={quote(clean)}"
        resp = requests.get(
            url,
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/120.0.0.0 Safari/537.36"},
            timeout=6,
        )
        if resp.status_code == 200:
            data = resp.json()
            if data and isinstance(data, list) and data[0]:
                translated = "".join([part[0] for part in data[0] if part and part[0]]).strip()
                if translated:
                    return translated
    except Exception:
        pass

    # 2. Respaldo MyMemory
    try:
        translated = MyMemoryTranslator(source="es-ES", target="en-US").translate(clean)
        if translated and isinstance(translated, str) and "MYMEMORY WARNING" not in translated.upper():
            return translated.strip()
    except Exception:
        pass
    return clean


def analyze_reference_image(img_bytes: bytes) -> dict[str, Any]:
    """Analiza una imagen de referencia para extraer su atmósfera lumínica, contraste,
    temperatura de color y paleta cromática para guiar la generación de todas las escenas."""
    img = Image.open(io.BytesIO(img_bytes)).convert("RGB")
    small = img.resize((128, 128), Image.Resampling.BILINEAR)
    arr = np.asarray(small, dtype=np.float32) / 255.0

    r_mean, g_mean, b_mean = float(arr[:, :, 0].mean()), float(arr[:, :, 1].mean()), float(arr[:, :, 2].mean())
    luminance = 0.299 * arr[:, :, 0] + 0.587 * arr[:, :, 1] + 0.114 * arr[:, :, 2]
    lum_mean = float(luminance.mean())
    lum_std = float(luminance.std())

    max_c = arr.max(axis=2)
    min_c = arr.min(axis=2)
    sat = np.where(max_c > 1e-4, (max_c - min_c) / np.maximum(max_c, 1e-4), 0.0)
    sat_mean = float(sat.mean())

    if lum_mean < 0.28:
        lighting_en = "low-key dark atmospheric lighting, deep dramatic shadows, chiaroscuro mood"
        lighting_es = "Iluminación oscura / Low-key dramática"
    elif lum_mean > 0.68:
        lighting_en = "high-key bright luminous lighting, soft clean exposure"
        lighting_es = "Iluminación brillante / High-key clara"
    else:
        lighting_en = "balanced cinematic lighting, rich midtones"
        lighting_es = "Iluminación cinematográfica equilibrada"

    if lum_std > 0.26:
        contrast_en = "high contrast dramatic dynamic range"
        contrast_es = "Alto contraste"
    elif lum_std < 0.14:
        contrast_en = "soft muted contrast, hazy atmospheric depth"
        contrast_es = "Contraste suave / Atmosférico"
    else:
        contrast_en = "natural filmic contrast"
        contrast_es = "Contraste fílmico natural"

    if sat_mean < 0.14:
        sat_en = "monochromatic desaturated noir color palette"
        sat_es = "Paleta desaturada / Noir"
    elif sat_mean < 0.30:
        sat_en = "muted cinematic film color grading"
        sat_es = "Colores sobrios de cine"
    elif sat_mean > 0.58:
        sat_en = "vibrant hyper-saturated rich colors"
        sat_es = "Colores vibrantes de alta saturación"
    else:
        sat_en = "rich natural color harmony"
        sat_es = "Saturación cromática rica"

    warmth = r_mean - b_mean
    if warmth > 0.09:
        temp_en = "warm golden amber and sepia color cast"
        temp_es = "Tonos cálidos / Ámbar"
    elif warmth < -0.08:
        temp_en = "cool cyan and deep blue atmospheric color cast"
        temp_es = "Tonos fríos / Azulados"
    else:
        temp_en = "balanced teal and warm highlights color grading"
        temp_es = "Balance térmico neutro / Teal & Orange"

    quant = small.quantize(colors=5, method=Image.Quantize.MEDIANCUT).convert("RGB")
    q_colors = quant.getcolors() or []
    q_colors.sort(key=lambda x: x[0], reverse=True)
    hex_palette = []
    for _, rgb in q_colors[:5]:
        hex_palette.append(f"#{rgb[0]:02x}{rgb[1]:02x}{rgb[2]:02x}")

    extracted_prompt = f"{lighting_en}, {contrast_en}, {sat_en}, {temp_en}, dominant color palette ({', '.join(hex_palette[:3])})"
    summary_es = f"{lighting_es} · {contrast_es} · {sat_es} · {temp_es}"

    return {
        "extracted_prompt": extracted_prompt,
        "summary_es": summary_es,
        "palette": hex_palette,
    }


def apply_reference_color_match(
    target_img: Image.Image,
    ref_img: Image.Image,
    strength: float = 0.55,
) -> Image.Image:
    """Transfiere la atmósfera cromática e iluminación de la imagen de referencia (Reinhard color grading)
    a cada escena generada para mantener consistencia visual entre todas las imágenes del video."""
    strength = max(0.0, min(1.0, float(strength)))
    if strength <= 0.01:
        return target_img

    tgt = np.asarray(target_img.convert("RGB"), dtype=np.float32)
    ref = np.asarray(ref_img.convert("RGB").resize(target_img.size, Image.Resampling.BILINEAR), dtype=np.float32)

    matched = np.empty_like(tgt)
    for c in range(3):
        t_mean, t_std = tgt[:, :, c].mean(), max(tgt[:, :, c].std(), 1.0)
        r_mean, r_std = ref[:, :, c].mean(), max(ref[:, :, c].std(), 1.0)
        blended_std = t_std * (1.0 - 0.6 * strength) + r_std * (0.6 * strength)
        normalized = (tgt[:, :, c] - t_mean) * (blended_std / t_std) + r_mean
        matched[:, :, c] = (1.0 - strength) * tgt[:, :, c] + strength * normalized

    matched = np.clip(matched, 0, 255).astype(np.uint8)
    return Image.fromarray(matched, mode="RGB")


def _split_long_sentence_into_visual_beats(sentence: str, max_beat_chars: int = 135) -> list[str]:
    """Si una oración es larga y contiene varias ideas separadas por conectores o signos,
    la divide en pulsos visuales ('beats') de ~3.5 a 5.0s para máxima retención visual."""
    sentence = sentence.strip()
    if len(sentence) <= max_beat_chars:
        return [sentence]

    # 1. Dividir primero por punto y coma, dos puntos o conectores narrativos y de cláusula (incl. doble acción #3)
    parts = re.split(
        r"(?<=[;:])\s+|,\s+(?=pero\b|aunque\b|mientras\b|donde\b|cuando\b|sin embargo\b|hasta que\b|porque\b|ya que\b|"
        r"y\s+(?:está|se|en|además|allí|ahí|luego|después|al|con|su|sus|el|la|los|las|hace|esconde|divide|mantiene)\b|"
        r"aquí\b|allí\b|lo que\b|provocando\b|dejando\b|creando\b|formando\b)|"
        r"\s+(?=y además\b|pero al mismo tiempo\b|mientras tanto\b|así que\b|por eso\b|lo que provocó\b|lo que permitió\b|y luego\b|y después\b|hasta convertirse\b)",
        sentence,
        flags=re.IGNORECASE,
    )
    beats: list[str] = []
    current = ""
    for part in parts:
        part = part.strip()
        if not part:
            continue
        if not current:
            current = part
        elif len(current) + 2 + len(part) <= max_beat_chars:
            current = f"{current}, {part}" if not current.endswith((";", ":")) else f"{current} {part}"
        else:
            if len(current) >= 32:
                beats.append(current)
                current = part
            else:
                current = f"{current}, {part}"
    if current:
        if beats and len(current) < 30:
            beats[-1] = f"{beats[-1]} {current}"
        else:
            beats.append(current)

    # 2. Segunda pasada (hasta 2 rondas): si algún pulso sigue siendo largo (> max_beat_chars + 20, ej. >5.5s),
    # partir en la coma o cláusula relativa más cercana al centro para evitar planos estáticos de 9-11s
    hard_limit = max_beat_chars + 20
    current_list = beats
    for _ in range(2):
        refined_beats = []
        changed = False
        for b in current_list:
            if len(b) <= hard_limit:
                refined_beats.append(b)
                continue
            mid = len(b) // 2
            split_candidates = [
                m.start()
                for m in re.finditer(
                    r",\s+|\s+(?=donde\b|mientras\b|cuando\b|aunque\b|pero\b|hasta\b|para\b|"
                    r"que\s+(?:se|hace|provoca|permite|esconde|divide|levanta|jamás|nunca|aún)\b|"
                    r"sobre\b|rodeada?s?\b|separados?\b|excavad[oa]s?\b|formad[oa]s?\b|ocult[oa]s?\b|durante\b|detrás\b|dentro\b)",
                    b,
                    flags=re.IGNORECASE,
                )
            ]
            valid_splits = [pos for pos in split_candidates if 32 <= pos <= len(b) - 32]
            if valid_splits:
                best_pos = min(valid_splits, key=lambda pos: abs(pos - mid))
                left = b[:best_pos].rstrip(" ,")
                right = b[best_pos:].lstrip(" ,")
                if left and right:
                    refined_beats.extend([left, right])
                    changed = True
                    continue
            refined_beats.append(b)
        current_list = refined_beats
        if not changed:
            break

    return current_list


def split_script_into_scenes(script: str, mode: str = "sentence") -> list[str]:
    """Divide el guion en fragmentos para calcular primero el timestamp exacto de cada frase
    y luego generar una imagen directamente alusiva a lo que dice ese timestamp.
    - 'sentence' (Recomendado): 1 timestamp e imagen por pulso visual (~3.5-5.5 seg, alta retención).
    - 'auto': agrupa ideas cortas en bloques de ~6-9 seg.
    - 'paragraph': 1 timestamp e imagen por cada párrafo.
    """
    paragraphs = [p.strip() for p in re.split(r"\n+", script) if p.strip()]
    if not paragraphs:
        return []

    if mode == "paragraph":
        scenes: list[str] = []
        for p in paragraphs:
            if len(p) <= 380:
                scenes.append(p)
            else:
                scenes.extend(_group_sentences(p, target_chars=260))
        return scenes

    if mode == "sentence":
        raw_beats: list[str] = []
        for p in paragraphs:
            sents = [s.strip() for s in re.split(r"(?<=[.!?…])\s+", p) if s.strip()]
            for s in sents:
                raw_beats.extend(_split_long_sentence_into_visual_beats(s, max_beat_chars=96))

        # Unir fragmentos demasiado breves (<30 caracteres) con el siguiente para evitar timestamps de <1.5s
        merged_beats: list[str] = []
        buffer = ""
        for b in raw_beats:
            if not buffer:
                buffer = b
            elif len(buffer) < 35:
                buffer = f"{buffer} {b}"
            else:
                merged_beats.append(buffer)
                buffer = b
        if buffer:
            if merged_beats and len(buffer) < 28:
                merged_beats[-1] = f"{merged_beats[-1]} {buffer}"
            else:
                merged_beats.append(buffer)
        return merged_beats

    # Modo 'auto' (~8-12 seg por imagen)
    scenes = []
    for p in paragraphs:
        scenes.extend(_group_sentences(p, target_chars=175))
    return scenes


def _group_sentences(text: str, target_chars: int = 175) -> list[str]:
    sentences = [s.strip() for s in re.split(r"(?<=[.!?…;])\s+", text) if s.strip()]
    grouped: list[str] = []
    current = ""
    for sent in sentences:
        if not current:
            current = sent
        elif len(current) + 1 + len(sent) <= target_chars:
            current = f"{current} {sent}"
        else:
            grouped.append(current)
            current = sent
    if current:
        grouped.append(current)
    return grouped


import os
import uuid
from urllib.parse import quote

# Ajustes de generación de imágenes (los carga/guarda app.py desde settings.json)
IMAGE_SETTINGS: dict[str, Any] = {
    "provider": os.environ.get("IMAGE_PROVIDER", "gemini_pro"),
    "gemini_api_key": os.environ.get("GEMINI_API_KEY", ""),
    "gemini_1psid": os.environ.get("GEMINI_1PSID", ""),
    "gemini_1psidts": os.environ.get("GEMINI_1PSIDTS", ""),
    "gemini_authuser": 0,
    "hf_token": os.environ.get("HF_TOKEN", ""),
    "runware_api_key": os.environ.get("RUNWARE_API_KEY", ""),
    "together_api_key": os.environ.get("TOGETHER_API_KEY", ""),
    "fal_api_key": os.environ.get("FAL_API_KEY", ""),
    "allow_fallback": False,
}
try:
    _sfile = Path(__file__).parent / "settings.json"
    if _sfile.exists():
        IMAGE_SETTINGS.update(json.loads(_sfile.read_text(encoding="utf-8")))
except Exception:
    pass
IMAGE_SETTINGS["provider"] = "gemini_pro"
IMAGE_SETTINGS["allow_fallback"] = False

_LAST_GEMINI_CALL_TS: float = 0.0


def _hf_headers(use_token: bool = True, rotate_ip: bool = False) -> dict[str, str]:
    """Cabeceras para los Spaces de Hugging Face.
    Si el token agotó su cuota diaria de ZeroGPU (0s left), permite rotar sesión con X-Forwarded-For."""
    headers = {"User-Agent": "Mozilla/5.0"}
    token = (IMAGE_SETTINGS.get("hf_token") or "").strip()
    if use_token and token:
        headers["Authorization"] = f"Bearer {token}"
    if rotate_ip:
        ip = f"{random.randint(11, 199)}.{random.randint(1, 254)}.{random.randint(1, 254)}.{random.randint(1, 254)}"
        headers["X-Forwarded-For"] = ip
        headers["X-Real-IP"] = ip
    return headers


FIXED_COMPOSITION = (
    "Visual continuity rules across the series: keep the exact same character design, line weight, "
    "and muted color palette in every scene, while actively varying camera distance and shot scale "
    "(wide establishing shot, cross-section cutaway diagram, close-up reaction, side-by-side comparison) "
    "to maintain high viewer retention"
)


def extract_key_elements(english_text: str, max_items: int = 4) -> list[str]:
    """Separa la frase hablada (ya traducida) en elementos visuales concretos (sujeto, acción,
    lugar, contraste) para que el generador dibuje exactamente lo que se menciona y nada más."""
    text = re.sub(r"[\"«»¡!¿?]", "", english_text or "").strip().rstrip(".")
    pieces = re.split(r",|;|:|\bbut\b|\bwhile\b|\bwhere\b|\bthat\b|\bso\b|\band\b|\bwhich\b|\bbecause\b", text, flags=re.IGNORECASE)
    items: list[str] = []
    for p in pieces:
        p = re.sub(r"^(even so|however|then|also|just|only)\s+", "", p.strip(), flags=re.IGNORECASE).strip()
        if len(p.split()) >= 3 and p.lower() not in (i.lower() for i in items):
            items.append(p)
    return items[:max_items]


# Reglas universales (compatibles con cualquier época o tema) para volver concretas frases abstractas
_VISUAL_EXPANSION_RULES: list[tuple[str, str]] = [
    (
        r"\b(neanderthal|cave|prehistoric|stone age|pleistocene|ancient human)\b",
        "a prehistoric stone cave illuminated by a warm campfire, rough rock walls, and a primitive character inside the cave",
    ),
    (
        r"\b(tooth|teeth|jaw|dental|dentist|mouth|infection|ache|pain)\b",
        "a character wincing in pain while holding his swollen jaw and cheek with one hand",
    ),
    (
        r"\b(plant|herb|bark|mushrooms?|mold|penicillin|aspirin|remedy|medicinal)\b",
        "wild green medicinal plants, tree bark, and natural moss/mold growing on damp rocks being gathered and examined",
    ),
    (
        r"\b(scientist|researcher|archaeologist|fossil|skull|skeleton|dna|microscope|laboratory)\b",
        "scientists in a research laboratory examining an ancient fossilized jawbone and teeth under a magnifying lens and microscope",
    ),
    (
        r"\b(ocean|trench|deep sea|submarine|abyss|bioluminescent|underwater)\b",
        "a deep dark underwater ocean trench with glowing bioluminescent marine creatures swimming in the abyss",
    ),
    (
        r"\b(bunker|radar|soviet|cold war|missile|nuclear|icbm|warhead|launch)\b",
        "a military radar control room with glowing radar screens, a world map display on the wall, and an operator at the console",
    ),
    (
        r"\b(satellite|orbit|space|sunlight reflecting)\b",
        "an orbital satellite high in space above the curved Earth with sunlight glinting off high-altitude clouds",
    ),
]


def _detect_recurring_character_brief(
    style_key: str = "cinematic",
    custom_style_prompt: Optional[str] = None,
    ref_style_descriptor: Optional[str] = None,
) -> tuple[str, str]:
    """Detecta si el estilo elegido o el Prompt Maestro define un personaje/presentador recurrente
    (como Stickman 2D, explorador, caricatura, etc.) para que el Director de Storyboard lo incluya
    activamente reaccionando e interactuando en las escenas en vez de generar solo paisajes vacíos."""
    combined = f"{custom_style_prompt or ''} {ref_style_descriptor or ''}".lower()
    if any(k in combined for k in ("stickman", "stick figure", "stick-figure", "white stick")):
        return (
            "RECURRING CHARACTER REQUIREMENT (CRITICAL): In at least 80% of the scenes, include our signature minimalist white stickman explorer/presenter (round white head, thick black outline, expressive cartoon eyes and eyebrows, no nose) actively interacting with the scene — e.g., standing tiny next to colossal waterfalls/craters/ruins to show dramatic scale, peering over a cliff edge in awe, covering their ears from a loud roar, holding a flashlight or magnifying glass, or reacting with wide-eyed shock! ALWAYS refer to characters explicitly as 'the white minimalist stickman' (NEVER write just 'the explorer', 'a man', 'a person', 'artisans', or 'a noble' without 'white stickman') so the image generator never draws realistic humans!",
            "minimalist white stickman explorer reacting in awe in the foreground",
        )
    if style_key == "sketch_bw":
        return (
            "RECURRING CHARACTER REQUIREMENT: Include a simple expressive stick-figure character with a round white head reacting, pointing, or interacting with the main subject in most scenes to add humor, human scale, and storytelling.",
            "expressive stick-figure character observing the scene",
        )
    if any(k in combined for k in ("protagonista", "explorador", "investigador", "presentador", "detective", "character", "explorer", "host")):
        snippet = (custom_style_prompt or "").strip()[:180]
        return (
            f"RECURRING PROTAGONIST REQUIREMENT: Respect the user's master style/character prompt ({snippet}) by placing that recurring character/explorer in the frame interacting with the environment or showing scale whenever narrative context allows.",
            "",
        )
    return ("", "")


def _extract_valid_gemini_api_key() -> str:
    raw = str(IMAGE_SETTINGS.get("gemini_api_key") or "").strip()
    m = re.search(r"\b(AIza[0-9A-Za-z_-]{28,48})\b", raw)
    return m.group(1) if m else ""


def _try_google_ai_studio_text(
    full_prompt: str,
    temperature: float = 0.45,
    timeout_sec: int = 34,
    max_output_tokens: int = 4096,
    json_mode: bool = False,
) -> Optional[str]:
    """Intenta generar texto usando Google AI Studio (API Key AIza...)."""
    api_key = _extract_valid_gemini_api_key()
    if not api_key:
        return None
    models = ["gemini-2.5-flash", "gemini-2.0-flash", "gemini-3.1-flash-lite-preview", "gemini-3-flash-preview"]
    gen_cfg: dict[str, Any] = {"temperature": temperature, "maxOutputTokens": max_output_tokens}
    if json_mode:
        gen_cfg["responseMimeType"] = "application/json"
    for model_name in models:
        try:
            r = requests.post(
                f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={api_key}",
                json={"contents": [{"parts": [{"text": full_prompt}]}], "generationConfig": gen_cfg},
                timeout=min(45, timeout_sec),
            )
            if r.status_code == 200:
                cands = r.json().get("candidates") or []
                if cands:
                    parts = ((cands[0].get("content") or {}).get("parts")) or []
                    txt = "".join(p.get("text", "") for p in parts if not p.get("thought")).strip()
                    if txt:
                        return txt
        except Exception:
            continue
    return None


LAST_LLM_DIAGNOSTICS: dict[str, str] = {}


def get_last_llm_error_summary() -> str:
    """Devuelve un resumen legible de por qué fallaron los motores IA en la última consulta."""
    if not LAST_LLM_DIAGNOSTICS:
        return "Ningún motor de IA estuvo disponible."
    labels = {
        "gemini_pro": "Gemini Pro",
        "google_ai_studio": "Google AI Studio",
        "pollinations": "Pollinations IA",
    }
    return " · ".join(f"{labels.get(k, k)}: {v}" for k, v in LAST_LLM_DIAGNOSTICS.items())


def _patch_gemini_webapi_cookie_loader() -> None:
    """Evita que gemini_webapi intente leer cookies del navegador local (cuelga en Windows)
    y evita crash cuando Google redirige a ServiceLogin."""
    import sys
    try:
        import gemini_webapi.utils.load_browser_cookies as _lbc
        _lbc.load_browser_cookies = lambda *a, **k: {}
        gat_mod = sys.modules.get("gemini_webapi.utils.get_access_token")
        if gat_mod is not None:
            gat_mod.load_browser_cookies = lambda *a, **k: {}
            if not getattr(gat_mod, "_patched_safe_extract", False):
                _orig_extract = gat_mod._extract_payload

                def _safe_extract_payload(response):
                    url_str = str(getattr(response, "url", "") or "")
                    txt_str = getattr(response, "text", "") or ""
                    if (
                        "accounts.google.com" in url_str
                        or "ServiceLogin" in url_str
                        or "boq_identityfrontend" in txt_str
                    ):
                        return None
                    return _orig_extract(response)

                gat_mod._extract_payload = _safe_extract_payload
                gat_mod._patched_safe_extract = True
    except Exception:
        pass


def _configure_gemini_web_client_cookies(client: Any, psid: str, psidts: str) -> None:
    """Inyecta todas las cookies sincronizadas en client._cookies igual que el generador de imágenes."""
    extra_cookies = IMAGE_SETTINGS.get("gemini_cookies_list") or []
    osid_val = str(IMAGE_SETTINGS.get("gemini_osid") or "").strip()

    for c in extra_cookies:
        c_name = (c.get("name") or "").strip()
        c_val = (c.get("value") or "").strip().replace("`$", "$")
        c_dom = (c.get("domain") or ".google.com").strip()
        if c_name in ("__Secure-1PSID", "__Secure-1PSIDTS"):
            continue
        if c_name and c_val:
            client._cookies.set(c_name, c_val, domain=c_dom, secure=True)

    if osid_val:
        if "ACgYKARoS" in osid_val:
            client._cookies.set("OSID", osid_val, domain="gemini.google.com", secure=True)
        else:
            client._cookies.set("__Secure-OSID", osid_val, domain="gemini.google.com", secure=True)
    if psid:
        client._cookies.set("__Secure-1PSID", psid, domain=".google.com", secure=True)
    if psidts:
        client._cookies.set("__Secure-1PSIDTS", psidts, domain=".google.com", secure=True)


def _persist_gemini_rotated_ts(client: Any) -> None:
    """Guarda en settings.json el __Secure-1PSIDTS rotado por Google si cambió."""
    try:
        live_ts = client.cookies.get("__Secure-1PSIDTS")
        if live_ts and live_ts != IMAGE_SETTINGS.get("gemini_1psidts"):
            IMAGE_SETTINGS["gemini_1psidts"] = live_ts
            for c in (IMAGE_SETTINGS.get("gemini_cookies_list") or []):
                if c.get("name") in ("__Secure-1PSIDTS", "__Secure-3PSIDTS"):
                    c["value"] = live_ts
            sf = Path(__file__).parent / "settings.json"
            sf.write_text(json.dumps(IMAGE_SETTINGS, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def _try_gemini_pro_web_text(
    full_prompt: str,
    timeout_sec: int = 34,
) -> Optional[str]:
    """Intenta generar texto usando la sesión autenticada de Gemini Pro Web (gemini.google.com)."""
    psid = str(IMAGE_SETTINGS.get("gemini_1psid") or "").strip()
    psidts = str(IMAGE_SETTINGS.get("gemini_1psidts") or "").strip()
    if not (psid and psidts):
        LAST_LLM_DIAGNOSTICS["gemini_pro"] = "Sin cookies de Gemini Pro configuradas"
        return None
    try:
        import asyncio
        import threading
        from gemini_webapi import GeminiClient

        _patch_gemini_webapi_cookie_loader()
        compact_prompt = full_prompt if len(full_prompt) <= 14000 else (full_prompt[:13950] + "\n}")

        async def _ask_gweb_auth() -> Optional[str]:
            _apply_gemini_authuser_endpoints(int(IMAGE_SETTINGS.get("gemini_authuser") or 0))
            client = GeminiClient(psid or None, psidts)
            _configure_gemini_web_client_cookies(client, psid, psidts)
            try:
                await asyncio.wait_for(client.init(timeout=20, auto_close=False, auto_refresh=False), timeout=22)
                _persist_gemini_rotated_ts(client)
                acc_status = getattr(client, "account_status", None)
                if (
                    acc_status == 1016
                    or str(acc_status).endswith("UNAUTHENTICATED")
                    or not getattr(client, "access_token", None)
                ):
                    LAST_LLM_DIAGNOSTICS["gemini_pro"] = "Sesión expirada (UNAUTHENTICATED). Reconecta Gemini Pro arriba."
                    return None
                resp = await asyncio.wait_for(
                    client.generate_content(compact_prompt, temporary=True),
                    timeout=max(18, timeout_sec),
                )
                txt = (getattr(resp, "text", None) or "").strip()
                txt_low = txt.lower()
                if not txt or any(
                    err_m in txt_low
                    for err_m in (
                        "i seem to be encountering an error",
                        "something went wrong",
                        "can i try something else",
                    )
                ):
                    LAST_LLM_DIAGNOSTICS["gemini_pro"] = "Gemini Pro devolvió un error genérico de sesión."
                    return None
                return txt
            except asyncio.TimeoutError:
                LAST_LLM_DIAGNOSTICS["gemini_pro"] = "Tiempo de espera agotado al conectar con Gemini Pro."
                return None
            except Exception as exc:
                LAST_LLM_DIAGNOSTICS["gemini_pro"] = f"Error: {type(exc).__name__}"
                return None
            finally:
                try:
                    await asyncio.wait_for(client.close(), timeout=4)
                except Exception:
                    pass

        out_box: list[Optional[str]] = [None]

        def _run_t():
            try:
                out_box[0] = asyncio.run(_ask_gweb_auth())
            except Exception:
                out_box[0] = None

        th = threading.Thread(target=_run_t, daemon=True)
        th.start()
        th.join(timeout=max(26, min(65, timeout_sec)))
        if out_box[0]:
            return out_box[0]
        if "gemini_pro" not in LAST_LLM_DIAGNOSTICS:
            LAST_LLM_DIAGNOSTICS["gemini_pro"] = "Tiempo límite excedido en Gemini Pro."
    except Exception as exc:
        LAST_LLM_DIAGNOSTICS["gemini_pro"] = f"Error al inicializar Gemini Pro: {type(exc).__name__}"
    return None


def _try_pollinations_text(
    user_prompt: str,
    system_prompt: str = "",
    json_mode: bool = False,
    temperature: float = 0.45,
    timeout_sec: int = 34,
) -> Optional[str]:
    """Intenta generar texto usando el endpoint gratuito OpenAI-compatible de Pollinations
    (sin response_format para evitar HTTP 400 con openai/gpt-6-luna)."""
    messages = []
    if system_prompt:
        messages.append({"role": "system", "content": system_prompt.strip()})
    messages.append({"role": "user", "content": user_prompt.strip()})

    model_candidates = ["openai-fast", "openai"]
    model_idx = 0
    waited_rate_limit = False

    for _ in range(3):
        model_name = model_candidates[min(model_idx, len(model_candidates) - 1)]
        payload_p: dict[str, Any] = {
            "model": model_name,
            "messages": messages,
            "temperature": temperature,
        }
        try:
            rp = requests.post(
                "https://text.pollinations.ai/openai",
                json=payload_p,
                headers={"Content-Type": "application/json"},
                timeout=max(35, timeout_sec),
            )
            if rp.status_code == 200:
                pdata = rp.json()
                choices = pdata.get("choices") or []
                if choices:
                    content = ((choices[0].get("message") or {}).get("content") or "").strip()
                    if content:
                        return content
            elif rp.status_code == 400 and model_idx + 1 < len(model_candidates):
                model_idx += 1
                continue
            elif rp.status_code in (402, 429) and not waited_rate_limit:
                waited_rate_limit = True
                m_wait = re.search(r"Retry after\s+(\d+)s", rp.text or "", flags=re.IGNORECASE)
                wait_s = int(m_wait.group(1)) + 2 if m_wait else 15
                if 1 <= wait_s <= 48:
                    time.sleep(wait_s)
                    continue
                LAST_LLM_DIAGNOSTICS["pollinations"] = f"Límite gratuito temporal (HTTP {rp.status_code}, espera {wait_s}s)"
                break
            else:
                LAST_LLM_DIAGNOSTICS["pollinations"] = f"HTTP {rp.status_code}"
            break
        except Exception as exc:
            LAST_LLM_DIAGNOSTICS["pollinations"] = f"Error de red: {type(exc).__name__}"
            break
    return None


def generate_free_llm_text_with_meta(
    user_prompt: str,
    system_prompt: str = "",
    json_mode: bool = False,
    temperature: float = 0.45,
    timeout_sec: int = 34,
    max_output_tokens: int = 4096,
    prefer_gemini_pro: Optional[bool] = None,
) -> tuple[Optional[str], str]:
    """Cadena triple de IA priorizando la suscripción Gemini Pro cuando está configurada,
    devolviendo (texto, motor_usado) con motor_usado en {'gemini_pro', 'google_ai_studio', 'pollinations', 'none'}."""
    LAST_LLM_DIAGNOSTICS.clear()
    full_prompt = f"{system_prompt.strip()}\n\n{user_prompt.strip()}".strip() if system_prompt else user_prompt.strip()

    use_pro_first = (
        prefer_gemini_pro
        if prefer_gemini_pro is not None
        else (str(IMAGE_SETTINGS.get("provider") or "gemini_pro") in ("gemini_pro", "auto"))
    )
    has_pro_cookies = bool(
        str(IMAGE_SETTINGS.get("gemini_1psid") or "").strip()
        and str(IMAGE_SETTINGS.get("gemini_1psidts") or "").strip()
    )

    attempts: list[tuple[str, Any]] = []
    if use_pro_first and has_pro_cookies:
        attempts.append(("gemini_pro", lambda: _try_gemini_pro_web_text(full_prompt, timeout_sec=timeout_sec)))
        attempts.append((
            "google_ai_studio",
            lambda: _try_google_ai_studio_text(
                full_prompt,
                temperature=temperature,
                timeout_sec=timeout_sec,
                max_output_tokens=max_output_tokens,
                json_mode=json_mode,
            ),
        ))
    else:
        attempts.append((
            "google_ai_studio",
            lambda: _try_google_ai_studio_text(
                full_prompt,
                temperature=temperature,
                timeout_sec=timeout_sec,
                max_output_tokens=max_output_tokens,
                json_mode=json_mode,
            ),
        ))
        if has_pro_cookies:
            attempts.append(("gemini_pro", lambda: _try_gemini_pro_web_text(full_prompt, timeout_sec=timeout_sec)))

    attempts.append((
        "pollinations",
        lambda: _try_pollinations_text(
            user_prompt=user_prompt,
            system_prompt=system_prompt,
            json_mode=json_mode,
            temperature=temperature,
            timeout_sec=timeout_sec,
        ),
    ))

    for engine_name, fn in attempts:
        txt = fn()
        if txt and str(txt).strip():
            return str(txt).strip(), engine_name
    return None, "none"


def generate_free_llm_text(
    user_prompt: str,
    system_prompt: str = "",
    json_mode: bool = False,
    temperature: float = 0.45,
    timeout_sec: int = 34,
    max_output_tokens: int = 4096,
) -> Optional[str]:
    """Wrapper compatible que devuelve únicamente el texto generado por la cadena triple de IA."""
    txt, _ = generate_free_llm_text_with_meta(
        user_prompt=user_prompt,
        system_prompt=system_prompt,
        json_mode=json_mode,
        temperature=temperature,
        timeout_sec=timeout_sec,
        max_output_tokens=max_output_tokens,
    )
    return txt


def _parse_json_object_safe(raw_text: Optional[str]) -> Optional[dict[str, Any]]:
    """Extrae un diccionario JSON tolerante desde respuestas LLM envueltas o con texto extra."""
    if not raw_text:
        return None
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", str(raw_text).strip(), flags=re.DOTALL).strip()
    try:
        parsed = json.loads(cleaned)
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        m = re.search(r"\{[\s\S]*\}", cleaned)
        if m:
            try:
                parsed2 = json.loads(m.group(0))
                return parsed2 if isinstance(parsed2, dict) else None
            except Exception:
                return None
    return None


def extract_video_visual_bible(
    spanish_texts: list[str],
    style_key: str = "cinematic",
    custom_style_prompt: Optional[str] = None,
) -> dict[str, Any]:
    """Analiza el guion completo una sola vez para fijar la Biblia Visual del video:
    sujeto protagonista, entorno base, vestuario/accesorios del personaje y paleta,
    evitando que frases con pronombres ('esto', 'allí abajo') dibujen escenas genéricas."""
    joined = "\n".join(t.strip() for t in (spanish_texts or []) if str(t or "").strip())
    if len(joined) < 20:
        return {}

    style_context = (custom_style_prompt or STYLE_PRESETS.get(style_key, "")).strip()[:220]
    sys_p = (
        "You are a Visual Continuity Director for 2D educational explainer videos. "
        "Always return strictly valid JSON."
    )
    user_p = (
        f"Visual Art Style: {style_context}\n\n"
        f"FULL SPANISH SCRIPT:\n{joined[:2800]}\n\n"
        "Extract a concise English Visual Bible so every single scene stays 100% faithful to the exact topic, country/location, species, organ, or historical setting.\n"
        "Return ONLY valid JSON with these keys:\n"
        "{\n"
        '  "main_subject": "Specific physical subject or creature or organ (e.g. translucent blind cave catfish with long whiskers, or human stomach lining)",\n'
        '  "base_environment": "Specific recurring setting (e.g. dark limestone underwater cavern in Agua Blanca, Tabasco, Mexico)",\n'
        '  "character_outfit": "Recurring costume/props for the white stickman narrator if applicable (e.g. white stickman explorer wearing a yellow cave helmet with headlamp)",\n'
        '  "key_props": ["prop 1", "prop 2", "prop 3"],\n'
        '  "color_palette": "3-5 dominant colors matching the mood"\n'
        "}"
    )
    raw, _ = generate_free_llm_text_with_meta(
        user_prompt=user_p,
        system_prompt=sys_p,
        json_mode=True,
        temperature=0.25,
        timeout_sec=28,
        max_output_tokens=900,
    )
    parsed = _parse_json_object_safe(raw)
    if not parsed:
        return {}

    key_props = parsed.get("key_props")
    if isinstance(key_props, list):
        props_clean = [str(p).strip() for p in key_props if str(p).strip()][:5]
    elif isinstance(key_props, str):
        props_clean = [p.strip() for p in key_props.split(",") if p.strip()][:5]
    else:
        props_clean = []

    return {
        "main_subject": str(parsed.get("main_subject") or "").strip()[:180],
        "base_environment": str(parsed.get("base_environment") or "").strip()[:180],
        "character_outfit": str(parsed.get("character_outfit") or "").strip()[:160],
        "key_props": props_clean,
        "color_palette": str(parsed.get("color_palette") or "").strip()[:120],
    }


def format_visual_bible_summary(visual_bible: Optional[dict[str, Any]]) -> str:
    """Convierte la Biblia Visual a una línea compacta para continuidad entre escenas."""
    if not isinstance(visual_bible, dict) or not visual_bible:
        return ""
    parts: list[str] = []
    if visual_bible.get("main_subject"):
        parts.append(f"Subject: {visual_bible['main_subject']}")
    if visual_bible.get("base_environment"):
        parts.append(f"Setting: {visual_bible['base_environment']}")
    if visual_bible.get("character_outfit"):
        parts.append(f"Character outfit: {visual_bible['character_outfit']}")
    props = visual_bible.get("key_props")
    if isinstance(props, list) and props:
        parts.append(f"Key props: {', '.join(str(p) for p in props[:4])}")
    return " | ".join(parts).strip()


def _normalize_stickman_cue(text_en: str, is_stickman: bool) -> str:
    if not is_stickman:
        return text_en
    low_i = (text_en or "").lower()
    if any(tok in low_i for tok in ("stickman", "stick-figure", "stick figure")):
        return text_en
    patched = re.sub(r"\bthe explorer\b", "the white stickman explorer", text_en, flags=re.IGNORECASE)
    patched = re.sub(r"\bthe presenter\b", "the white stickman presenter", patched, flags=re.IGNORECASE)
    patched = re.sub(r"\bthe scientist\b", "the white stickman scientist", patched, flags=re.IGNORECASE)
    patched = re.sub(r"\bthe character\b", "the white stickman character", patched, flags=re.IGNORECASE)
    if not any(tok in patched.lower() for tok in ("stickman", "stick-figure", "stick figure")):
        patched = f"Minimalist 2D white stickman scene: {patched}"
    return patched


def _generate_storyboard_descriptions_with_gemini_llm(
    spanish_texts: list[str],
    style_key: str = "cinematic",
    custom_style_prompt: Optional[str] = None,
    ref_style_descriptor: Optional[str] = None,
    visual_bible: Optional[dict[str, Any]] = None,
) -> Optional[list[str]]:
    """Usa el motor IA prioritario (Gemini Pro) como Director de Storyboard en lotes de 8 escenas
    con Biblia Visual fija, resolución de pronombres, plano cinematográfico intencional y 35-55 palabras visuales."""
    if not spanish_texts:
        return None

    char_rule, _ = _detect_recurring_character_brief(style_key, custom_style_prompt, ref_style_descriptor)
    style_context = (custom_style_prompt or STYLE_PRESETS.get(style_key, "")).strip()[:240]
    is_stickman = any(k in style_context.lower() for k in ("stickman", "stick figure", "stick-figure", "white stick"))
    vb_summary = format_visual_bible_summary(visual_bible)

    results: list[str] = []
    batch_size = 8

    for start_idx in range(0, len(spanish_texts), batch_size):
        batch = spanish_texts[start_idx : start_idx + batch_size]
        numbered = "\n".join(f"{i + 1}. {txt}" for i, txt in enumerate(batch))
        prev_scene_ctx = results[-1] if results else ""

        sys_p = (
            "You are an elite YouTube Storyboard Director (Kurzgesagt / Paint Explainer / MinuteEarth) "
            "converting Spanish narration into 100% literal, unmistakable 2D visual scenes. Always output valid JSON."
        )
        user_p = (
            f"Visual Art Style Context: {style_context}\n"
            f"{('VIDEO VISUAL BIBLE (MUST STAY CONSISTENT ACROSS ALL SCENES): ' + vb_summary + chr(10)) if vb_summary else ''}"
            f"{('PREVIOUS SCENE CONTEXT: ' + prev_scene_ctx[:220] + chr(10)) if prev_scene_ctx else ''}"
            f"{char_rule + chr(10) if char_rule else ''}"
            f"Below are {len(batch)} consecutive Spanish narration lines (numbered 1 to {len(batch)}).\n"
            "For EACH numbered line, design ONE concrete, unmistakable visual scene (35 to 55 English words) directly illustrating the EXACT meaning spoken.\n"
            "CRITICAL FIDELITY RULES:\n"
            "1. FORMULA PER SCENE: [Intentional camera shot] + [Stickman character pose/facial emotion] + [Literal physical subject/analogy matching the spoken line] + [Background setting from the Visual Bible].\n"
            "2. RESOLVE ALL PRONOUNS & ABSTRACT IDEAS: Never write vague things like 'it', 'this', 'down there', or 'energy'. Replace them with the concrete physical subject (e.g., if line talks about saving energy, show a low glowing battery beside dark unlit eyes; if about sound/water vibrations, show concentric glowing ripples hitting sensory whiskers).\n"
            "3. SHOT-SCALE CHOREOGRAPHY (CRITICAL — NEVER USE THE SAME FRAMING TWICE IN A ROW): "
            "Scene 1 (Hook) must be an extreme contrast, macro close-up, or epic scale shot that stops scrolling. "
            "Body scenes must alternate dynamically between: Monumental Wide Shot (tiny stickman next to huge subject) -> "
            "Cross-Section Cutaway Diagram (for internal biology/mechanisms) -> Expressive Close-Up Reaction -> "
            "Side-by-Side Scale Comparison (WITHOUT written numbers). "
            "Twist/Climax scenes must use a dramatic low-angle or high-energy reveal shot.\n"
            "4. ZERO TEXT: NEVER request words, labels, letters, numbers, captions, red X marks, or checkmarks.\n"
            f'Return ONLY valid JSON: {{"scenes": [{{"index": 1, "visual": "..."}}, ... {{"index": {len(batch)}, "visual": "..."}}]}}\n\n'
            f"{numbered}"
        )

        raw_reply, _ = generate_free_llm_text_with_meta(
            user_prompt=user_p,
            system_prompt=sys_p,
            json_mode=True,
            temperature=0.30,
            timeout_sec=34,
            max_output_tokens=2600,
        )
        if not raw_reply:
            return None

        cand_text = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_reply.strip(), flags=re.DOTALL).strip()
        indexed_map: dict[int, str] = {}
        try:
            parsed = _parse_json_object_safe(cand_text)
            arr = parsed.get("scenes") if isinstance(parsed, dict) else None
            if arr is None:
                m_arr = re.search(r"\[[\s\S]*\]", cand_text)
                if m_arr:
                    arr = json.loads(m_arr.group(0))
            if isinstance(arr, list):
                for pos, item in enumerate(arr, start=1):
                    if isinstance(item, dict):
                        try:
                            idx_val = int(item.get("index") or pos)
                        except Exception:
                            idx_val = pos
                        vis_txt = str(item.get("visual") or item.get("scene") or item.get("description") or "").strip()
                        if 1 <= idx_val <= len(batch) and vis_txt:
                            indexed_map[idx_val] = vis_txt
                    elif isinstance(item, str) and item.strip() and 1 <= pos <= len(batch):
                        indexed_map[pos] = item.strip()
        except Exception:
            indexed_map = {}

        if len(indexed_map) < max(1, (len(batch) + 1) // 2):
            return None

        batch_out: list[str] = []
        for idx_1, orig_es in enumerate(batch, start=1):
            vis_desc = indexed_map.get(idx_1)
            if not vis_desc:
                tr_fb = translate_es_to_en(orig_es)
                vis_desc = f"{tr_fb.rstrip('.')}. ({vb_summary})" if vb_summary else tr_fb
            batch_out.append(_normalize_stickman_cue(vis_desc, is_stickman))

        results.extend(batch_out)

    return results


def generate_single_scene_literal_prompt(
    scene_text: str,
    prev_text: str = "",
    next_text: str = "",
    visual_bible: Optional[dict[str, Any]] = None,
    style_key: str = "cinematic",
    custom_style_prompt: Optional[str] = None,
    ref_style_descriptor: Optional[str] = None,
) -> tuple[str, str]:
    """Reconstruye un prompt visual 100% literal y detallado (35-55 palabras) para una sola escena,
    resolviendo pronombres con la Biblia Visual y las escenas vecinas."""
    style_context = (custom_style_prompt or STYLE_PRESETS.get(style_key, "")).strip()[:240]
    is_stickman = any(k in style_context.lower() for k in ("stickman", "stick figure", "stick-figure", "white stick"))
    vb_summary = format_visual_bible_summary(visual_bible)

    sys_p = (
        "You are an elite 2D YouTube Storyboard Director converting one Spanish narration line "
        "into a crystal-clear 35-55 word English visual scene. Always return valid JSON."
    )
    user_p = (
        f"Visual Art Style: {style_context}\n"
        f"{('VISUAL BIBLE: ' + vb_summary + chr(10)) if vb_summary else ''}"
        f"{('PREVIOUS LINE (context only): ' + prev_text + chr(10)) if prev_text else ''}"
        f"TARGET NARRATION LINE TO ILLUSTRATE LITERALLY: {scene_text}\n"
        f"{('NEXT LINE (context only): ' + next_text + chr(10)) if next_text else ''}\n"
        "Write ONE vivid visual scene (35 to 55 English words) with: [camera shot] + [character action/emotion] + "
        "[exact physical object/analogy of the target line] + [consistent setting]. Resolve pronouns into real objects. NO text or letters.\n"
        'Return ONLY JSON: {"visual": "..."}'
    )
    raw, _ = generate_free_llm_text_with_meta(
        user_prompt=user_p,
        system_prompt=sys_p,
        json_mode=True,
        temperature=0.30,
        timeout_sec=28,
        max_output_tokens=500,
    )
    parsed = _parse_json_object_safe(raw)
    vis_en = str((parsed or {}).get("visual") or "").strip() if parsed else ""
    if not vis_en:
        vis_en = translate_es_to_en(scene_text)
        if vb_summary:
            vis_en = f"{vis_en.rstrip('.')}. ({vb_summary})"
    vis_en = _normalize_stickman_cue(vis_en, is_stickman)

    full_prompt = build_scene_prompt(
        scene_text=scene_text,
        style_key=style_key,
        custom_style_prompt=custom_style_prompt,
        ref_style_descriptor=ref_style_descriptor,
        translated_en=vis_en,
        global_context_en=vb_summary or None,
    )
    return vis_en, full_prompt


def _sanitize_text_triggers(english_text: str) -> str:
    """Reemplaza expresiones que incitan al generador de imágenes a escribir letras/palabras en pantalla
    por equivalentes puramente visuales (iconos, símbolos luminosos, pantallas gráficas)."""
    s = english_text
    s = re.sub(
        r"\ba word lit up([^.]*?):\s*[\w\-]+",
        r"a glowing red warning alert symbol and rocket icon flashing\1",
        s,
        flags=re.IGNORECASE,
    )
    s = re.sub(
        r"\b(word|words|text|message|sign|letters|caption)\s+(lit up|appeared|flashed|saying|reading|that said|on the screen)[^.,;]*",
        "a glowing red warning symbol and graphical alert icon flashing on the monitor screen",
        s,
        flags=re.IGNORECASE,
    )
    s = re.sub(r":\s*(launch|attack|missile|warning|danger)\b", " showing a flashing red rocket alert icon", s, flags=re.IGNORECASE)
    return s


def _extract_visual_setting_anchor(translations_en: list[str]) -> str:
    """Extrae una descripción breve del escenario/tema físico general a partir de las primeras escenas del guion
    para que ninguna escena posterior pierda el contexto de dónde ocurre la historia."""
    joined = " ".join(translations_en[:4]).strip()
    if not joined:
        return ""
    joined = re.sub(r"[\"«»¡!¿?]", "", joined)
    # Tomar la primera oración informativa como ancla de escenario
    first_sent = re.split(r"(?<=[.!?])\s+", joined)[0].strip().rstrip(".")
    if len(first_sent) > 130:
        first_sent = first_sent[:130].rsplit(" ", 1)[0]
    return first_sent


def _concretize_visual_action(
    english_action: str,
    prev_en: Optional[str] = None,
    next_en: Optional[str] = None,
    global_anchor: Optional[str] = None,
) -> tuple[str, str]:
    """Convierte cualquier frase hablada (incluso abstracta o reflexiva) en una instrucción
    visual concreta con objetos físicos, acción del personaje y continuidad con las escenas vecinas."""
    clean_en = _sanitize_text_triggers(english_action)
    visual_additions: list[str] = []

    for pattern, visual_cue in _VISUAL_EXPANSION_RULES:
        if re.search(pattern, clean_en, flags=re.IGNORECASE):
            visual_additions.append(visual_cue)
            if len(visual_additions) >= 2:
                break

    # Si la frase es corta o muy abstracta (sin pista visual detectada), apoyarse en la escena vecina y el ancla global
    neighbor_context = ""
    if not visual_additions:
        for nb in (prev_en, next_en):
            if nb:
                for pattern, visual_cue in _VISUAL_EXPANSION_RULES:
                    if re.search(pattern, nb, flags=re.IGNORECASE):
                        visual_additions.append(visual_cue)
                        break
            if visual_additions:
                break
        if prev_en:
            neighbor_context = _sanitize_text_triggers(prev_en)

    concrete_cues = "; ".join(visual_additions)
    if concrete_cues:
        scene_visual = f"{clean_en} (Visual elements to draw in the scene: {concrete_cues})"
    elif neighbor_context:
        scene_visual = f"{clean_en} (Continuing in the same scene as: {neighbor_context})"
    else:
        scene_visual = clean_en

    context_line = global_anchor or ""
    return scene_visual, context_line


def _extract_compact_style_header(style_block: str) -> str:
    """Extrae un encabezado compacto de estilo (~18 palabras) para que incluso los modelos gratuitos con ventana
    CLIP de 77 tokens (~55 palabras) lean SIEMPRE tanto el estilo visual (ej: stick-figures en fondo blanco)
    como el objeto central de la escena dentro de las primeras 50 palabras."""
    low = style_block.lower()
    if "stick figure" in low or ("sketch" in low and "white background" in low):
        return (
            "2D hand-drawn black ink sketch on pure white paper background, vibrant flat color fills, "
            "simple stick-figure characters with round white heads, dot eyes and messy spiky hair"
        )
    words = style_block.split()
    if len(words) <= 22:
        return style_block.rstrip(".")
    return " ".join(words[:22]).rstrip(".,;:")


def build_scene_prompt(
    scene_text: str,
    style_key: str = "cinematic",
    custom_style_prompt: Optional[str] = None,
    ref_style_descriptor: Optional[str] = None,
    translated_en: Optional[str] = None,
    global_context_en: Optional[str] = None,
    timestamp_label: Optional[str] = None,
    prev_translated_en: Optional[str] = None,
    next_translated_en: Optional[str] = None,
) -> str:
    """Construye un prompt de Storyboard optimizado para modelos de difusión (ventana CLIP de 77 tokens) y modelos LLM:
    1. Primeras 28 palabras: Objeto físico central y acción exacta de la escena (diseñada por Gemini 3.1 Flash).
    2. Siguientes 22 palabras: Resumen compacto del estilo (stick-figures / tinta negra / fondo blanco puro) dentro del límite de 55 palabras.
    3. Resto: Reglas completas de estilo para motores T5/LLM."""
    english_action = (translated_en or scene_text).strip()
    english_action = re.sub(r"[\"«»¡!¿?]", "", english_action).strip()
    clean_action = _sanitize_text_triggers(english_action)

    master = (custom_style_prompt or "").strip()
    if master:
        style_block = master
    else:
        style_block = STYLE_PRESETS.get(style_key, "")
        if ref_style_descriptor and ref_style_descriptor.strip():
            style_block = f"{style_block}, {ref_style_descriptor.strip()}".strip(", ")

    parts: list[str] = [f"SCENE TO DRAW: {clean_action}"]
    if style_block:
        if master:
            # Si el usuario definió un Prompt Maestro personalizado, inyectarlo limpio una sola vez sin duplicar las primeras 22 palabras
            parts.append(f"STYLE: {style_block}")
        else:
            compact_header = _extract_compact_style_header(style_block)
            if len(style_block.split()) <= 22 or compact_header == style_block.rstrip("."):
                parts.append(f"STYLE: {style_block}")
            else:
                remainder = style_block[len(compact_header):].lstrip(" .,;:") if style_block.startswith(compact_header) else style_block
                parts.append(f"STYLE: {compact_header}. {remainder}" if remainder else f"STYLE: {compact_header}")
    parts.append("No text, no letters, no written words, no numbers, no watermark")

    return ". ".join(p.strip().rstrip(".") for p in parts if p.strip()) + "."


def populate_timestamp_visual_prompts(
    scenes_meta: list[dict[str, Any]],
    style_key: str = "cinematic",
    custom_style_prompt: Optional[str] = None,
    ref_style_descriptor: Optional[str] = None,
    visual_bible: Optional[dict[str, Any]] = None,
) -> list[dict[str, Any]]:
    """Una vez calculados los timestamps exactos de la narración:
    1. Usa Biblia Visual fija + Director de Storyboard en lotes de 8 con Gemini Pro para diseñar
       escenas literales y fieles al estilo maestro (ej. Stickman 2D).
    2. Como último recurso si la IA falla, traduce en paralelo conservando contexto de Biblia Visual."""
    texts_es = [sc["text"] for sc in scenes_meta]
    if visual_bible is None and len(texts_es) >= 2:
        visual_bible = extract_video_visual_bible(
            texts_es,
            style_key=style_key,
            custom_style_prompt=custom_style_prompt,
        )

    _, fallback_char_cue = _detect_recurring_character_brief(style_key, custom_style_prompt, ref_style_descriptor)
    gemini_scenes_en = _generate_storyboard_descriptions_with_gemini_llm(
        texts_es,
        style_key=style_key,
        custom_style_prompt=custom_style_prompt,
        ref_style_descriptor=ref_style_descriptor,
        visual_bible=visual_bible,
    )
    if gemini_scenes_en and len(gemini_scenes_en) == len(texts_es):
        translations_en = gemini_scenes_en
    else:
        with ThreadPoolExecutor(max_workers=6) as executor:
            translations_en = list(executor.map(translate_es_to_en, texts_es))
        if fallback_char_cue:
            enriched_en: list[str] = []
            for idx_t, tr in enumerate(translations_en):
                if idx_t % 4 != 2 and "stick" not in tr.lower() and "character" not in tr.lower():
                    enriched_en.append(f"{tr.rstrip('.')}, with a {fallback_char_cue}.")
                else:
                    enriched_en.append(tr)
            translations_en = enriched_en

    global_context_en = format_visual_bible_summary(visual_bible) or _extract_visual_setting_anchor(translations_en)

    total = len(scenes_meta)
    for i, (sc, tr_en) in enumerate(zip(scenes_meta, translations_en)):
        prev_en = translations_en[i - 1] if i > 0 else None
        next_en = translations_en[i + 1] if i + 1 < total else None
        sc["translated_en"] = tr_en
        sc["image_prompt"] = build_scene_prompt(
            scene_text=sc["text"],
            style_key=style_key,
            custom_style_prompt=custom_style_prompt,
            ref_style_descriptor=ref_style_descriptor,
            translated_en=tr_en,
            global_context_en=global_context_en,
            timestamp_label=sc.get("timestamp_label"),
            prev_translated_en=prev_en,
            next_translated_en=next_en,
        )
    return scenes_meta


def generate_srt_content(scenes: list[dict[str, Any]]) -> str:
    blocks = []
    for idx, sc in enumerate(scenes, start=1):
        start_str = format_srt_time(sc["start_sec"])
        end_str = format_srt_time(sc["end_sec"])
        blocks.append(f"{idx}\n{start_str} --> {end_str}\n{sc['text']}\n")
    return "\n".join(blocks)


def _crop_and_resize_to_target(img: Image.Image, target_w: int, target_h: int) -> Image.Image:
    """Ajusta una imagen al tamaño objetivo (ej. 1920x1080) mediante recorte centrado proporcional
    si la relación de aspecto difiere, evitando deformar o estirar a los personajes."""
    src_w, src_h = img.size
    if (src_w, src_h) == (target_w, target_h):
        return img

    src_ratio = src_w / max(1.0, float(src_h))
    tgt_ratio = target_w / max(1.0, float(target_h))

    if abs(src_ratio - tgt_ratio) > 0.06:
        if src_ratio > tgt_ratio:
            new_w = int(round(src_h * tgt_ratio))
            left = max(0, (src_w - new_w) // 2)
            img = img.crop((left, 0, left + new_w, src_h))
        else:
            new_h = int(round(src_w / tgt_ratio))
            top = max(0, (src_h - new_h) // 2)
            img = img.crop((0, top, src_w, top + new_h))

    resized = img.resize((target_w, target_h), Image.Resampling.LANCZOS)
    return resized.filter(ImageFilter.UnsharpMask(radius=1.1, percent=55, threshold=2))


_GEMINI_FREE_TIER_NO_IMAGE_KEY: str = ""


def _generate_with_gemini(
    prompt: str,
    width: int,
    height: int,
    seed: int,
    reference_image_path: Optional[Path] = None,
) -> tuple[Optional[Image.Image], str]:
    """Genera imágenes usando Google AI Studio (Gemini 2.5/3.1 Flash Image).
    Si la clave está en Free Tier sin facturación para imagen (limit: 0), cede inmediatamente el paso
    a FLUX.1-dev (28 pasos) mientras sigue usando Gemini 3.1 Flash gratis como Director de Storyboard."""
    global _LAST_GEMINI_CALL_TS, _GEMINI_FREE_TIER_NO_IMAGE_KEY
    api_key = (IMAGE_SETTINGS.get("gemini_api_key") or "").strip()
    if not api_key:
        return None, "Falta tu API Key gratuita de Google AI Studio (aistudio.google.com/apikey)"
    if _GEMINI_FREE_TIER_NO_IMAGE_KEY == api_key:
        return None, "Usando Gemini 3.1 como Director de Prompts + FLUX.1-dev (28 pasos) para dibujo"

    aspect_str = "16:9 widescreen horizontal landscape" if width >= height else "9:16 vertical portrait"
    aspect_code = "16:9" if width >= height else "9:16"

    # Preparar imagen de referencia en base64 si existe en el proyecto
    ref_part = None
    if reference_image_path and reference_image_path.exists():
        try:
            ref_im = Image.open(reference_image_path).convert("RGB")
            ref_im.thumbnail((768, 768), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            ref_im.save(buf, format="PNG")
            ref_b64 = base64.b64encode(buf.getvalue()).decode("ascii")
            ref_part = {
                "inline_data": {
                    "mime_type": "image/png",
                    "data": ref_b64,
                }
            }
        except Exception:
            ref_part = None

    if ref_part:
        text_instruction = (
            f"Use the attached reference image STRICTLY as the visual style, line-art technique, shading, color palette, "
            f"and character design reference. Do NOT copy the static pose or background of the reference image. "
            f"Instead, generate a brand-new {aspect_str} storyboard illustration that depicts the exact scene and action below:\n\n"
            f"{prompt}\n\n"
            f"Important: Draw the specific environment, objects, and character action described above in a {aspect_str} frame. No text or letters."
        )
        parts = [ref_part, {"text": text_instruction}]
    else:
        text_instruction = (
            f"Generate a high-quality {aspect_str} storyboard illustration depicting the exact scene and action below:\n\n"
            f"{prompt}\n\n"
            f"Important: Draw the specific physical environment, props, and character action clearly in {aspect_str} composition. No text or letters."
        )
        parts = [{"text": text_instruction}]

    gemini_models = [
        "gemini-2.5-flash-image",
        "gemini-3.1-flash-image",
        "gemini-3.1-flash-lite-image",
        "gemini-3-pro-image",
    ]

    last_err = "Error desconocido en Gemini"
    free_tier_zero_limit = False
    for attempt in range(2):
        if free_tier_zero_limit:
            break
        elapsed = time.time() - _LAST_GEMINI_CALL_TS
        if elapsed < 4.5:
            time.sleep(4.5 - elapsed)

        # 1. Probar primero con el endpoint oficial de Google Imagen 3
        try:
            imagen_url = f"https://generativelanguage.googleapis.com/v1beta/models/imagen-3.0-generate-002:predict?key={api_key}"
            imagen_payload = {
                "instances": [{"prompt": prompt}],
                "parameters": {"sampleCount": 1, "aspectRatio": aspect_code}
            }
            resp_img = requests.post(imagen_url, json=imagen_payload, timeout=35)
            if resp_img.status_code == 200:
                img_data = resp_img.json()
                preds = img_data.get("predictions") or []
                if preds and preds[0].get("bytesBase64Encoded"):
                    raw_b = base64.b64decode(preds[0]["bytesBase64Encoded"])
                    return Image.open(io.BytesIO(raw_b)).convert("RGB"), ""
        except Exception:
            pass

        for model_name in gemini_models:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={api_key}"
            payload = {
                "contents": [{"parts": parts}],
                "generationConfig": {
                    "responseModalities": ["TEXT", "IMAGE"],
                },
            }
            try:
                _LAST_GEMINI_CALL_TS = time.time()
                resp = requests.post(url, json=payload, timeout=45)
                if resp.status_code == 429:
                    if "limit: 0" in resp.text:
                        _GEMINI_FREE_TIER_NO_IMAGE_KEY = api_key
                        last_err = "La cuenta gratuita de Google AI Studio permite Gemini Director de Prompts gratis, pero requiere vincular facturación para el endpoint directo de imagen; usando automáticamente FLUX.1-dev (28 pasos)"
                        free_tier_zero_limit = True
                        break
                    last_err = "Límite por minuto de Google AI Studio alcanzado; esperando unos segundos..."
                    time.sleep(8.0 + attempt * 4.0)
                    break
                if resp.status_code == 404:
                    last_err = f"Modelo {model_name} no habilitado en esta cuenta"
                    continue
                if resp.status_code != 200:
                    err_json = resp.json() if resp.text else {}
                    msg = err_json.get("error", {}).get("message", resp.text[:160])
                    last_err = f"Gemini HTTP {resp.status_code}: {msg}"
                    continue

                data = resp.json()
                candidates = data.get("candidates") or []
                for cand in candidates:
                    c_parts = (cand.get("content") or {}).get("parts") or []
                    for p in c_parts:
                        inline = p.get("inlineData") or p.get("inline_data")
                        if inline and inline.get("data"):
                            raw_bytes = base64.b64decode(inline["data"])
                            return Image.open(io.BytesIO(raw_bytes)).convert("RGB"), ""
                last_err = "Gemini respondió sin imagen adjunta"
            except Exception as exc:
                last_err = str(exc)

    return None, last_err


def _generate_with_runware(prompt: str, w: int, h: int, seed: int) -> tuple[Optional[Image.Image], str]:
    """Genera imágenes con Runware.ai (FLUX.1-dev a 28 pasos, ultra bajo costo ~$0.0013/img)."""
    api_key = (IMAGE_SETTINGS.get("runware_api_key") or "").strip()
    if not api_key:
        return None, "Falta tu API Key de Runware.ai"

    rw_w = max(512, min(1344, (w // 64) * 64))
    rw_h = max(512, min(1344, (h // 64) * 64))
    payload = [
        {"taskType": "authentication", "apiKey": api_key},
        {
            "taskType": "imageInference",
            "taskUUID": str(uuid.uuid4()),
            "positivePrompt": prompt,
            "width": rw_w,
            "height": rw_h,
            "model": "runware:101@1",  # FLUX.1-dev (alta obediencia al prompt)
            "steps": 28,
            "CFGScale": 3.5,
            "seed": seed,
            "numberResults": 1,
            "outputFormat": "PNG",
        },
    ]
    try:
        r = requests.post("https://api.runware.ai/v1", json=payload, timeout=45)
        if r.status_code != 200:
            return None, f"Runware HTTP {r.status_code}: {r.text[:160]}"
        items = r.json().get("data") or []
        for item in items:
            if item.get("imageURL"):
                img_bytes = requests.get(item["imageURL"], timeout=30).content
                return Image.open(io.BytesIO(img_bytes)).convert("RGB"), ""
        return None, f"Runware sin imagen: {r.text[:160]}"
    except Exception as exc:
        return None, str(exc)


def _generate_with_together(prompt: str, w: int, h: int, seed: int) -> tuple[Optional[Image.Image], str]:
    """Genera imágenes con Together AI usando FLUX.1-dev (28 pasos)."""
    api_key = (IMAGE_SETTINGS.get("together_api_key") or "").strip()
    if not api_key:
        return None, "Falta tu API Key de Together AI"

    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    for model_id, steps in [("black-forest-labs/FLUX.1-dev", 28), ("black-forest-labs/FLUX.1-schnell", 4)]:
        payload = {
            "model": model_id,
            "prompt": prompt,
            "width": w,
            "height": h,
            "steps": steps,
            "n": 1,
            "seed": seed,
            "response_format": "b64_json",
        }
        try:
            r = requests.post("https://api.together.xyz/v1/images/generations", headers=headers, json=payload, timeout=50)
            if r.status_code == 200:
                data = r.json().get("data") or []
                if data and data[0].get("b64_json"):
                    raw = base64.b64decode(data[0]["b64_json"])
                    return Image.open(io.BytesIO(raw)).convert("RGB"), ""
                if data and data[0].get("url"):
                    raw = requests.get(data[0]["url"], timeout=30).content
                    return Image.open(io.BytesIO(raw)).convert("RGB"), ""
        except Exception as exc:
            last_err = str(exc)
            continue
    return None, "Error al generar en Together AI"


def _generate_with_fal(prompt: str, w: int, h: int, seed: int) -> tuple[Optional[Image.Image], str]:
    """Genera imágenes con Fal.ai usando FLUX.1-dev (28 pasos)."""
    api_key = (IMAGE_SETTINGS.get("fal_api_key") or "").strip()
    if not api_key:
        return None, "Falta tu API Key de Fal.ai"

    headers = {"Authorization": f"Key {api_key}", "Content-Type": "application/json"}
    img_size = "landscape_16_9" if w >= h else "portrait_16_9"
    payload = {
        "prompt": prompt,
        "image_size": img_size,
        "num_inference_steps": 28,
        "guidance_scale": 3.5,
        "seed": seed,
        "num_images": 1,
    }
    try:
        r = requests.post("https://fal.run/fal-ai/flux/dev", headers=headers, json=payload, timeout=55)
        if r.status_code != 200:
            return None, f"Fal.ai HTTP {r.status_code}: {r.text[:160]}"
        images = r.json().get("images") or []
        if images and images[0].get("url"):
            raw = requests.get(images[0]["url"], timeout=30).content
            return Image.open(io.BytesIO(raw)).convert("RGB"), ""
        return None, "Fal.ai no devolvió imagen"
    except Exception as exc:
        return None, str(exc)


def _generate_with_pollinations(prompt: str, w: int, h: int, seed: int) -> tuple[Optional[Image.Image], str]:
    """Genera imágenes 100% gratis y sin cuenta con Pollinations AI."""
    last_err = "Pollinations ocupado"
    clean_p = quote(prompt[:750])
    urls = [
        f"https://image.pollinations.ai/prompt/{clean_p}?width={w}&height={h}&seed={seed}&nologo=true",
        f"https://image.pollinations.ai/prompt/{clean_p}?nologo=true",
    ]
    for url in urls:
        try:
            r = requests.get(url, timeout=35, headers={"User-Agent": "Mozilla/5.0"})
            if r.status_code == 200 and "image" in r.headers.get("content-type", ""):
                return Image.open(io.BytesIO(r.content)).convert("RGB"), ""
            if r.status_code == 402:
                last_err = "Pollinations cuota temporal de 45s por IP"
            else:
                last_err = f"Pollinations HTTP {r.status_code}"
        except Exception as exc:
            last_err = str(exc)
        time.sleep(1.2)
    return None, last_err


def _generate_with_subnp_magic(prompt: str) -> tuple[Optional[Image.Image], str]:
    """Genera imágenes 100% gratis, sin cuenta, sin API Key y sin límite de 15 imágenes (MagicStudio vía SubNP).
    Ideal para continuar videos largos cuando se agota la cuota diaria de Hugging Face ZeroGPU."""
    last_err = "Servidor MagicStudio ocupado"
    for attempt in range(2):
        try:
            r = requests.post(
                "https://subnp.com/api/free/generate",
                json={"prompt": prompt[:950], "model": "magic"},
                timeout=35,
                headers={"User-Agent": "Mozilla/5.0"},
            )
            if r.status_code == 200:
                img_url = None
                for line in r.text.splitlines():
                    if line.startswith("data:"):
                        raw = line[len("data:") :].strip()
                        if not raw:
                            continue
                        try:
                            obj = json.loads(raw)
                            if obj.get("imageUrl"):
                                img_url = obj["imageUrl"]
                                break
                            if obj.get("error"):
                                last_err = str(obj["error"])
                        except Exception:
                            pass
                if img_url:
                    img_resp = requests.get(img_url, timeout=25, headers={"User-Agent": "Mozilla/5.0"})
                    if img_resp.status_code == 200:
                        return Image.open(io.BytesIO(img_resp.content)).convert("RGB"), ""
            else:
                last_err = f"MagicStudio HTTP {r.status_code}"
        except Exception as exc:
            last_err = str(exc)
        time.sleep(1.5)
    return None, last_err


def _get_hf_token_candidates() -> list[str]:
    """Permite pegar 1 o varios tokens gratuitos de Hugging Face separados por coma (ej: hf_uno, hf_dos)
    más un intento sin token para multiplicar la cuota diaria gratuita."""
    raw = (IMAGE_SETTINGS.get("hf_token") or "").strip()
    tokens = [t.strip() for t in re.split(r"[,;\s]+", raw) if t.strip().startswith("hf_")]
    tokens.append("")  # Intento anónimo por IP
    return tokens


_EXHAUSTED_HF_TOKENS: set[str] = set()


def _generate_with_hf_spaces(
    prompt: str,
    w: int,
    h: int,
    seed: int,
    prefer_dev_28: bool = True,
) -> tuple[Optional[Image.Image], str]:
    """Genera imágenes usando Spaces de Hugging Face rotando entre todos los tokens configurados."""
    dev_spaces = [
        ("https://multimodalart-flux-1-merged.hf.space", "/gradio_api/call/infer", [prompt, seed, False, w, h, 3.5, 8]),
        ("https://black-forest-labs-flux-1-schnell.hf.space", "/gradio_api/call/infer", [prompt, seed, False, w, h, 4]),
        ("https://black-forest-labs-flux-1-dev.hf.space", "/gradio_api/call/infer", [prompt, seed, False, w, h, 3.5, 28]),
        ("https://stabilityai-stable-diffusion-3-5-large-turbo.hf.space", "/gradio_api/call/infer", [prompt, "text, watermark, blurry, deformed, letters", seed, False, w, h, 0.0, 4]),
    ]
    fast_spaces = [
        ("https://black-forest-labs-flux-1-schnell.hf.space", "/gradio_api/call/infer", [prompt, seed, False, w, h, 4]),
        ("https://multimodalart-flux-1-merged.hf.space", "/gradio_api/call/infer", [prompt, seed, False, w, h, 3.5, 8]),
        ("https://stabilityai-stable-diffusion-3-5-large-turbo.hf.space", "/gradio_api/call/infer", [prompt, "text, watermark, blurry, deformed, letters", seed, False, w, h, 0.0, 4]),
    ]
    spaces = dev_spaces if prefer_dev_28 else fast_spaces
    last_error = "Cuota de Hugging Face ZeroGPU agotada"

    candidates = [t for t in _get_hf_token_candidates() if t not in _EXHAUSTED_HF_TOKENS]
    if not candidates:
        return None, last_error

    for tok in candidates:
        req_headers = {"User-Agent": "Mozilla/5.0"}
        if tok:
            req_headers["Authorization"] = f"Bearer {tok}"
            # Intentar primero el Router Oficial Serverless de Hugging Face (no consume ZeroGPU por IP si el token tiene permiso Inference Providers)
            for router_model in ("black-forest-labs/FLUX.1-schnell", "black-forest-labs/FLUX.1-dev"):
                try:
                    r_inf = requests.post(
                        f"https://router.huggingface.co/hf-inference/models/{router_model}",
                        headers=req_headers,
                        json={"inputs": prompt, "parameters": {"width": w, "height": h, "seed": seed}},
                        timeout=32,
                    )
                    if r_inf.status_code == 200 and "image" in (r_inf.headers.get("content-type") or ""):
                        return Image.open(io.BytesIO(r_inf.content)).convert("RGB"), ""
                    if r_inf.status_code == 403 and "sufficient permissions to call inference providers" in r_inf.text.lower():
                        last_error = (
                            "Tu Token de Hugging Face es de solo lectura ('Read') y ya agotó la cuota ZeroGPU de hoy. "
                            "Crea un token con el permiso 'Make calls to Inference Providers' en huggingface.co/settings/tokens"
                        )
                        break
                except Exception:
                    pass

        zero_left_count = 0
        for base_url, endpoint, data_args in spaces:
            try:
                call_resp = requests.post(
                    f"{base_url}{endpoint}",
                    json={"data": data_args},
                    timeout=18,
                    headers=req_headers,
                )
                if call_resp.status_code != 200:
                    last_error = f"HTTP {call_resp.status_code} en {base_url.split('//')[1][:25]}"
                    continue

                event_id = call_resp.json().get("event_id")
                if not event_id:
                    continue

                sse_resp = requests.get(
                    f"{base_url}{endpoint}/{event_id}",
                    timeout=55,
                    headers=req_headers,
                )
                img_url = None
                is_err = False
                cur_event = ""
                for line in sse_resp.text.splitlines():
                    if line.startswith("event:"):
                        cur_event = line.split(":", 1)[1].strip().lower()
                        if "error" in cur_event:
                            is_err = True
                    elif line.startswith("data:"):
                        raw_json = line[len("data:") :].strip()
                        if not raw_json or raw_json == "null":
                            continue
                        try:
                            payload = json.loads(raw_json)
                            if isinstance(payload, dict) and payload.get("error"):
                                err_str = str(payload["error"])
                                last_error = err_str[:140]
                                if "0s left" in err_str.lower():
                                    zero_left_count += 1
                            elif isinstance(payload, list) and payload and isinstance(payload[0], dict):
                                # Ignorar frames intermedios de 'generating' (ruido latente del paso 1); tomar solo 'complete'
                                if cur_event in ("complete", ""):
                                    cand_url = payload[0].get("url")
                                    if not cand_url and payload[0].get("path"):
                                        cand_url = f"{base_url}/gradio_api/file={payload[0]['path']}"
                                    if cand_url:
                                        img_url = cand_url
                        except Exception:
                            pass

                if img_url and not is_err:
                    img_bytes = requests.get(img_url, timeout=30, headers=req_headers).content
                    return Image.open(io.BytesIO(img_bytes)).convert("RGB"), ""
                if zero_left_count >= 2:
                    _EXHAUSTED_HF_TOKENS.add(tok)
                    break
            except Exception as exc:
                last_error = str(exc)

    return None, last_error


import threading as _threading
_GEMINI_PRO_LOCK = _threading.Lock()


def _apply_gemini_authuser_endpoints(authuser: int = 0) -> None:
    """Configura dinámicamente los endpoints de gemini_webapi para la cuenta /u/{authuser}/."""
    import sys
    from enum import StrEnum
    import gemini_webapi.client as _gclient
    import gemini_webapi.constants as _gconst
    import gemini_webapi.utils.get_access_token  # asegura registro del módulo en sys.modules

    u = max(0, min(9, int(authuser or 0)))
    prefix = f"/u/{u}" if u > 0 else ""

    class _DynamicEndpoint(StrEnum):
        GOOGLE = "https://www.google.com"
        INIT = f"https://gemini.google.com{prefix}/app"
        GENERATE = f"https://gemini.google.com{prefix}/_/BardChatUi/data/assistant.lamda.BardFrontendService/StreamGenerate"
        ROTATE_COOKIES = "https://accounts.google.com/RotateCookies"
        UPLOAD = "https://content-push.googleapis.com/upload"
        BATCH_EXEC = f"https://gemini.google.com{prefix}/_/BardChatUi/data/batchexecute"

    _gconst.Endpoint = _DynamicEndpoint
    _gclient.Endpoint = _DynamicEndpoint
    for mod_name in ("gemini_webapi.utils.get_access_token", "gemini_webapi.utils.rotate_1psidts"):
        mod = sys.modules.get(mod_name)
        if mod is not None and hasattr(mod, "Endpoint"):
            mod.Endpoint = _DynamicEndpoint


def _inject_google_authuser(url: str, authuser: int) -> str:
    """Agrega authuser={N} en URLs de Google sin sobrescribir parámetros existentes ni URLs firmadas."""
    if not url or authuser <= 0 or not url.startswith(("http://", "https://")):
        return url
    from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

    p = urlparse(url)
    host = (p.hostname or "").lower()
    is_google_host = any(
        host == dom or host.endswith(f".{dom}")
        for dom in ("google.com", "googleusercontent.com", "googleapis.com")
    )
    if not is_google_host:
        return url
    if "Signature=" in p.query or "X-Goog-Signature=" in p.query:
        return url
    q_list = parse_qsl(p.query, keep_blank_values=True)
    if any(k == "authuser" for k, _ in q_list):
        return url
    q_list.append(("authuser", str(authuser)))
    return urlunparse(p._replace(query=urlencode(q_list, doseq=True)))


async def _download_gemini_generated_image(
    client: Any,
    img: Any,
    authuser: int = 0,
) -> tuple[Optional[Image.Image], str]:
    """Descarga imágenes generadas por Gemini Pro preservando authuser={N} y cookies en cada redirección."""
    from urllib.parse import urljoin, urlparse, urlunparse
    import curl_cffi.requests as _creq

    u = max(0, min(9, int(authuser or 0)))
    referer = f"https://gemini.google.com/u/{u}/" if u > 0 else "https://gemini.google.com/"
    headers = {
        "Origin": "https://gemini.google.com",
        "Referer": referer,
        "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
    }

    async def _fetch_following_authuser(sess: Any, start_url: str) -> tuple[Optional[Image.Image], int, str]:
        curr_url = start_url
        for _ in range(8):
            curr_url = _inject_google_authuser(curr_url, u)
            r = await sess.get(curr_url, headers=headers, allow_redirects=False, timeout=45)
            if r.status_code in (301, 302, 303, 307, 308):
                loc = (r.headers.get("location") or "").strip()
                if not loc:
                    return None, r.status_code, "Redirección vacía"
                curr_url = urljoin(curr_url, loc)
                continue
            if r.status_code == 200:
                ct = (r.headers.get("content-type") or "").lower()
                if "text" in ct:
                    body_text = (r.text or "").strip()
                    if body_text.startswith(("http://", "https://")):
                        curr_url = body_text
                        continue
                try:
                    im = Image.open(io.BytesIO(r.content)).convert("RGB")
                    return im, 200, ""
                except Exception:
                    return None, 200, f"Respuesta no-imagen ({ct[:40]})"
            return None, r.status_code, f"HTTP {r.status_code}"
        return None, 310, "Demasiadas redirecciones"

    candidates: list[tuple[str, str]] = []
    seen_urls: set[str] = set()

    def _add_candidate(label: str, raw_url: str) -> None:
        clean_u = (raw_url or "").strip()
        if clean_u and clean_u not in seen_urls:
            seen_urls.add(clean_u)
            candidates.append((label, clean_u))

    if all([
        getattr(img, "cid", ""),
        getattr(img, "rid", ""),
        getattr(img, "rcid", ""),
        getattr(img, "image_id", ""),
    ]):
        try:
            orig_url = await client._get_full_size_image(
                cid=img.cid,
                rid=img.rid,
                rcid=img.rcid,
                image_id=img.image_id,
            )
            if orig_url:
                _add_candidate("rpc_full_alr", f"{orig_url}=d-I?alr=yes")
                _add_candidate("rpc_full_direct", f"{orig_url}=s2048-rj")
        except Exception as exc_rpc:
            logger.debug(f"No se pudo obtener URL full_size vía RPC: {exc_rpc}")

    base_url = (getattr(img, "url", "") or "").strip()
    if base_url:
        if "=s1024-rj" in base_url:
            url_2048 = base_url.replace("=s1024-rj", "=s2048-rj")
            url_1024 = base_url
        elif "=s2048-rj" in base_url:
            url_2048 = base_url
            url_1024 = base_url.replace("=s2048-rj", "=s1024-rj")
        elif "=d" in base_url:
            url_2048 = base_url
            url_1024 = base_url
        else:
            url_2048 = f"{base_url}=s2048-rj"
            url_1024 = f"{base_url}=s1024-rj"

        _add_candidate("url_2048_alr", f"{url_2048}?alr=yes" if "?" not in url_2048 else f"{url_2048}&alr=yes")
        _add_candidate("url_2048", url_2048)
        if u > 0 and "lh3.googleusercontent.com/" in url_2048:
            p_2048 = urlparse(url_2048)
            if "/u/" not in p_2048.path:
                _add_candidate("url_2048_upath", urlunparse(p_2048._replace(path=f"/u/{u}{p_2048.path}")))
        _add_candidate("url_1024", url_1024)
        _add_candidate("url_raw", base_url)

    sess = getattr(client, "client", None)
    close_sess = False
    if sess is None:
        sess = _creq.AsyncSession(impersonate="chrome124", cookies=getattr(client, "cookies", None))
        close_sess = True

    last_status = 0
    last_err = "Sin URL de imagen"
    try:
        for label, cand_url in candidates:
            try:
                im, status, err = await _fetch_following_authuser(sess, cand_url)
                if im is not None:
                    return im, ""
                last_status = status
                last_err = f"{label}: {err}"
                logger.debug(f"[GEMINI_PRO] Candidata fallida ({last_err})")
            except Exception as exc_cand:
                last_err = f"{label}: {exc_cand}"
                logger.debug(f"[GEMINI_PRO] Excepción en candidata ({last_err})")

        if u == 0 and hasattr(img, "save"):
            tmp_dir = Path(__file__).parent / "outputs" / "gemini_web_tmp"
            tmp_dir.mkdir(parents=True, exist_ok=True)
            fname = f"gweb_{int(time.time() * 1000)}_{random.randint(100, 999)}.png"
            saved_file = await img.save(path=str(tmp_dir), filename=fname, full_size=True)
            if saved_file and Path(saved_file).exists():
                im = Image.open(saved_file).convert("RGB")
                try:
                    Path(saved_file).unlink(missing_ok=True)
                except Exception:
                    pass
                return im, ""
    finally:
        if close_sess:
            try:
                await sess.close()
            except Exception:
                pass

    if last_status == 403 and u > 0:
        logger.warning(f"[GEMINI_PRO] HTTP 403 en todas las candidatas ({len(candidates)}) para /u/{u}/: {last_err}")
    return None, f"Error downloading image: {last_status or 'unknown'} ({last_err})"


def _format_gemini_pro_image_prompts(
    prompt: str,
    aspect_str: str,
    narration_es: Optional[str] = None,
    visual_bible_summary: Optional[str] = None,
    has_reference_image: bool = False,
) -> tuple[str, str]:
    """Construye el prompt dual colocando SIEMPRE el estilo 2D primero (con bloqueo anti-fotorrealismo),
    seguido de continuidad visual, composición exacta y la intención literal del narrador."""
    if "STYLE:" in prompt:
        raw_scene_p, raw_style_p = prompt.split("STYLE:", 1)
        scene_part = raw_scene_p.replace("SCENE TO DRAW:", "").strip().rstrip(".")
        style_part = raw_style_p.strip()
    else:
        scene_part = prompt.replace("SCENE TO DRAW:", "").strip()
        style_part = ""

    style_low = style_part.lower()
    is_2d_style = any(
        k in style_low
        for k in (
            "2d", "cartoon", "stickman", "stick figure", "stick-figure",
            "vector", "cel-shading", "sketch", "hand-drawn", "line art", "flat",
        )
    )
    anti_photo_guard = (
        " STRICT RULE: Strictly flat 2D illustrated style — NO photorealism, NO 3D render, NO photography, NO realistic human skin or faces."
        if is_2d_style
        else ""
    )
    clean_nar = re.sub(r'["«»\n\r]+', " ", (narration_es or "").strip())
    clean_nar = re.sub(r"\s{2,}", " ", clean_nar).strip()[:280]
    clean_vb = (visual_bible_summary or "").strip()[:240]

    continuity_line = f"\nSTORY CONTINUITY: {clean_vb}" if clean_vb else ""
    ref_line = (
        "\nCHARACTER & STYLE REFERENCE: Match the EXACT 2D drawing style, line weight, stickman head/body proportions, "
        "and muted color palette of the attached reference image, while creating a COMPLETELY NEW scene, pose, and "
        "background that literally depicts the new narration below."
        if has_reference_image
        else ""
    )
    intent_line = (
        f'\nNARRATOR INTENT TO ILLUSTRATE VISUALLY (DO NOT render any of these words as text — draw the exact visual meaning): "{clean_nar}"'
        if clean_nar
        else ""
    )

    if style_part:
        detail_cue = "clean composition" if is_2d_style else "rich details"
        full_prompt = (
            f"Generate an image ({aspect_str}) using your image generation tool.\n"
            f"STRICT VISUAL STYLE (MUST FOLLOW): {style_part}{anti_photo_guard}"
            f"{ref_line}"
            f"{continuity_line}\n"
            f"SCENE TO DRAW ({detail_cue}, no text, no letters, no watermark): {scene_part}"
            f"{intent_line}"
        )
        retry_vb = f" Continuity: {clean_vb}." if clean_vb else ""
        retry_ref = " Match the exact 2D line style and stickman proportions of the attached reference image in a brand-new pose and scene." if has_reference_image else ""
        retry_intent = f' Exact spoken meaning to depict visually (no text): "{clean_nar}".' if clean_nar else ""
        retry_prompt = (
            f"Generate an image using your image generation tool ({aspect_str}). "
            f"STRICT ART STYLE: {style_part}.{anti_photo_guard}{retry_ref}{retry_vb} "
            f"SCENE: {scene_part}.{retry_intent} No text, no watermark."
        )
    else:
        full_prompt = (
            f"Generate a high-quality image ({aspect_str}) using your image generation tool. "
            f"Depict the following scene with rich details, no text, no letters, no watermark:\n\n"
            f"{prompt}{ref_line}{continuity_line}{intent_line}"
        )
        retry_prompt = (
            f"Generate an image using your image generation tool ({aspect_str}): {scene_part}. "
            "No text, no watermark."
        )
    return full_prompt, retry_prompt


def _run_gemini_pro_image_prompts(
    full_prompt: str,
    retry_prompt: str,
    reference_image_path: Optional[Path] = None,
) -> tuple[Optional[Image.Image], str]:
    """Ejecuta generación + reintento + descarga multicuenta con la sesión autenticada de Gemini Pro Web."""
    psid = (IMAGE_SETTINGS.get("gemini_1psid") or "").strip()
    psidts = (IMAGE_SETTINGS.get("gemini_1psidts") or "").strip() or None
    extra_cookies: list[dict[str, Any]] = IMAGE_SETTINGS.get("gemini_cookies_list") or []
    if not psid and not extra_cookies:
        return (
            None,
            "Falta conectar tu sesión de Gemini Pro. Haz clic en '🌐 Conectar Gemini Pro en 1 Clic (Captura Automática)' en '🔑 Configurar Motor de Imágenes'.",
        )

    import asyncio
    import sys
    from gemini_webapi import GeminiClient

    try:
        import gemini_webapi.utils.load_browser_cookies as _lbc
        _lbc.load_browser_cookies = lambda *a, **k: {}
        gat_mod = sys.modules.get("gemini_webapi.utils.get_access_token")
        if gat_mod is not None:
            gat_mod.load_browser_cookies = lambda *a, **k: {}
            if not getattr(gat_mod, "_patched_safe_extract", False):
                _orig_extract = gat_mod._extract_payload

                def _safe_extract_payload(response):
                    url_str = str(getattr(response, "url", "") or "")
                    txt_str = getattr(response, "text", "") or ""
                    if (
                        "accounts.google.com" in url_str
                        or "ServiceLogin" in url_str
                        or "boq_identityfrontend" in txt_str
                    ):
                        return None
                    return _orig_extract(response)

                gat_mod._extract_payload = _safe_extract_payload
                gat_mod._patched_safe_extract = True
    except Exception:
        pass

    files = [str(reference_image_path)] if (reference_image_path and reference_image_path.exists()) else None

    async def _async_gen() -> tuple[Optional[Image.Image], str]:
        authuser = max(0, min(9, int(IMAGE_SETTINGS.get("gemini_authuser") or 0)))
        _apply_gemini_authuser_endpoints(authuser)
        client = GeminiClient(psid or None, psidts)
        osid_val = (IMAGE_SETTINGS.get("gemini_osid") or "").strip()

        for c in extra_cookies:
            c_name = (c.get("name") or "").strip()
            c_val = (c.get("value") or "").strip().replace("`$", "$")
            c_dom = (c.get("domain") or ".google.com").strip()
            if c_name in ("__Secure-1PSID", "__Secure-1PSIDTS"):
                continue
            if c_name and c_val:
                client._cookies.set(c_name, c_val, domain=c_dom, secure=True)

        if osid_val:
            if "ACgYKARoS" in osid_val:
                client._cookies.set("OSID", osid_val, domain="gemini.google.com", secure=True)
            else:
                client._cookies.set("__Secure-OSID", osid_val, domain="gemini.google.com", secure=True)
        if psid:
            client._cookies.set("__Secure-1PSID", psid, domain=".google.com", secure=True)
        if psidts:
            client._cookies.set("__Secure-1PSIDTS", psidts, domain=".google.com", secure=True)

        def _persist_rotated_ts() -> None:
            try:
                live_ts = client.cookies.get("__Secure-1PSIDTS")
                if live_ts and live_ts != IMAGE_SETTINGS.get("gemini_1psidts"):
                    IMAGE_SETTINGS["gemini_1psidts"] = live_ts
                    for c in (IMAGE_SETTINGS.get("gemini_cookies_list") or []):
                        if c.get("name") in ("__Secure-1PSIDTS", "__Secure-3PSIDTS"):
                            c["value"] = live_ts
                    sf = Path(__file__).parent / "settings.json"
                    sf.write_text(json.dumps(IMAGE_SETTINGS, ensure_ascii=False, indent=2), encoding="utf-8")
            except Exception:
                pass

        try:
            await client.init(timeout=120, watchdog_timeout=90, auto_close=False, auto_refresh=False)
            _persist_rotated_ts()

            acc_status = getattr(client, "account_status", None)
            if acc_status == 1016 or str(acc_status).endswith("UNAUTHENTICATED"):
                return (
                    None,
                    "Google indicó que las cookies guardadas deben actualizarse. En gemini.google.com abre F12 → Network (Red), presiona Ctrl+E (o el botón rojo 🔴 arriba a la izquierda de F12) para pausar nuevas filas, haz clic derecho en la última fila → Copy → Copy as PowerShell (o Copy as cURL cmd), pégalo en 'Opción 1: Pegar cURL' y pulsa ⚡ Sincronizar Sesión.",
                )

            response = await client.generate_content(full_prompt, files=files, temporary=True)
            _persist_rotated_ts()
            txt_first = (response.text or "").strip()
            if not response.images and (
                "Solo soy una IA que trabaja con textos" in txt_first
                or "text-based AI" in txt_first
                or "can't create it" in txt_first
                or "I can try to find an image" in txt_first
            ):
                return (
                    None,
                    "Tu sesión de Gemini Pro bajó a modo invitado sin generador de imágenes. Haz clic en '🌐 Conectar Gemini Pro en 1 Clic (Captura Automática)' en '🔑 Configurar Motor de Imágenes' para sincronizar todas las cookies de sesión.",
                )

            if not response.images:
                await asyncio.sleep(1.5)
                response = await client.generate_content(
                    retry_prompt,
                    files=files,
                    temporary=True,
                )
            if not response.images:
                txt_preview = (response.text or "").strip()[:140]
                return None, f"Gemini Pro respondió con texto sin imagen ({txt_preview})"

            im, dl_err = await _download_gemini_generated_image(client, response.images[0], authuser=authuser)
            if im is not None:
                return im, ""
            return None, dl_err or "No se pudo descargar la imagen generada desde Gemini Pro"
        except Exception as exc:
            return None, f"Sesión de Gemini Pro: {exc}"
        finally:
            try:
                await client.close()
            except Exception:
                pass

    with _GEMINI_PRO_LOCK:
        res_box: list[tuple[Optional[Image.Image], str]] = [(None, "Tiempo de espera agotado en Gemini Pro")]

        def _runner():
            try:
                res_box[0] = asyncio.run(_async_gen())
            except Exception as exc:
                res_box[0] = (None, f"Gemini Pro: {exc}")

        t = _threading.Thread(target=_runner, daemon=True)
        t.start()
        t.join(timeout=135)
        return res_box[0]


def _generate_with_gemini_pro_web(
    prompt: str,
    width: int,
    height: int,
    reference_image_path: Optional[Path] = None,
    narration_es: Optional[str] = None,
    visual_bible_summary: Optional[str] = None,
) -> tuple[Optional[Image.Image], str]:
    """Usa directamente la suscripción de Gemini Pro (gemini.google.com) del usuario mediante gemini-webapi
    para generar ilustraciones con Nano Banana / Imagen 3 sin pagar API adicional."""
    aspect_str = "16:9 widescreen horizontal landscape" if width >= height else "9:16 vertical portrait"
    has_ref = bool(reference_image_path and reference_image_path.exists())
    full_prompt, retry_prompt = _format_gemini_pro_image_prompts(
        prompt,
        aspect_str,
        narration_es=narration_es,
        visual_bible_summary=visual_bible_summary,
        has_reference_image=has_ref,
    )
    return _run_gemini_pro_image_prompts(full_prompt, retry_prompt, reference_image_path)


def design_viral_cover_concept_from_script(
    full_script_text: str,
    style_prompt: str = "",
    avoid_headline: str = "",
    variation: bool = False,
) -> dict[str, str]:
    """Analiza el guion completo del proyecto con IA para proponer:
    - headline: titular viral corto y natural en español (2 a 4 palabras, gramática impecable)
    - visual_concept_en: concepto visual de portada de alto CTR en inglés fiel al guion."""
    clean_script = (full_script_text or "").strip()[:1800]
    if not clean_script:
        return {"headline": "", "visual_concept_en": ""}

    avoid_note = (
        f'\nIMPORTANTE (variación): NO repitas el titular anterior ("{avoid_headline}"); propón un enfoque y titular distintos.'
        if (avoid_headline or "").strip()
        else ""
    )
    style_hint = f"\nESTILO VISUAL DEL CANAL: {style_prompt.strip()[:220]}" if (style_prompt or "").strip() else ""

    sys_p = (
        "Eres un Director Creativo experto en portadas virales de YouTube de altísimo CTR (estilo divulgación visual y curiosidades). "
        "Siempre respondes ÚNICAMENTE en JSON válido."
    )
    user_p = (
        "Analiza el siguiente GUION COMPLETO y diseña la MEJOR portada posible para atraer clics:\n\n"
        f"GUION:\n{clean_script}\n"
        f"{style_hint}{avoid_note}\n\n"
        "REGLAS ESTRICTAS PARA EL TITULAR ('headline'):\n"
        "1. Debe estar en ESPAÑOL PERFECTO Y NATURAL (2 a 4 palabras máximo, <= 26 caracteres, con sentido completo por sí solo).\n"
        "2. Ejemplos buenos: '¡NO PUEDE MORIR!', '¡ESTÁN VIVOS!', '¡NO ERA UNA FLOR!', '¿ES INMORTAL?', 'EL TRUCO OCULTO', 'MÁS PROFUNDO QUE TODO'.\n"
        "3. PROHIBIDO juntar palabras rotas sin sentido o verbos sueltos en infinitivo (NUNCA cosas como '¡MEDUSA TENER!' o '¡CUERPO PODER!').\n"
        "4. Resume la revelación o misterio central de TODO el guion, no solo la primera palabra.\n\n"
        "Devuelve ÚNICAMENTE este JSON:\n"
        "{\n"
        '  "headline": "TITULAR CORTO EN ESPAÑOL NATURAL",\n'
        '  "visual_concept_en": "25 to 40 words in English describing the single most dramatic, unmistakable visual focal scene from the script for a YouTube thumbnail"\n'
        "}"
    )

    raw = generate_free_llm_text(
        user_prompt=user_p,
        system_prompt=sys_p,
        json_mode=True,
        temperature=0.65 if variation else 0.45,
        timeout_sec=22,
        max_output_tokens=600,
    )
    if not raw:
        return {"headline": "", "visual_concept_en": ""}

    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip(), flags=re.DOTALL).strip()
    parsed = None
    try:
        parsed = json.loads(cleaned)
    except Exception:
        m_obj = re.search(r"\{[\s\S]*\}", cleaned)
        if m_obj:
            try:
                parsed = json.loads(m_obj.group(0))
            except Exception:
                parsed = None
    if not isinstance(parsed, dict):
        return {"headline": "", "visual_concept_en": ""}

    headline = re.sub(r"[\"«»*#]", "", str(parsed.get("headline") or "")).strip()
    headline = re.sub(r"\s+", " ", headline).strip().upper()
    if len(headline) < 2 or len(headline) > 36 or len(headline.split()) > 6:
        headline = ""

    visual_concept_en = re.sub(r"\s+", " ", str(parsed.get("visual_concept_en") or "")).strip()
    return {"headline": headline, "visual_concept_en": visual_concept_en}


def _build_viral_cover_prompt(
    topic_context: str,
    hook_text: str = "",
    aspect_ratio: str = "16:9",
    style_key: str = "none",
    custom_style_prompt: str = "",
    include_text: bool = True,
    custom_idea: str = "",
    variation: bool = False,
    visual_concept_en: str = "",
) -> tuple[str, str]:
    """Construye prompt principal y de reintento optimizados para generar portadas virales de YouTube con Gemini Pro."""
    aspect_str = (
        "9:16 vertical portrait YouTube Shorts / TikTok cover"
        if aspect_ratio == "9:16"
        else "16:9 widescreen horizontal YouTube thumbnail"
    )
    style_part = (custom_style_prompt or "").strip() or STYLE_PRESETS.get(style_key, "").strip()
    style_low = style_part.lower()
    is_2d_style = any(
        k in style_low
        for k in (
            "2d", "cartoon", "stickman", "stick figure", "stick-figure",
            "vector", "cel-shading", "sketch", "hand-drawn", "line art", "flat",
        )
    )
    anti_photo_guard = (
        " STRICT RULE: Strictly flat 2D illustrated cartoon style — NO photorealism, NO 3D render, NO real human faces, NO photography."
        if is_2d_style
        else ""
    )

    raw_ctx = (topic_context or "").strip()[:420]
    if (visual_concept_en or "").strip():
        topic_en = visual_concept_en.strip()
    else:
        topic_en = translate_es_to_en(raw_ctx) if raw_ctx else "Surprising scientific or historical mystery reveal"
    clean_hook = re.sub(r'["«»]', "", (hook_text or "").strip())

    if include_text and clean_hook:
        text_rule = (
            f'TEXT OVERLAY REQUIREMENT: Integrate ONLY the exact bold Spanish headline "{clean_hook}" '
            "in huge, ultra-legible impact display lettering (bright yellow and crisp white fill with thick black outline "
            "and drop shadow), spelled 100% accurately, placed cleanly without covering the character's face. "
            "Do NOT add any other random words, logos, or watermarks."
        )
        retry_text = f'Integrate ONLY the exact Spanish headline "{clean_hook}" in huge bold yellow/white letters with black outline.'
    else:
        text_rule = (
            "NO TEXT RULE: Absolutely NO text, NO letters, NO numbers, NO logos, NO watermarks; "
            "leave clean visual breathing room on one side."
        )
        retry_text = "Absolutely NO text, NO letters, NO watermark."

    idea_rule = f"\nEXTRA CREATIVE DIRECTION FROM CREATOR: {custom_idea.strip()}" if (custom_idea or "").strip() else ""
    var_rule = (
        "\nCREATE A FRESH ALTERNATIVE CONCEPT: use a different bold angle, dramatic color contrast, "
        "and visual focal point than a standard shot."
        if variation
        else ""
    )
    style_line = (
        f"STRICT VISUAL STYLE (MUST FOLLOW): {style_part}{anti_photo_guard}\n"
        if style_part
        else "STRICT VISUAL STYLE: Ultra-eye-catching, high-contrast viral YouTube thumbnail illustration.\n"
    )

    full_prompt = (
        f"Design and generate the BEST possible viral {aspect_str} using your image generation tool.\n"
        f"{style_line}"
        "VIRAL THUMBNAIL COMPOSITION RULES:\n"
        "- Instant 0.5-second readability on a small phone screen (rule of thirds).\n"
        "- ONE colossal, unmistakable focal subject or visual conflict in crisp foreground, exaggerated expressive reaction "
        "(wide eyes, awe/shock if a character or stickman is present), and high color contrast.\n"
        "- Dramatic rim/warm lighting separating the hero subject from a clean background.\n"
        f"{text_rule}{idea_rule}{var_rule}\n"
        f"VIDEO TOPIC & VISUAL SUBJECT: {topic_en}"
    )

    retry_style = f"STRICT VISUAL STYLE: {style_part}.{anti_photo_guard} " if style_part else ""
    retry_prompt = (
        f"Generate a viral high-CTR {aspect_str} using your image generation tool. "
        f"{retry_style}Big close-up focal subject, dramatic contrast, {retry_text} "
        f"Topic: {topic_en[:240]}"
    )
    return full_prompt, retry_prompt


def generate_viral_cover_with_gemini_pro(
    topic_context: str,
    hook_text: str = "",
    aspect_ratio: str = "16:9",
    style_key: str = "none",
    custom_style_prompt: str = "",
    reference_image_path: Optional[Path] = None,
    include_text: bool = True,
    custom_idea: str = "",
    variation: bool = False,
    visual_concept_en: str = "",
) -> tuple[Optional[Image.Image], str, str]:
    """Genera una portada viral personalizada directamente con Gemini Pro y devuelve (Imagen, prompt_usado, error)."""
    full_prompt, retry_prompt = _build_viral_cover_prompt(
        topic_context=topic_context,
        hook_text=hook_text,
        aspect_ratio=aspect_ratio,
        style_key=style_key,
        custom_style_prompt=custom_style_prompt,
        include_text=include_text,
        custom_idea=custom_idea,
        variation=variation,
        visual_concept_en=visual_concept_en,
    )
    im, err = _run_gemini_pro_image_prompts(full_prompt, retry_prompt, reference_image_path)
    return im, full_prompt, err


def _is_gemini_rate_limit_error(msg: str) -> bool:
    """Detecta límites temporales anti-ráfaga / cuota de Gemini Pro Web (1095, 1100, 1060, 1037)."""
    low = str(msg or "").lower()
    if not low:
        return False
    return any(
        m in low
        for m in ("1095", "1100", "1060", "1037", "usage limit", "rate limit", "temporarily blocked")
    )


def generate_image_for_scene(
    prompt: str,
    width: int,
    height: int,
    dest_path: Path,
    seed: Optional[int] = None,
    reference_image_path: Optional[Path] = None,
    color_match_strength: float = 0.45,
    narration_es: Optional[str] = None,
    visual_bible_summary: Optional[str] = None,
) -> Path:
    """Genera la imagen de una escena EXCLUSIVAMENTE con tu suscripción de Gemini Pro
    (sin respaldos a Pollinations, Hugging Face, MagicStudio ni otros motores para no mezclar estilos)."""
    if seed is None:
        seed = random.randint(1000, 9999999)

    generated_img, last_error = _generate_with_gemini_pro_web(
        prompt,
        width,
        height,
        reference_image_path,
        narration_es=narration_es,
        visual_bible_summary=visual_bible_summary,
    )
    if generated_img is None:
        err_low = str(last_error or "").lower()
        auth_markers = (
            "unauthenticated",
            "cookie",
            "1psid",
            "faltan",
            "expirad",
            "inicia sesión",
            "autenticadas",
            "1016",
            "rechazó la sesión",
            "modo invitado",
        )
        is_auth = any(m in err_low for m in auth_markers)
        is_rate_limit = _is_gemini_rate_limit_error(err_low)

        if is_rate_limit and reference_image_path is not None and reference_image_path.exists():
            # Fallback 1x SIN archivo adjunto: muchas veces el error 1095/1100 surge por el límite de subida de imágenes
            # de referencia; mantenemos el prompt Stickman 2D + Biblia Visual y el color-match local post-descarga.
            logger.warning(
                f"[GEMINI_PRO] Error {last_error} con imagen adjunta; reintentando 1 vez SIN adjunto (solo prompt 2D + Biblia Visual)..."
            )
            generated_img, last_error = _generate_with_gemini_pro_web(
                prompt,
                width,
                height,
                None,
                narration_es=narration_es,
                visual_bible_summary=visual_bible_summary,
            )
            err_low = str(last_error or "").lower()
            is_rate_limit = _is_gemini_rate_limit_error(err_low)
        elif (not is_auth) and (not is_rate_limit):
            logger.warning(f"[GEMINI_PRO] Error transitorio ({last_error}); reintentando una vez en 2.5s...")
            time.sleep(2.5)
            generated_img, last_error = _generate_with_gemini_pro_web(
                prompt,
                width,
                height,
                reference_image_path,
                narration_es=narration_es,
                visual_bible_summary=visual_bible_summary,
            )

    if generated_img is None:
        logger.warning(f"[GEMINI_PRO] Falló generación exclusiva con Gemini Pro: {last_error}")
        raise RuntimeError(str(last_error or "Gemini Pro no pudo generar la imagen."))

    used_provider = "gemini_pro"
    generated_img = _crop_and_resize_to_target(generated_img, width, height)

    # Si el estilo pide fondo blanco puro (ej: boceto en papel blanco / stick figures), no teñir el blanco con color_match
    prompt_low = prompt.lower()
    is_white_bg_sketch = "white background" in prompt_low or "white paper" in prompt_low
    effective_strength = 0.0 if is_white_bg_sketch else (color_match_strength * 0.45 if used_provider == "gemini" else color_match_strength)
    if reference_image_path and reference_image_path.exists() and effective_strength > 0:
        try:
            ref_img = Image.open(reference_image_path).convert("RGB")
            generated_img = apply_reference_color_match(generated_img, ref_img, strength=effective_strength)
        except Exception:
            pass

    dest_path.parent.mkdir(parents=True, exist_ok=True)
    generated_img.save(dest_path, format="PNG")
    return dest_path


def audit_scene_image_alignment_with_gemini_pro(
    image_path: Path,
    narration_es: str,
    current_prompt: str,
    visual_bible: Optional[dict[str, Any]] = None,
    custom_style_prompt: str = "",
) -> dict[str, Any]:
    """Usa Gemini Pro Vision para auditar si una imagen realmente ilustra lo que dice el narrador,
    respeta el estilo 2D Stickman y está libre de texto no deseado; si falla coincidencia, propone prompt corregido."""
    psid = str(IMAGE_SETTINGS.get("gemini_1psid") or "").strip()
    psidts = str(IMAGE_SETTINGS.get("gemini_1psidts") or "").strip()
    if not (psid and psidts):
        return {
            "error": "Faltan cookies activas de Gemini Pro para auditar visualmente.",
            "auth_error": True,
        }
    if not image_path or not image_path.exists():
        return {"error": "No existe la imagen en disco para esta escena."}

    vb_summary = format_visual_bible_summary(visual_bible)
    style_hint = (custom_style_prompt or "").strip()[:200]
    vision_prompt = (
        "Evalúa estrictamente esta imagen generada para un video educativo 2D.\n"
        f"NARRACIÓN EXACTA DEL LOCUTOR (ES): \"{narration_es}\"\n"
        f"{('BIBLIA VISUAL DEL VIDEO: ' + vb_summary + chr(10)) if vb_summary else ''}"
        f"{('ESTILO 2D ESPERADO: ' + style_hint + chr(10)) if style_hint else ''}"
        f"PROMPT ACTUAL UTILIZADO: {current_prompt[:320]}\n\n"
        "Devuelve ÚNICAMENTE un objeto JSON válido con estas claves exactas:\n"
        "{\n"
        '  "match_score": 0-100,\n'
        '  "aligned": true o false (>=75 es aligned=true),\n'
        '  "style_consistent": true o false (¿mantiene el estilo 2D cartoon/stickman sin volverse fotorrealista o 3D?),\n'
        '  "has_unwanted_text": true o false (¿aparecen letras, palabras o marcas no deseadas?),\n'
        '  "reason_es": "1 oración clara en español explicando qué coincide o qué falta respecto a lo que dice el narrador",\n'
        '  "improved_scene_en": "Si match_score < 75 o style_consistent es false o has_unwanted_text es true, escribe aquí una NUEVA descripción visual en inglés (35-55 palabras, sin texto, con el estilo stickman/2D y los elementos literales exactos que faltaron); de lo contrario cadena vacía"\n'
        "}"
    )

    import asyncio
    from gemini_webapi import GeminiClient

    _patch_gemini_webapi_cookie_loader()
    res_box: list[dict[str, Any]] = [{"error": "Tiempo de espera agotado al auditar imagen con Gemini Pro."}]

    async def _run_vision_audit() -> dict[str, Any]:
        _apply_gemini_authuser_endpoints(int(IMAGE_SETTINGS.get("gemini_authuser") or 0))
        client = GeminiClient(psid or None, psidts)
        _configure_gemini_web_client_cookies(client, psid, psidts)
        try:
            await asyncio.wait_for(client.init(timeout=20, auto_close=False, auto_refresh=False), timeout=22)
            _persist_gemini_rotated_ts(client)
            acc_status = getattr(client, "account_status", None)
            if (
                acc_status == 1016
                or str(acc_status).endswith("UNAUTHENTICATED")
                or not getattr(client, "access_token", None)
            ):
                return {
                    "error": "Sesión de Gemini Pro expirada (UNAUTHENTICATED). Reconecta Gemini Pro arriba.",
                    "auth_error": True,
                }
            resp = await asyncio.wait_for(
                client.generate_content(vision_prompt, files=[str(image_path)], temporary=True),
                timeout=35,
            )
            parsed = _parse_json_object_safe(getattr(resp, "text", None))
            if not parsed:
                return {"error": "Gemini Pro Vision no devolvió un JSON válido de auditoría."}
            try:
                score = max(0, min(100, int(parsed.get("match_score", 0))))
            except Exception:
                score = 0
            aligned = bool(parsed.get("aligned", score >= 75)) and score >= 75
            style_ok = bool(parsed.get("style_consistent", True))
            unwanted_txt = bool(parsed.get("has_unwanted_text", False))
            if not style_ok or unwanted_txt:
                aligned = False
            return {
                "match_score": score,
                "aligned": aligned,
                "style_consistent": style_ok,
                "has_unwanted_text": unwanted_txt,
                "reason_es": str(parsed.get("reason_es") or "").strip(),
                "improved_scene_en": str(parsed.get("improved_scene_en") or "").strip(),
                "auth_error": False,
            }
        except asyncio.TimeoutError:
            return {"error": "Tiempo límite excedido en Gemini Pro Vision."}
        except Exception as exc:
            return {"error": f"Error al auditar imagen: {type(exc).__name__}"}
        finally:
            try:
                await asyncio.wait_for(client.close(), timeout=4)
            except Exception:
                pass

    def _runner() -> None:
        try:
            with _GEMINI_PRO_LOCK:
                res_box[0] = asyncio.run(_run_vision_audit())
        except Exception as exc:
            res_box[0] = {"error": f"Error en auditoría visual: {type(exc).__name__}"}

    th = _threading.Thread(target=_runner, daemon=True)
    th.start()
    th.join(timeout=45)
    return res_box[0]


def _load_ui_font(size: int, bold: bool = True) -> ImageFont.ImageFont:
    """Carga una fuente TrueType compatible con Windows (Arial/Segoe) y Linux/Docker (DejaVu)."""
    names = (
        ("arialbd.ttf", "segoeuib.ttf", "DejaVuSans-Bold.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")
        if bold
        else ("arial.ttf", "segoeui.ttf", "DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")
    )
    for name in names:
        try:
            return ImageFont.truetype(name, size)
        except Exception:
            continue
    return ImageFont.load_default()


def _draw_subtitle_on_image(img: Image.Image, text: str) -> Image.Image:
    out = img.copy().convert("RGBA")
    overlay = Image.new("RGBA", out.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)

    w, h = out.size
    font_size = max(22, int(h * 0.036))
    font = _load_ui_font(font_size, bold=True)

    max_chars_per_line = max(28, int(w / (font_size * 0.58)))
    lines = textwrap.wrap(text, width=max_chars_per_line)
    if len(lines) > 3:
        lines = lines[:3]
        lines[-1] += "..."

    line_height = int(font_size * 1.32)
    total_h = len(lines) * line_height + 24
    box_w = int(w * 0.88)
    box_x = (w - box_w) // 2
    box_y = h - total_h - int(h * 0.06)

    draw.rounded_rectangle(
        [box_x, box_y, box_x + box_w, box_y + total_h],
        radius=16,
        fill=(10, 14, 26, 205),
    )

    curr_y = box_y + 12
    for line in lines:
        bbox = draw.textbbox((0, 0), line, font=font)
        tw = bbox[2] - bbox[0]
        tx = (w - tw) // 2
        draw.text((tx, curr_y), line, font=font, fill=(255, 255, 255, 255))
        curr_y += line_height

    return Image.alpha_composite(out, overlay).convert("RGB")


def _create_placeholder_image(
    width: int,
    height: int,
    scene_idx: int,
    text: str,
    ts_label: str,
    draw_sub: bool = True,
) -> Image.Image:
    img = Image.new("RGB", (width, height), (15, 23, 42))
    draw = ImageDraw.Draw(img)
    draw.rectangle([40, 40, width - 40, height - 40], outline=(99, 102, 241), width=3)
    font_title = _load_ui_font(34, bold=False)
    draw.text((80, 80), f"Escena #{scene_idx}  [{ts_label}]", fill=(165, 180, 252), font=font_title)
    return _draw_subtitle_on_image(img, text) if draw_sub else img


# ==============================================================================
# 1. GENERADOR DE SUBTÍTULOS DINÁMICOS (.ASS) ESTILO VIRAL / HORMOZI / DOCUMENTAL
# ==============================================================================

def _format_ass_time(seconds: float) -> str:
    """Convierte segundos a formato ASS H:MM:SS.cc (centésimas)."""
    seconds = max(0.0, float(seconds))
    total_cs = int(round(seconds * 100))
    hrs = total_cs // 360000
    rem = total_cs % 360000
    mins = rem // 6000
    rem = rem % 6000
    secs = rem // 100
    cs = rem % 100
    return f"{hrs}:{mins:02d}:{secs:02d}.{cs:02d}"


def _escape_ass_text(text: str) -> str:
    return (
        text.replace("\\", "")
        .replace("{", "(")
        .replace("}", ")")
        .replace("\n", " ")
        .strip()
    )


_INSEPARABLE_END_WORDS = {
    "de", "del", "en", "con", "por", "a", "al", "sin", "sobre", "tras", "hacia", "desde",
    "un", "una", "unos", "unas", "el", "la", "los", "las", "su", "sus", "mi", "mis", "tu", "tus",
    "y", "e", "o", "u", "ni", "que", "no", "más", "muy", "tan", "casi", "siglo", "año", "anos",
}

_UNIT_FOLLOWERS = {
    "metros", "metro", "km", "kilómetros", "kilometros", "km²", "km/h", "años", "anos",
    "toneladas", "grados", "mil", "millones", "veces", "horas", "minutos", "segundos",
    "milisegundos", "litros", "decibelios", "días", "dias", "por", "ciento",
}


def _is_number_before_unit(curr_tok: str, next_tok: str) -> bool:
    c_clean = curr_tok.strip(".,;:!?()\"'¿¡")
    n_clean = next_tok.lower().strip(".,;:!?()\"'¿¡")
    return any(ch.isdigit() for ch in c_clean) and (n_clean in _UNIT_FOLLOWERS or n_clean.startswith("%"))


def _choose_balanced_ass_break_index(words: list[str], is_vertical: bool) -> Optional[int]:
    """Calcula un salto de línea sintácticamente balanceado (2 líneas equilibradas) en español,
    evitando separar artículos/preposiciones de su sustantivo o números de su unidad."""
    if len(words) < 4:
        return None
    total_chars = sum(len(w) for w in words) + max(0, len(words) - 1)
    if total_chars <= (18 if is_vertical else 28):
        return None

    best_k: Optional[int] = None
    best_score = 1e9
    for k in range(1, len(words)):
        left_len = sum(len(w) for w in words[:k]) + max(0, k - 1)
        right_len = sum(len(w) for w in words[k:]) + max(0, len(words) - k - 1)
        score = abs(left_len - right_len)
        end_w = words[k - 1].lower().strip(".,;:!?()\"'¿¡")
        if end_w in _INSEPARABLE_END_WORDS:
            score += 18
        if _is_number_before_unit(words[k - 1], words[k]):
            score += 24
        if words[k - 1].endswith((",", ";", ":")):
            score -= 8
        if score < best_score:
            best_score = score
            best_k = k
    return best_k


def _group_words_for_dynamic_subs(words: list[str], max_words: int = 5, max_chars: int = 32) -> list[list[str]]:
    """Agrupa las palabras de una escena en cláusulas sintácticas completas (4 a 6 palabras)
    con sentido gramatical natural, sin separar artículos/preposiciones ni cifras de su unidad."""
    if not words:
        return []
    groups: list[list[Any]] = []
    current: list[Any] = []
    curr_len = 0

    BREAK_AFTER_PUNCT = (",", ";", ":", ".", "!", "?", "…")

    for idx, item in enumerate(words):
        w = item if isinstance(item, str) else (item.get("word") or "")
        next_item = words[idx + 1] if idx + 1 < len(words) else None
        next_w = (next_item if isinstance(next_item, str) else (next_item.get("word") or "")) if next_item is not None else ""
        w_len = len(w)
        low_w = w.lower().strip(".,;:!?()\"'¿¡")
        is_punct = any(w.endswith(p) for p in BREAK_AFTER_PUNCT)
        glued_to_next = bool(next_w) and (low_w in _INSEPARABLE_END_WORDS or _is_number_before_unit(w, next_w))

        current.append(item)
        curr_len += (1 + w_len) if curr_len > 0 else w_len

        should_split = False
        if is_punct and len(current) >= 2:
            should_split = True
        elif len(current) >= max_words:
            if not glued_to_next or len(current) >= max_words + 2:
                should_split = True
        elif curr_len >= max_chars and len(current) >= 3:
            if not glued_to_next:
                should_split = True

        if should_split and idx < len(words) - 1:
            groups.append(current)
            current = []
            curr_len = 0

    if current:
        if len(current) == 1 and groups and len(groups[-1]) <= max_words:
            groups[-1].extend(current)
        else:
            groups.append(current)

    return groups


def _detect_best_ass_font_name() -> str:
    """Selecciona la mejor tipografía display extra-bold instalada en el sistema para subtítulos virales HD."""
    fonts_dir = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    candidates = [
        ("Montserrat-ExtraBold.ttf", "Montserrat ExtraBold"),
        ("Montserrat-Black.ttf", "Montserrat Black"),
        ("seguibl.ttf", "Segoe UI Black"),
        ("ariblk.ttf", "Arial Black"),
        ("trebucbd.ttf", "Trebuchet MS"),
    ]
    for fname, family in candidates:
        if (fonts_dir / fname).exists():
            return family
    return "Segoe UI Black"


_SEMANTIC_DANGER_WORDS = {
    "ciego", "ciegos", "ciega", "imposible", "jamás", "jamas", "nunca", "peligro", "peligroso",
    "secreto", "secretos", "secreta", "oculto", "oculta", "ocultos", "destruye", "destruyen",
    "corroe", "corroer", "ácido", "acido", "veneno", "letal", "silencio", "silenciosa",
    "extremo", "extrema", "desapareció", "desaparecieron", "prohibido", "prohibida",
    "error", "trampa", "rompe", "colapso", "colapsado", "extinción", "critico", "crítico",
    "inmortal", "falso", "verdad", "realidad", "mortal",
}

_SEMANTIC_SCIENCE_OR_MEXICO_WORDS = {
    "méxico", "mexico", "xochimilco", "oaxaca", "chihuahua", "yucatán", "yucatan", "chiapas",
    "tabasco", "sonora", "veracruz", "puebla", "michoacán", "michoacan", "guerrero", "jalisco",
    "cdmx", "tenochtitlan", "tenochtitlán", "moctezuma", "olmeca", "maya", "azteca", "mexica",
    "ajolote", "cenote", "cenotes", "cueva", "caverna", "volcán", "volcan", "subterráneo", "subterránea",
    "agua", "salada", "cerebro", "corazón", "corazon", "hueso", "huesos", "esqueleto", "sangre",
    "nervioso", "nervios", "neuronas", "células", "celulas", "córnea", "cornea", "retina",
    "hígado", "higado", "estómago", "estomago", "cerebelo", "oído", "oido", "oxígeno", "oxigeno",
    "bacteria", "bacterias", "proteína", "proteina", "adn", "músculo", "musculo", "piel", "evolutivo",
}

_SEMANTIC_METRIC_UNITS = {
    "metros", "kilómetros", "kilometros", "km", "años", "anos", "días", "dias", "horas",
    "segundos", "milisegundos", "toneladas", "grados", "decibelios", "decibeles", "litros",
    "millones", "mil", "ciento", "veces",
}


def _resolve_semantic_ass_highlight(token: str, default_color: str, full_semantic_mode: bool = False) -> tuple[str, int]:
    """Determina el color ASS (&HAABBGGRR) y escala Pop según la semántica de la palabra:
    - Cifras y unidades -> Verde Esmeralda / Oro con Pop 120%
    - Contraste / Peligro / Impacto -> Rojo Coral vibrante (#FB7185) con Pop 118%
    - Órganos / Regiones de México / Ciencia -> Cyan Neón con Pop 116%
    - Palabras normales -> Color base con Pop sutil 106% para jerarquía clara."""
    clean_w = re.sub(r"[^\wáéíóúüñÁÉÍÓÚÜÑ%]", "", token or "").lower()
    has_digit = any(ch.isdigit() for ch in token) or "%" in token

    if has_digit or clean_w in _SEMANTIC_METRIC_UNITS:
        metric_col = "&H0080DE4A&" if default_color != "&H0080DE4A&" else "&H0015CCFA&"
        return (metric_col, 120)

    if clean_w in _SEMANTIC_DANGER_WORDS:
        return ("&H008571FB&", 118)

    if clean_w in _SEMANTIC_SCIENCE_OR_MEXICO_WORDS:
        sci_col = "&H00F8BD38&" if default_color != "&H00F8BD38&" else "&H0015CCFA&"
        return (sci_col, 116 if full_semantic_mode else 114)

    return (default_color, 106)


def generate_ass_subtitles(
    scenes: list[dict[str, Any]],
    width: int = 1920,
    height: int = 1080,
    subtitle_style: str = "hormozi_yellow",
) -> str:
    """Genera un archivo de subtítulos Advanced SubStation Alpha (.ASS) sincronizado al milisegundo con WordBoundary,
    coloreado semántico inteligente, Zona Segura Oficial de YouTube Shorts/TikTok y doble capa Glow."""
    is_vertical = height > width
    font_family = _detect_best_ass_font_name()
    font_size = int(height * 0.050) if not is_vertical else int(width * 0.062)

    # Zona Segura Oficial Reforzada de YouTube Shorts / TikTok / Reels:
    # - Evita el cajón inferior de título/canal/música (~23.5% inferior en vertical)
    # - Evita la columna derecha de iconos de Like/Comentarios/Compartir (~14.5% derecho en vertical)
    if is_vertical:
        margin_v = int(height * 0.235)
        margin_l = int(width * 0.068)
        margin_r = int(width * 0.145)
    else:
        margin_v = int(height * 0.095)
        margin_l = int(width * 0.075)
        margin_r = int(width * 0.075)

    # Colores en formato ASS (&HAABBGGRR)
    highlight_map = {
        "hormozi_yellow": "&H0015CCFA&",  # Amarillo vibrante (#FACC15)
        "semantic_pro": "&H0015CCFA&",    # Multicolor Semántico Inteligente ★
        "hormozi_cyan": "&H00F8BD38&",    # Cyan neón (#38BDF8)
        "hormozi_green": "&H0080DE4A&",   # Verde esmeralda (#4ADE80)
        "viral_pill": "&H0015CCFA&",      # Cápsula dorada activa estilo Submagic/CapCut Pro
    }
    active_color = highlight_map.get(subtitle_style, "&H0015CCFA&")
    use_semantic = subtitle_style in ("semantic_pro", "hormozi_yellow", "hormozi_cyan")
    full_semantic = subtitle_style == "semantic_pro"
    base_white = "&H00FFFFFF&"
    dark_ink = "&H00140E0A&"
    base_outline = "&H00080808&"

    header = f"""[Script Info]
Title: Dynamic YouTube Subtitles Pro
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: ViralGlow,{font_family},{font_size},&H40000000,&H40000000,&H68000000,&H00000000,-1,0,0,0,100,100,1.0,0,1,8.5,0.0,2,{margin_l},{margin_r},{margin_v},1
Style: ViralSub,{font_family},{font_size},&H00FFFFFF,&H0015CCFA,&H00080808,&H78000000,-1,0,0,0,100,100,1.0,0,1,4.6,2.2,2,{margin_l},{margin_r},{margin_v},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    events: list[str] = []

    max_words_per_chunk = 4 if is_vertical else 6
    max_chars_per_chunk = 27 if is_vertical else 36

    for sc in scenes:
        raw_text = _escape_ass_text(sc.get("text", ""))
        if not raw_text:
            continue

        start_sec = float(sc.get("start_sec", 0.0))
        end_sec = float(sc.get("end_sec", start_sec + 2.0))
        scene_dur = max(0.3, end_sec - start_sec)

        # 1. Usar marcas exactas al milisegundo (WordBoundary) si la escena las posee;
        #    de lo contrario, usar estimación fonética inteligente (números/cifras expandidos)
        raw_wt = sc.get("word_timings") or []
        timed_words: list[dict[str, Any]] = []
        if isinstance(raw_wt, list) and len(raw_wt) > 0:
            for item in raw_wt:
                w_clean = _escape_ass_text(str(item.get("word", "")))
                if not w_clean:
                    continue
                ws = min(end_sec - 0.02, start_sec + max(0.0, float(item.get("start", 0.0))))
                we = min(end_sec, start_sec + max(float(item.get("start", 0.0)) + 0.04, float(item.get("end", 0.1))))
                timed_words.append({"word": w_clean, "start": ws, "end": we})
            # Extender suavemente el fin de cada palabra hasta el inicio de la siguiente (sin parpadeos <140ms)
            for idx_w in range(len(timed_words) - 1):
                gap = timed_words[idx_w + 1]["start"] - timed_words[idx_w]["end"]
                if 0.0 < gap < 0.22:
                    timed_words[idx_w]["end"] = timed_words[idx_w + 1]["start"]

        if not timed_words:
            words = [w for w in raw_text.split() if w]
            if not words:
                continue
            speak_dur = max(0.25, scene_dur - min(0.22, scene_dur * 0.12))
            weights: list[float] = []
            for w in words:
                digits = sum(ch.isdigit() for ch in w)
                # Los años y números ("1520", "12,262") tardan mucho más en pronunciarse que su longitud escrita
                phonetic_len = float(len(w)) + (digits * 3.4)
                base_w = max(2.4, phonetic_len)
                if w.endswith((",", ";", ":")):
                    base_w += 2.2
                elif w.endswith((".", "!", "?", "…")):
                    base_w += 3.0
                weights.append(base_w)
            total_weight = sum(weights) or 1.0
            t_cur = start_sec
            for w, w_weight in zip(words, weights):
                wd = speak_dur * (w_weight / total_weight)
                timed_words.append({"word": w, "start": t_cur, "end": min(end_sec, t_cur + wd)})
                t_cur = min(end_sec, t_cur + wd)

        groups = _group_words_for_dynamic_subs(
            timed_words, max_words=max_words_per_chunk, max_chars=max_chars_per_chunk
        )

        for grp in groups:
            if not grp:
                continue
            grp_start = float(grp[0]["start"])
            grp_end = max(grp_start + 0.08, float(grp[-1]["end"]))
            plain_words = [str(item["word"]) for item in grp]
            break_idx = _choose_balanced_ass_break_index(plain_words, is_vertical=is_vertical)
            if break_idx is not None:
                phrase_str = " ".join(plain_words[:break_idx]) + r"\N" + " ".join(plain_words[break_idx:])
            else:
                phrase_str = " ".join(plain_words)

            # Capa 0: Halo difuminado suave de fondo (despega el texto de fondos blancos o complejos)
            glow_tag = r"{\blur7\fad(45,45)}"
            events.append(
                f"Dialogue: 0,{_format_ass_time(grp_start)},{_format_ass_time(grp_end)},ViralGlow,,0,0,0,,{glow_tag}{phrase_str}"
            )

            if subtitle_style == "cinematic_pop":
                pop_tag = r"{\fscx88\fscy88\t(0,105,\fscx103\fscy103)\t(105,190,\fscx100\fscy100)}"
                events.append(
                    f"Dialogue: 1,{_format_ass_time(grp_start)},{_format_ass_time(grp_end)},ViralSub,,0,0,0,,{pop_tag}{phrase_str}"
                )
            else:
                grp_len = len(grp)
                # Auto-escala sutil en 9:16 si el bloque tiene palabras muy largas para que nunca se corte en móvil
                max_word_len = max((len(w) for w in plain_words), default=0)
                total_plain_chars = sum(len(w) for w in plain_words)
                if is_vertical and max_word_len >= 16:
                    base_scale_pct = 82
                elif is_vertical and (max_word_len >= 13 or total_plain_chars >= 24):
                    base_scale_pct = 89
                else:
                    base_scale_pct = 100
                _impact_re = re.compile(
                    r"^(?:\d[\d.,/%]*|(?:nunca|siempre|secreto|único|unica|única|cero|imposible|jamás|jamas|muertas|millones|siglo|años|anos|real))$",
                    re.IGNORECASE,
                )
                for j, item in enumerate(grp):
                    w_start = float(item["start"])
                    w_end = grp_end if j == grp_len - 1 else float(grp[j + 1]["start"])
                    if w_end - w_start < 0.025:
                        w_end = min(grp_end, w_start + 0.03)
                    if w_end <= w_start:
                        continue

                    rendered_tokens: list[str] = []
                    for k, tok_obj in enumerate(grp):
                        token = str(tok_obj["word"])
                        clean_tok = re.sub(r"[^\wáéíóúüñ%.,/0-9]", "", token)
                        if k == j:
                            w_col, w_pop = (
                                _resolve_semantic_ass_highlight(token, active_color, full_semantic_mode=full_semantic)
                                if use_semantic
                                else (active_color, 113)
                            )
                            pop_scaled = int(round(w_pop * (base_scale_pct / 100.0)))
                            if subtitle_style == "viral_pill":
                                pill_col, _ = _resolve_semantic_ass_highlight(token, active_color, full_semantic_mode=True)
                                rendered_tokens.append(
                                    f"{{\\c{dark_ink}\\3c{pill_col}\\bord8.5\\blur0.8\\fscx{int(round(110 * base_scale_pct / 100.0))}\\fscy{int(round(110 * base_scale_pct / 100.0))}}}{token}"
                                    f"{{\\c{base_white}\\3c{base_outline}\\bord4.6\\blur0\\fscx{base_scale_pct}\\fscy{base_scale_pct}}}"
                                )
                            else:
                                rendered_tokens.append(
                                    f"{{\\c{w_col}\\fscx{pop_scaled}\\fscy{pop_scaled}}}{token}{{\\c{base_white}\\fscx{base_scale_pct}\\fscy{base_scale_pct}}}"
                                )
                        elif use_semantic and clean_tok and _impact_re.match(clean_tok):
                            # Resalte sutil permanente en cifras/años y palabras clave aunque no sea la palabra activa
                            emp_col = "&H00F8BD38&" if any(ch.isdigit() for ch in clean_tok) else "&H0015CCFA&"
                            rendered_tokens.append(
                                f"{{\\c{emp_col}}}{token}{{\\c{base_white}}}"
                            )
                        else:
                            rendered_tokens.append(token)

                    scale_prefix = f"{{\\fscx{base_scale_pct}\\fscy{base_scale_pct}}}" if base_scale_pct != 100 else ""
                    line_prefix = (r"{\fscx93\fscy93\t(0,80,\fscx100\fscy100)}" if (j == 0 and base_scale_pct == 100) else scale_prefix)
                    if break_idx is not None:
                        line_text = line_prefix + " ".join(rendered_tokens[:break_idx]) + r"\N" + " ".join(rendered_tokens[break_idx:])
                    else:
                        line_text = line_prefix + " ".join(rendered_tokens)
                    events.append(
                        f"Dialogue: 1,{_format_ass_time(w_start)},{_format_ass_time(w_end)},ViralSub,,0,0,0,,{line_text}"
                    )

    return header + "\n".join(events) + "\n"


# ==============================================================================
# 2. MÚSICA DE FONDO SIN COPYRIGHT (100% LIBRE DE CONTENT ID) + VOICE DUCKING
# ==============================================================================

ROYALTY_FREE_MUSIC_CATALOG: dict[str, dict[str, str]] = {
    "doc_mystery": {
        "id": "doc_mystery",
        "name": "🕵️ Misterio / Investigación Documental (Pad Profundo + Pulso ★)",
        "desc": "Atmósfera envolvente estilo documental de investigación, historia y misterios.",
    },
    "warm_story": {
        "id": "warm_story",
        "name": "🌅 Storytelling Cálido / Reflexivo (Piano Rhodes + Cuerdas ★)",
        "desc": "Acordes cálidos e íntimos ideales para historias humanas, finanzas y análisis.",
    },
    "lofi_chill": {
        "id": "lofi_chill",
        "name": "☕ Lo-Fi Chill / Estudio Suave (Acordes Jazz + Pulso Relajado)",
        "desc": "Fondo moderno y relajado que acompaña la voz sin distraer.",
    },
    "dark_suspense": {
        "id": "dark_suspense",
        "name": "🌑 Suspenso Oscuro / Intriga Cinematográfica",
        "desc": "Tensión cinematográfica profunda para temas de impacto o revelaciones.",
    },
    "inspiring_science": {
        "id": "inspiring_science",
        "name": "🚀 Ciencia, Futuro y Descubrimiento (Ambient Cristalino)",
        "desc": "Arpegios espaciales e inspiradores para tecnología, ciencia y universo.",
    },
    "none": {
        "id": "none",
        "name": "🔇 Sin Música de Fondo (Solo la voz del narrador)",
        "desc": "El video se renderiza únicamente con la voz del locutor.",
    },
}


def generate_royalty_free_music(style: str = "doc_mystery", duration_sec: float = 15.0, sr: int = 24000) -> np.ndarray:
    """Sintetiza música instrumental de fondo 100% libre de derechos de autor y Content ID
    con progresiones armónicas ricas, filtro cálido y reverberación ambiental."""
    dur = max(3.0, min(float(duration_sec), 1800.0))
    n_samples = int(sr * dur)
    if style == "none" or not style:
        return np.zeros(n_samples, dtype=np.float32)

    # Sintetizamos un ciclo musical de 16 segundos (4 acordes de 4 segundos) perfectamente loopable
    loop_sec = 16.0
    loop_n = int(sr * loop_sec)
    t = np.linspace(0.0, loop_sec, loop_n, endpoint=False, dtype=np.float32)

    # Progresiones de acordes en Hz (4 compases de 4.0s cada uno)
    progressions: dict[str, list[list[float]]] = {
        "doc_mystery": [
            # Dm9 -> Bbmaj7 -> Gm9 -> A7sus4
            [73.42, 146.83, 174.61, 220.00, 261.63, 329.63],
            [58.27, 116.54, 174.61, 220.00, 293.66, 349.23],
            [98.00, 146.83, 196.00, 233.08, 293.66, 392.00],
            [55.00, 110.00, 164.81, 196.00, 220.00, 293.66],
        ],
        "warm_story": [
            # Am9 -> Fmaj7 -> Cmaj9 -> G6
            [110.00, 164.81, 220.00, 261.63, 329.63, 493.88],
            [87.31, 174.61, 220.00, 261.63, 329.63, 440.00],
            [65.41, 130.81, 196.00, 246.94, 293.66, 392.00],
            [98.00, 146.83, 196.00, 246.94, 329.63, 392.00],
        ],
        "lofi_chill": [
            # Fmaj9 -> Em7 -> Dm9 -> Cmaj7
            [87.31, 174.61, 220.00, 261.63, 329.63, 392.00],
            [82.41, 164.81, 196.00, 246.94, 293.66, 392.00],
            [73.42, 146.83, 174.61, 220.00, 261.63, 329.63],
            [65.41, 130.81, 164.81, 196.00, 246.94, 329.63],
        ],
        "dark_suspense": [
            # Cm -> Abmaj7 -> Fm7 -> G7b9
            [65.41, 130.81, 155.56, 196.00, 261.63, 311.13],
            [51.91, 103.83, 155.56, 207.65, 246.94, 311.13],
            [43.65, 87.31, 130.81, 174.61, 207.65, 261.63],
            [49.00, 98.00, 146.83, 196.00, 233.08, 293.66],
        ],
        "inspiring_science": [
            # Cmaj9 -> Gadd9 -> Am7 -> Fmaj7#11
            [65.41, 130.81, 196.00, 246.94, 293.66, 392.00],
            [98.00, 146.83, 196.00, 246.94, 293.66, 440.00],
            [110.00, 164.81, 220.00, 261.63, 329.63, 392.00],
            [87.31, 174.61, 220.00, 261.63, 329.63, 369.99],
        ],
    }

    chords = progressions.get(style, progressions["doc_mystery"])
    bar_sec = 4.0
    bar_n = int(sr * bar_sec)
    # 4 capas independientes para evolución musical real por actos (evita fatiga de loop plano)
    pad_buf = np.zeros(loop_n, dtype=np.float32)
    arp_buf = np.zeros(loop_n, dtype=np.float32)
    pulse_buf = np.zeros(loop_n, dtype=np.float32)
    shimmer_buf = np.zeros(loop_n, dtype=np.float32)

    for b_idx, notes in enumerate(chords):
        start_i = b_idx * bar_n
        end_i = min(loop_n, start_i + bar_n)
        seg_n = end_i - start_i
        bt = np.linspace(0.0, bar_sec, seg_n, endpoint=False, dtype=np.float32)

        # Capa 1: Pad armónico envolvente
        env_pad = np.sin(np.pi * (bt / bar_sec)) ** 0.65
        chord_sig = np.zeros(seg_n, dtype=np.float32)
        for n_i, freq in enumerate(notes):
            detune = 1.0 + (0.0018 if n_i % 2 == 0 else -0.0018)
            amp = 0.28 if n_i == 0 else (0.18 / (1.0 + 0.22 * n_i))
            sig = np.sin(2.0 * np.pi * freq * bt) + 0.45 * np.sin(2.0 * np.pi * (freq * detune) * bt + 0.4)
            if style in ("warm_story", "lofi_chill"):
                sig += 0.18 * np.sin(2.0 * np.pi * (freq * 2.0) * bt) * np.exp(-bt * 0.9)
            chord_sig += amp * sig * env_pad
        pad_buf[start_i:end_i] += chord_sig

        # Capa 4: Shimmer sutil en octava superior (entra en el Giro / Clímax 65%–94%)
        top_f = min(1400.0, notes[-1] * 2.0)
        fifth_f = min(1400.0, notes[-2] * 2.0)
        shimmer_sig = (
            0.055 * np.sin(2.0 * np.pi * top_f * bt)
            + 0.040 * np.sin(2.0 * np.pi * fifth_f * bt + 0.7)
        ) * env_pad
        shimmer_buf[start_i:end_i] += shimmer_sig

        # Capa 2: Arpegio / pulso melódico
        arp_notes = notes[1:]
        steps = 8 if style in ("doc_mystery", "inspiring_science", "warm_story") else 4
        step_sec = bar_sec / float(steps)
        step_n = int(sr * step_sec)
        for s_i in range(steps):
            s_start = s_i * step_n
            s_end = min(seg_n, s_start + step_n)
            if s_end <= s_start:
                continue
            st = np.linspace(0.0, (s_end - s_start) / float(sr), s_end - s_start, endpoint=False, dtype=np.float32)
            note_f = arp_notes[(s_i + b_idx) % len(arp_notes)] * (2.0 if style == "inspiring_science" else 1.0)
            pluck_env = np.clip(st / 0.025, 0.0, 1.0) * np.exp(-st * (3.8 if style != "dark_suspense" else 2.2))
            pluck = np.sin(2.0 * np.pi * note_f * st) + 0.25 * np.sin(2.0 * np.pi * (note_f * 2.0) * st)
            arp_gain = 0.095 if style != "dark_suspense" else 0.055
            arp_buf[start_i + s_start : start_i + s_end] += arp_gain * pluck * pluck_env

        # Capa 3: Pulso sub-grave suave (heartbeat / lo-fi pulse)
        if style in ("doc_mystery", "dark_suspense", "lofi_chill"):
            beats = 4 if style != "dark_suspense" else 2
            beat_n = seg_n // beats
            for k in range(beats):
                k_start = k * beat_n
                k_end = min(seg_n, k_start + int(sr * 0.45))
                kt = np.linspace(0.0, (k_end - k_start) / float(sr), k_end - k_start, endpoint=False, dtype=np.float32)
                sub_f = 55.0 * (1.0 + 0.6 * np.exp(-kt * 18.0))
                sub_env = np.exp(-kt * 7.5)
                pulse_buf[start_i + k_start : start_i + k_end] += 0.16 * np.sin(2.0 * np.pi * sub_f * kt) * sub_env

    # Aplicar reverberación espacial y filtrado cálido a cada capa por separado
    freqs = np.fft.rfftfreq(loop_n, d=1.0 / float(sr))
    cutoff = 1600.0 if style in ("lofi_chill", "dark_suspense") else 2350.0
    lp_mask = 1.0 / (1.0 + (freqs / cutoff) ** 4)
    voice_pocket = 1.0 - 0.22 * np.exp(-0.5 * ((freqs - 520.0) / 220.0) ** 2)
    eq_mask = (lp_mask * voice_pocket).astype(np.float32)

    def _polish_layer(layer: np.ndarray) -> np.ndarray:
        if not np.any(layer != 0):
            return layer
        rev = layer.copy()
        for delay_ms, decay in ((113, 0.34), (197, 0.24), (311, 0.16), (463, 0.10)):
            rev += decay * np.roll(layer, int(sr * (delay_ms / 1000.0)))
        return np.fft.irfft(np.fft.rfft(rev) * eq_mask, n=loop_n).astype(np.float32)

    pad_l = _polish_layer(pad_buf)
    arp_l = _polish_layer(arp_buf)
    pulse_l = _polish_layer(pulse_buf)
    shimmer_l = _polish_layer(shimmer_buf)

    # Envolventes evolutivas de arreglo musical a lo largo de la duración real del video
    repeats = (n_samples // loop_n) + 2
    full_pad = np.tile(pad_l, repeats)[:n_samples]
    full_arp = np.tile(arp_l, repeats)[:n_samples]
    full_pulse = np.tile(pulse_l, repeats)[:n_samples]
    full_shimmer = np.tile(shimmer_l, repeats)[:n_samples]

    pos = np.linspace(0.0, 1.0, n_samples, dtype=np.float32)
    # 0–18% Hook: pad limpio, pulso/arpegio sutiles; 18–65% Desarrollo: rampa; 65–94% Clímax: shimmer; 94–100%: resolución
    arp_env = np.interp(pos, [0.0, 0.18, 0.45, 0.90, 1.0], [0.32, 0.38, 1.0, 0.95, 0.28]).astype(np.float32)
    pulse_env = np.interp(pos, [0.0, 0.18, 0.38, 0.90, 1.0], [0.22, 0.25, 1.0, 0.85, 0.18]).astype(np.float32)
    shimmer_env = np.interp(pos, [0.0, 0.60, 0.70, 0.92, 1.0], [0.0, 0.0, 0.92, 0.85, 0.12]).astype(np.float32)

    full_music = full_pad + (full_arp * arp_env) + (full_pulse * pulse_env) + (full_shimmer * shimmer_env)
    peak = float(np.max(np.abs(full_music)))
    if peak > 1e-5:
        full_music = (full_music / peak) * 0.85

    # Fade-in suave de 1.2s y fade-out de 2.2s al final
    fade_in = min(int(sr * 1.2), n_samples // 4)
    fade_out = min(int(sr * 2.2), n_samples // 3)
    if fade_in > 10:
        full_music[:fade_in] *= np.linspace(0.0, 1.0, fade_in, dtype=np.float32)
    if fade_out > 10:
        full_music[-fade_out:] *= np.linspace(1.0, 0.0, fade_out, dtype=np.float32)

    return full_music.astype(np.float32)


def _load_custom_music_resampled(custom_path: Path, target_n: int, sr: int = 24000) -> np.ndarray:
    """Carga un archivo MP3/WAV personalizado usando FFmpeg a la frecuencia de muestreo de la narración."""
    ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
    tmp_wav = custom_path.parent / "_tmp_custom_music_24k.wav"
    cmd = [
        ffmpeg_exe,
        "-nostdin",
        "-y",
        "-i",
        str(custom_path),
        "-ac",
        "1",
        "-ar",
        str(sr),
        str(tmp_wav),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0 or not tmp_wav.exists():
        return np.zeros(target_n, dtype=np.float32)
    try:
        import soundfile as sf

        data, _ = sf.read(tmp_wav, dtype="float32")
        if data.ndim > 1:
            data = data.mean(axis=1)
        if len(data) < 100:
            return np.zeros(target_n, dtype=np.float32)
        peak = float(np.max(np.abs(data)))
        if peak > 1e-5:
            data = (data / peak) * 0.85
        repeats = (target_n // len(data)) + 2
        looped = np.tile(data, repeats)[:target_n]
        fade_out = min(int(sr * 2.2), target_n // 3)
        if fade_out > 10:
            looped[-fade_out:] *= np.linspace(1.0, 0.0, fade_out, dtype=np.float32)
        return looped.astype(np.float32)
    finally:
        try:
            tmp_wav.unlink(missing_ok=True)
        except Exception:
            pass


def _synthesize_gentle_ambient_bed(scenes: Optional[list[dict[str, Any]]], n_samples: int, sr: int) -> np.ndarray:
    """Genera una atmósfera ambiental orgánica ultra sutil (-34 dB, sin ruidos bruscos ni sustos)
    acorde al escenario del guion (brisa de agua/cascada o aire profundo de caverna/montaña)."""
    if not scenes or n_samples < sr * 2:
        return np.zeros(n_samples, dtype=np.float32)
    joined = " ".join((sc.get("text") or "") for sc in scenes[:6]).lower()
    is_water = any(k in joined for k in ("cascada", "mar", "océano", "oceano", "río", "rio", "lago", "agua", "isla", "ola"))
    is_cavern_wind = any(k in joined for k in ("cueva", "caverna", "cráter", "crater", "volcán", "volcan", "desierto", "montaña", "selva", "pirámide", "abismo", "túnel"))
    if not (is_water or is_cavern_wind):
        return np.zeros(n_samples, dtype=np.float32)

    # Ciclo suave de 8 segundos filtrado por FFT para evitar artefactos y consumo de memoria
    cyc_n = min(n_samples, sr * 8)
    rng = np.random.RandomState(2026)
    white = rng.normal(0.0, 1.0, cyc_n).astype(np.float32)
    freqs = np.fft.rfftfreq(cyc_n, d=1.0 / float(sr))
    spec = np.fft.rfft(white)
    if is_water:
        # Brisa suave de agua/cascada lejana (pasabanda suave 180-1100 Hz, cero siseo agudo)
        mask = np.exp(-0.5 * ((freqs - 480.0) / 340.0) ** 2) * np.clip((freqs - 90.0) / 120.0, 0.0, 1.0)
        gain_lvl = 0.014
    else:
        # Aire cálido de caverna/altitud (90-420 Hz muy suave)
        mask = np.exp(-0.5 * ((freqs - 210.0) / 140.0) ** 2) * np.clip((freqs - 65.0) / 80.0, 0.0, 1.0)
        gain_lvl = 0.011

    bed_cyc = np.fft.irfft(spec * mask, n=cyc_n).astype(np.float32)
    pk = float(np.max(np.abs(bed_cyc)))
    if pk > 1e-5:
        bed_cyc = (bed_cyc / pk) * gain_lvl
    # Modulación respiratoria lenta para que el ciclo empalme sin costura
    t_cyc = np.linspace(0.0, 2.0 * np.pi, cyc_n, endpoint=False, dtype=np.float32)
    bed_cyc *= 0.82 + 0.18 * np.sin(t_cyc)
    reps = (n_samples // cyc_n) + 2
    full_bed = np.tile(bed_cyc, reps)[:n_samples]
    fade = min(int(sr * 1.5), n_samples // 4)
    if fade > 10:
        full_bed[:fade] *= np.linspace(0.0, 1.0, fade, dtype=np.float32)
        full_bed[-fade:] *= np.linspace(1.0, 0.0, fade, dtype=np.float32)
    return full_bed


def _build_three_act_music_envelope(scenes: Optional[list[dict[str, Any]]], n_samples: int, sr: int) -> np.ndarray:
    """Construye una envolvente narrativa en 3 Actos para la música de fondo:
    - Acto 1 (Hook 0-3.2s): entrada contenida (0.70x) para que el gancho de voz impacte al 100%.
    - Acto 2 (Desarrollo): nivel nominal (1.0x).
    - Acto 3 (Giro / Revelación): 'Music Drop' dramático de ~0.95s (baja al 15%) seguido de clímax épico (1.14x)."""
    env = np.ones(n_samples, dtype=np.float32)
    if n_samples < sr * 8:
        return env

    # Acto 1: contener ligeramente la música en los primeros 3.0s del Hook
    hook_end = min(n_samples, int(sr * 3.0))
    ramp_end = min(n_samples, int(sr * 4.2))
    env[:hook_end] = 0.70
    if ramp_end > hook_end:
        env[hook_end:ramp_end] = np.linspace(0.70, 1.0, ramp_end - hook_end, dtype=np.float32)

    # Detectar instante exacto del Giro / Revelación para el Music Drop dramático (0.42s)
    twist_sec: Optional[float] = None
    if scenes and len(scenes) >= 4:
        for sc in scenes[2:]:
            role = sc.get("narrative_role") or ""
            low = (sc.get("text") or "").strip().lower()
            if role == "twist" or re.match(
                r"^(sin embargo|pero\s+aqu[ií]|pero\s+en\s+realidad|pero\b|el\s+verdadero|el\s+secreto|lo\s+curioso|lo\s+sorprendente|lo\s+m[aá]s\s+asombroso|nadie\s+imaginaba)",
                low,
            ):
                twist_sec = float(sc.get("start_sec", 0.0))
                break
        if twist_sec is None:
            twist_sec = float(scenes[-2].get("start_sec", 0.0))

    if twist_sec is not None and 4.5 < twist_sec < (n_samples / float(sr)) - 3.0:
        drop_center = int(twist_sec * sr)
        drop_pre = max(0, drop_center - int(sr * 0.14))
        drop_hold_end = min(n_samples, drop_center + int(sr * 0.42))
        drop_swell_end = min(n_samples, drop_hold_end + int(sr * 0.62))

        if drop_center > drop_pre:
            env[drop_pre:drop_center] = np.linspace(1.0, 0.06, drop_center - drop_pre, dtype=np.float32)
        if drop_hold_end > drop_center:
            env[drop_center:drop_hold_end] = 0.06
        if drop_swell_end > drop_hold_end:
            env[drop_hold_end:drop_swell_end] = np.linspace(0.06, 1.16, drop_swell_end - drop_hold_end, dtype=np.float32)
        if drop_swell_end < n_samples:
            env[drop_swell_end:] = 1.16

    # #6 Micro-caída sutil de música (220ms) justo antes de cifras/datos clave ('key_fact')
    if scenes:
        dips_applied = 0
        last_dip_idx = -4
        for sc_i, sc in enumerate(scenes):
            if sc_i < 1 or dips_applied >= 2 or (sc_i - last_dip_idx) < 3:
                continue
            role = sc.get("narrative_role") or ""
            if role != "key_fact":
                continue
            kf_sec = float(sc.get("start_sec", 0.0))
            if twist_sec is not None and abs(kf_sec - twist_sec) < 2.2:
                continue
            c_idx = int(kf_sec * sr)
            pre_i = max(0, c_idx - int(sr * 0.06))
            hold_i = min(n_samples, c_idx + int(sr * 0.20))
            rec_i = min(n_samples, hold_i + int(sr * 0.28))
            if hold_i > c_idx and c_idx > pre_i:
                env[pre_i:c_idx] *= np.linspace(1.0, 0.58, c_idx - pre_i, dtype=np.float32)
                env[c_idx:hold_i] *= 0.58
                if rec_i > hold_i:
                    env[hold_i:rec_i] *= np.linspace(0.58, 1.0, rec_i - hold_i, dtype=np.float32)
                dips_applied += 1
                last_dip_idx = sc_i

    return env


def _split_vocal_pocket_band(audio: np.ndarray, sr: int) -> tuple[np.ndarray, np.ndarray]:
    """Separa en dominio FFT la banda de inteligibilidad vocal (1.2 kHz – 3.8 kHz) del resto del espectro
    con reconstrucción exacta (vocal_band + rest == audio) para Sidechain EQ Ducking (#4)."""
    n = len(audio)
    if n < 256:
        return np.zeros(n, dtype=np.float32), audio.astype(np.float32)
    freqs = np.fft.rfftfreq(n, d=1.0 / float(max(1, sr)))
    spec = np.fft.rfft(audio.astype(np.float32))
    # Máscara suave tipo meseta en 1200–3800 Hz sin artefactos de fase
    low_edge = np.clip((freqs - 850.0) / 450.0, 0.0, 1.0)
    high_edge = np.clip((4500.0 - freqs) / 800.0, 0.0, 1.0)
    mask = (low_edge * high_edge).astype(np.float32)
    vocal_band = np.fft.irfft(spec * mask, n=n).astype(np.float32)
    rest_band = (audio.astype(np.float32) - vocal_band).astype(np.float32)
    return vocal_band, rest_band


def mix_narration_with_bg_music(
    narration_wav_path: Path,
    output_wav_path: Path,
    bg_music_style: str = "doc_mystery",
    bg_music_volume: float = 0.14,
    custom_music_path: Optional[Path] = None,
    scenes: Optional[list[dict[str, Any]]] = None,
    enable_foley: bool = False,
    enable_sfx: bool = False,
    badge_map: Optional[dict[int, Any]] = None,
    transition: str = "crossfade",
    extra_tail_sec: float = 0.0,
    per_cut_transitions: Optional[list[tuple[str, float]]] = None,
) -> Path:
    """Mezcla la narración maestra con música de fondo aplicando Auto-Ducking inteligente,
    Arco Musical en 3 Actos, SFX sincronizados opcionales y fade-out para pantalla final."""
    import soundfile as sf

    if not narration_wav_path.exists():
        return narration_wav_path

    voice_samples, sr = sf.read(narration_wav_path, dtype="float32")
    if voice_samples.ndim > 1:
        voice_samples = voice_samples.mean(axis=1)
    if extra_tail_sec > 0.1:
        tail_n = int(round(sr * float(extra_tail_sec)))
        if tail_n > 0:
            voice_samples = np.concatenate([voice_samples, np.zeros(tail_n, dtype=np.float32)])
    n_samples = len(voice_samples)
    dur_sec = n_samples / float(sr)

    # 1. Atmósfera ambiental documental ultra sutil (agua/brisa suave según el guion, sin golpes bruscos)
    ambient_bed = _synthesize_gentle_ambient_bed(scenes, n_samples, sr)

    # 2. Capa de Música de fondo con Auto-Ducking + Arco Dramático en 3 Actos (Music Drop en el Giro)
    if bg_music_style != "none" and bg_music_volume > 0.005:
        if bg_music_style == "custom" and custom_music_path and custom_music_path.exists():
            music_samples = _load_custom_music_resampled(custom_music_path, n_samples, sr=sr)
        else:
            music_samples = generate_royalty_free_music(bg_music_style, duration_sec=dur_sec, sr=sr)

        if len(music_samples) < n_samples:
            music_samples = np.pad(music_samples, (0, n_samples - len(music_samples)))
        else:
            music_samples = music_samples[:n_samples]

        # Auto-Ducking Espectral Inteligente (#4):
        # La banda de la voz (1.2-3.8 kHz) se atenúa más que graves/brillo cuando habla Sebastián,
        # manteniendo la música llena y envolvente sin competir nunca con la narración.
        win = max(64, int(sr * 0.28))
        kernel = np.ones(win, dtype=np.float32) / float(win)
        voice_env = np.convolve(np.abs(voice_samples), kernel, mode="same")
        speaking_mask = np.clip(voice_env / 0.035, 0.0, 1.0)

        narrative_arc_env = _build_three_act_music_envelope(scenes, n_samples, sr)
        base_vol = float(np.clip(bg_music_volume, 0.0, 0.55))
        music_vocal_band, music_rest_band = _split_vocal_pocket_band(music_samples, sr)
        gain_rest = base_vol * (1.34 - 0.28 * speaking_mask) * narrative_arc_env
        gain_vocal_pocket = base_vol * (1.28 - 0.62 * speaking_mask) * narrative_arc_env
        music_layer = (music_rest_band * gain_rest) + (music_vocal_band * gain_vocal_pocket)
    else:
        music_layer = np.zeros(n_samples, dtype=np.float32)

    if extra_tail_sec > 0.1 and n_samples > int(sr * 2.0):
        fade_n = min(n_samples, int(round(sr * min(2.4, max(1.2, extra_tail_sec * 0.55)))))
        fade_curve = np.linspace(1.0, 0.0, fade_n, dtype=np.float32) ** 1.4
        music_layer[-fade_n:] *= fade_curve
        ambient_bed[-fade_n:] *= fade_curve

    sfx_layer = np.zeros(n_samples, dtype=np.float32)
    if enable_sfx or enable_foley:
        try:
            from studio.video_quality_extras import synthesize_cinematic_sfx_layer
            sfx_layer = synthesize_cinematic_sfx_layer(
                scenes=scenes,
                n_samples=n_samples,
                sr=sr,
                transition=transition,
                badge_map=badge_map,
                per_cut_transitions=per_cut_transitions,
                enable_foley=enable_foley,
            )
        except Exception as exc_sfx:
            logger.debug(f"Aviso en síntesis SFX: {exc_sfx}")

    # Cierre limpio musical (fade-out suave en los últimos 0.75s para evitar cortes duros / favorecer bucle en Shorts)
    tail_fade = min(int(sr * 0.75), max(0, n_samples // 4))
    if tail_fade > 32 and np.any(music_layer != 0):
        music_layer[-tail_fade:] *= np.linspace(1.0, 0.0, tail_fade, dtype=np.float32)

    # Mezcla final en Estéreo Espacial Real (L/R):
    # Voz firme y centrada (V, V) + música, ambiente y SFX con apertura estéreo natural mono-compatible.
    try:
        from studio.audio_mastering import master_final_mix_stereo, stereoize_background_bed

        voice_st = np.stack([voice_samples, voice_samples], axis=1).astype(np.float32)
        music_st = stereoize_background_bed(music_layer, sr=sr, width=0.58, delay_ms=11.0)
        amb_st = stereoize_background_bed(ambient_bed, sr=sr, width=0.72, delay_ms=15.0)
        sfx_st = stereoize_background_bed(sfx_layer, sr=sr, width=0.35, delay_ms=6.0)
        mixed_st = voice_st + amb_st + music_st + sfx_st
        mixed_st = master_final_mix_stereo(mixed_st, sample_rate=sr)
        sf.write(output_wav_path, mixed_st.astype(np.float32), sr, format="WAV", subtype="PCM_16")
    except Exception as exc:
        logger.debug(f"Stereo mastering fallback: {exc}")
        mixed = voice_samples + ambient_bed + music_layer + sfx_layer
        peak = float(np.max(np.abs(mixed)))
        if peak > 0.96:
            mixed = (mixed / peak) * 0.95
        sf.write(output_wav_path, mixed.astype(np.float32), sr, format="WAV", subtype="PCM_16")
    return output_wav_path


# ==============================================================================
# 3. EFECTOS DE CÁMARA VIVA Y ATMÓSFERA VISUAL MIENTRAS PASA CADA IMAGEN
# ==============================================================================

def _build_vignette_overlay(width: int, height: int, strength: float = 0.36) -> Image.Image:
    """Crea una máscara RGBA con viñeta óptica de cine y partículas sutiles de luz."""
    x = np.linspace(-1.0, 1.0, width, dtype=np.float32)
    y = np.linspace(-1.0, 1.0, height, dtype=np.float32)
    xx, yy = np.meshgrid(x, y)
    radius = np.sqrt(xx * xx + yy * yy)
    vig = np.clip((radius - 0.58) / 0.82, 0.0, 1.0) ** 1.6
    alpha = (vig * 255.0 * strength).astype(np.uint8)
    rgba = np.zeros((height, width, 4), dtype=np.uint8)
    rgba[:, :, 3] = alpha
    return Image.fromarray(rgba, mode="RGBA")


def _is_2d_illustration_style(style_hint: str) -> bool:
    low = (style_hint or "").lower()
    return any(
        k in low
        for k in (
            "stickman",
            "stick figure",
            "2d",
            "cartoon",
            "vector",
            "cel-shading",
            "anime",
            "sketch",
            "comic",
            "line art",
            "illustration",
        )
    )


def _prepare_master_2k_canvas(img: Image.Image, target_w: int, target_h: int, is_2d_style: bool = False) -> Image.Image:
    """Pre-escala cada escena a un lienzo maestro 2K (1.30x) con realce adaptativo de líneas/detalle
    para que los zooms y paneos a 1080p conserven máxima nitidez sin bordes borrosos ni vibración sub-píxel."""
    scale_2k = 1.30
    master_w = int(round(target_w * scale_2k))
    master_h = int(round(target_h * scale_2k))
    upscaled = img.resize((master_w, master_h), Image.Resampling.LANCZOS)
    if is_2d_style:
        # Realce limpio de contornos de tinta sin crear halos en áreas planas
        return upscaled.filter(ImageFilter.UnsharpMask(radius=0.95, percent=70, threshold=4))
    return upscaled.filter(ImageFilter.UnsharpMask(radius=1.15, percent=55, threshold=2))


def _build_cinema_mastering_lut(is_2d_style: bool = False) -> list[int]:
    """Construye una LUT RGB de 768 entradas (<0.15ms por frame en C) con curva S suave de cine
    y balance cálido/limpio en altas luces."""
    x = np.linspace(0.0, 1.0, 256, dtype=np.float32)
    # Curva S sutil (más delicada en 2D para preservar blancos limpios del Stickman)
    strength = 0.10 if is_2d_style else 0.16
    s_curve = x - strength * np.sin(2.0 * np.pi * x) / (2.0 * np.pi)
    s_curve = np.clip(s_curve, 0.0, 1.0)

    r_lut = np.clip(s_curve * 1.008, 0.0, 1.0)
    g_lut = s_curve
    b_lut = np.clip(s_curve * (0.996 if is_2d_style else 0.992) + 0.003 * (1.0 - s_curve), 0.0, 1.0)

    lut: list[int] = []
    for ch_arr in (r_lut, g_lut, b_lut):
        lut.extend(int(round(v * 255.0)) for v in ch_arr)
    return lut


def _build_film_light_leak_frame(width: int, height: int) -> Image.Image:
    """Crea un fotograma orgánico de Light-Leak / destello cálido de cine para la transición 'film_flash'."""
    x = np.linspace(0.0, 1.0, width, dtype=np.float32)
    y = np.linspace(0.0, 1.0, height, dtype=np.float32)
    xx, yy = np.meshgrid(x, y)
    glow = np.exp(-(((xx - 0.42) ** 2) / 0.28 + ((yy - 0.38) ** 2) / 0.32))
    r = np.clip(215 + 40 * glow, 0, 255).astype(np.uint8)
    g = np.clip(165 + 78 * glow, 0, 255).astype(np.uint8)
    b = np.clip(105 + 115 * (glow ** 1.4), 0, 255).astype(np.uint8)
    return Image.fromarray(np.stack([r, g, b], axis=-1), mode="RGB")


def _apply_fast_horizontal_motion_blur(img: Image.Image, intensity: float) -> Image.Image:
    """Desenfoque direccional horizontal ultrarrápido (<0.8ms) para transiciones Whip-Pan."""
    amt = max(0.0, min(1.0, float(intensity)))
    if amt < 0.06:
        return img
    w, h = img.size
    factor = max(2, int(round(2 + 12 * amt)))
    small_w = max(32, w // factor)
    squashed = img.resize((small_w, h), Image.Resampling.BILINEAR)
    return squashed.resize((w, h), Image.Resampling.BICUBIC)


def _render_transition_frame(
    end_curr: Image.Image,
    start_next: Image.Image,
    transition: str,
    raw_a: float,
    width: int,
    height: int,
    black_img: Optional[Image.Image] = None,
    white_img: Optional[Image.Image] = None,
    light_leak_img: Optional[Image.Image] = None,
) -> Image.Image:
    """Renderiza transiciones modernas de edición profesional (Zoom-Through, Whip-Pan Blur, Film Flash, etc.)."""
    p = max(0.0, min(1.0, float(raw_a)))
    alpha = p * p * (3.0 - 2.0 * p)

    if transition == "zoom_through":
        # Curva quintic ease-in-out para inmersión óptica fluida
        q = p * p * p * (p * (p * 6.0 - 15.0) + 10.0)
        # Escena A acelera hacia adentro (1.0 -> 1.36x)
        z_a = 1.0 + 0.36 * q
        cw_a, ch_a = width / z_a, height / z_a
        la, ta = (width - cw_a) * 0.5, (height - ch_a) * 0.46
        zoomed_a = end_curr.resize((width, height), Image.Resampling.BICUBIC, box=(la, ta, la + cw_a, ta + ch_a))
        # Escena B aterriza desacelerando desde un plano abierto/cercano (1.24x -> 1.0x)
        z_b = 1.0 + 0.24 * (1.0 - q)
        cw_b, ch_b = width / z_b, height / z_b
        lb, tb = (width - cw_b) * 0.5, (height - ch_b) * 0.46
        zoomed_b = start_next.resize((width, height), Image.Resampling.BICUBIC, box=(lb, tb, lb + cw_b, tb + ch_b))
        blended = Image.blend(zoomed_a, zoomed_b, q)
        blur_peak = math.sin(p * math.pi)
        if blur_peak > 0.25:
            blended = blended.filter(ImageFilter.GaussianBlur(radius=1.8 * blur_peak))
        return blended

    if transition == "whip_pan":
        q = p * p * p * (p * (p * 6.0 - 15.0) + 10.0)
        canvas = Image.new("RGB", (width, height))
        shift = int(round(width * q))
        canvas.paste(end_curr, (-shift, 0))
        canvas.paste(start_next, (width - shift, 0))
        blur_strength = math.sin(p * math.pi) ** 0.85
        return _apply_fast_horizontal_motion_blur(canvas, blur_strength)

    if transition == "film_flash" and light_leak_img is not None:
        base_mix = Image.blend(end_curr, start_next, alpha)
        flash_amt = (math.sin(p * math.pi) ** 1.7) * 0.82
        return Image.blend(base_mix, light_leak_img, flash_amt)

    if transition == "fade_black" and black_img is not None:
        if alpha <= 0.5:
            return Image.blend(end_curr, black_img, alpha * 2.0)
        return Image.blend(black_img, start_next, (alpha - 0.5) * 2.0)

    if transition == "fade_white" and white_img is not None:
        if alpha <= 0.5:
            return Image.blend(end_curr, white_img, alpha * 2.0)
        return Image.blend(white_img, start_next, (alpha - 0.5) * 2.0)

    if transition == "slide_left":
        blended = Image.new("RGB", (width, height))
        shift = int(round(width * alpha))
        blended.paste(end_curr, (-shift, 0))
        blended.paste(start_next, (width - shift, 0))
        return blended

    return Image.blend(end_curr, start_next, alpha)


def _draw_minimal_progress_bar(frame: Image.Image, global_progress: float, width: int, height: int) -> Image.Image:
    """Dibuja una barra de progreso minimalista luminosa (6px) en el borde inferior para retención en Shorts."""
    p = max(0.0, min(1.0, float(global_progress)))
    bar_h = 6 if height > width else 5
    fill_w = max(2, int(round(width * p)))
    draw = ImageDraw.Draw(frame)
    y0 = height - bar_h
    draw.rectangle([0, y0, width, height], fill=(15, 23, 42))
    draw.rectangle([0, y0, fill_w, height], fill=(250, 204, 21))
    if fill_w > 6:
        draw.rectangle([max(0, fill_w - 8), y0, fill_w, height], fill=(255, 248, 210))
    return frame


def _render_camera_motion_frame(
    base_img: Image.Image,
    progress: float,
    motion_type: str,
    width: int,
    height: int,
    vignette_overlay: Optional[Image.Image] = None,
    focal_point: tuple[float, float] = (0.50, 0.45),
    extra_zoom_boost: float = 0.0,
) -> Image.Image:
    """Aplica movimiento continuo de cámara sub-píxel desde el lienzo maestro 2K apuntando al Smart Focal Point."""
    p = float(np.clip(progress, 0.0, 1.0))
    smooth_p = 0.30 * p + 0.70 * (p * p * (3.0 - 2.0 * p))

    # Zoom-punch suave en el corte inicial + micro-punch sincronizado con palabra clave
    punch = 0.028 * math.exp(-p * 13.0) + max(0.0, float(extra_zoom_boost or 0.0))
    shake_x = 0.0022 * math.sin(p * 18.0)
    shake_y = 0.0022 * math.cos(p * 23.0)

    fx, fy = focal_point
    if motion_type == "zoom_in":
        zoom = 1.0 + 0.14 * smooth_p + punch
        cx = (0.50 + (fx - 0.50) * (0.35 + 0.65 * smooth_p)) + shake_x
        cy = (0.48 + (fy - 0.48) * (0.35 + 0.65 * smooth_p)) + shake_y
    elif motion_type == "zoom_out":
        zoom = (1.14 - 0.13 * smooth_p) + punch
        cx = (fx + (0.50 - fx) * smooth_p) + shake_x
        cy = (fy + (0.48 - fy) * smooth_p) + shake_y
    elif motion_type == "pan_right":
        zoom = 1.12 + punch
        cx = max(0.32, min(0.68, (fx - 0.055) + 0.11 * smooth_p)) + shake_x
        cy = (0.48 + (fy - 0.48) * 0.6) + shake_y
    elif motion_type == "pan_left":
        zoom = 1.12 + punch
        cx = max(0.32, min(0.68, (fx + 0.055) - 0.11 * smooth_p)) + shake_x
        cy = (0.48 + (fy - 0.48) * 0.6) + shake_y
    else:
        if base_img.size != (width, height):
            return base_img.resize((width, height), Image.Resampling.LANCZOS)
        return base_img

    src_w, src_h = base_img.size
    crop_w = min(float(src_w), src_w / zoom)
    crop_h = min(float(src_h), src_h / zoom)
    left = max(0.0, min(float(src_w - crop_w), (src_w * cx) - (crop_w / 2.0)))
    top = max(0.0, min(float(src_h - crop_h), (src_h * cy) - (crop_h / 2.0)))

    framed = base_img.resize(
        (width, height),
        resample=Image.Resampling.BICUBIC,
        box=(left, top, left + crop_w, top + crop_h),
    )

    if vignette_overlay is not None:
        framed = Image.alpha_composite(framed.convert("RGBA"), vignette_overlay).convert("RGB")

    return framed


def _build_two_pass_loudnorm_filter(ffmpeg_exe: str, audio_path: Path) -> str:
    """Mide la sonoridad real del audio (pasada 1) para aplicar loudnorm lineal exacto a -14 LUFS / -1.0 dBTP."""
    fallback = "loudnorm=I=-14:TP=-1.0:LRA=11"
    if not audio_path or not audio_path.exists():
        return fallback
    try:
        res = subprocess.run(
            [
                ffmpeg_exe,
                "-hide_banner",
                "-nostats",
                "-i", str(audio_path.resolve()),
                "-af", "loudnorm=I=-14:TP=-1.0:LRA=11:print_format=json",
                "-f", "null",
                "-",
            ],
            capture_output=True,
            text=True,
            timeout=25,
            check=False,
        )
        stderr_txt = res.stderr or ""
        matches = re.findall(r"\{[\s\S]*?\}", stderr_txt)
        if not matches:
            return fallback
        stats = json.loads(matches[-1])
        in_i = float(stats["input_i"])
        in_tp = float(stats["input_tp"])
        in_lra = float(stats["input_lra"])
        in_th = float(stats["input_thresh"])
        off = float(stats["target_offset"])
        if not all(math.isfinite(v) for v in (in_i, in_tp, in_lra, in_th, off)):
            return fallback
        if not (-60.0 < in_i < 0.0):
            return fallback
        return (
            f"loudnorm=I=-14:TP=-1.0:LRA=11:"
            f"measured_I={in_i:.2f}:measured_LRA={in_lra:.2f}:"
            f"measured_TP={in_tp:.2f}:measured_thresh={in_th:.2f}:"
            f"offset={off:.2f}:linear=true:print_format=summary"
        )
    except Exception as exc:
        logger.debug(f"Fallback loudnorm 1 pasada: {exc}")
        return fallback


def _build_closeup_cut_image(
    base_img: Image.Image,
    width: int,
    height: int,
    scene_idx: int,
    focal_point: Optional[tuple[float, float]] = None,
    is_2d_style: bool = False,
) -> Image.Image:
    """Pre-recorta en alta calidad (LANCZOS) un plano detalle (Close-Up 1.24x)
    centrado exactamente en el protagonista o punto focal detectado."""
    src_w, src_h = base_img.size
    zoom_cut = 1.24
    cw = src_w / zoom_cut
    ch = src_h / zoom_cut
    if focal_point is not None:
        cx, cy = focal_point
    else:
        cx = 0.52 if scene_idx % 2 == 1 else 0.48
        cy = 0.43
    left = max(0.0, min(float(src_w - cw), (src_w * cx) - (cw / 2.0)))
    top = max(0.0, min(float(src_h - ch), (src_h * cy) - (ch / 2.0)))
    target_w, target_h = src_w, src_h
    cropped = base_img.resize((target_w, target_h), resample=Image.Resampling.LANCZOS, box=(left, top, left + cw, top + ch))
    if is_2d_style:
        # En ilustración 2D / Stickman mantener trazos negros completamente nítidos sin blur periférico
        return cropped.filter(ImageFilter.UnsharpMask(radius=0.8, percent=38, threshold=3))
    sharpened = cropped.filter(ImageFilter.UnsharpMask(radius=1.0, percent=48, threshold=3))

    # Sutil efecto de profundidad de campo óptica (bokeh periférico ligero manteniendo el sujeto ultra nítido)
    blurred_bg = cropped.filter(ImageFilter.GaussianBlur(radius=2.4))
    focus_mask = Image.new("L", (target_w, target_h), 0)
    d_m = ImageDraw.Draw(focus_mask)
    rx, ry = int(target_w * 0.36), int(target_h * 0.34)
    mcx, mcy = target_w // 2, int(target_h * 0.47)
    d_m.ellipse([mcx - rx, mcy - ry, mcx + rx, mcy + ry], fill=255)
    focus_mask = focus_mask.filter(ImageFilter.GaussianBlur(radius=max(18, target_w // 18)))
    return Image.composite(sharpened, blurred_bg, focus_mask)


def render_project_video(
    project_dir: Path,
    scenes: list[dict[str, Any]],
    width: int = 1920,
    height: int = 1080,
    burn_subtitles: bool = True,
    transition: str = "crossfade",
    transition_duration: float = 0.5,
    subtitle_style: str = "hormozi_yellow",
    camera_effect: str = "ken_burns_mix",
    bg_music: str = "doc_mystery",
    bg_music_volume: float = 0.14,
    custom_music_path: Optional[Path] = None,
    show_context_badges: bool = True,
    fps: int = 60,
    cinema_mastering: bool = True,
    show_progress_bar: bool = True,
    style_hint: str = "",
    enable_sfx: bool = True,
    show_chapter_banners: bool = True,
    include_end_screen: bool = True,
    chapters: Optional[list[dict[str, Any]]] = None,
    project_title: str = "",
    show_intro_hook: bool = True,
    intro_hook_text: str = "",
    normalize_scene_color: bool = True,
    enable_parallax_25d: bool = True,
    enable_keyword_punch: bool = True,
    show_watermark: bool = True,
    show_closing_cta: bool = True,
    channel_name: str = "HistorIAndo",
) -> Path:
    # Forzar salida en Full HD 1080p manteniendo la relación de aspecto (1920x1080 horizontal o 1080x1920 vertical)
    if width >= height and width < 1920:
        width, height = 1920, 1080
    elif height > width and height < 1920:
        width, height = 1080, 1920

    is_vertical = height > width
    render_fps = 60 if int(fps) >= 50 else 30
    use_end_screen = bool(include_end_screen and not is_vertical)

    # Detectar si el proyecto es estilo ilustración 2D / Stickman para activar -tune animation y nitidez vectorial
    first_prompt = (scenes[0].get("image_prompt", "") if scenes else "")
    is_2d_style = _is_2d_illustration_style(f"{style_hint} {first_prompt}")
    cinema_lut = _build_cinema_mastering_lut(is_2d_style=is_2d_style) if cinema_mastering else None

    ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
    frames_dir = project_dir / "render_frames"
    if frames_dir.exists():
        for old_f in frames_dir.glob("*.jpg"):
            try:
                old_f.unlink()
            except Exception:
                pass
    frames_dir.mkdir(parents=True, exist_ok=True)

    use_ass_subs = burn_subtitles and subtitle_style != "classic_box"
    burn_static_box = burn_subtitles and subtitle_style == "classic_box"

    # 1. Cargar fotogramas en Lienzo Maestro 2K + Igualación de color + Paralaje 2.5D + Smart Focus + Punch-In + Mood LUT (#9)
    raw_scene_images: list[
        tuple[Image.Image, Optional[Image.Image], float, str, str, Any, float, bool, str, tuple[float, float], list[float], Any]
    ] = []
    motion_cycle = ["zoom_in", "pan_right", "zoom_out", "pan_left"]

    badge_map: dict[int, dict[str, Any]] = {}
    if show_context_badges:
        try:
            from studio.context_badges import build_animated_badge_sprites, extract_scene_context_badges
            badge_map = extract_scene_context_badges(scenes)
        except Exception as e_bdg:
            logger.debug(f"Aviso en extracción de tarjetas documentales: {e_bdg}")

    from studio.living_scene_engine import detect_smart_focal_point, prepare_25d_parallax_layers
    from studio.video_quality_extras import (
        apply_scene_mood_grade,
        build_channel_watermark_sprite,
        build_closing_cta_sprite,
        build_intro_hook_banner_sprite,
        build_scene_mood_luts,
        compute_punch_zoom_boost,
        compute_scene_tone_stats,
        derive_intro_hook_text,
        extract_scene_impact_timestamps,
        normalize_scene_exposure_and_tone,
        overlay_channel_watermark,
        overlay_closing_cta,
        overlay_intro_hook_banner,
        resolve_smart_transitions,
    )
    mood_luts = build_scene_mood_luts(is_2d_style=is_2d_style)

    ref_tone_stats: Optional[dict[str, Any]] = None
    for idx, sc in enumerate(scenes, start=1):
        img_file = project_dir / "images" / f"scene_{idx:03d}.png"
        sc_text = sc.get("text", "")
        if img_file.exists():
            orig_img = Image.open(img_file).convert("RGB")
            if normalize_scene_color:
                if ref_tone_stats is None:
                    ref_tone_stats = compute_scene_tone_stats(orig_img)
                else:
                    try:
                        orig_img = normalize_scene_exposure_and_tone(
                            orig_img, ref_tone_stats, is_2d_style=is_2d_style, strength=0.40
                        )
                    except Exception as exc_norm:
                        logger.debug(f"Aviso en igualación de color escena {idx}: {exc_norm}")
            focal_pt = detect_smart_focal_point(orig_img, is_2d_style=is_2d_style)
            if burn_static_box:
                base_img = orig_img.resize((width, height), Image.Resampling.LANCZOS)
                base_img = _draw_subtitle_on_image(base_img, sc_text)
            elif cinema_mastering and camera_effect != "none":
                base_img = _prepare_master_2k_canvas(orig_img, width, height, is_2d_style=is_2d_style)
            else:
                base_img = orig_img.resize((width, height), Image.Resampling.LANCZOS)
                base_img = base_img.filter(ImageFilter.UnsharpMask(radius=1.1, percent=55, threshold=2))
        else:
            ts_label = f"{format_mm_ss(sc['start_sec'])} - {format_mm_ss(sc['end_sec'])}"
            base_img = _create_placeholder_image(width, height, idx, sc_text, ts_label, draw_sub=burn_static_box)
            focal_pt = (0.50, 0.45)

        duration = max(0.4, float(sc.get("duration_sec", 1.0)))
        if camera_effect in ("living_ai_motion", "ken_burns_mix"):
            m_type = motion_cycle[(idx - 1) % len(motion_cycle)]
        elif camera_effect == "zoom_in_dramatic":
            m_type = "zoom_in"
        elif camera_effect == "pan_cinema":
            m_type = "pan_right" if idx % 2 == 1 else "pan_left"
        else:
            m_type = "none"

        closeup_img = (
            _build_closeup_cut_image(base_img, width, height, idx, focal_point=focal_pt, is_2d_style=is_2d_style)
            if (duration > 5.2 and camera_effect != "none" and not burn_static_box)
            else None
        )

        badge_sprites = None
        badge_trigger_sec = 0.20
        badge_loop_pulse = False
        if show_context_badges and (idx - 1) in badge_map:
            b_info = badge_map[idx - 1]
            badge_trigger_sec = float(b_info.get("trigger_sec", 0.20))
            badge_loop_pulse = b_info.get("kind") in ("mexico_pin", "location")
            try:
                from studio.context_badges import build_animated_badge_sprites
                badge_sprites = build_animated_badge_sprites(b_info, width, height)
            except Exception:
                badge_sprites = None

        sc_role = str(sc.get("narrative_role") or ("hook" if idx == 1 else ("outro_loop" if idx == len(scenes) else "body")))
        impact_times = extract_scene_impact_timestamps(sc) if (enable_keyword_punch and camera_effect != "none") else []
        parallax_layers = None
        if enable_parallax_25d and camera_effect == "living_ai_motion" and m_type != "none" and not burn_static_box:
            try:
                parallax_layers = prepare_25d_parallax_layers(base_img, focal_point=focal_pt, is_2d_style=is_2d_style)
            except Exception as exc_px:
                logger.debug(f"Aviso en parallax 2.5D escena {idx}: {exc_px}")

        raw_scene_images.append(
            (base_img, closeup_img, duration, m_type, sc_text, badge_sprites, badge_trigger_sec, badge_loop_pulse, sc_role, focal_pt, impact_times, parallax_layers)
        )

    vignette_strength = 0.20 if is_2d_style else 0.30
    vignette_overlay = _build_vignette_overlay(width, height, strength=vignette_strength) if camera_effect != "none" else None

    wm_sprite: Optional[Image.Image] = None
    if show_watermark:
        try:
            wm_sprite = build_channel_watermark_sprite(width, height, channel_name=channel_name)
        except Exception as exc_wm:
            logger.debug(f"Aviso en marca de agua: {exc_wm}")

    cta_sprite: Optional[Image.Image] = None
    if show_closing_cta and len(scenes) >= 2:
        try:
            last_txt = (scenes[-1].get("text") or "").strip()
            cta_sprite = build_closing_cta_sprite(width, height, is_question=("?" in last_txt), channel_name=channel_name)
        except Exception as exc_cta:
            logger.debug(f"Aviso en CTA final: {exc_cta}")

    intro_hook_sprite: Optional[Image.Image] = None
    if show_intro_hook and len(scenes) >= 1:
        try:
            resolved_hook = derive_intro_hook_text(scenes, thumbnail_hook=intro_hook_text, title=project_title)
            intro_hook_sprite = build_intro_hook_banner_sprite(resolved_hook, width, height)
        except Exception as exc_hk:
            logger.debug(f"Aviso en gancho visual inicial: {exc_hk}")

    use_smart_mix = transition == "smart_mix"
    black_img = Image.new("RGB", (width, height), (0, 0, 0)) if (transition == "fade_black" or use_smart_mix) else None
    white_img = Image.new("RGB", (width, height), (255, 255, 255)) if (transition == "fade_white" or use_smart_mix) else None
    light_leak_img = _build_film_light_leak_frame(width, height) if (transition == "film_flash" or use_smart_mix) else None

    chapter_sprites: dict[int, Image.Image] = {}
    if not is_vertical and show_chapter_banners:
        try:
            from studio.video_quality_extras import build_chapter_banner_sprite, compute_project_chapters
            resolved_ch, _ = compute_project_chapters(scenes, chapters)
            for ch in resolved_ch:
                sc_i = int(ch.get("scene_index", 0))
                chapter_sprites[sc_i] = build_chapter_banner_sprite(
                    chapter_num=int(ch.get("chapter_num", 1)),
                    title=str(ch.get("title") or ""),
                    width=width,
                    height=height,
                )
        except Exception as exc_ch:
            logger.debug(f"Aviso en banners de capítulo: {exc_ch}")

    # Coordinación inteligente de capas en pantalla (#4): cero choques entre banner de gancho inicial,
    # banners de capítulo 16:9 y tarjetas pop-up de datos/cifras.
    coordinated_scene_items = []
    for idx_c, item in enumerate(raw_scene_images):
        base_i, closeup_i, dur_i, m_i, txt_i, b_spr, b_trig, b_loop, role_i, foc_i, imp_i, px_i = item
        if b_spr is not None:
            if idx_c == 0 and intro_hook_sprite is not None:
                if dur_i < 3.9:
                    b_spr = None
                else:
                    b_trig = max(float(b_trig), 2.45)
            elif idx_c in chapter_sprites:
                if dur_i < 4.9:
                    b_spr = None
                else:
                    b_trig = max(float(b_trig), 3.60)
        coordinated_scene_items.append(
            (base_i, closeup_i, dur_i, m_i, txt_i, b_spr, b_trig, b_loop, role_i, foc_i, imp_i, px_i)
        )
    raw_scene_images = coordinated_scene_items

    if use_smart_mix:
        per_cut_transitions = resolve_smart_transitions(
            scenes,
            base_duration=float(transition_duration),
            chapter_scene_indices=set(chapter_sprites.keys()),
        )
    else:
        per_cut_transitions = [
            (transition, float(transition_duration) if (transition and transition != "none") else 0.0)
            for _ in range(max(0, len(scenes) - 1))
        ]

    # 2. Preparar pista de audio final (Narración + Música Sin Copyright + Arco 3 Actos + SFX + Cola End Screen)
    narration_path = project_dir / "narracion_completa.wav"
    mixed_audio_path = project_dir / "audio_mezclado_final.wav"
    final_audio_path = mix_narration_with_bg_music(
        narration_wav_path=narration_path,
        output_wav_path=mixed_audio_path,
        bg_music_style=bg_music,
        bg_music_volume=bg_music_volume,
        custom_music_path=custom_music_path,
        scenes=scenes,
        enable_foley=enable_sfx,
        enable_sfx=enable_sfx,
        badge_map=badge_map,
        transition=transition,
        extra_tail_sec=6.0 if use_end_screen else 0.0,
        per_cut_transitions=per_cut_transitions if use_smart_mix else None,
    )

    # 3. Generar archivo de subtítulos dinámicos .ASS si está activado
    ass_filename = "subtitulos_dinamicos.ass"
    ass_path = project_dir / ass_filename
    if use_ass_subs:
        ass_content = generate_ass_subtitles(
            scenes=scenes,
            width=width,
            height=height,
            subtitle_style=subtitle_style,
        )
        ass_path.write_text(ass_content, encoding="utf-8")

    output_mp4 = project_dir / "video_youtube.mp4"
    tmp_mp4 = project_dir / f"video_youtube_tmp_{os.getpid()}_{int(time.time()*1000)}.mp4"

    # 4. Renderizado continuo a 30/60 FPS con perfil optimizado (animation para 2D/Stickman, film para documental) + anti-banding
    num_scenes = len(raw_scene_images)
    log_err_path = project_dir / "render_ffmpeg.log"

    vf_filters: list[str] = []
    if cinema_mastering:
        # Suavizado anti-banding de gradientes antes de compresión H.264 para evitar bloques de color en YouTube
        vf_filters.append("gradfun=strength=1.1:radius=8")
    if use_ass_subs and ass_path.exists():
        vf_filters.append(f"ass={ass_filename}")
    # Forzar píxeles cuadrados (SAR 1:1) para que YouTube reconozca exactamente 9:16 o 16:9 nativo
    vf_filters.append("setsar=1:1")
    dar_tag = "9:16" if height > width else ("1:1" if height == width else "16:9")

    cmd = [
        ffmpeg_exe,
        "-y",
        "-f", "rawvideo",
        "-vcodec", "rawvideo",
        "-pix_fmt", "rgb24",
        "-s", f"{width}x{height}",
        "-r", str(render_fps),
        "-i", "-",
        "-i", str(final_audio_path.resolve()),
    ]
    if vf_filters:
        cmd.extend(["-vf", ",".join(vf_filters)])

    loudnorm_filter = _build_two_pass_loudnorm_filter(ffmpeg_exe, final_audio_path)
    x264_tune = "animation" if is_2d_style else "film"
    cmd.extend(
        [
            "-map",
            "0:v:0",
            "-map",
            "1:a:0",
            "-c:v",
            "libx264",
            "-profile:v",
            "high",
            "-level",
            "4.2",
            "-tune",
            x264_tune,
            "-crf",
            "17",
            "-preset",
            "faster",
            "-pix_fmt",
            "yuv420p",
            "-aspect",
            dar_tag,
            "-movflags",
            "+faststart",
            "-af",
            loudnorm_filter,
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-ar",
            "44100",
            "-ac",
            "2",
            "-shortest",
            str(tmp_mp4.resolve()),
        ]
    )

    def _get_rendered_scene_frame(
        base: Image.Image,
        closeup: Optional[Image.Image],
        t_sec: float,
        p_norm: float,
        dur_s: float,
        m_dir: str,
        text_s: str,
        badge_spr: Any = None,
        badge_trig_s: float = 0.20,
        badge_loop_p: bool = False,
        sc_role_s: str = "body",
        focal_pt: tuple[float, float] = (0.50, 0.45),
        chapter_spr: Any = None,
        impact_times: Optional[list[float]] = None,
        parallax_layers: Any = None,
        is_opening_scene: bool = False,
    ) -> Image.Image:
        active_base = base
        active_p = p_norm
        active_dur = dur_s
        active_t = t_sec
        active_motion = m_dir
        active_focal = focal_pt
        active_parallax = parallax_layers

        # Cambio de plano dinámico (Wide -> Close-Up Punch-In centrado en el sujeto) al 52% si la escena dura > 5.2s
        if closeup is not None and p_norm >= 0.52:
            active_base = closeup
            active_p = (p_norm - 0.52) / 0.48
            active_t = max(0.0, t_sec - (dur_s * 0.52))
            active_dur = max(1.0, dur_s * 0.48)
            active_motion = "zoom_in" if m_dir != "zoom_in" else "pan_left"
            active_focal = (0.50, 0.46)
            active_parallax = None

        z_boost = compute_punch_zoom_boost(t_sec, impact_times or []) if enable_keyword_punch else 0.0
        # Pattern Interrupt en el primer 1.35s de Escena 1 para frenar el scroll en Shorts/Reels/TikTok
        if is_opening_scene and t_sec <= 1.35:
            z_boost += 0.055 * math.exp(-t_sec * 4.5)

        if camera_effect == "living_ai_motion":
            try:
                from studio.living_scene_engine import render_living_scene_frame
                out_frame = render_living_scene_frame(
                    base_img=active_base,
                    t=active_t,
                    scene_duration=active_dur,
                    scene_text=text_s,
                    width=width,
                    height=height,
                    motion_type=active_motion,
                    vignette_overlay=vignette_overlay,
                    focal_point=active_focal,
                    parallax_layers=active_parallax,
                    extra_zoom_boost=z_boost,
                )
            except Exception as e_liv:
                logger.debug(f"Aviso en living motion: {e_liv}")
                out_frame = _render_camera_motion_frame(
                    active_base,
                    active_p,
                    active_motion,
                    width,
                    height,
                    vignette_overlay=vignette_overlay,
                    focal_point=active_focal,
                    extra_zoom_boost=z_boost,
                )
        else:
            out_frame = _render_camera_motion_frame(
                active_base,
                active_p,
                active_motion,
                width,
                height,
                vignette_overlay=vignette_overlay,
                focal_point=active_focal,
                extra_zoom_boost=z_boost,
            )

        if cinema_lut is not None:
            out_frame = out_frame.point(cinema_lut)
        out_frame = apply_scene_mood_grade(out_frame, sc_role_s, mood_luts)

        if badge_spr is not None:
            try:
                from studio.context_badges import overlay_badge_on_frame
                out_frame = overlay_badge_on_frame(
                    out_frame,
                    badge_spr,
                    t_sec,
                    dur_s,
                    width,
                    height,
                    trigger_sec=badge_trig_s,
                    loop_pulse=badge_loop_p,
                )
            except Exception:
                pass
        if chapter_spr is not None:
            try:
                from studio.video_quality_extras import overlay_chapter_banner
                out_frame = overlay_chapter_banner(out_frame, chapter_spr, t_sec, width, height)
            except Exception:
                pass
        return out_frame

    # Calcular el total aproximado de fotogramas respetando transiciones mixtas (smart_mix)
    total_planned_frames = 0
    scene_frame_plan: list[tuple[int, int, float, str]] = []
    for i in range(num_scenes):
        dur_i = raw_scene_images[i][2]
        has_next_i = i < num_scenes - 1
        if has_next_i and i < len(per_cut_transitions):
            eff_trans_i, raw_dur_i = per_cut_transitions[i]
        else:
            eff_trans_i, raw_dur_i = ("none", 0.0)
        t_dur_i = (
            min(float(raw_dur_i), dur_i * 0.40, 0.85)
            if (has_next_i and eff_trans_i and eff_trans_i != "none" and raw_dur_i > 0.0)
            else 0.0
        )
        sc_f = max(1, int(round(dur_i * render_fps)))
        tr_f = max(2, int(round(t_dur_i * render_fps))) if t_dur_i >= 0.12 else 0
        hd_f = max(1, sc_f - tr_f)
        scene_frame_plan.append((sc_f, tr_f, t_dur_i, eff_trans_i))
        total_planned_frames += hd_f + (tr_f if has_next_i else 0)
    total_planned_frames = max(1, total_planned_frames)
    total_narration_sec = total_planned_frames / float(render_fps)
    emitted_frames = 0

    with open(log_err_path, "wb") as err_file:
        proc = subprocess.Popen(
            cmd,
            cwd=str(project_dir.resolve()),
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=err_file,
        )
        assert proc.stdin is not None
        try:
            last_emitted_frame: Optional[Image.Image] = None
            for i in range(num_scenes):
                curr_base, curr_closeup, dur, curr_motion, sc_text, curr_badge, curr_btrig, curr_bloop, curr_role, curr_focal, curr_impacts, curr_parallax = raw_scene_images[i]
                curr_chapter_spr = chapter_sprites.get(i)
                has_next = i < num_scenes - 1
                scene_frames, trans_frames, t_dur, eff_trans = scene_frame_plan[i]
                hold_frames = max(1, scene_frames - trans_frames)

                # Fotogramas principales de la escena
                for f in range(hold_frames):
                    t_sec = f / float(render_fps)
                    p_prog = f / float(max(1, scene_frames))
                    global_t_sec = emitted_frames / float(render_fps)
                    remaining_sec = total_narration_sec - global_t_sec
                    frame = _get_rendered_scene_frame(
                        curr_base, curr_closeup, t_sec, p_prog, dur, curr_motion, sc_text,
                        curr_badge, curr_btrig, curr_bloop, curr_role, curr_focal, curr_chapter_spr, curr_impacts, curr_parallax,
                        is_opening_scene=(i == 0),
                    )
                    if intro_hook_sprite is not None and global_t_sec < 2.35:
                        frame = overlay_intro_hook_banner(frame, intro_hook_sprite, global_t_sec, width, height)
                    if wm_sprite is not None:
                        frame = overlay_channel_watermark(frame, wm_sprite, width, height)
                    if cta_sprite is not None and 0.20 <= remaining_sec <= 4.60:
                        frame = overlay_closing_cta(frame, cta_sprite, remaining_sec, width, height)
                    emitted_frames += 1
                    if show_progress_bar and is_vertical:
                        frame = _draw_minimal_progress_bar(frame, emitted_frames / float(total_planned_frames), width, height)
                    last_emitted_frame = frame
                    proc.stdin.write(frame.tobytes())

                # Transición fluida con la siguiente escena
                if trans_frames > 0 and has_next:
                    next_base, next_closeup, next_dur, next_motion, next_text, next_badge, next_btrig, next_bloop, next_role, next_focal, next_impacts, next_parallax = raw_scene_images[i + 1]
                    next_chapter_spr = chapter_sprites.get(i + 1)
                    for s in range(trans_frames):
                        f_cur = hold_frames + s
                        t_sec_cur = f_cur / float(render_fps)
                        p_cur = f_cur / float(max(1, scene_frames))
                        global_t_sec = emitted_frames / float(render_fps)
                        remaining_sec = total_narration_sec - global_t_sec
                        end_curr = _get_rendered_scene_frame(
                            curr_base, curr_closeup, t_sec_cur, p_cur, dur, curr_motion, sc_text,
                            curr_badge, curr_btrig, curr_bloop, curr_role, curr_focal, curr_chapter_spr, curr_impacts, curr_parallax,
                        )

                        t_sec_next = s / float(render_fps)
                        p_next = (s / float(max(1, trans_frames))) * (t_dur / max(0.5, next_dur))
                        start_next = _get_rendered_scene_frame(
                            next_base, next_closeup, t_sec_next, p_next, next_dur, next_motion, next_text,
                            next_badge, next_btrig, next_bloop, next_role, next_focal, next_chapter_spr, next_impacts, next_parallax,
                        )

                        raw_a = (s + 1) / float(trans_frames)
                        blended = _render_transition_frame(
                            end_curr=end_curr,
                            start_next=start_next,
                            transition=eff_trans,
                            raw_a=raw_a,
                            width=width,
                            height=height,
                            black_img=black_img,
                            white_img=white_img,
                            light_leak_img=light_leak_img,
                        )
                        if intro_hook_sprite is not None and global_t_sec < 2.35:
                            blended = overlay_intro_hook_banner(blended, intro_hook_sprite, global_t_sec, width, height)
                        if wm_sprite is not None:
                            blended = overlay_channel_watermark(blended, wm_sprite, width, height)
                        if cta_sprite is not None and 0.20 <= remaining_sec <= 4.60:
                            blended = overlay_closing_cta(blended, cta_sprite, remaining_sec, width, height)
                        emitted_frames += 1
                        if show_progress_bar and is_vertical:
                            blended = _draw_minimal_progress_bar(
                                blended, emitted_frames / float(total_planned_frames), width, height
                            )
                        last_emitted_frame = blended
                        proc.stdin.write(blended.tobytes())

            # Pantalla Final 16:9 (6 segundos limpios para tarjetas finales de YouTube Studio)
            if use_end_screen:
                from studio.video_quality_extras import render_end_screen_frame
                end_frames = max(1, int(round(6.0 * render_fps)))
                cross_f = min(end_frames // 3, max(2, int(round(0.45 * render_fps))))
                for ef in range(end_frames):
                    p_end = ef / float(max(1, end_frames - 1))
                    es_frame = render_end_screen_frame(p_end, width, height, title_text=project_title)
                    if last_emitted_frame is not None and ef < cross_f:
                        a_cross = (ef + 1) / float(cross_f)
                        a_smooth = a_cross * a_cross * (3.0 - 2.0 * a_cross)
                        es_frame = Image.blend(last_emitted_frame, es_frame, a_smooth)
                    proc.stdin.write(es_frame.tobytes())

            proc.stdin.close()
        except Exception:
            try:
                proc.stdin.close()
            except Exception:
                pass
            raise
        proc.wait()

    if proc.returncode != 0:
        if tmp_mp4.exists():
            try:
                tmp_mp4.unlink()
            except Exception:
                pass
        err_msg = log_err_path.read_text(encoding="utf-8", errors="ignore") if log_err_path.exists() else "Unknown"
        raise RuntimeError(f"Error en FFmpeg (returncode {proc.returncode}): {err_msg[-400:]}")

    # Reemplazo atómico hacia el archivo definitivo para evitar archivos corruptos o colisiones de lectura
    try:
        os.replace(str(tmp_mp4), str(output_mp4))
    except Exception:
        try:
            if output_mp4.exists():
                output_mp4.unlink()
            shutil.move(str(tmp_mp4), str(output_mp4))
        except Exception as e_mv:
            logger.error(f"Error al mover video temporal a definitivo: {e_mv}")
            if tmp_mp4.exists() and not output_mp4.exists():
                tmp_mp4.rename(output_mp4)

    return output_mp4


def create_project_zip(project_dir: Path, meta: dict[str, Any]) -> Path:
    zip_path = project_dir / "paquete_youtube.zip"
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        wav_path = project_dir / "narracion_completa.wav"
        if wav_path.exists():
            zf.write(wav_path, arcname="narracion_completa.wav")

        srt_path = project_dir / "subtitulos_timestamps.srt"
        if srt_path.exists():
            zf.write(srt_path, arcname="subtitulos_timestamps.srt")

        json_path = project_dir / "project.json"
        if json_path.exists():
            zf.write(json_path, arcname="timestamps_escenas.json")

        report_lines = ["=== REPORTE DE ESCENAS Y TIMESTAMPS PARA YOUTUBE ===\n"]
        if meta.get("custom_style_prompt"):
            report_lines.append(f"Prompt Maestro de Estilo: {meta['custom_style_prompt']}\n")
        for sc in meta.get("scenes", []):
            idx = sc["index"]
            t_start = format_mm_ss(sc["start_sec"])
            t_end = format_mm_ss(sc["end_sec"])
            report_lines.append(f"Timestamp #{idx:02d} [{t_start} -> {t_end}] ({sc['duration_sec']:.2f}s)")
            report_lines.append(f"Lo que dice la voz (ES): {sc['text']}")
            if sc.get("translated_en"):
                report_lines.append(f"Acción Visual Alusiva (EN): {sc['translated_en']}")
            report_lines.append(f"Prompt Completo Imagen: {sc['image_prompt']}\n")
        zf.writestr("guion_timestamps_y_prompts.txt", "\n".join(report_lines))

        images_dir = project_dir / "images"
        if images_dir.exists():
            for sc in meta.get("scenes", []):
                idx = sc["index"]
                img_p = images_dir / f"scene_{idx:03d}.png"
                if img_p.exists():
                    t_start = format_mm_ss(sc["start_sec"]).replace(":", "m").replace(".", "s")
                    t_end = format_mm_ss(sc["end_sec"]).replace(":", "m").replace(".", "s")
                    zf.write(img_p, arcname=f"imagenes/escena_{idx:02d}_{t_start}_a_{t_end}.png")

        mp4_path = project_dir / "video_youtube.mp4"
        if mp4_path.exists():
            zf.write(mp4_path, arcname="video_youtube.mp4")

        thumb_16_9 = project_dir / "miniatura_youtube_1280x720.png"
        if thumb_16_9.exists():
            zf.write(thumb_16_9, arcname="miniatura_youtube_1280x720.png")

        cover_9_16 = project_dir / "portada_short_1080x1920.png"
        if cover_9_16.exists():
            zf.write(cover_9_16, arcname="portada_short_1080x1920.png")

        ai_cover = project_dir / "portada_ia_gemini.png"
        if ai_cover.exists():
            zf.write(ai_cover, arcname="portada_ia_gemini.png")

    return zip_path
