"""Tarjetas Gráficas Limpias de Contexto Documental (Full HD 1080p).

Extrae datos verificados directamente del guion en español (ubicación geográfica,
año/época histórica y magnitudes/cifras clave) y pre-renderiza insignias tipográficas
nítidas con supersampling 2x (fuera del modelo de difusión para cero errores de texto).
"""

from __future__ import annotations

import os
import re
from typing import Any, Optional

import numpy as np
from PIL import Image, ImageDraw, ImageFont


_KNOWN_LOCATIONS: list[tuple[str, str]] = [
    (r"\bchiapas\b", "Chiapas, México"),
    (r"\bguanajuato\b", "Guanajuato, México"),
    (r"\bcampeche\b", "Campeche, México"),
    (r"\bxochimilco\b", "Xochimilco, CDMX"),
    (r"\bciudad de m[eé]xico\b|\bcdmx\b|\bcentro hist[oó]rico\b", "Ciudad de México"),
    (r"\bteotihuac[aá]n\b", "Teotihuacán, México"),
    (r"\bchihuahua\b|\bnaica\b", "Chihuahua, México"),
    (r"\bdurango\b", "Durango, México"),
    (r"\bsan luis potos[ií]\b|\baquism[oó]n\b", "San Luis Potosí, México"),
    (r"\byucat[aá]n\b|\bchich[eé]n itz[aá]\b", "Yucatán, México"),
    (r"\boaxaca\b|\bmonte alb[aá]n\b", "Oaxaca, México"),
    (r"\bveracruz\b", "Veracruz, México"),
    (r"\bmichoac[aá]n\b|\bjanitzio\b|\bp[aá]tzcuaro\b", "Michoacán, México"),
    (r"\bchapultepec\b", "Bosque de Chapultepec, CDMX"),
    (r"\bpalenque\b", "Palenque, Chiapas"),
    (r"\bcapadocia\b|\bderinkuyu\b", "Capadocia, Turquía"),
    (r"\bturkmenist[aá]n\b|\bdarvaza\b", "Desierto de Karakum"),
    (r"\bmontes urales\b|\bdyatlov\b", "Montes Urales, Rusia"),
    (r"\bfosa de las marianas\b|\babismo challenger\b", "Océano Pacífico Occidental"),
    (r"\bpunto nemo\b", "Pacífico Sur Inaccesible"),
    (r"\bsvalbard\b", "Archipiélago de Svalbard, Ártico"),
    (r"\bg[oö]bekli tepe\b", "Anatolia Suroriental, Turquía"),
    (r"\bnazca\b|\bpalpa\b", "Desierto de Nazca, Perú"),
    (r"\bfilipinas\b|\bluz[oó]n\b", "Luzón, Filipinas"),
    (r"\bm[eé]xico\b", "Territorio de México"),
]

_WORD_NUMBER_PATTERNS: list[tuple[str, str]] = [
    (r"m[aá]s de cien metros", "+100 metros"),
    (r"cien metros", "100 metros"),
    (r"doscientos metros", "200 metros"),
    (r"trescientos metros", "300 metros"),
    (r"quinientos metros", "500 metros"),
    (r"mil metros", "1,000 metros"),
    (r"dos mil metros", "2,000 metros"),
    (r"tres mil metros", "3,000 metros"),
    (r"once mil metros", "11,000 metros"),
    (r"doce mil metros", "12,000 metros"),
    (r"seis mil seiscientas setenta y cuatro estructuras", "6,674 estructuras"),
    (r"cincuenta mil personas", "50,000 habitantes"),
    (r"treinta mil personas", "30,000 habitantes"),
    (r"mil veces superior", "1,000× presión"),
]


def _load_clean_font(size: int, bold: bool = True) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    win_fonts = Path_fonts = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")
    candidates = (
        ["segoeuib.ttf", "arialbd.ttf", "calibrib.ttf", "verdanab.ttf"]
        if bold
        else ["segoeui.ttf", "arial.ttf", "calibri.ttf", "verdana.ttf"]
    )
    for fname in candidates:
        fpath = os.path.join(Path_fonts, fname)
        if os.path.exists(fpath):
            try:
                return ImageFont.truetype(fpath, size=size)
            except Exception:
                continue
    return ImageFont.load_default()


