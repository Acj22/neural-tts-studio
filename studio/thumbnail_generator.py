"""Generador Automático de Miniaturas Virales HD (1280x720 YouTube + 1080x1920 Portada Short).

Toma la mejor escena ilustrada del proyecto (o la elegida por el creador), aplica realce de color,
contraste dramático, viñeta focal y tipografía extra-bold en supersampling 2x con contorno grueso,
sombra profunda y jerarquía bicolor (Blanco + Amarillo Oro) para maximizar el CTR.
"""

from __future__ import annotations

import os
import re
import time
from pathlib import Path
from typing import Any, Optional

import numpy as np
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont


def _load_display_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    fonts_dir = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")
    for fname in ("seguibl.ttf", "ariblk.ttf", "impact.ttf", "segoeuib.ttf", "arialbd.ttf"):
        fpath = os.path.join(fonts_dir, fname)
        if os.path.exists(fpath):
            try:
                return ImageFont.truetype(fpath, size=size)
            except Exception:
                continue
    return ImageFont.load_default()


def _derive_auto_hook_from_scenes(scenes: list[dict[str, Any]]) -> str:
    """Extrae un titular corto, natural e impactante (2 a 4 palabras) desde el guion si no se generó con IA."""
    if not scenes:
        return "¿LO SABÍAS?"
    combined_txt = " ".join((s.get("text") or "").strip() for s in scenes[:4]).strip()
    first_txt = (scenes[0].get("text") or "").strip()

    # Palabras y temas de alto impacto frecuentes en Cuerpo Humano / México / Curiosidades
    impact_patterns = [
        (r"medusa.*inmortal|turritopsis|vuelve\s+a\s+ser\s+p[oó]lipo|reiniciar\s+su\s+(?:ciclo|vida)", "¡NO PUEDE MORIR!"),
        (r"cochinilla|carm[ií]n|nocheztli", "¡NO ERA UNA FLOR!"),
        (r"tard[ií]grado|oso\s+de\s+agua", "¡INDESTRUCTIBLE!"),
        (r"naica|cristales?\s+gigantes?", "CUEVA IMPOSIBLE"),
        (r"cuatro\s+ci[eé]negas|estromatolitos?", "VIDA PREHISTÓRICA"),
        (r"chinampas?", "ISLAS FLOTANTES"),
        (r"teotihuac[aá]n", "SECRETO OCULTO"),
        (r"punto\s+ciego", "¡PUNTO CIEGO!"),
        (r"silencio|silencios[oa]", "SILENCIO TOTAL"),
        (r"huesos?", "¡ESTÁN VIVOS!"),
        (r"arrugan?\s+.*dedos?|dedos?.*agua", "NO ES AGUA"),
        (r"ajolote", "SE REGENERA"),
        (r"est[oó]mago|[aá]cido", "ÁCIDO EXTREMO"),
        (r"cosquillas?", "ES IMPOSIBLE"),
        (r"barrancas?\s+del\s+cobre", "4X MÁS GRANDE"),
        (r"r[ií]o\s+subterr[aá]neo|cenotes?", "BAJO LA SELVA"),
        (r"flota[rsn]?|salada", "FLOTAS SOLO"),
        (r"cerebro", "TU CEREBRO"),
        (r"coraz[oó]n", "NUNCA PARA"),
        (r"moctezuma|painani", "EN 24 HORAS"),
    ]
    for pat, label in impact_patterns:
        if re.search(pat, combined_txt, flags=re.IGNORECASE):
            return label

    # Buscar cifra + sustantivo si existe en la apertura
    m_num = re.search(r"\b(\d[\d.,]*\s*(?:años|metros|km|días|toneladas|horas|grados|%|veces))\b", first_txt, re.IGNORECASE)
    if m_num:
        return f"¡{m_num.group(1).upper()}!"

    return "¡EL SECRETO REAL!"


