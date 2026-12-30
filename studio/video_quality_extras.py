"""Mejoras avanzadas de producción y calidad editorial para AI Video Studio:
1. Diseño sonoro cinematográfico (SFX sincronizados: sub-impactos, whoosh y pops de tarjeta).
2. Capítulos automáticos con banners animados en pantalla y Timestamps SEO exactos para YouTube.
3. Auditoría automática de escenas (faltantes, ritmo lento y desviación de estilo 2D vs foto).
4. Pantalla final (End Screen 16:9 de 6 segundos) limpia para tarjetas de YouTube Studio.
"""

from __future__ import annotations

import math
import os
import re
from pathlib import Path
from typing import Any, Optional

import numpy as np
from PIL import Image, ImageDraw, ImageFont


def _load_font(size: int, bold: bool = True) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    fonts_dir = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")
    candidates = (
        ("segoeuib.ttf", "arialbd.ttf", "seguibl.ttf")
        if bold
        else ("segoeui.ttf", "arial.ttf")
    )
    for fname in candidates:
        fpath = os.path.join(fonts_dir, fname)
        if os.path.exists(fpath):
            try:
                return ImageFont.truetype(fpath, size=size)
            except Exception:
                continue
    return ImageFont.load_default()


# ==============================================================================
# 1. DISEÑO SONORO CINEMATOGRÁFICO (SFX SINCRONIZADOS CON NUMPY PURO)
# ==============================================================================

def _add_audio_segment(target: np.ndarray, start_idx: int, seg: np.ndarray) -> None:
    if start_idx >= len(target) or len(seg) == 0:
        return
    src_start = 0
    if start_idx < 0:
        src_start = -start_idx
        start_idx = 0
    if src_start >= len(seg):
        return
    avail = min(len(target) - start_idx, len(seg) - src_start)
    if avail > 0:
        target[start_idx : start_idx + avail] += seg[src_start : src_start + avail]


def _make_sub_impact(sr: int, duration_sec: float = 0.28, amp: float = 0.15) -> np.ndarray:
    n = max(1, int(round(sr * duration_sec)))
    t = np.arange(n, dtype=np.float32) / float(sr)
    freq = 90.0 * np.exp(-t * 6.5) + 46.0
    phase = 2.0 * np.pi * np.cumsum(freq) / float(sr)
    env = np.sin(np.pi * np.clip(t / 0.018, 0.0, 0.5)) * np.exp(-t * 10.5)
    return (np.sin(phase) * env * amp).astype(np.float32)


def _make_whoosh(sr: int, rng: np.random.Generator, duration_sec: float = 0.26, amp: float = 0.08) -> np.ndarray:
    n = max(1, int(round(sr * duration_sec)))
    noise = rng.standard_normal(n).astype(np.float32)
    win = max(12, int(sr * 0.0028))
    kernel = np.ones(win, dtype=np.float32) / float(win)
    smooth = np.convolve(noise, kernel, mode="same")
    # Enfatizar zona media eliminando rumble grave con resta de suavizado más ancho
    wide_win = max(win * 4, int(sr * 0.012))
    wide_k = np.ones(wide_win, dtype=np.float32) / float(wide_win)
    filtered = smooth - 0.65 * np.convolve(smooth, wide_k, mode="same")
    peak = float(np.max(np.abs(filtered))) or 1.0
    filtered = filtered / peak
    t = np.linspace(0.0, 1.0, n, dtype=np.float32)
    env = np.maximum(0.0, np.sin(np.pi * t)) ** 1.65
    return (filtered * env * amp).astype(np.float32)


def _make_badge_pop_chime(sr: int, duration_sec: float = 0.095, amp: float = 0.085) -> np.ndarray:
    n = max(1, int(round(sr * duration_sec)))
    t = np.arange(n, dtype=np.float32) / float(sr)
    freq = np.where(t < duration_sec * 0.42, 880.0, 1320.0)
    phase = 2.0 * np.pi * np.cumsum(freq) / float(sr)
    env = np.clip(t / 0.006, 0.0, 1.0) * np.exp(-t * 28.0)
    return (np.sin(phase) * env * amp).astype(np.float32)


def _make_soft_heartbeat(sr: int, amp: float = 0.065) -> np.ndarray:
    """Latido suave (lub-dub) para escenas de corazón, pulso o cuerpo humano."""
    total_n = max(1, int(round(sr * 0.56)))
    out = np.zeros(total_n, dtype=np.float32)
    for offset_s, peak_scale, dur_s in ((0.0, 1.0, 0.16), (0.24, 0.72, 0.14)):
        n = max(1, int(round(sr * dur_s)))
        t = np.arange(n, dtype=np.float32) / float(sr)
        freq = 58.0 * np.exp(-t * 4.5) + 36.0
        phase = 2.0 * np.pi * np.cumsum(freq) / float(sr)
        env = np.sin(np.pi * np.clip(t / 0.018, 0.0, 0.5)) * np.exp(-t * 18.0)
        _add_audio_segment(out, int(round(offset_s * sr)), (np.sin(phase) * env * amp * peak_scale).astype(np.float32))
    return out


def _make_soft_clock_ticks(sr: int, amp: float = 0.042) -> np.ndarray:
    """Tres pulsos suaves de reloj/tiempo para escenas históricas o cronológicas."""
    total_n = max(1, int(round(sr * 0.92)))
    out = np.zeros(total_n, dtype=np.float32)
    for i, (offset_s, f_hz) in enumerate(((0.0, 1800.0), (0.38, 1450.0), (0.76, 1800.0))):
        n = max(1, int(round(sr * 0.022)))
        t = np.arange(n, dtype=np.float32) / float(sr)
        sig = np.sin(2.0 * np.pi * f_hz * t) * np.exp(-t * 180.0) * amp * (1.0 - 0.15 * i)
        _add_audio_segment(out, int(round(offset_s * sr)), sig.astype(np.float32))
    return out


def _make_soft_water_shimmer(sr: int, rng: np.random.Generator, amp: float = 0.032) -> np.ndarray:
    """Oleo suave de agua/brisa filtrada para lagos, cenotes, ríos y océanos."""
    n = max(1, int(round(sr * 0.90)))
    noise = rng.standard_normal(n).astype(np.float32)
    win = max(10, int(sr * 0.0022))
    smooth = np.convolve(noise, np.ones(win, dtype=np.float32) / float(win), mode="same")
    wide = max(win * 6, int(sr * 0.015))
    band = smooth - 0.72 * np.convolve(smooth, np.ones(wide, dtype=np.float32) / float(wide), mode="same")
    peak = float(np.max(np.abs(band))) or 1.0
    t = np.linspace(0.0, 1.0, n, dtype=np.float32)
    env = np.maximum(0.0, np.sin(np.pi * t)) ** 1.35
    return ((band / peak) * env * amp).astype(np.float32)


def _make_soft_spark_hum(sr: int, amp: float = 0.038) -> np.ndarray:
    """Destello armónico sutil para ciencia, electricidad, química o física."""
    n = max(1, int(round(sr * 0.35)))
    t = np.arange(n, dtype=np.float32) / float(sr)
    sig = (0.65 * np.sin(2.0 * np.pi * 1100.0 * t) + 0.35 * np.sin(2.0 * np.pi * 1650.0 * t))
    env = np.clip(t / 0.025, 0.0, 1.0) * np.exp(-t * 9.5)
    return (sig * env * amp).astype(np.float32)


