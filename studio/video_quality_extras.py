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


def synthesize_cinematic_sfx_layer(
    scenes: Optional[list[dict[str, Any]]],
    n_samples: int,
    sr: int,
    transition: str = "crossfade",
    badge_map: Optional[dict[int, Any]] = None,
    per_cut_transitions: Optional[list[tuple[str, float]]] = None,
) -> np.ndarray:
    """Genera una pista SFX limpia sincronizada con gancho inicial, transiciones (incluyendo smart_mix) y tarjetas."""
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

    # 3. Pop/chime discreto al entrar cada tarjeta de dato/cifra
    if badge_map:
        for sc_zero_idx in badge_map.keys():
            if 0 <= int(sc_zero_idx) < len(scenes):
                start_t = float(scenes[int(sc_zero_idx)].get("start_sec", 0.0))
                _add_audio_segment(out, int(round((start_t + 0.18) * sr)), pop_sfx)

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