def _detect_topic_pill(scenes: list[dict[str, Any]]) -> tuple[str, tuple[int, int, int]]:
    full_txt = " ".join((s.get("text") or "") for s in scenes[:6]).lower()
    if any(k in full_txt for k in ("méxico", "mexico", "xochimilco", "oaxaca", "chihuahua", "yucatán", "cdmx", "moctezuma", "tenochtitlan", "mexica")):
        return ("DATO DE MÉXICO", (16, 185, 129))
    if any(k in full_txt for k in ("cerebro", "ojo", "hueso", "sangre", "cuerpo", "estómago", "corazón", "nervioso", "célula", "piel", "músculo", "oído")):
        return ("CUERPO HUMANO", (56, 189, 248))
    return ("CURIOSIDAD REAL", (251, 191, 36))


def _pick_best_scene_image(proj_dir: Path, scenes: list[dict[str, Any]], preferred_index: Optional[int] = None) -> Optional[Path]:
    images_dir = proj_dir / "images"
    if not images_dir.exists():
        return None

    if preferred_index is not None:
        cand = images_dir / f"scene_{int(preferred_index):03d}.png"
        if cand.exists() and cand.stat().st_size > 1024:
            return cand

    # Evaluar las primeras 6 escenas con imagen y elegir la de mayor contraste y riqueza visual
    best_path: Optional[Path] = None
    best_score = -1.0
    for sc in scenes[:8]:
        idx = int(sc.get("index", 1))
        p = images_dir / f"scene_{idx:03d}.png"
        if p.exists() and p.stat().st_size > 1024:
            try:
                im = Image.open(p).convert("RGB").resize((120, 120), Image.Resampling.BILINEAR)
                arr = np.asarray(im, dtype=np.float32)
                contrast = float(arr.std())
                # Ligero bono a la Escena #1 o #2 por representar el gancho
                bonus = 12.0 if idx in (1, 2) else 0.0
                score = contrast + bonus
                if score > best_score:
                    best_score = score
                    best_path = p
            except Exception:
                if best_path is None:
                    best_path = p

    if best_path is not None:
        return best_path

    pngs = sorted(f for f in images_dir.glob("scene_*.png") if f.stat().st_size > 1024)
    return pngs[0] if pngs else None


def _smart_cover_crop(src: Image.Image, target_w: int, target_h: int) -> Image.Image:
    """Adapta cualquier ilustración (9:16 o 16:9) al lienzo de miniatura centrando en el punto focal del personaje."""
    try:
        from studio.living_scene_engine import detect_smart_focal_point
        fx, fy = detect_smart_focal_point(src)
    except Exception:
        fx, fy = 0.50, 0.44

    sw, sh = src.size
    target_ratio = target_w / float(target_h)
    src_ratio = sw / float(sh)

    if src_ratio > target_ratio:
        new_w = sh * target_ratio
        left = max(0.0, min(sw - new_w, sw * fx - new_w / 2.0))
        box = (left, 0.0, left + new_w, float(sh))
    else:
        new_h = sw / target_ratio
        top = max(0.0, min(sh - new_h, sh * fy - new_h * 0.45))
        box = (0.0, top, float(sw), top + new_h)

    cropped = src.resize((target_w, target_h), Image.Resampling.LANCZOS, box=box)
    cropped = ImageEnhance.Color(cropped).enhance(1.16)
    cropped = ImageEnhance.Contrast(cropped).enhance(1.12)
    return cropped.filter(ImageFilter.UnsharpMask(radius=1.2, percent=65, threshold=2))