def _make_curiosity_chime(sr: int, amp: float = 0.045) -> np.ndarray:
    """Acento cálido de dos notas para preguntas clave."""
    n = max(1, int(round(sr * 0.22)))
    t = np.arange(n, dtype=np.float32) / float(sr)
    freq = np.where(t < 0.095, 660.0, 990.0)
    phase = 2.0 * np.pi * np.cumsum(freq) / float(sr)
    env = np.clip(t / 0.010, 0.0, 1.0) * np.exp(-t * 16.0)
    return (np.sin(phase) * env * amp).astype(np.float32)


_SEMANTIC_FOLEY_GROUPS: list[tuple[str, re.Pattern[str]]] = [
    ("heartbeat", re.compile(r"\b(coraz[oó]n|latid[oa]s?|latiendo|pulso|sangre|arterias?|venas?)\b", re.I)),
    ("clock", re.compile(r"\b(siglos?|d[eé]cadas?|milenios?|segundos?|milisegundos?|reloj|tiempo|1[4-9]\d{2}|20[0-2]\d)\b", re.I)),
    ("water", re.compile(r"\b(agua|lago|laguna|cenote|r[ií]o|oc[eé]ano|mar|lluvia|cascada|inundaci[oó]n|brisa)\b", re.I)),
    ("spark", re.compile(r"\b(electricidad|el[eé]ctric[oa]|neurona|rayo|energ[ií]a|l[aá]ser|quimic|qu[ií]mic|[aá]cido|átomo|atomo)\b", re.I)),
    ("curiosity", re.compile(r"[¿?]", re.I)),
]


def _find_semantic_foley_trigger(scene: dict[str, Any]) -> Optional[tuple[str, float]]:
    text = (scene.get("text") or "").strip()
    if not text:
        return None
    sc_dur = max(0.8, float(scene.get("duration_sec") or 4.0))
    word_timings = scene.get("word_timings") or []
    for foley_kind, pat in _SEMANTIC_FOLEY_GROUPS:
        m = pat.search(text)
        if not m:
            continue
        matched_tok = re.sub(r"[^\wáéíóúüñ0-9]", "", m.group(0).lower())
        trigger_offset = 0.32
        if matched_tok and word_timings:
            for wt in word_timings:
                w_norm = re.sub(r"[^\wáéíóúüñ0-9]", "", str(wt.get("word", "")).lower())
                if w_norm and (matched_tok in w_norm or (len(w_norm) >= 4 and w_norm in matched_tok)):
                    trigger_offset = max(0.15, min(float(wt.get("start", 0.32)), sc_dur - 0.55))
                    break
        elif foley_kind == "curiosity" and "?" in text:
            trigger_offset = max(0.25, min(sc_dur * 0.65, sc_dur - 0.55))
        return foley_kind, trigger_offset
    return None


def synthesize_cinematic_sfx_layer(
    scenes: Optional[list[dict[str, Any]]],
    n_samples: int,
    sr: int,
    transition: str = "crossfade",
    badge_map: Optional[dict[int, Any]] = None,
    per_cut_transitions: Optional[list[tuple[str, float]]] = None,
    enable_foley: bool = True,
) -> np.ndarray:
    """Genera una pista SFX + foley semántico sincronizada con gancho inicial, transiciones,
    tarjetas pop-up (`trigger_sec`) y palabras clave del guion."""
    out = np.zeros(max(0, int(n_samples)), dtype=np.float32)
    if n_samples <= 0 or not scenes:
        return out

    rng = np.random.default_rng(42)
    sub_sfx = _make_sub_impact(sr)
    pop_sfx = _make_badge_pop_chime(sr)

    # 1. Sub-impacto inicial y en el giro principal (~55% de escenas)
    _add_audio_segment(out, int(round(0.04 * sr)), sub_sfx)
    if len(scenes) >= 5:
        twist_idx = int(round(len(scenes) * 0.55))
        twist_idx = max(1, min(len(scenes) - 1, twist_idx))
        twist_t = float(scenes[twist_idx].get("start_sec", 0.0))
        _add_audio_segment(out, int(round(twist_t * sr)), sub_sfx * 0.85)

    # 2. Whoosh sutil en cambios de escena (respetando cortes limpios en smart_mix)
    if per_cut_transitions:
        whoosh_fast = _make_whoosh(sr, rng, duration_sec=0.25, amp=0.095)
        whoosh_soft = _make_whoosh(sr, rng, duration_sec=0.24, amp=0.055)
        for idx in range(min(len(scenes) - 1, len(per_cut_transitions))):
            t_name, t_dur = per_cut_transitions[idx]
            if not t_name or t_name == "none" or float(t_dur) < 0.08:
                continue
            end_t = float(scenes[idx].get("end_sec", 0.0))
            if end_t <= 0.25:
                continue
            if t_name in ("zoom_through", "film_flash"):
                _add_audio_segment(out, int(round((end_t - 0.12) * sr)), whoosh_fast)
                _add_audio_segment(out, int(round(end_t * sr)), sub_sfx * 0.55)
            elif t_name in ("whip_pan", "slide_left"):
                _add_audio_segment(out, int(round((end_t - 0.12) * sr)), whoosh_fast)
            else:
                _add_audio_segment(out, int(round((end_t - 0.12) * sr)), whoosh_soft)
    elif transition and transition != "none":
        amp = 0.09 if transition in ("whip_pan", "zoom_through", "slide_left") else 0.055
        whoosh = _make_whoosh(sr, rng, duration_sec=0.26, amp=amp)
        step = 1 if len(scenes) <= 20 else 2
        for idx in range(0, len(scenes) - 1, step):
            end_t = float(scenes[idx].get("end_sec", 0.0))
            if end_t > 0.25:
                _add_audio_segment(out, int(round((end_t - 0.13) * sr)), whoosh)

    # 3. Pop/chime discreto sincronizado al instante exacto en que aparece cada tarjeta de dato/cifra
    if badge_map:
        for sc_zero_idx, b_info in badge_map.items():
            if 0 <= int(sc_zero_idx) < len(scenes):
                start_t = float(scenes[int(sc_zero_idx)].get("start_sec", 0.0))
                trig = float(b_info.get("trigger_sec", 0.20)) if isinstance(b_info, dict) else 0.20
                _add_audio_segment(out, int(round((start_t + max(0.08, trig)) * sr)), pop_sfx)

    # 4. Foley semántico sutil guiado por el guion (máx. 1 micro-efecto cada 2 escenas, saltando el gancho)
    if enable_foley:
        foley_cache = {
            "heartbeat": _make_soft_heartbeat(sr),
            "clock": _make_soft_clock_ticks(sr),
            "water": _make_soft_water_shimmer(sr, rng),
            "spark": _make_soft_spark_hum(sr),
            "curiosity": _make_curiosity_chime(sr),
        }
        last_foley_idx = -2
        for sc_i, sc in enumerate(scenes):
            if sc_i == 0 or (sc_i - last_foley_idx) < 2:
                continue
            trig_res = _find_semantic_foley_trigger(sc)
            if not trig_res:
                continue
            f_kind, offset_s = trig_res
            seg = foley_cache.get(f_kind)
            if seg is not None:
                sc_start = float(sc.get("start_sec", 0.0))
                _add_audio_segment(out, int(round((sc_start + offset_s) * sr)), seg)
                last_foley_idx = sc_i

    return np.clip(out, -0.45, 0.45).astype(np.float32)


# ==============================================================================
# 2. CAPÍTULOS Y BANNERS ANIMADOS + TIMESTAMPS SEO PARA YOUTUBE
# ==============================================================================