def extract_scene_context_badges(scenes: list[dict[str, Any]]) -> dict[int, dict[str, str]]:
    """Analiza las escenas del guion y devuelve un mapa {scene_index_0based: badge_dict}
    con etiquetas documentales limpias (Ubicación, Fecha o Cifra Clave), espaciadas con buen gusto."""
    badges: dict[int, dict[str, str]] = {}
    used_values: set[str] = set()
    has_location = False
    last_badge_idx = -2
    max_badges = 5 if len(scenes) <= 14 else 8

    for i, sc in enumerate(scenes):
        if len(badges) >= max_badges:
            break
        if i - last_badge_idx < 2 and i != 0:
            continue

        text = (sc.get("text") or "").strip()
        if not text:
            continue

        found: Optional[dict[str, str]] = None

        # 1. Priorizar Ubicación Geográfica la primera vez que aparece
        if not has_location:
            for pat, loc_label in _KNOWN_LOCATIONS:
                if re.search(pat, text, flags=re.IGNORECASE):
                    if loc_label == "Territorio de México":
                        # Esperar por si en la siguiente escena aparece el estado específico
                        later_specific = any(
                            re.search(p2, (s2.get("text") or ""), flags=re.IGNORECASE)
                            for s2 in scenes[i + 1 : i + 4]
                            for p2, lbl2 in _KNOWN_LOCATIONS[:-1]
                        )
                        if later_specific:
                            continue
                    found = {
                        "kind": "location",
                        "kicker": "UBICACIÓN DOCUMENTADA",
                        "value": loc_label,
                    }
                    has_location = True
                    break

        # 2. Buscar Año o Época Histórica exacta
        if found is None:
            m_era = re.search(
                r"\b((?:octubre|enero|febrero|marzo|abril|mayo|junio|julio|agosto|septiembre|noviembre|diciembre)\s+de\s+(?:1\d{3}|20\d{2}))\b",
                text,
                flags=re.IGNORECASE,
            )
            if m_era:
                val = m_era.group(1).strip()
                val = val[0].upper() + val[1:]
                found = {"kind": "date", "kicker": "REGISTRO HISTÓRICO", "value": val}
            else:
                m_bc = re.search(r"\b(\d{3,4}\s*(?:a\.?\s*C\.?|d\.?\s*C\.?))\b", text)
                if m_bc:
                    found = {"kind": "date", "kicker": "CRONOLOGÍA", "value": m_bc.group(1).strip()}
                else:
                    m_yr = re.search(r"\b(1[4-9]\d{2}|20[0-2]\d)\b", text)
                    if m_yr:
                        found = {"kind": "date", "kicker": "AÑO DOCUMENTADO", "value": f"Año {m_yr.group(1)}"}

        # 3. Buscar Magnitud / Cifra Física o Histórica impactante
        if found is None:
            m_num = re.search(
                r"(\+?\d[\d.,]*\s*(?:mil\s+|millones\s+de\s+)?(?:metros|kil[oó]metros|km²|km|atm[oó]sferas|grados|°C|toneladas|estructuras|habitantes|personas|pisos|niveles|segundos|a[ñn]os))\b",
                text,
                flags=re.IGNORECASE,
            )
            if m_num:
                val = re.sub(r"\s+", " ", m_num.group(1).strip())
                found = {"kind": "metric", "kicker": "DATO VERIFICADO", "value": val}
            else:
                for w_pat, w_label in _WORD_NUMBER_PATTERNS:
                    if re.search(w_pat, text, flags=re.IGNORECASE):
                        found = {"kind": "metric", "kicker": "ESCALA REAL", "value": w_label}
                        break

        if found and found["value"].lower() not in used_values:
            used_values.add(found["value"].lower())
            badges[i] = found
            last_badge_idx = i

    return badges


