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


_KNOWN_LOCATIONS: list[tuple[str, str, bool]] = [
    (r"\bxochimilco\b", "Xochimilco, CDMX", True),
    (r"\bteotihuac[aá]n\b", "Teotihuacán, Edo. Méx.", True),
    (r"\bchapultepec\b", "Bosque de Chapultepec, CDMX", True),
    (r"\bciudad de m[eé]xico\b|\bcdmx\b|\bcentro hist[oó]rico\b|\btenochtitl[aá]n\b|\btexcoco\b", "Ciudad de México", True),
    (r"\bbarrancas del cobre\b|\burique\b|\bsierra tarahumara\b|\bnaica\b|\bchihuahua\b", "Chihuahua, México", True),
    (r"\bcuatro\s*ci[eé]negas\b|\bcoahuila\b", "Coahuila, México", True),
    (r"\bs[oó]tano de las golondrinas\b|\baquism[oó]n\b|\bsan luis potos[ií]\b", "San Luis Potosí, México", True),
    (r"\bpinacate\b|\bsonora\b", "Sonora, México", True),
    (r"\bprismas bas[aá]lticos\b|\bhuasca\b|\bhidalgo\b", "Hidalgo, México", True),
    (r"\bislas marietas\b|\bnayarit\b", "Nayarit, México", True),
    (r"\bmanialtepec\b|\b[aá]rbol del tule\b|\bjalapa del marqu[eé]s\b|\boaxaca\b|\bmonte alb[aá]n\b", "Oaxaca, México", True),
    (r"\bcuexcomate\b|\bcholula\b|\bpuebla\b", "Puebla, México", True),
    (r"\blas coloradas\b|\bchich[eé]n itz[aá]\b|\bcenotes?\b.*yucat[aá]n|\byucat[aá]n\b", "Yucatán, México", True),
    (r"\bquintana roo\b|\bmar caribe\b.*m[eé]xico|\barrecife mesoamericano\b", "Quintana Roo, México", True),
    (r"\bvaleriana\b|\bcampeche\b", "Campeche, México", True),
    (r"\bpalenque\b|\bmisol[\s-]*h[aá]\b|\bchiapas\b", "Chiapas, México", True),
    (r"\bpico de orizaba\b|\bcitlalt[eé]petl\b|\bveracruz\b", "Veracruz, México", True),
    (r"\bmariposa monarca\b.*\bmichoac[aá]n\b|\bjanitzio\b|\bp[aá]tzcuaro\b|\bmichoac[aá]n\b", "Michoacán, México", True),
    (r"\bzacat[oó]n\b|\breserva del cielo\b|\btamaulipas\b", "Tamaulipas, México", True),
    (r"\bbaja california\b", "Baja California, México", True),
    (r"\bjalisco\b|\bchapala\b", "Jalisco, México", True),
    (r"\bguanajuato\b", "Guanajuato, México", True),
    (r"\bdurango\b|\bmapim[ií]\b", "Durango, México", True),
    (r"\bacapulco\b|\bguerrero\b", "Guerrero, México", True),
    (r"\btultepec\b|\bestado de m[eé]xico\b", "Estado de México", True),
    (r"\bcapadocia\b|\bderinkuyu\b", "Capadocia, Turquía", False),
    (r"\bturkmenist[aá]n\b|\bdarvaza\b", "Desierto de Karakum", False),
    (r"\bmontes urales\b|\bdyatlov\b", "Montes Urales, Rusia", False),
    (r"\bfosa de las marianas\b|\babismo challenger\b", "Océano Pacífico Occidental", False),
    (r"\bpunto nemo\b", "Pacífico Sur Inaccesible", False),
    (r"\bsvalbard\b", "Archipiélago de Svalbard, Ártico", False),
    (r"\bg[oö]bekli tepe\b", "Anatolia Suroriental, Turquía", False),
    (r"\bnazca\b|\bpalpa\b", "Desierto de Nazca, Perú", False),
    (r"\bfilipinas\b|\bluz[oó]n\b", "Luzón, Filipinas", False),
    (r"\bm[eé]xico\b", "Territorio de México", True),
]