def format_youtube_timestamp(seconds: float) -> str:
    total = max(0, int(round(float(seconds))))
    hrs = total // 3600
    mins = (total % 3600) // 60
    secs = total % 60
    if hrs > 0:
        return f"{hrs}:{mins:02d}:{secs:02d}"
    return f"{mins:02d}:{secs:02d}"


def compute_project_chapters(
    scenes: list[dict[str, Any]],
    raw_chapters: Optional[list[dict[str, Any]]] = None,
) -> tuple[list[dict[str, Any]], str]:
    """Calcula timestamps reales de capítulos (primer capítulo en 00:00) y texto listo para YouTube."""
    if not scenes:
        return [], ""

    total_dur = max(0.0, float(scenes[-1].get("end_sec", 0.0)))
    clean_raw = [
        {"title": str(c.get("title") or "").strip()}
        for c in (raw_chapters or [])
        if isinstance(c, dict) and str(c.get("title") or "").strip()
    ]

    if not clean_raw:
        if len(scenes) < 4 or total_dur < 55.0:
            return [], ""
        if total_dur >= 105.0 and len(scenes) >= 8:
            clean_raw = [
                {"title": "Introducción y Misterio Inicial"},
                {"title": "El Contexto Real"},
                {"title": "Cómo Funciona por Dentro"},
                {"title": "Datos Clave y Comparaciones"},
                {"title": "Conclusión Final"},
            ]
        else:
            clean_raw = [
                {"title": "Introducción"},
                {"title": "Explicación Paso a Paso"},
                {"title": "Conclusión"},
            ]

    n_ch = min(len(clean_raw), len(scenes))
    if n_ch < 3 and len(scenes) >= 6 and total_dur >= 45.0:
        clean_raw = [
            {"title": "Introducción"},
            {"title": "Desarrollo Principal"},
            {"title": "Conclusión"},
        ]
        n_ch = 3

    if n_ch == 0:
        return [], ""

    assigned: list[dict[str, Any]] = []
    last_start = -999.0
    used_indices: set[int] = set()
    for idx_ch in range(n_ch):
        sc_idx = 0 if idx_ch == 0 else min(len(scenes) - 1, int(round(idx_ch * len(scenes) / float(n_ch))))
        while sc_idx in used_indices and sc_idx < len(scenes) - 1:
            sc_idx += 1
        if sc_idx in used_indices:
            continue
        used_indices.add(sc_idx)

        st_sec = 0.0 if idx_ch == 0 else max(0.0, float(scenes[sc_idx].get("start_sec", 0.0)))
        if idx_ch > 0 and (st_sec - last_start) < 10.0:
            continue
        last_start = st_sec
        ts_str = "00:00" if idx_ch == 0 else format_youtube_timestamp(st_sec)
        assigned.append({
            "chapter_num": len(assigned) + 1,
            "scene_index": sc_idx,
            "start_sec": round(st_sec, 2),
            "timestamp": ts_str,
            "title": clean_raw[idx_ch]["title"][:64],
        })

    if len(assigned) < 2:
        return [], ""

    chapters_text = "\n".join(f"{c['timestamp']} {c['title']}" for c in assigned)
    return assigned, chapters_text