def _render_thumbnail_canvas(
    base_src: Optional[Image.Image],
    hook_text: str,
    pill_label: str,
    pill_rgb: tuple[int, int, int],
    target_w: int,
    target_h: int,
) -> Image.Image:
    is_vertical = target_h > target_w
    if base_src is not None:
        canvas = _smart_cover_crop(base_src, target_w, target_h)
    else:
        canvas = Image.new("RGB", (target_w, target_h), (15, 23, 42))

    # 1. Degradado oscuro suave en la franja tipográfica + viñeta dramática para lectura instantánea en móvil
    x = np.linspace(-1.0, 1.0, target_w, dtype=np.float32)
    y = np.linspace(0.0, 1.0, target_h, dtype=np.float32)
    xx, yy = np.meshgrid(x, y)
    rad = np.sqrt(xx * xx + ((yy - 0.45) * 1.5) ** 2)
    vig = np.clip((rad - 0.55) / 0.95, 0.0, 1.0) ** 1.5 * 0.42
    if is_vertical:
        grad = np.clip((yy - 0.52) / 0.48, 0.0, 1.0) ** 1.3 * 0.78
    else:
        grad = np.clip((yy - 0.38) / 0.62, 0.0, 1.0) ** 1.25 * 0.80
    dark_alpha = np.clip(np.maximum(vig, grad) * 255.0, 0, 225).astype(np.uint8)
    shade_rgba = np.zeros((target_h, target_w, 4), dtype=np.uint8)
    shade_rgba[:, :, :3] = np.array([6, 10, 20], dtype=np.uint8)
    shade_rgba[:, :, 3] = dark_alpha

    comp = Image.alpha_composite(canvas.convert("RGBA"), Image.fromarray(shade_rgba, mode="RGBA"))

    # 2. Dibujar texto y etiqueta en supersampling 2x para bordes redondos y trazos ultra limpios
    scale = 2
    ov_hi = Image.new("RGBA", (target_w * scale, target_h * scale), (0, 0, 0, 0))
    draw = ImageDraw.Draw(ov_hi)

    clean_hook = re.sub(r"[^\w\sáéíóúüñÁÉÍÓÚÜÑ¡!¿?+%.,-]", "", (hook_text or "").strip()).upper()
    if not clean_hook:
        clean_hook = "¡DATO REAL!"

    words = clean_hook.split()
    if len(words) >= 3:
        mid = max(1, len(words) // 2)
        lines = [" ".join(words[:mid]), " ".join(words[mid:])]
    elif len(words) == 2 and len(clean_hook) > 12:
        lines = [words[0], words[1]]
    else:
        lines = [clean_hook]

    base_fsize = (94 if is_vertical else 88) * scale
    max_text_w = int(target_w * scale * 0.88)
    font_main = _load_display_font(base_fsize)
    while base_fsize > 44 * scale:
        font_main = _load_display_font(base_fsize)
        widest = max((draw.textbbox((0, 0), ln, font=font_main, stroke_width=10 * scale)[2] for ln in lines), default=0)
        if widest <= max_text_w:
            break
        base_fsize -= 6 * scale

    # Calcular bloque vertical de las líneas
    line_boxes = [draw.textbbox((0, 0), ln, font=font_main, stroke_width=10 * scale) for ln in lines]
    line_heights = [b[3] - b[1] for b in line_boxes]
    gap_y = int(base_fsize * 0.14)
    total_text_h = sum(line_heights) + gap_y * max(0, len(lines) - 1)

    anchor_bottom = int(target_h * scale * (0.83 if is_vertical else 0.90))
    start_y = anchor_bottom - total_text_h

    # Etiqueta superior tipo cápsula ("DATO DE MÉXICO" / "CUERPO HUMANO")
    pill_font = _load_display_font((26 if is_vertical else 22) * scale)
    pb = draw.textbbox((0, 0), pill_label, font=pill_font)
    pw, ph = pb[2] - pb[0], pb[3] - pb[1]
    pill_pad_x, pill_pad_y = 22 * scale, 10 * scale
    pill_total_w = pw + pill_pad_x * 2
    pill_total_h = ph + pill_pad_y * 2
    pill_x = (target_w * scale - pill_total_w) // 2 if is_vertical else int(target_w * scale * 0.06)
    pill_y = max(32 * scale, start_y - pill_total_h - 22 * scale)

    draw.rounded_rectangle(
        [pill_x + 4 * scale, pill_y + 5 * scale, pill_x + pill_total_w + 4 * scale, pill_y + pill_total_h + 5 * scale],
        radius=14 * scale,
        fill=(0, 0, 0, 165),
    )
    draw.rounded_rectangle(
        [pill_x, pill_y, pill_x + pill_total_w, pill_y + pill_total_h],
        radius=14 * scale,
        fill=(*pill_rgb, 245),
        outline=(255, 255, 255, 210),
        width=3 * scale,
    )
    draw.text(
        (pill_x + pill_pad_x - pb[0], pill_y + pill_pad_y - pb[1]),
        pill_label,
        font=pill_font,
        fill=(10, 15, 25, 255),
    )

    # Líneas principales con sombra profunda + contorno negro grueso + jerarquía Blanco / Amarillo Oro
    cur_y = start_y
    stroke_w = max(6 * scale, int(base_fsize * 0.11))
    shadow_off = max(6 * scale, int(base_fsize * 0.09))
    for idx_ln, (ln, lb, lh) in enumerate(zip(lines, line_boxes, line_heights)):
        lw = lb[2] - lb[0]
        lx = (target_w * scale - lw) // 2 if is_vertical else int(target_w * scale * 0.06)
        ly = cur_y - lb[1]
        fill_color = (250, 204, 21, 255) if (idx_ln == len(lines) - 1) else (255, 255, 255, 255)

        # Sombra sólida desplazada
        draw.text(
            (lx + shadow_off, ly + shadow_off),
            ln,
            font=font_main,
            fill=(0, 0, 0, 210),
            stroke_width=stroke_w,
            stroke_fill=(0, 0, 0, 210),
        )
        # Texto principal ultra nítido
        draw.text(
            (lx, ly),
            ln,
            font=font_main,
            fill=fill_color,
            stroke_width=stroke_w,
            stroke_fill=(8, 10, 16, 255),
        )
        cur_y += lh + gap_y

    # Marco exterior sutil luminoso de alto CTR
    border_w = 5 * scale
    draw.rectangle(
        [border_w // 2, border_w // 2, target_w * scale - border_w // 2, target_h * scale - border_w // 2],
        outline=(*pill_rgb, 150),
        width=border_w,
    )

    ov_final = ov_hi.resize((target_w, target_h), Image.Resampling.LANCZOS)
    return Image.alpha_composite(comp, ov_final).convert("RGB")


def generate_project_thumbnails(
    proj_dir: Path,
    meta: dict[str, Any],
    hook_text: Optional[str] = None,
    scene_index: Optional[int] = None,
) -> dict[str, str]:
    """Genera miniatura horizontal 1280x720 y portada vertical 1080x1920 listas para publicar."""
    scenes = meta.get("scenes") or []
    resolved_hook = (hook_text or meta.get("thumbnail_hook") or "").strip() or _derive_auto_hook_from_scenes(scenes)
    pill_label, pill_rgb = _detect_topic_pill(scenes)

    best_img_path = _pick_best_scene_image(proj_dir, scenes, preferred_index=scene_index)
    src_img = Image.open(best_img_path).convert("RGB") if best_img_path and best_img_path.exists() else None

    thumb_16_9 = _render_thumbnail_canvas(src_img, resolved_hook, pill_label, pill_rgb, 1280, 720)
    cover_9_16 = _render_thumbnail_canvas(src_img, resolved_hook, pill_label, pill_rgb, 1080, 1920)

    p_16_9 = proj_dir / "miniatura_youtube_1280x720.png"
    p_9_16 = proj_dir / "portada_short_1080x1920.png"
    thumb_16_9.save(p_16_9, format="PNG", optimize=True)
    cover_9_16.save(p_9_16, format="PNG", optimize=True)

    project_id = meta.get("project_id") or proj_dir.name
    ts = int(time.time())
    return {
        "hook_text": resolved_hook,
        "thumbnail_16_9_url": f"/projects/{project_id}/miniatura_youtube_1280x720.png?t={ts}",
        "cover_9_16_url": f"/projects/{project_id}/portada_short_1080x1920.png?t={ts}",
        "primary_url": (
            f"/projects/{project_id}/portada_short_1080x1920.png?t={ts}"
            if meta.get("aspect_ratio") == "9:16"
            else f"/projects/{project_id}/miniatura_youtube_1280x720.png?t={ts}"
        ),
    }