def render_badge_sprite(badge: dict[str, str], video_width: int, video_height: int) -> Image.Image:
    """Pre-renderiza en supersampling 2x la tarjeta gráfica RGBA para superponerla a 30 FPS sin costo CPU."""
    is_vertical = video_height > video_width
    scale = 2  # Supersampling 2x para bordes redondeados y letras ultra nítidas

    accent_map = {
        "location": (251, 191, 36),  # Ámbar dorado
        "date": (52, 211, 153),      # Esmeralda documental
        "metric": (56, 189, 248),    # Cyan científico
    }
    accent_rgb = accent_map.get(badge.get("kind", "location"), (251, 191, 36))

    kicker_size = (19 if is_vertical else 18) * scale
    value_size = (31 if is_vertical else 30) * scale
    font_kicker = _load_clean_font(kicker_size, bold=True)
    font_value = _load_clean_font(value_size, bold=True)

    kicker_txt = badge.get("kicker", "DATO DOCUMENTADO")
    value_txt = badge.get("value", "")

    dummy = ImageDraw.Draw(Image.new("RGBA", (10, 10)))
    kb = dummy.textbbox((0, 0), kicker_txt, font=font_kicker)
    vb = dummy.textbbox((0, 0), value_txt, font=font_value)
    kw, kh = kb[2] - kb[0], kb[3] - kb[1]
    vw, vh = vb[2] - vb[0], vb[3] - vb[1]

    pad_x = 28 * scale
    pad_y = 16 * scale
    bar_w = 6 * scale
    gap_y = 6 * scale

    card_w = max(kw, vw) + pad_x * 2 + bar_w + (10 * scale)
    card_h = kh + vh + gap_y + pad_y * 2 + (4 * scale)
    radius = 18 * scale

    canvas = Image.new("RGBA", (card_w + 12 * scale, card_h + 12 * scale), (0, 0, 0, 0))
    draw = ImageDraw.Draw(canvas)

    # Sombra suave inferior
    sh_off = 4 * scale
    draw.rounded_rectangle(
        [sh_off, sh_off, card_w + sh_off, card_h + sh_off],
        radius=radius,
        fill=(0, 0, 0, 110),
    )

    # Fondo oscuro glassmorphism + borde sutil del color de acento
    draw.rounded_rectangle(
        [0, 0, card_w, card_h],
        radius=radius,
        fill=(10, 15, 28, 224),
        outline=(*accent_rgb, 175),
        width=2 * scale,
    )

    # Barra vertical luminosa a la izquierda
    bar_x = 16 * scale
    bar_top = 15 * scale
    bar_bot = card_h - 15 * scale
    draw.rounded_rectangle(
        [bar_x, bar_top, bar_x + bar_w, bar_bot],
        radius=3 * scale,
        fill=(*accent_rgb, 255),
    )

    text_x = bar_x + bar_w + 14 * scale
    kicker_y = pad_y - kb[1]
    value_y = pad_y + kh + gap_y - vb[1]

    draw.text((text_x, kicker_y), kicker_txt, font=font_kicker, fill=(*accent_rgb, 245))
    draw.text((text_x, value_y), value_txt, font=font_value, fill=(248, 250, 252, 255))

    final_w = canvas.width // scale
    final_h = canvas.height // scale
    return canvas.resize((final_w, final_h), Image.Resampling.LANCZOS)


def _interpolate_badge_number_text(value_txt: str, kind: str, progress: float) -> str:
    """Anima el conteo numérico (Number Roll-Up) hacia la cifra documental verificada."""
    p = max(0.0, min(1.0, float(progress)))
    if p >= 0.995:
        return value_txt

    m = re.search(r"\d[\d.,]*", value_txt)
    if not m:
        return value_txt

    num_str = m.group(0)
    clean_digits = re.sub(r"[^\d]", "", num_str)
    if not clean_digits:
        return value_txt

    target_val = int(clean_digits)
    if target_val <= 1:
        return value_txt

    ease = 1.0 - (1.0 - p) ** 3
    if kind == "date" and 1000 <= target_val <= 2100:
        # En años históricos, contar los últimos 60 años (ej. 1460 -> 1520) para lectura cinematográfica
        start_val = max(1, target_val - 60)
        cur_val = int(round(start_val + (target_val - start_val) * ease))
        formatted = str(cur_val)
    else:
        start_val = max(0, int(round(target_val * 0.08)))
        cur_val = int(round(start_val + (target_val - start_val) * ease))
        if "," in num_str and len(clean_digits) >= 4:
            formatted = f"{cur_val:,}"
        elif "." in num_str and len(clean_digits) >= 4:
            formatted = f"{cur_val:,}".replace(",", ".")
        else:
            formatted = str(cur_val)

    return value_txt[: m.start()] + formatted + value_txt[m.end() :]