_BODY_AND_SCIENCE_BADGES: list[tuple[str, str, str]] = [
    (r"\bpunto ciego\b|\bnervio [oó]ptico\b|\bretina\b|\bfotorreceptor", "SISTEMA VISUAL HUMANO", "Retina y Nervio Óptico"),
    (r"\bc[oó]rnea\b", "ANATOMÍA OCULAR", "Córnea (0 Vasos Sanguíneos)"),
    (r"\bosteoclastos?\b|\bosteoblastos?\b|\bremodelaci[oó]n [oó]sea\b|\btejido [oó]seo\b", "FISIOLOGÍA ÓSEA", "Osteoclastos + Osteoblastos"),
    (r"\b[aá]cido clorh[ií]drico\b|\bjugo g[aá]strico\b|\bmucosa g[aá]strica\b", "QUÍMICA DIGESTIVA", "Ácido Gástrico (pH 1.5 – 2.0)"),
    (r"\bcerebelo\b", "NEUROCIENCIA", "Predicción del Cerebelo"),
    (r"\bsistema nervioso\b|\bvasos sangu[ií]neos\b.*dedos", "REFLEJO AUTÓNOMO", "Sistema Nervioso Simpático"),
    (r"\botolitos?\b|\bo[ií]do interno\b|\bsistema vestibular\b", "EQUILIBRIO HUMANO", "Otolitos del Oído Interno"),
    (r"\bgl[oó]bulos? blancos?\b|\bleucocitos?\b|\bsistema inmune\b", "DEFENSA CELULAR", "Glóbulos Blancos Activos"),
    (r"\bh[ií]gado\b.*regener", "REGENERACIÓN HUMANA", "Tejido Hepático Vivo"),
    (r"\bsistema glinf[aá]tico\b", "LIMPIEZA NOCTURNA", "Sistema Glinfático Cerebral"),
    (r"\bneuronas?\b|\bsinapsis\b", "RED NEURONAL", "86,000 Millones de Neuronas"),
    (r"\bc[aá]mara anecoica\b", "ACÚSTICA EXTREMA", "Cámara Anecoica"),
    (r"\bpetricor\b|\bgeosmina\b", "QUÍMICA NATURAL", "Geosmina y Petricor"),
    (r"\btard[ií]grados?\b|\bcriptobiosis\b", "BIOLOGÍA EXTREMA", "Criptobiosis (Tardígrado)"),
    (r"\bajolote\b|\bambystoma\b", "ENDEMISMO DE MÉXICO", "Ambystoma mexicanum"),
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


def compute_badge_trigger_time(
    scene: dict[str, Any],
    badge: dict[str, Any],
    matched_text: str = "",
) -> float:
    """Calcula el segundo exacto dentro de la escena en que el narrador pronuncia la fecha, cifra,
    término o lugar de la tarjeta pop-up usando `word_timings` de Edge Neural."""
    word_timings = scene.get("word_timings") or []
    scene_dur = max(0.6, float(scene.get("duration_sec") or 4.0))
    if not word_timings:
        return 0.20

    search_src = f"{matched_text or ''} {badge.get('value') or ''}".lower()
    stop_tokens = {
        "año", "ano", "méxico", "mexico", "territorio", "región", "region",
        "estado", "ciudad", "sistema", "red", "tejido", "dato", "cifra", "escala",
        "real", "verificada", "documentada", "documentado",
    }
    # Priorizar el texto literalmente encontrado en el guion (ej. 'Tenochtitlan' aunque el label sea 'Ciudad de México')
    m_low = (matched_text or "").lower()
    m_digits = re.findall(r"\d+", m_low)
    m_words = [re.sub(r"[^\wáéíóúüñ]", "", w) for w in m_low.split()]
    m_key_words = [w for w in m_words if len(w) >= 4 and w not in stop_tokens]

    digits = m_digits or re.findall(r"\d+", search_src)
    words = [re.sub(r"[^\wáéíóúüñ]", "", w) for w in search_src.split()]
    key_words = m_key_words or [w for w in words if len(w) >= 4 and w not in stop_tokens]

    def _norm_wt(raw: str) -> str:
        return re.sub(r"[^\wáéíóúüñ0-9]", "", (raw or "").lower())

    for wt in word_timings:
        wt_norm = _norm_wt(str(wt.get("word", "")))
        if not wt_norm:
            continue
        matched = False
        if digits and any(d in wt_norm for d in digits):
            matched = True
        elif key_words and any((kw in wt_norm or (len(wt_norm) >= 4 and wt_norm in kw)) for kw in key_words):
            matched = True
        if matched:
            raw_st = float(wt.get("start", 0.20))
            return round(max(0.10, min(raw_st - 0.06, max(0.20, scene_dur - 1.55))), 3)
    return 0.20


def extract_scene_context_badges(scenes: list[dict[str, Any]]) -> dict[int, dict[str, Any]]:
    """Analiza las escenas del guion y devuelve un mapa {scene_index_0based: badge_dict}
    con etiquetas documentales limpias (Ubicación, Fecha o Cifra Clave), espaciadas con buen gusto
    y sincronizadas con `word_timings`."""
    badges: dict[int, dict[str, Any]] = {}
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

        found: Optional[dict[str, Any]] = None
        matched_span = ""

        # 1. Priorizar Ubicación Geográfica (con distintivo especial para estados/regiones de México)
        if not has_location:
            for pat, loc_label, is_mx in _KNOWN_LOCATIONS:
                m_loc = re.search(pat, text, flags=re.IGNORECASE)
                if m_loc:
                    if loc_label == "Territorio de México":
                        later_specific = any(
                            re.search(p2, (s2.get("text") or ""), flags=re.IGNORECASE)
                            for s2 in scenes[i + 1 : i + 4]
                            for p2, lbl2, _ in _KNOWN_LOCATIONS[:-1]
                        )
                        if later_specific:
                            continue
                    found = {
                        "kind": "mexico_pin" if is_mx else "location",
                        "kicker": "REGIÓN DE MÉXICO" if is_mx else "UBICACIÓN DOCUMENTADA",
                        "value": loc_label,
                    }
                    matched_span = m_loc.group(0)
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
                matched_span = m_era.group(0)
            else:
                m_bc = re.search(r"\b(\d{3,4}\s*(?:a\.?\s*C\.?|d\.?\s*C\.?))\b", text)
                if m_bc:
                    found = {"kind": "date", "kicker": "CRONOLOGÍA", "value": m_bc.group(1).strip()}
                    matched_span = m_bc.group(0)
                else:
                    m_yr = re.search(r"\b(1[4-9]\d{2}|20[0-2]\d)\b", text)
                    if m_yr:
                        found = {"kind": "date", "kicker": "AÑO DOCUMENTADO", "value": f"Año {m_yr.group(1)}"}
                        matched_span = m_yr.group(0)

        # 3. Buscar Comparación de Escala (A vs B) o pH
        if found is None:
            m_mult = re.search(
                r"\b(\d+(?:[.,]\d+)?)\s*(?:veces|×|x)\s+m[aá]s\s+(grande|profund[oa]|r[aá]pid[oa]|alt[oa]|fuert[ea]|pesad[oa]|potente|largo|cerca)\b",
                text,
                flags=re.IGNORECASE,
            )
            m_ph = re.search(r"\bpH\s*(\d+(?:[.,]\d+)?)\b", text, flags=re.IGNORECASE)
            if m_mult:
                raw_mult = m_mult.group(1).replace(",", ".")
                adj = m_mult.group(2).lower()
                try:
                    ratio_v = max(1.5, min(20.0, float(raw_mult)))
                except Exception:
                    ratio_v = 4.0
                found = {
                    "kind": "comparison",
                    "kicker": "ESCALA COMPARATIVA",
                    "value": f"{raw_mult}× más {adj}",
                    "comp_ratio": round(ratio_v, 2),
                    "comp_labels": ("Base 1×", f"{raw_mult}×"),
                }
                matched_span = m_mult.group(0)
            elif m_ph:
                raw_ph = m_ph.group(1).replace(",", ".")
                try:
                    ph_v = max(0.5, min(14.0, float(raw_ph)))
                except Exception:
                    ph_v = 2.0
                found = {
                    "kind": "comparison",
                    "kicker": "ESCALA DE ACIDEZ",
                    "value": f"pH {raw_ph} vs Neutro 7.0",
                    "comp_ratio": round(max(1.5, min(14.0, 7.0 / max(0.5, ph_v))), 2),
                    "comp_labels": (f"pH {raw_ph}", "pH 7.0"),
                    "comp_fractions": (round(max(0.08, min(1.0, ph_v / 14.0)), 3), 0.50),
                }
                matched_span = m_ph.group(0)

        # 4. Buscar Magnitud Científica, Acústica, Fisiológica, Porcentaje o Física (ej. 80%, -20 dB, 300 km/h, 512 metros)
        if found is None:
            m_pct_only = re.search(r"(\d+(?:[.,]\d+)?\s*%)", text)
            m_num = re.search(
                r"([+\-−]?\d[\d.,]*\s*(?:%|mil\s+|millones\s+de\s+)?(?:metros|kil[oó]metros|km/h|km²|km|decibelios|decibeles|dBA|dB|Hz|atm[oó]sferas|grados|°C|toneladas|litros|milisegundos|segundos|horas|a[ñn]os|estructuras|habitantes|neuronas|veces))\b",
                text,
                flags=re.IGNORECASE,
            )
            if m_num:
                val = re.sub(r"\s+", " ", m_num.group(1).strip())
                found = {"kind": "metric", "kicker": "CIFRA VERIFICADA", "value": val}
                matched_span = m_num.group(0)
            elif m_pct_only:
                val = re.sub(r"\s+", "", m_pct_only.group(1).strip())
                found = {"kind": "metric", "kicker": "PROPORCIÓN REAL", "value": val}
                matched_span = m_pct_only.group(0)
            else:
                for w_pat, w_label in _WORD_NUMBER_PATTERNS:
                    m_wn = re.search(w_pat, text, flags=re.IGNORECASE)
                    if m_wn:
                        found = {"kind": "metric", "kicker": "ESCALA REAL", "value": w_label}
                        matched_span = m_wn.group(0)
                        break
            if found and "%" in found.get("value", ""):
                mp = re.search(r"(\d+(?:[.,]\d+)?)", found["value"])
                if mp:
                    try:
                        found["pct_value"] = round(min(100.0, max(1.0, float(mp.group(1).replace(",", ".")))), 2)
                    except Exception:
                        pass

        # 4. Buscar Concepto de Cuerpo Humano / Anatomía / Ciencia Curiosa
        if found is None:
            for bio_pat, bio_kicker, bio_val in _BODY_AND_SCIENCE_BADGES:
                m_bio = re.search(bio_pat, text, flags=re.IGNORECASE)
                if m_bio:
                    found = {"kind": "bio_science", "kicker": bio_kicker, "value": bio_val}
                    matched_span = m_bio.group(0)
                    break

        if found and found["value"].lower() not in used_values:
            found["trigger_sec"] = compute_badge_trigger_time(sc, found, matched_text=matched_span)
            used_values.add(found["value"].lower())
            badges[i] = found
            last_badge_idx = i

    return badges


def render_badge_sprite(
    badge: dict[str, Any],
    video_width: int,
    video_height: int,
    anim_progress: float = 1.0,
) -> Image.Image:
    """Pre-renderiza en supersampling 2x la tarjeta gráfica RGBA con barra animada de porcentaje
    o pin/radar de ubicación cuando corresponde."""
    is_vertical = video_height > video_width
    scale = 2  # Supersampling 2x para bordes redondeados y letras ultra nítidas
    p = max(0.0, min(1.0, float(anim_progress)))
    ease_p = 1.0 - (1.0 - p) ** 3

    accent_map = {
        "mexico_pin": (34, 197, 94),    # Verde México vibrante
        "location": (251, 191, 36),     # Ámbar dorado
        "date": (52, 211, 153),         # Esmeralda documental
        "metric": (56, 189, 248),       # Cyan científico
        "comparison": (168, 85, 247),   # Púrpura comparativo A vs B
        "bio_science": (244, 114, 182), # Rosa/Coral biomédico para Cuerpo Humano y Ciencia
    }
    kind_key = badge.get("kind", "location")
    accent_rgb = accent_map.get(kind_key, (251, 191, 36))
    is_pin_radar = kind_key in ("mexico_pin", "location")
    pct_val = badge.get("pct_value")
    has_pct_bar = isinstance(pct_val, (int, float)) and float(pct_val) > 0.0
    is_comparison = kind_key == "comparison" and (
        isinstance(badge.get("comp_ratio"), (int, float)) or isinstance(badge.get("comp_fractions"), (list, tuple))
    )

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
    radar_slot = (46 * scale) if is_pin_radar else 0
    pct_extra_h = (28 * scale) if is_comparison else ((16 * scale) if has_pct_bar else 0)

    card_w = max(kw, vw) + pad_x * 2 + bar_w + (10 * scale) + radar_slot
    card_h = kh + vh + gap_y + pad_y * 2 + (4 * scale) + pct_extra_h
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

    # Barra vertical luminosa a la izquierda (tricolor sutil cuando es región de México)
    bar_x = 16 * scale
    bar_top = 15 * scale
    bar_bot = card_h - 15 * scale
    if kind_key == "mexico_pin":
        seg = max(4, (bar_bot - bar_top) // 3)
        draw.rounded_rectangle([bar_x, bar_top, bar_x + bar_w, bar_top + seg], radius=2 * scale, fill=(34, 197, 94, 255))
        draw.rectangle([bar_x, bar_top + seg, bar_x + bar_w, bar_top + 2 * seg], fill=(248, 250, 252, 255))
        draw.rounded_rectangle([bar_x, bar_top + 2 * seg, bar_x + bar_w, bar_bot], radius=2 * scale, fill=(239, 68, 68, 255))
    else:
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

    # #7 Barra horizontal animada de porcentaje / escala
    if is_comparison:
        bx1 = text_x
        bx2 = card_w - pad_x
        total_bw = max(40 * scale, bx2 - bx1)
        by_top = card_h - pad_y - 18 * scale
        by_bot = by_top + 9 * scale
        comp_fracs = badge.get("comp_fractions")
        if isinstance(comp_fracs, (list, tuple)) and len(comp_fracs) == 2:
            f_a, f_b = float(comp_fracs[0]), float(comp_fracs[1])
        else:
            ratio_v = max(1.5, min(20.0, float(badge.get("comp_ratio") or 4.0)))
            f_a = max(0.08, min(0.45, 1.0 / ratio_v))
            f_b = 1.0
        draw.rounded_rectangle([bx1, by_top, bx2, by_top + 6 * scale], radius=3 * scale, fill=(255, 255, 255, 36))
        wa = max(6 * scale, int(round(total_bw * f_a * ease_p)))
        draw.rounded_rectangle([bx1, by_top, min(bx2, bx1 + wa), by_top + 6 * scale], radius=3 * scale, fill=(148, 163, 184, 240))
        draw.rounded_rectangle([bx1, by_bot, bx2, by_bot + 7 * scale], radius=3 * scale, fill=(255, 255, 255, 36))
        wb = max(8 * scale, int(round(total_bw * f_b * ease_p)))
        draw.rounded_rectangle([bx1, by_bot, min(bx2, bx1 + wb), by_bot + 7 * scale], radius=3 * scale, fill=(*accent_rgb, 255))
    elif has_pct_bar:
        bx1 = text_x
        bx2 = card_w - pad_x
        by1 = card_h - pad_y - 7 * scale
        by2 = by1 + 8 * scale
        draw.rounded_rectangle([bx1, by1, bx2, by2], radius=4 * scale, fill=(255, 255, 255, 42))
        fill_frac = max(0.03, min(1.0, (float(pct_val) / 100.0) * ease_p))
        fx2 = int(round(bx1 + (bx2 - bx1) * fill_frac))
        if fx2 > bx1 + 4:
            draw.rounded_rectangle([bx1, by1, fx2, by2], radius=4 * scale, fill=(*accent_rgb, 255))

    # #8 Pin minimalista de mapa con onda radar pulsante para lugares/estados de México
    if is_pin_radar:
        rcx = card_w - 28 * scale
        rcy = card_h // 2
        ring_r = int(round((7 + 14 * p) * scale))
        ring_a = int(round(max(0, 195 * (1.0 - p))))
        if ring_a > 8:
            draw.ellipse(
                [rcx - ring_r, rcy - ring_r, rcx + ring_r, rcy + ring_r],
                outline=(*accent_rgb, ring_a),
                width=max(2, 2 * scale),
            )
        pin_r = 7 * scale
        draw.ellipse(
            [rcx - pin_r, rcy - pin_r - 2 * scale, rcx + pin_r, rcy + pin_r - 2 * scale],
            fill=(*accent_rgb, 255),
            outline=(10, 15, 28, 230),
            width=scale,
        )
        draw.polygon(
            [(rcx - 5 * scale, rcy + 1 * scale), (rcx + 5 * scale, rcy + 1 * scale), (rcx, rcy + 11 * scale)],
            fill=(*accent_rgb, 255),
        )
        dot_r = 2 * scale
        draw.ellipse(
            [rcx - dot_r, rcy - dot_r - 2 * scale, rcx + dot_r, rcy + dot_r - 2 * scale],
            fill=(248, 250, 252, 255),
        )

    final_w = canvas.width // scale
    final_h = canvas.height // scale
    return canvas.resize((final_w, final_h), Image.Resampling.LANCZOS)


def _interpolate_badge_number_text(value_txt: str, kind: str, progress: float) -> str:
    """Anima el conteo numérico (Number Roll-Up) hacia la cifra documental verificada,
    respetando decimales reales (ej. pH 1.5, 4.5×, 99.9%) y separadores de miles."""
    p = max(0.0, min(1.0, float(progress)))
    if p >= 0.995:
        return value_txt

    m = re.search(r"\d[\d.,]*", value_txt)
    if not m:
        return value_txt

    num_str = m.group(0)
    ease = 1.0 - (1.0 - p) ** 3

    # Detectar decimal real (ej. "1.5", "4.5", "99.9", "1,5") vs separador de miles (ej. "12,000", "1.500")
    dec_match = re.fullmatch(r"(\d+)([.,])(\d{1,2})", num_str)
    if dec_match and kind != "date":
        dec_sep = dec_match.group(2)
        dec_places = len(dec_match.group(3))
        target_f = float(f"{dec_match.group(1)}.{dec_match.group(3)}")
        if target_f <= 0.0:
            return value_txt
        start_f = target_f * 0.12
        cur_f = start_f + (target_f - start_f) * ease
        formatted = f"{cur_f:.{dec_places}f}"
        if dec_sep == ",":
            formatted = formatted.replace(".", ",")
        return value_txt[: m.start()] + formatted + value_txt[m.end() :]

    clean_digits = re.sub(r"[^\d]", "", num_str)
    if not clean_digits:
        return value_txt

    target_val = int(clean_digits)
    if target_val <= 1:
        return value_txt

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


def build_animated_badge_sprites(
    badge: dict[str, Any],
    video_width: int,
    video_height: int,
    steps: int = 14,
) -> list[Image.Image]:
    """Pre-renderiza una secuencia ligera de sprites para animar:
    - Conteo numérico (Number Roll-Up)
    - Barra de porcentaje/escala (#7)
    - Pulso radar/pin de ubicación (#8)"""
    val = badge.get("value", "")
    kind = badge.get("kind", "metric")
    has_digit = bool(re.search(r"\d", val))
    is_pin_radar = kind in ("mexico_pin", "location")
    has_pct_bar = isinstance(badge.get("pct_value"), (int, float)) and float(badge.get("pct_value", 0)) > 0.0
    is_comparison = kind == "comparison" and (
        isinstance(badge.get("comp_ratio"), (int, float)) or isinstance(badge.get("comp_fractions"), (list, tuple))
    )

    final_sprite = render_badge_sprite(badge, video_width, video_height, anim_progress=1.0)
    if not has_digit and not is_pin_radar and not has_pct_bar and not is_comparison:
        return [final_sprite]

    frames: list[Image.Image] = []
    for s in range(steps):
        prog = s / float(max(1, steps - 1))
        if is_pin_radar:
            img_s = render_badge_sprite(badge, video_width, video_height, anim_progress=prog)
        else:
            anim_txt = _interpolate_badge_number_text(val, kind, prog) if has_digit else val
            b_copy = dict(badge)
            b_copy["value"] = anim_txt
            img_s = render_badge_sprite(b_copy, video_width, video_height, anim_progress=prog)
        frames.append(img_s)
    if not is_pin_radar:
        frames[-1] = final_sprite
    return frames


def overlay_badge_on_frame(
    frame_rgb: Image.Image,
    sprite_rgba: Any,
    t_sec: float,
    scene_dur: float,
    video_width: int,
    video_height: int,
    trigger_sec: float = 0.20,
    loop_pulse: bool = False,
) -> Image.Image:
    """Superpone la tarjeta con animación fluida de entrada (slide + fade-in), conteo numérico (Number Roll-Up),
    barra de porcentaje o pulso radar continuo, sincronizada al milisegundo con `trigger_sec`."""
    start_t = max(0.08, min(float(trigger_sec or 0.20), max(0.20, scene_dur - 1.50)))
    end_t = min(scene_dur - 0.12, max(start_t + 1.65, min(start_t + 3.05, scene_dur - 0.15)))
    if end_t <= start_t:
        end_t = min(scene_dur, start_t + 1.40)
    if t_sec < start_t or t_sec > end_t:
        return frame_rgb

    if isinstance(sprite_rgba, list) and len(sprite_rgba) > 0:
        if len(sprite_rgba) == 1:
            active_sprite = sprite_rgba[0]
        elif loop_pulse:
            roll_p = ((t_sec - start_t) % 1.15) / 1.15
            idx_s = min(len(sprite_rgba) - 1, int(round(roll_p * (len(sprite_rgba) - 1))))
            active_sprite = sprite_rgba[idx_s]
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