def build_chapter_banner_sprite(
    chapter_num: int,
    title: str,
    width: int,
    height: int,
) -> Image.Image:
    """Construye una cápsula RGBA supersampled 2x para anunciar cada capítulo en pantalla."""
    scale = 2
    tag = f"CAPÍTULO {chapter_num:02d}"
    clean_title = (title or "").strip()[:52]

    f_tag = _load_font(int(round((14 if width >= height else 16) * scale)), bold=True)
    f_title = _load_font(int(round((22 if width >= height else 24) * scale)), bold=True)

    dummy = Image.new("RGBA", (16, 16), (0, 0, 0, 0))
    d_tmp = ImageDraw.Draw(dummy)
    tb = d_tmp.textbbox((0, 0), tag, font=f_tag)
    ttb = d_tmp.textbbox((0, 0), clean_title, font=f_title)
    tag_w, tag_h = tb[2] - tb[0], tb[3] - tb[1]
    title_w, title_h = ttb[2] - ttb[0], ttb[3] - ttb[1]

    pad_x = 18 * scale
    pad_y = 11 * scale
    accent_w = 5 * scale
    gap_y = 5 * scale
    box_w = max(tag_w, title_w) + pad_x * 2 + accent_w + 10 * scale
    box_h = tag_h + gap_y + title_h + pad_y * 2

    max_w = int(width * 0.72 * scale)
    if box_w > max_w:
        box_w = max_w

    hi = Image.new("RGBA", (box_w + 12 * scale, box_h + 12 * scale), (0, 0, 0, 0))
    draw = ImageDraw.Draw(hi)

    # Sombra + cápsula oscura translúcida con borde dorado
    draw.rounded_rectangle(
        [4 * scale, 5 * scale, box_w + 4 * scale, box_h + 5 * scale],
        radius=12 * scale,
        fill=(0, 0, 0, 145),
    )
    draw.rounded_rectangle(
        [0, 0, box_w, box_h],
        radius=12 * scale,
        fill=(10, 15, 28, 225),
        outline=(250, 204, 21, 220),
        width=2 * scale,
    )
    # Barra lateral dorada
    draw.rounded_rectangle(
        [10 * scale, 10 * scale, 10 * scale + accent_w, box_h - 10 * scale],
        radius=3 * scale,
        fill=(250, 204, 21, 255),
    )

    tx = 10 * scale + accent_w + 12 * scale
    draw.text((tx - tb[0], pad_y - tb[1]), tag, font=f_tag, fill=(250, 204, 21, 255))
    draw.text(
        (tx - ttb[0], pad_y + tag_h + gap_y - ttb[1]),
        clean_title,
        font=f_title,
        fill=(248, 250, 252, 255),
    )

    return hi.resize((hi.width // scale, hi.height // scale), Image.Resampling.LANCZOS)


def overlay_chapter_banner(
    frame: Image.Image,
    sprite: Image.Image,
    t_sec: float,
    width: int,
    height: int,
) -> Image.Image:
    """Superpone suavemente el banner de capítulo durante los primeros 2.8 segundos de la escena."""
    dur_show = 2.8
    if t_sec < 0.0 or t_sec > dur_show:
        return frame

    if t_sec < 0.35:
        p = t_sec / 0.35
        ease = 1.0 - (1.0 - p) ** 3
        alpha_k = ease
        slide_off = int(round((1.0 - ease) * -36))
    elif t_sec > (dur_show - 0.40):
        alpha_k = max(0.0, (dur_show - t_sec) / 0.40)
        slide_off = 0
    else:
        alpha_k = 1.0
        slide_off = 0

    if alpha_k <= 0.02:
        return frame

    layer = sprite
    if alpha_k < 0.99:
        r, g, b, a = sprite.split()
        a = a.point(lambda v: int(round(v * alpha_k)))
        layer = Image.merge("RGBA", (r, g, b, a))

    px = max(12, int(round(width * 0.032)) + slide_off)
    py = max(16, int(round(height * 0.045)))
    base = frame.convert("RGBA")
    base.alpha_composite(layer, dest=(px, py))
    return base.convert("RGB")


# ==============================================================================
# 3. AUDITORÍA AUTOMÁTICA DE ESCENAS ANTES DE RENDERIZAR
# ==============================================================================

def _is_2d_prompt_text(hint: str) -> bool:
    low = (hint or "").lower()
    return any(
        k in low
        for k in (
            "stickman", "stick figure", "stick-figure", "2d", "cartoon",
            "vector", "cel-shading", "anime", "sketch", "line art", "flat",
        )
    )


def audit_project_scenes(proj_dir: Path, meta: dict[str, Any]) -> dict[str, Any]:
    """Audita imágenes faltantes, ritmo demasiado lento y posibles desviaciones de estilo en las escenas."""
    scenes = meta.get("scenes") or []
    images_dir = proj_dir / "images"
    style_hint = f"{meta.get('style', '')} {meta.get('custom_style_prompt', '')} {(scenes[0].get('image_prompt', '') if scenes else '')}"
    is_2d = _is_2d_prompt_text(style_hint)

    issues: list[dict[str, Any]] = []
    metrics_by_idx: dict[int, tuple[float, float, float]] = {}

    for sc in scenes:
        idx = int(sc.get("index", 1))
        dur = float(sc.get("duration_sec", 0.0))
        img_p = images_dir / f"scene_{idx:03d}.png"

        if not img_p.exists() or img_p.stat().st_size < 1024:
            issues.append({
                "scene_index": idx,
                "severity": "error",
                "code": "missing_image",
                "message": "Falta la imagen de esta escena (se mostraría marcador temporal al renderizar).",
            })
        else:
            try:
                im = Image.open(img_p).convert("RGB").resize((160, 160), Image.Resampling.BILINEAR)
                arr = np.asarray(im, dtype=np.float32)
                lum = 0.299 * arr[:, :, 0] + 0.587 * arr[:, :, 1] + 0.114 * arr[:, :, 2]
                lum_mean = float(lum.mean())
                max_c = arr.max(axis=2)
                min_c = arr.min(axis=2)
                sat = np.where(max_c > 1.0, (max_c - min_c) / np.maximum(max_c, 1.0), 0.0)
                sat_mean = float(sat.mean())
                g_map = np.abs(lum[:-1, 1:] - lum[:-1, :-1]) + np.abs(lum[1:, :-1] - lum[:-1, :-1])
                flat_ratio = float((g_map < 12.0).mean())
                metrics_by_idx[idx] = (lum_mean, sat_mean, flat_ratio)
            except Exception:
                issues.append({
                    "scene_index": idx,
                    "severity": "error",
                    "code": "corrupt_image",
                    "message": "La imagen de esta escena no se pudo abrir correctamente.",
                })

        if dur > 7.8:
            issues.append({
                "scene_index": idx,
                "severity": "warn",
                "code": "long_duration",
                "message": f"Escena larga ({dur:.1f}s). Considera dividir su texto o revisar el ritmo.",
            })

    # Comparar consistencia visual entre escenas existentes usando mediana y MAD
    if len(metrics_by_idx) >= 3:
        vals = np.array(list(metrics_by_idx.values()), dtype=np.float32)
        med = np.median(vals, axis=0)
        mad = np.median(np.abs(vals - med), axis=0)
        med_lum, med_sat, med_flat = float(med[0]), float(med[1]), float(med[2])
        mad_lum = max(10.0, float(mad[0]) * 1.4826)
        mad_sat = max(0.05, float(mad[1]) * 1.4826)
        mad_flat = max(0.06, float(mad[2]) * 1.4826)

        for idx, (lum_m, sat_m, flat_r) in metrics_by_idx.items():
            z_lum = abs(lum_m - med_lum) / mad_lum
            z_sat = abs(sat_m - med_sat) / mad_sat
            z_flat = abs(flat_r - med_flat) / mad_flat
            photo_in_2d = is_2d and ((med_flat >= 0.48 and flat_r < 0.28) or z_flat > 3.2)
            strong_shift = (z_lum > 2.8 and z_sat > 2.4) or (z_lum > 3.4)
            if photo_in_2d or strong_shift:
                reason = (
                    "Posible cambio de estilo a fotorrealismo/textura compleja en proyecto 2D."
                    if photo_in_2d
                    else "Diferencia marcada de iluminación o paleta respecto al resto del video."
                )
                issues.append({
                    "scene_index": idx,
                    "severity": "warn",
                    "code": "style_drift",
                    "message": reason,
                })

    missing_count = sum(1 for x in issues if x["code"] in ("missing_image", "corrupt_image"))
    style_alerts = sum(1 for x in issues if x["code"] == "style_drift")
    pacing_alerts = sum(1 for x in issues if x["code"] == "long_duration")

    score = max(0, min(100, 100 - 15 * missing_count - 8 * style_alerts - 4 * pacing_alerts))
    issues.sort(key=lambda x: (0 if x["severity"] == "error" else 1, x["scene_index"]))

    return {
        "score": int(score),
        "total_scenes": len(scenes),
        "missing_count": missing_count,
        "style_alerts_count": style_alerts,
        "pacing_alerts_count": pacing_alerts,
        "issues": issues,
    }


# ==============================================================================
# 4. PANTALLA FINAL (END SCREEN 16:9 DE 6 SEGUNDOS PARA YOUTUBE STUDIO)
# ==============================================================================

_END_SCREEN_BG_CACHE: dict[tuple[int, int, str, tuple[int, int, int]], Image.Image] = {}


def _build_end_screen_base(
    width: int,
    height: int,
    title_text: str,
    accent_rgb: tuple[int, int, int],
) -> Image.Image:
    key = (width, height, title_text[:48], accent_rgb)
    if key in _END_SCREEN_BG_CACHE:
        return _END_SCREEN_BG_CACHE[key]

    x = np.linspace(-1.0, 1.0, width, dtype=np.float32)
    y = np.linspace(-1.0, 1.0, height, dtype=np.float32)
    xx, yy = np.meshgrid(x, y)
    glow = np.exp(-((xx * 0.85) ** 2 + (yy * 1.1) ** 2) * 1.6)
    r = np.clip(10 + 18 * glow + accent_rgb[0] * 0.05 * glow, 0, 255).astype(np.uint8)
    g = np.clip(15 + 24 * glow + accent_rgb[1] * 0.05 * glow, 0, 255).astype(np.uint8)
    b = np.clip(32 + 46 * glow + accent_rgb[2] * 0.05 * glow, 0, 255).astype(np.uint8)
    base = Image.fromarray(np.stack([r, g, b], axis=-1), mode="RGB").convert("RGBA")

    draw = ImageDraw.Draw(base)
    f_head = _load_font(max(32, int(height * 0.056)), bold=True)
    f_sub = _load_font(max(20, int(height * 0.026)), bold=False)
    f_box = _load_font(max(18, int(height * 0.024)), bold=True)

    header = "¡GRACIAS POR VER!"
    hb = draw.textbbox((0, 0), header, font=f_head)
    hx = (width - (hb[2] - hb[0])) // 2
    hy = int(height * 0.10)
    draw.text((hx - hb[0], hy - hb[1]), header, font=f_head, fill=(248, 250, 252, 255))

    subtitle = "Elige el siguiente video o suscríbete para más datos reales"
    sb = draw.textbbox((0, 0), subtitle, font=f_sub)
    sx = (width - (sb[2] - sb[0])) // 2
    sy = hy + (hb[3] - hb[1]) + int(height * 0.022)
    draw.text((sx - sb[0], sy - sb[1]), subtitle, font=f_sub, fill=(*accent_rgb, 240))

    # Zona izquierda para Tarjeta de Video / Lista en YouTube End Screen
    vx0, vy0 = int(width * 0.11), int(height * 0.36)
    vx1, vy1 = int(width * 0.49), int(height * 0.78)
    draw.rounded_rectangle(
        [vx0, vy0, vx1, vy1],
        radius=22,
        fill=(15, 23, 42, 195),
        outline=(*accent_rgb, 210),
        width=4,
    )
    lbl_v = "PRÓXIMO VIDEO"
    vb = draw.textbbox((0, 0), lbl_v, font=f_box)
    draw.text(
        ((vx0 + vx1 - (vb[2] - vb[0])) // 2 - vb[0], (vy0 + vy1 - (vb[3] - vb[1])) // 2 - vb[1]),
        lbl_v,
        font=f_box,
        fill=(226, 232, 240, 225),
    )

    # Zona derecha circular para Botón de Suscripción en YouTube End Screen
    cx, cy = int(width * 0.74), int(height * 0.57)
    rad = int(height * 0.175)
    draw.ellipse(
        [cx - rad, cy - rad, cx + rad, cy + rad],
        fill=(15, 23, 42, 200),
        outline=(56, 189, 248, 220),
        width=4,
    )
    lbl_s = "SUSCRÍBETE"
    subb = draw.textbbox((0, 0), lbl_s, font=f_box)
    draw.text(
        (cx - (subb[2] - subb[0]) // 2 - subb[0], cy - (subb[3] - subb[1]) // 2 - subb[1]),
        lbl_s,
        font=f_box,
        fill=(186, 230, 253, 240),
    )

    out = base.convert("RGB")
    if len(_END_SCREEN_BG_CACHE) >= 6:
        _END_SCREEN_BG_CACHE.clear()
    _END_SCREEN_BG_CACHE[key] = out
    return out


def render_end_screen_frame(
    progress: float,
    width: int,
    height: int,
    title_text: str = "",
    accent_rgb: tuple[int, int, int] = (250, 204, 21),
) -> Image.Image:
    """Renderiza un frame limpio de Pantalla Final (6 segundos) con fade-in y fade-out suaves."""
    p = max(0.0, min(1.0, float(progress)))
    base = _build_end_screen_base(width, height, title_text, accent_rgb)
    if p < 0.10:
        gain = p / 0.10
    elif p > 0.85:
        gain = max(0.0, (1.0 - p) / 0.15)
    else:
        gain = 1.0

    if gain < 0.99:
        black = Image.new("RGB", (width, height), (6, 10, 20))
        return Image.blend(black, base, gain)
    return base


# ==============================================================================
# 5. GANCHO VISUAL ANIMADO (PRIMEROS 2.35 SEGUNDOS)
# ==============================================================================

def derive_intro_hook_text(
    scenes: list[dict[str, Any]],
    thumbnail_hook: str = "",
    title: str = "",
) -> str:
    """Obtiene un titular corto y potente (2-4 palabras) para el gancho visual de apertura."""
    cand = re.sub(r"[^\w\sáéíóúüñÁÉÍÓÚÜÑ¡!¿?+%.,-]", "", (thumbnail_hook or "").strip()).strip()
    if cand and 2 <= len(cand) <= 32:
        words = cand.split()
        if 1 <= len(words) <= 5:
            return " ".join(words[:4]).upper()

    try:
        from studio.thumbnail_generator import _derive_auto_hook_from_scenes
        auto_h = _derive_auto_hook_from_scenes(scenes)
        if auto_h:
            return auto_h.upper()
    except Exception:
        pass

    clean_title = re.sub(r"[^\w\sáéíóúüñÁÉÍÓÚÜÑ¡!¿?]", "", (title or "").strip()).strip()
    if clean_title:
        return " ".join(clean_title.split()[:4]).upper()
    return "¿SABÍAS ESTO?"


def build_intro_hook_banner_sprite(
    hook_text: str,
    width: int,
    height: int,
) -> Image.Image:
    """Construye un titular pop-in extra-bold en supersampling 2x con placa oscura y acento dorado."""
    scale = 2
    is_vertical = height > width
    clean_text = (hook_text or "¿SABÍAS ESTO?").strip().upper()
    if len(clean_text) > 30:
        clean_text = clean_text[:28].rsplit(" ", 1)[0]

    base_px = int(round((width * (0.068 if is_vertical else 0.044)) * scale))
    max_text_w = int(width * (0.80 if is_vertical else 0.64) * scale)
    f_hook = _load_font(base_px, bold=True)
    dummy = ImageDraw.Draw(Image.new("RGBA", (16, 16), (0, 0, 0, 0)))

    stroke_w = max(4 * scale, int(round(base_px * 0.095)))
    while base_px > 26 * scale:
        f_hook = _load_font(base_px, bold=True)
        stroke_w = max(4 * scale, int(round(base_px * 0.095)))
        bb = dummy.textbbox((0, 0), clean_text, font=f_hook, stroke_width=stroke_w)
        if (bb[2] - bb[0]) <= max_text_w:
            break
        base_px -= 4 * scale

    bb = dummy.textbbox((0, 0), clean_text, font=f_hook, stroke_width=stroke_w)
    tw, th = bb[2] - bb[0], bb[3] - bb[1]
    pad_x = 26 * scale
    pad_y = 14 * scale
    accent_h = 6 * scale
    box_w = tw + pad_x * 2
    box_h = th + pad_y * 2 + accent_h

    hi = Image.new("RGBA", (box_w + 16 * scale, box_h + 18 * scale), (0, 0, 0, 0))
    draw = ImageDraw.Draw(hi)

    draw.rounded_rectangle(
        [6 * scale, 9 * scale, box_w + 6 * scale, box_h + 9 * scale],
        radius=18 * scale,
        fill=(0, 0, 0, 170),
    )
    draw.rounded_rectangle(
        [0, 0, box_w, box_h],
        radius=18 * scale,
        fill=(10, 15, 28, 226),
        outline=(250, 204, 21, 240),
        width=3 * scale,
    )
    # Franja superior de impacto (ámbar -> coral)
    draw.rounded_rectangle(
        [16 * scale, 0, box_w - 16 * scale, accent_h],
        radius=3 * scale,
        fill=(251, 146, 60, 255),
    )

    tx = pad_x - bb[0]
    ty = pad_y + accent_h - bb[1]
    draw.text((tx + 3 * scale, ty + 4 * scale), clean_text, font=f_hook, fill=(0, 0, 0, 200))
    draw.text(
        (tx, ty),
        clean_text,
        font=f_hook,
        fill=(250, 204, 21, 255),
        stroke_width=stroke_w,
        stroke_fill=(8, 12, 22, 255),
    )

    return hi.resize((hi.width // scale, hi.height // scale), Image.Resampling.LANCZOS)


def overlay_intro_hook_banner(
    frame: Image.Image,
    hook_sprite: Image.Image,
    global_t_sec: float,
    width: int,
    height: int,
    duration_sec: float = 2.35,
) -> Image.Image:
    """Superpone el gancho visual animado con pop-in elástico (0-0.22s), sostén y fade/slide-out."""
    if hook_sprite is None or global_t_sec < 0.0 or global_t_sec >= duration_sec:
        return frame

    if global_t_sec < 0.22:
        p = global_t_sec / 0.22
        # Overshoot suave estilo elastic pop-in
        scale_k = 0.72 + 0.34 * (1.0 - (1.0 - p) ** 3)
        if p > 0.72:
            q = (p - 0.72) / 0.28
            scale_k = 1.06 - 0.06 * q
        alpha_k = min(1.0, p * 1.45)
        y_off = int(round((1.0 - p) * -28))
    elif global_t_sec > duration_sec - 0.40:
        p_out = (global_t_sec - (duration_sec - 0.40)) / 0.40
        scale_k = 1.0 - 0.05 * p_out
        alpha_k = max(0.0, 1.0 - p_out)
        y_off = int(round(-24 * (p_out ** 1.5)))
    else:
        scale_k = 1.0
        alpha_k = 1.0
        y_off = 0

    if alpha_k <= 0.02:
        return frame

    layer = hook_sprite
    if abs(scale_k - 1.0) > 0.015:
        nw = max(16, int(round(hook_sprite.width * scale_k)))
        nh = max(12, int(round(hook_sprite.height * scale_k)))
        layer = hook_sprite.resize((nw, nh), Image.Resampling.BILINEAR)

    if alpha_k < 0.99:
        r, g, b, a = layer.split()
        a = a.point(lambda v: int(round(v * alpha_k)))
        layer = Image.merge("RGBA", (r, g, b, a))

    is_vertical = height > width
    base_y = int(round(height * (0.105 if is_vertical else 0.078)))
    px = max(8, (width - layer.width) // 2)
    py = max(8, base_y + y_off)

    out = frame.convert("RGBA")
    out.alpha_composite(layer, dest=(px, py))
    return out.convert("RGB")


# ==============================================================================
# 6. PUNCH-IN EN PALABRAS CLAVE + TRANSICIONES SMART_MIX + IGUALACIÓN DE COLOR
# ==============================================================================

_IMPACT_PUNCH_WORDS = {
    "pero", "nunca", "jamás", "jamas", "secreto", "secretos", "imposible",
    "realidad", "oculto", "oculta", "único", "única", "unico", "unica",
    "mortal", "ácido", "acido", "ciego", "ciega", "millones", "falso",
    "verdad", "inmortal", "destruye", "destruyen", "extremo", "extrema",
    "sorprendente", "gigante", "colosal", "peligro",
}


def extract_scene_impact_timestamps(scene: dict[str, Any]) -> list[float]:
    """Extrae hasta 3 marcas relativas (seg) de palabras clave/cifras para aplicar micro Punch-In."""
    raw_wt = scene.get("word_timings") or []
    if not isinstance(raw_wt, list) or not raw_wt:
        return []
    out: list[float] = []
    last_t = -99.0
    for item in raw_wt:
        word = str(item.get("word") or "")
        clean_w = re.sub(r"[^\wáéíóúüñÁÉÍÓÚÜÑ%]", "", word).lower()
        t_start = float(item.get("start", 0.0))
        if t_start < 0.28:
            continue
        is_hit = any(ch.isdigit() for ch in word) or "%" in word or clean_w in _IMPACT_PUNCH_WORDS
        if is_hit and (t_start - last_t) >= 1.60:
            out.append(round(t_start, 3))
            last_t = t_start
            if len(out) >= 3:
                break
    return out


def compute_punch_zoom_boost(t_sec: float, impact_times: list[float]) -> float:
    """Devuelve un micro-impulso de zoom (hasta +0.048) sincronizado con una palabra clave."""
    if not impact_times:
        return 0.0
    boost = 0.0
    for t_imp in impact_times:
        dt = t_sec - t_imp
        if 0.0 <= dt <= 0.42:
            if dt <= 0.09:
                cur = 0.048 * (dt / 0.09)
            else:
                decay = (dt - 0.09) / 0.33
                cur = 0.048 * ((1.0 - decay) ** 1.8)
            if cur > boost:
                boost = cur
    return boost


def resolve_smart_transitions(
    scenes: list[dict[str, Any]],
    base_duration: float = 0.42,
    chapter_scene_indices: Optional[set[int]] = None,
) -> list[tuple[str, float]]:
    """Asigna transiciones inteligentes mixtas (hard cut, whip_pan, crossfade, zoom_through, film_flash)
    para cada corte i -> i+1 según el ritmo narrativo y los giros/capítulos."""
    n = len(scenes)
    if n <= 1:
        return []
    ch_set = chapter_scene_indices or set()
    twist_re = re.compile(
        r"^(sin embargo|pero\b|en realidad|el verdadero|el secreto|lo m[aá]s asombroso|lo sorprendente|nadie imaginaba)",
        flags=re.IGNORECASE,
    )
    out: list[tuple[str, float]] = []
    twist_toggle = 0
    mid_toggle = 0
    bd = max(0.18, min(0.65, float(base_duration)))

    for i in range(n - 1):
        curr_sc = scenes[i]
        next_sc = scenes[i + 1]
        curr_dur = float(curr_sc.get("duration_sec", 4.0))
        next_role = str(next_sc.get("narrative_role") or "").lower()
        next_txt = str(next_sc.get("text") or "").strip()

        is_chapter_or_twist = (
            (i + 1) in ch_set
            or next_role == "twist"
            or bool(twist_re.match(next_txt))
        )
        if is_chapter_or_twist:
            if twist_toggle % 2 == 0:
                out.append(("zoom_through", min(0.42, bd)))
            else:
                out.append(("film_flash", min(0.36, bd)))
            twist_toggle += 1
        elif curr_dur < 3.6:
            out.append(("none", 0.0))
        else:
            if mid_toggle % 2 == 0:
                out.append(("whip_pan", min(0.34, bd)))
            else:
                out.append(("crossfade", min(0.32, bd)))
            mid_toggle += 1

    return out


def compute_scene_tone_stats(img: Image.Image) -> dict[str, Any]:
    """Calcula estadísticas de tonos medios (excluyendo blancos de Stickman y negros de trazo)."""
    small = img.convert("RGB").resize((160, 160), Image.Resampling.BILINEAR)
    arr = np.asarray(small, dtype=np.float32)
    lum = 0.299 * arr[:, :, 0] + 0.587 * arr[:, :, 1] + 0.114 * arr[:, :, 2]
    mid_mask = (lum >= 30.0) & (lum <= 232.0)
    if int(mid_mask.sum()) < 200:
        return {"mean_rgb": [128.0, 128.0, 128.0], "lum_std": 45.0, "valid": False}
    mid_px = arr[mid_mask]
    return {
        "mean_rgb": [float(mid_px[:, 0].mean()), float(mid_px[:, 1].mean()), float(mid_px[:, 2].mean())],
        "lum_std": float(lum[mid_mask].std()),
        "valid": True,
    }


def normalize_scene_exposure_and_tone(
    img: Image.Image,
    ref_stats: dict[str, Any],
    is_2d_style: bool = True,
    strength: float = 0.40,
) -> Image.Image:
    """Iguala suavemente exposición y temperatura hacia ref_stats protegiendo blancos puros y líneas negras."""
    if not ref_stats or not ref_stats.get("valid"):
        return img
    cur_stats = compute_scene_tone_stats(img)
    if not cur_stats.get("valid"):
        return img

    ref_rgb = np.array(ref_stats["mean_rgb"], dtype=np.float32)
    cur_rgb = np.array(cur_stats["mean_rgb"], dtype=np.float32)
    raw_gains = ref_rgb / np.maximum(cur_rgb, 24.0)
    eff_s = float(np.clip(strength if not is_2d_style else strength * 0.85, 0.0, 0.65))
    gains = np.clip(1.0 + (raw_gains - 1.0) * eff_s, 0.87, 1.15)

    if float(np.max(np.abs(gains - 1.0))) < 0.015:
        return img

    arr = np.asarray(img.convert("RGB"), dtype=np.float32)
    lum = 0.299 * arr[:, :, 0] + 0.587 * arr[:, :, 1] + 0.114 * arr[:, :, 2]
    # Peso 0 en negros (<22) y blancos (>238) para NO ensuciar al Stickman blanco ni los trazos negros
    w_low = np.clip((lum - 22.0) / 28.0, 0.0, 1.0)
    w_high = np.clip((238.0 - lum) / 28.0, 0.0, 1.0)
    w_mask = (w_low * w_high)[:, :, None]

    adjusted = arr * (1.0 + (gains[None, None, :] - 1.0) * w_mask)
    return Image.fromarray(np.clip(adjusted, 0.0, 255.0).astype(np.uint8), mode="RGB")


# ==============================================================================
# 8. MARCA DISCRETA DEL CANAL (HistorIAndo) Y CTA ANIMADO DE CIERRE
# ==============================================================================

def build_channel_watermark_sprite(
    width: int,
    height: int,
    channel_name: str = "HistorIAndo",
) -> Image.Image:
    """Pre-renderiza en supersampling 2x una marca discreta y elegante del canal para esquina segura."""
    is_vertical = height > width
    scale = 2
    font_size = (21 if is_vertical else 19) * scale
    font = _load_font(font_size, bold=True)
    label = (channel_name or "HistorIAndo").strip()

    dummy = ImageDraw.Draw(Image.new("RGBA", (10, 10)))
    bbox = dummy.textbbox((0, 0), label, font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]

    dot_r = 4 * scale
    pad_x = 16 * scale
    pad_y = 9 * scale
    gap = 9 * scale
    pill_w = pad_x * 2 + dot_r * 2 + gap + tw
    pill_h = th + pad_y * 2

    canvas = Image.new("RGBA", (pill_w, pill_h), (0, 0, 0, 0))
    d = ImageDraw.Draw(canvas)
    d.rounded_rectangle(
        [0, 0, pill_w - 1, pill_h - 1],
        radius=pill_h // 2,
        fill=(10, 15, 28, 105),
        outline=(251, 191, 36, 95),
        width=max(1, scale),
    )
    dot_cx = pad_x + dot_r
    dot_cy = pill_h // 2
    d.ellipse([dot_cx - dot_r, dot_cy - dot_r, dot_cx + dot_r, dot_cy + dot_r], fill=(251, 191, 36, 205))
    tx = dot_cx + dot_r + gap
    ty = pad_y - bbox[1]
    d.text((tx, ty), label, font=font, fill=(248, 250, 252, 178))

    return canvas.resize((max(1, pill_w // scale), max(1, pill_h // scale)), Image.Resampling.LANCZOS)


def overlay_channel_watermark(
    frame_rgb: Image.Image,
    wm_sprite: Optional[Image.Image],
    width: int,
    height: int,
) -> Image.Image:
    """Superpone la marca discreta en esquina superior derecha (libre de tarjetas y botones de Shorts)."""
    if wm_sprite is None:
        return frame_rgb
    is_vertical = height > width
    pos_x = max(8, width - wm_sprite.width - 36)
    pos_y = 92 if is_vertical else 32
    out = frame_rgb.copy()
    out.paste(wm_sprite, (pos_x, pos_y), mask=wm_sprite)
    return out


def build_closing_cta_sprite(
    width: int,
    height: int,
    is_question: bool = True,
    channel_name: str = "HistorIAndo",
) -> Image.Image:
    """Pre-renderiza en supersampling 2x una micro-tarjeta limpia de cierre (comentario / suscripción)."""
    is_vertical = height > width
    scale = 2
    font_size = (25 if is_vertical else 22) * scale
    font = _load_font(font_size, bold=True)
    name = (channel_name or "HistorIAndo").strip()
    label = (
        f"¿Qué opinas? Comenta abajo  ·  {name}"
        if is_question
        else f"Suscríbete a {name} para más historias reales"
    )

    dummy = ImageDraw.Draw(Image.new("RGBA", (10, 10)))
    bbox = dummy.textbbox((0, 0), label, font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]

    max_allowed = int(width * (0.86 if is_vertical else 0.62)) * scale
    if tw + 72 * scale > max_allowed:
        font_size = max(14 * scale, int(font_size * (max_allowed - 72 * scale) / max(1, tw)))
        font = _load_font(font_size, bold=True)
        bbox = dummy.textbbox((0, 0), label, font=font)
        tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]

    dot_r = 6 * scale
    pad_x = 26 * scale
    pad_y = 14 * scale
    gap = 12 * scale
    pill_w = pad_x * 2 + dot_r * 2 + gap + tw
    pill_h = th + pad_y * 2

    canvas = Image.new("RGBA", (pill_w + 8 * scale, pill_h + 8 * scale), (0, 0, 0, 0))
    d = ImageDraw.Draw(canvas)
    sh = 3 * scale
    d.rounded_rectangle([sh, sh, pill_w + sh, pill_h + sh], radius=pill_h // 2, fill=(0, 0, 0, 105))
    d.rounded_rectangle(
        [0, 0, pill_w, pill_h],
        radius=pill_h // 2,
        fill=(12, 18, 34, 224),
        outline=(251, 191, 36, 200),
        width=2 * scale,
    )
    dot_cx = pad_x + dot_r
    dot_cy = pill_h // 2
    d.ellipse([dot_cx - dot_r, dot_cy - dot_r, dot_cx + dot_r, dot_cy + dot_r], fill=(244, 63, 94, 255))
    tx = dot_cx + dot_r + gap
    ty = pad_y - bbox[1]
    d.text((tx, ty), label, font=font, fill=(248, 250, 252, 255))

    return canvas.resize((max(1, canvas.width // scale), max(1, canvas.height // scale)), Image.Resampling.LANCZOS)


def overlay_closing_cta(
    frame_rgb: Image.Image,
    cta_sprite: Optional[Image.Image],
    remaining_sec: float,
    width: int,
    height: int,
) -> Image.Image:
    """Superpone suavemente la micro-tarjeta CTA en los últimos 4.6 segundos sin tapar subtítulos."""
    if cta_sprite is None or remaining_sec < 0.20 or remaining_sec > 4.60:
        return frame_rgb

    if remaining_sec > 4.25:
        p = (4.60 - remaining_sec) / 0.35
        opacity = 1.0 - (1.0 - p) ** 3
        slide_dy = int(round(-16 * (1.0 - opacity)))
    elif remaining_sec < 0.55:
        p = max(0.0, (remaining_sec - 0.20) / 0.35)
        opacity = p * p * (3.0 - 2.0 * p)
        slide_dy = 0
    else:
        opacity = 1.0
        slide_dy = 0

    if opacity <= 0.02:
        return frame_rgb

    is_vertical = height > width
    pos_x = max(8, (width - cta_sprite.width) // 2)
    pos_y = max(8, (int(height * 0.145) if is_vertical else 36) + slide_dy)

    if opacity < 0.99:
        r, g, b, a = cta_sprite.split()
        a = a.point(lambda px: int(px * opacity))
        spr = Image.merge("RGBA", (r, g, b, a))
    else:
        spr = cta_sprite

    out = frame_rgb.copy()
    out.paste(spr, (pos_x, pos_y), mask=spr)
    return out


# ==============================================================================
# 9. MOOD GRADING POR ACTO NARRATIVO (LUT RGB ULTRA-RÁPIDA PROTEGIENDO 2D)
# ==============================================================================

def build_scene_mood_luts(is_2d_style: bool = True) -> dict[str, Optional[list[int]]]:
    """Genera tablas LUT RGB (768 valores) sutiles por acto narrativo:
    - hook: pop nítido y cálido en los primeros segundos.
    - twist: mayor profundidad y contraste dramático en el giro.
    - key_fact: claridad limpia para cifras y datos clave.
    - outro_loop: tono cálido de resolución/cierre.
    Protege negros puros (0..14) y blancos puros (245..255) cuando is_2d_style=True."""
    def _make_lut(contrast: float = 1.0, r_gain: float = 1.0, g_gain: float = 1.0, b_gain: float = 1.0, mid_shift: float = 0.0) -> list[int]:
        out: list[int] = []
        for gain in (r_gain, g_gain, b_gain):
            for i in range(256):
                x = i / 255.0
                # Peso 0 en extremos si es 2D para proteger líneas negras y Stickman blanco
                if is_2d_style:
                    w_low = max(0.0, min(1.0, (i - 14.0) / 26.0))
                    w_high = max(0.0, min(1.0, (245.0 - i) / 26.0))
                    w = w_low * w_high
                else:
                    w = 1.0
                y = ((x - 0.5) * contrast + 0.5 + mid_shift) * gain
                y = max(0.0, min(1.0, x + (y - x) * w))
                out.append(int(round(y * 255.0)))
        return out

    return {
        "hook": _make_lut(contrast=1.038, r_gain=1.015, g_gain=1.008, b_gain=0.992),
        "twist": _make_lut(contrast=1.045, r_gain=0.985, g_gain=0.992, b_gain=1.022, mid_shift=-0.018),
        "key_fact": _make_lut(contrast=1.028, r_gain=1.005, g_gain=1.008, b_gain=1.008),
        "outro_loop": _make_lut(contrast=1.018, r_gain=1.022, g_gain=1.010, b_gain=0.986),
        "body": None,
    }


def apply_scene_mood_grade(
    frame_rgb: Image.Image,
    narrative_role: str,
    mood_luts: Optional[dict[str, Optional[list[int]]]],
) -> Image.Image:
    if not mood_luts:
        return frame_rgb
    lut = mood_luts.get(narrative_role or "body")
    if lut is None:
        return frame_rgb
    return frame_rgb.point(lut)


# ==============================================================================
# 12. CONTROL DE CALIDAD AUTOMÁTICO DEL MP4 FINAL (QUALITY GATE)
# ==============================================================================

def _parse_ffmpeg_duration_sec(text: str) -> float:
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", text or "")
    if not m:
        return 0.0
    return int(m.group(1)) * 3600.0 + int(m.group(2)) * 60.0 + float(m.group(3))


def validate_rendered_mp4_quality(
    mp4_path: Path,
    expected_duration_sec: float = 0.0,
    require_stereo: bool = True,
) -> dict[str, Any]:
    """Verifica en <1s la integridad del MP4 final usando imageio_ffmpeg (sin requerir ffprobe):
    - Existencia y tamaño mínimo (>30 KB).
    - Stream de video válido (resolución, SAR 1:1) y brillo medio en fotograma central (no negro/corrupto).
    - Stream de audio presente y estéreo real (cuando require_stereo=True).
    - Sincronía de duración entre video y pista esperada."""
    import subprocess
    import imageio_ffmpeg

    warnings: list[str] = []
    if not mp4_path or not mp4_path.exists():
        return {
            "passed": False,
            "fatal": True,
            "warnings": ["El archivo MP4 no existe."],
            "video_info": {},
            "audio_channels": 0,
            "av_sync_diff_sec": 0.0,
            "center_luma": 0.0,
        }

    size_bytes = mp4_path.stat().st_size
    if size_bytes < 30 * 1024:
        return {
            "passed": False,
            "fatal": True,
            "warnings": [f"El archivo MP4 es demasiado pequeño ({size_bytes} bytes)."],
            "video_info": {},
            "audio_channels": 0,
            "av_sync_diff_sec": 0.0,
            "center_luma": 0.0,
        }

    ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
    width, height, duration_sec = 0, 0, 0.0
    sar_ok = True
    has_video = False
    has_audio = False
    audio_channels = 0
    center_luma = 0.0

    try:
        probe = subprocess.run(
            [ffmpeg_exe, "-hide_banner", "-i", str(mp4_path.resolve())],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        info_txt = (probe.stderr or "") + "\n" + (probe.stdout or "")
        duration_sec = _parse_ffmpeg_duration_sec(info_txt)

        m_vid = re.search(r"Stream\s+#\d+:\d+.*?Video:.*?(\d{3,5})x(\d{3,5})", info_txt)
        if m_vid:
            has_video = True
            width, height = int(m_vid.group(1)), int(m_vid.group(2))
            m_sar = re.search(r"SAR\s+(\d+:\d+)", info_txt)
            if m_sar and m_sar.group(1) != "1:1":
                sar_ok = False
                warnings.append(f"SAR no cuadrado detectado ({m_sar.group(1)}); esperado 1:1.")

        m_aud = re.search(r"Stream\s+#\d+:\d+.*?Audio:[^\n]*", info_txt)
        if m_aud:
            has_audio = True
            aud_line = m_aud.group(0).lower()
            if "stereo" in aud_line or "2 channels" in aud_line:
                audio_channels = 2
            elif "mono" in aud_line or "1 channels" in aud_line:
                audio_channels = 1
            elif "5.1" in aud_line:
                audio_channels = 6
            else:
                audio_channels = 2

        if not has_video:
            return {
                "passed": False,
                "fatal": True,
                "warnings": ["No se detectó pista de video en el MP4."],
                "video_info": {},
                "audio_channels": audio_channels,
                "av_sync_diff_sec": 0.0,
                "center_luma": 0.0,
            }
        if not has_audio:
            warnings.append("No se detectó pista de audio en el MP4.")
        elif require_stereo and audio_channels < 2:
            warnings.append(f"Audio en {audio_channels} canal(es); se esperaba estéreo (2).")

        # Muestra ultrarrápida del fotograma central para descartar video completamente negro
        if duration_sec > 0.2:
            mid_t = max(0.05, duration_sec * 0.5)
            snap = subprocess.run(
                [
                    ffmpeg_exe,
                    "-hide_banner",
                    "-loglevel", "error",
                    "-ss", f"{mid_t:.2f}",
                    "-i", str(mp4_path.resolve()),
                    "-frames:v", "1",
                    "-vf", "scale=64:64",
                    "-f", "rawvideo",
                    "-pix_fmt", "rgb24",
                    "-",
                ],
                capture_output=True,
                timeout=12,
                check=False,
            )
            if snap.returncode == 0 and len(snap.stdout) >= 64 * 64 * 3:
                arr = np.frombuffer(snap.stdout[: 64 * 64 * 3], dtype=np.uint8).astype(np.float32)
                center_luma = round(float(arr.mean()), 2)
                if center_luma < 3.0:
                    warnings.append(f"Fotograma central muy oscuro/negro (luma={center_luma:.1f}).")
    except Exception as exc:
        warnings.append(f"No se pudo completar inspección FFmpeg: {exc}")

    av_sync_diff = 0.0
    if expected_duration_sec > 0.5 and duration_sec > 0.0:
        av_sync_diff = round(abs(duration_sec - float(expected_duration_sec)), 3)
        # Permitir cola de pantalla final 16:9 (+6s) sin falso positivo
        if duration_sec < float(expected_duration_sec) - 0.85:
            warnings.append(
                f"Video más corto que la narración ({duration_sec:.2f}s vs {float(expected_duration_sec):.2f}s)."
            )

    fatal = (not has_video) or (not has_audio)
    passed = (not fatal) and sar_ok and len([w for w in warnings if "negro" in w.lower() or "corto" in w.lower()]) == 0
    return {
        "passed": passed,
        "fatal": fatal,
        "warnings": warnings,
        "video_info": {
            "width": width,
            "height": height,
            "duration_sec": round(duration_sec, 2),
            "size_mb": round(size_bytes / (1024 * 1024), 2),
            "sar_ok": sar_ok,
        },
        "audio_channels": audio_channels,
        "av_sync_diff_sec": av_sync_diff,
        "center_luma": center_luma,
    }