def build_animated_badge_sprites(badge: dict[str, str], video_width: int, video_height: int, steps: int = 14) -> list[Image.Image]:
    """Pre-renderiza una secuencia ligera de sprites para animar el conteo de cifras (Number Roll-Up)
    a 30/60 FPS con cero costo durante el bucle de codificación de video."""
    final_sprite = render_badge_sprite(badge, video_width, video_height)
    val = badge.get("value", "")
    if not re.search(r"\d", val):
        return [final_sprite]

    kind = badge.get("kind", "metric")
    frames: list[Image.Image] = []
    last_txt = None
    last_img = final_sprite
    for s in range(steps):
        prog = s / float(max(1, steps - 1))
        anim_txt = _interpolate_badge_number_text(val, kind, prog)
        if anim_txt == val:
            img_s = final_sprite
        elif anim_txt == last_txt:
            img_s = last_img
        else:
            b_copy = dict(badge)
            b_copy["value"] = anim_txt
            img_s = render_badge_sprite(b_copy, video_width, video_height)
            last_txt = anim_txt
            last_img = img_s
        frames.append(img_s)
    frames[-1] = final_sprite
    return frames


def overlay_badge_on_frame(
    frame_rgb: Image.Image,
    sprite_rgba: Any,
    t_sec: float,
    scene_dur: float,
    video_width: int,
    video_height: int,
) -> Image.Image:
    """Superpone la tarjeta con animación fluida de entrada (slide + fade-in), conteo numérico (Number Roll-Up)
    y salida suave (fade-out). Acepta tanto un sprite RGBA único como una lista pre-renderizada de Roll-Up."""
    start_t = 0.20
    end_t = min(max(1.85, scene_dur - 0.25), 3.25)
    if t_sec < start_t or t_sec > end_t:
        return frame_rgb

    if isinstance(sprite_rgba, list) and len(sprite_rgba) > 0:
        if len(sprite_rgba) == 1:
            active_sprite = sprite_rgba[0]
        else:
            roll_dur = 0.64
            roll_p = max(0.0, min(1.0, (t_sec - start_t) / roll_dur))
            idx_s = min(len(sprite_rgba) - 1, int(round(roll_p * (len(sprite_rgba) - 1))))
            active_sprite = sprite_rgba[idx_s]
    else:
        active_sprite = sprite_rgba

    if active_sprite is None:
        return frame_rgb

    fade_in_dur = 0.28
    fade_out_dur = 0.32
    if t_sec < start_t + fade_in_dur:
        p_in = (t_sec - start_t) / fade_in_dur
        ease = 1.0 - (1.0 - p_in) ** 3
        opacity = ease
        slide_dx = int(round(-24 * (1.0 - ease)))
    elif t_sec > end_t - fade_out_dur:
        p_out = max(0.0, (end_t - t_sec) / fade_out_dur)
        opacity = p_out * p_out * (3.0 - 2.0 * p_out)
        slide_dx = 0
    else:
        opacity = 1.0
        slide_dx = 0

    if opacity <= 0.02:
        return frame_rgb

    is_vertical = video_height > video_width
    base_x = 46 if is_vertical else 58
    base_y = 92 if is_vertical else 52
    pos_x = max(8, base_x + slide_dx)
    pos_y = base_y

    if opacity < 0.99:
        r, g, b, a = active_sprite.split()
        a = a.point(lambda px: int(px * opacity))
        cur_sprite = Image.merge("RGBA", (r, g, b, a))
    else:
        cur_sprite = active_sprite

    out = frame_rgb.copy()
    out.paste(cur_sprite, (pos_x, pos_y), mask=cur_sprite)
    return out
