"""Motor de Escenas Vivas 2.5D, Enfoque Inteligente (Smart Focus) y Micro-Animación Procedural.

Módulo independiente y optimizado para 30/60 FPS que añade profundidad óptica y vida procedural:
1. Smart Focal Point: Detecta automáticamente la silueta/bordes del protagonista (ej. Stickman 2D, rostro o reliquia)
   evitando bordes vacíos y la franja inferior de subtítulos.
2. Parallax 2.5D y Vida en Personajes: Desplazamiento diferencial suave entre el plano focal del personaje y el fondo,
   con respiración orgánica y foco lumínico sutil.
3. Mar y Barcos: Balanceo pendular orgánico (heave & tilt) y reflejos especulares suaves en el agua.
4. Velocidad y Acción: Trazos cinéticos translúcidos y destellos anamórficos suaves.
5. Misterio e Iluminación Volumétrica: Haces de luz (God-Rays) difuminados con canal Alpha real y motas en suspensión.
"""

from __future__ import annotations

import math
from typing import Optional, Tuple

import numpy as np
from PIL import Image, ImageDraw, ImageFilter


def detect_smart_focal_point(img: Image.Image, is_2d_style: bool = False) -> Tuple[float, float]:
    """Detecta en <0.5ms el centro de interés visual (personaje Stickman, rostro o sujeto principal)
    mediante energía de gradientes (bordes + contraste local + trazos negros 2D) ponderada fuera del área de subtítulos."""
    small_w, small_h = 160, 160
    gray = np.asarray(img.convert("L").resize((small_w, small_h), Image.Resampling.BILINEAR), dtype=np.float32)

    # Gradientes horizontales y verticales (detecta trazos negros sobre blanco y siluetas iluminadas)
    gx = np.abs(np.diff(gray, axis=1, prepend=gray[:, :1]))
    gy = np.abs(np.diff(gray, axis=0, prepend=gray[:1, :]))
    edge_energy = gx + gy

    # Contraste respecto al color dominante del fondo (útil para personajes blancos sobre fondos de color o viceversa)
    bg_median = float(np.median(gray))
    contrast_energy = np.abs(gray - bg_median) * 0.35
    saliency = edge_energy + contrast_energy

    # En estilo 2D Stickman, reforzar energía de contornos de tinta negra para centrar cabezas/ojos
    if is_2d_style:
        ink_mask = np.clip((95.0 - gray) / 95.0, 0.0, 1.0) * 18.0
        saliency = saliency + ink_mask

    # Ventana espacial: priorizar tercio superior/central y evitar la zona inferior de subtítulos (y > 0.74)
    ys = np.linspace(0.0, 1.0, small_h, dtype=np.float32)[:, None]
    xs = np.linspace(0.0, 1.0, small_w, dtype=np.float32)[None, :]
    y_center = 0.38 if is_2d_style else 0.42
    spatial_prior = np.exp(-((xs - 0.50) ** 2) / (2.0 * 0.28 ** 2)) * np.exp(-((ys - y_center) ** 2) / (2.0 * 0.24 ** 2))
    spatial_prior = np.where(ys > 0.75, spatial_prior * 0.15, spatial_prior)

    weighted = saliency * spatial_prior
    # Quedarse con el 15% de píxeles más salientes para localizar al sujeto con precisión
    thresh = float(np.percentile(weighted, 85))
    top_mask = np.maximum(0.0, weighted - thresh)
    total = float(top_mask.sum())
    if total <= 1e-3:
        return (0.50, 0.44)

    fx = float((top_mask * xs).sum() / total)
    fy = float((top_mask * ys).sum() / total)

    # Acotar con margen seguro para nunca cortar cabezas ni acercarse a los bordes
    fx = max(0.34, min(0.66, fx))
    fy = max(0.30 if is_2d_style else 0.32, min(0.54 if is_2d_style else 0.55, fy))
    return (round(fx, 4), round(fy, 4))


def classify_living_motif(text: str) -> str:
    """Clasifica el texto de la escena o su prompt en uno de los motivos de micro-animación procedural."""
    low = (text or "").lower()

    if any(k in low for k in (
        "mar", "barco", "océano", "oceano", "agua", "ola", "olas", "río", "rio", "lago",
        "nave", "buque", "carabela", "bote", "pescador", "puerto", "costa", "playa",
        "isla", "xochimilco", "chinampa", "canal", "trajinera", "marino", "navío", "cascada",
        "ship", "boat", "sea", "ocean", "water", "wave", "sailing", "river", "lake", "waterfall"
    )):
        return "water_marine"

    if any(k in low for k in (
        "cohete", "athena", "velocidad", "rápido", "rapido", "vuelo", "bala", "disparo",
        "proyectil", "asteroide", "meteorito", "explosión", "explosion", "impacto",
        "rayo", "láser", "laser", "energía", "fuerza", "turbina", "motor", "fuego",
        "speed", "fast", "rocket", "missile", "blast", "laser", "flying", "impact"
    )):
        return "speed_kinetic"

    if any(k in low for k in (
        "persona", "hombre", "mujer", "rostro", "cara", "asombrad", "sorprendid", "grit",
        "ojos", "manos", "científico", "cientifico", "ingeniero", "arqueólogo", "rey",
        "emperador", "guerrero", "moctezuma", "montezuma", "cuauhtémoc", "soldado", "personaje",
        "explorador", "stickman", "cortés", "cortes", "piloto", "capitán", "capitan",
        "man", "woman", "person", "face", "portrait", "scientist", "amazed", "shocked", "explorer"
    )):
        return "character_portrait"

    if any(k in low for k in (
        "sonido", "eco", "acústic", "acustic", "música", "musica", "telégrafo", "telegrafo",
        "señal", "senal", "frecuencia", "onda", "ondas", "vibración", "vibracion", "latido",
        "sound", "echo", "music", "telegraph", "signal", "frequency", "wave", "heartbeat",
    )):
        return "sound_waves"

    if any(k in low for k in (
        "ciencia", "átomo", "atomo", "adn", "electricidad", "estrella", "estrellas", "espacio",
        "cerebro", "neurona", "célula", "celula", "química", "quimica", "física", "fisica",
        "bioluminiscencia", "molécula", "molecula", "órgano", "organo", "córnea", "cornea",
        "science", "atom", "dna", "electricity", "star", "space", "brain", "neuron", "cell",
    )):
        return "science_sparks"

    if any(k in low for k in (
        "pirámide", "piramide", "templo", "ruina", "códice", "codice", "tumba", "tesoro",
        "cueva", "subsuelo", "cripta", "mineral", "magnetita", "silencio", "durango",
        "sahara", "valeriana", "maya", "teotihuacán", "antiguo", "misterio", "secreto", "oro",
        "pyramid", "temple", "ruin", "treasure", "ancient", "mystery", "tomb", "dossier", "gold"
    )):
        return "ancient_mystery"

    return "ambient_living"


_CACHED_MASKS: dict[Tuple[int, int, int], Image.Image] = {}
_CACHED_GODRAYS: dict[Tuple[int, int], Image.Image] = {}


def _get_cached_soft_mask(bw: int, bh: int, feather: int = 28) -> Image.Image:
    key = (bw, bh, feather)
    if key not in _CACHED_MASKS:
        mask = Image.new("L", (bw, bh), 0)
        d_m = ImageDraw.Draw(mask)
        pad = max(12, feather)
        d_m.ellipse([pad, pad, max(pad + 4, bw - pad), max(pad + 4, bh - pad)], fill=235)
        _CACHED_MASKS[key] = mask.filter(ImageFilter.GaussianBlur(radius=max(8, feather // 2)))
    return _CACHED_MASKS[key]


def _get_cached_godray_sprite(width: int, height: int) -> Image.Image:
    """Crea y cachea un haz de luz volumétrico suave (God-Ray) con transparencia real."""
    key = (width, height)
    if key not in _CACHED_GODRAYS:
        sw, sh = max(160, width // 4), max(160, height // 4)
        ray = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
        d = ImageDraw.Draw(ray)
        # Haz diagonal cálido muy sutil (máximo alpha ~26/255 para no ensuciar estilos 2D ni tapar detalles)
        poly1 = [(int(sw * 0.18), 0), (int(sw * 0.36), 0), (int(sw * 0.72), sh), (int(sw * 0.46), sh)]
        poly2 = [(int(sw * 0.44), 0), (int(sw * 0.54), 0), (int(sw * 0.88), sh), (int(sw * 0.74), sh)]
        d.polygon(poly1, fill=(255, 236, 185, 22))
        d.polygon(poly2, fill=(255, 244, 210, 15))
        ray = ray.filter(ImageFilter.GaussianBlur(radius=max(10, sw // 12)))
        _CACHED_GODRAYS[key] = ray.resize((width, height), Image.Resampling.BILINEAR)
    return _CACHED_GODRAYS[key]


_RND = np.random.RandomState(42)
_DUST_PARTICLES = [
    {
        "x": float(_RND.uniform(0.06, 0.94)),
        "y": float(_RND.uniform(0.08, 0.86)),
        "speed_x": float(_RND.uniform(-0.012, 0.020)),
        "speed_y": float(_RND.uniform(-0.028, -0.008)),
        "size": float(_RND.uniform(1.8, 4.2)),
        "phase": float(_RND.uniform(0.0, 6.28)),
        "alpha": int(_RND.uniform(45, 115)),
        "color": (255, int(_RND.uniform(220, 248)), int(_RND.uniform(165, 215))),
    }
    for _ in range(22)
]

_SPEED_LINES = [
    {
        "base_y": float(_RND.uniform(0.12, 0.85)),
        "angle_deg": float(_RND.uniform(-16.0, -7.0)),
        "length": float(_RND.uniform(130, 290)),
        "speed": float(_RND.uniform(1.1, 2.2)),
        "alpha": int(_RND.uniform(45, 105)),
        "width": int(_RND.uniform(2, 3)),
    }
    for _ in range(10)
]


def apply_water_and_boat_bobbing(
    img: Image.Image,
    t: float,
    width: int,
    height: int,
    focal_point: Tuple[float, float] = (0.5, 0.52),
) -> Image.Image:
    """Aplica cabeceo pendular orgánico al sujeto y reflejos acuáticos translúcidos."""
    bw = int(width * 0.46)
    bh = int(height * 0.30)
    cx = int(width * focal_point[0])
    cy = int(height * max(0.45, focal_point[1]))

    heave = int(5.5 * math.sin(t * 2.4))
    tilt = 1.15 * math.sin(t * 1.9)

    x1 = max(0, min(width - bw, cx - bw // 2))
    y1 = max(0, min(height - bh, cy - bh // 2))
    subject_crop = img.crop((x1, y1, x1 + bw, y1 + bh))
    actual_w, actual_h = subject_crop.size
    rotated_sub = subject_crop.rotate(tilt, resample=Image.Resampling.BICUBIC)

    mask = _get_cached_soft_mask(actual_w, actual_h, feather=32)
    paste_y = max(0, min(height - actual_h, y1 + heave))
    img.paste(rotated_sub, (x1, paste_y), mask)

    # Destellos especulares translúcidos suaves en el agua
    ov = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)
    for k in range(3):
        y_w = int(height * (0.56 + k * 0.06))
        sh_x = int(((t * (42 + k * 14)) + k * 310) % (width + 160) - 80)
        d.line([(sh_x - 55, y_w), (sh_x + 55, y_w)], fill=(255, 255, 255, 48 - k * 10), width=2)
    return Image.alpha_composite(img.convert("RGBA"), ov).convert("RGB")


def apply_character_portrait_life(
    img: Image.Image,
    t: float,
    width: int,
    height: int,
    p_norm: float = 0.5,
    motion_type: str = "zoom_in",
    focal_point: Tuple[float, float] = (0.5, 0.44),
) -> Image.Image:
    """Efecto Parallax 2.5D Real + Respiración Viva del Personaje:
    Separa suavemente el plano focal del protagonista respecto al fondo para que se desplace
    con mayor presencia tridimensional y micro-respiración orgánica."""
    pw = int(width * 0.56)
    ph = int(height * 0.52)
    cx = int(width * focal_point[0])
    cy = int(height * focal_point[1])

    x1 = max(0, min(width - pw, cx - pw // 2))
    y1 = max(0, min(height - ph, cy - ph // 2))
    fg_crop = img.crop((x1, y1, x1 + pw, y1 + ph))
    aw, ah = fg_crop.size

    # Escala diferencial Parallax (el primer plano avanza un ~2.2% extra respecto al fondo + micro-respiración)
    fg_scale = 1.0 + 0.022 * p_norm + 0.006 * math.sin(t * 2.15)
    sw = max(16, int(round(aw / fg_scale)))
    sh = max(16, int(round(ah / fg_scale)))
    sx = (aw - sw) / 2.0
    sy = (ah - sh) / 2.0
    fg_zoomed = fg_crop.resize((aw, ah), resample=Image.Resampling.BICUBIC, box=(sx, sy, sx + sw, sy + sh))

    # Desplazamiento horizontal Parallax opuesto al paneo del fondo para sensación 2.5D real
    shift_x = 0
    if motion_type == "pan_right":
        shift_x = int(round(-width * 0.012 * (p_norm - 0.5)))
    elif motion_type == "pan_left":
        shift_x = int(round(width * 0.012 * (p_norm - 0.5)))
    shift_y = int(round(2.5 * math.sin(t * 2.15)))

    mask = _get_cached_soft_mask(aw, ah, feather=44)
    px = max(0, min(width - aw, x1 + shift_x))
    py = max(0, min(height - ah, y1 + shift_y))
    out = img.copy()
    out.paste(fg_zoomed, (px, py), mask)
    return out


def apply_speed_kinetic_lines(
    img: Image.Image,
    t: float,
    width: int,
    height: int,
) -> Image.Image:
    """Aplica líneas cinéticas translúcidas con canal Alpha real."""
    ov = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(ov)

    for sl in _SPEED_LINES:
        p_x = int(((sl["base_y"] * 1000.0) - (t * sl["speed"] * width * 0.85)) % (width + 400) - 200)
        p_y = int(sl["base_y"] * height + (p_x * math.tan(math.radians(sl["angle_deg"]))))
        line_len = sl["length"]
        x2 = int(p_x + line_len * math.cos(math.radians(sl["angle_deg"])))
        y2 = int(p_y + line_len * math.sin(math.radians(sl["angle_deg"])))

        a = sl["alpha"]
        draw.line([(p_x, p_y), (x2, y2)], fill=(255, 232, 170, a // 2), width=sl["width"] + 2)
        draw.line([(p_x, p_y), (x2, y2)], fill=(255, 255, 255, a), width=max(1, sl["width"]))

    return Image.alpha_composite(img.convert("RGBA"), ov).convert("RGB")


def apply_ancient_dust_and_embers(
    img: Image.Image,
    t: float,
    width: int,
    height: int,
) -> Image.Image:
    """Aplica iluminación volumétrica suave (God-Rays) y motas atmosféricas translúcidas con Alpha real."""
    base_rgba = img.convert("RGBA")
    ov = Image.new("RGBA", (width, height), (0, 0, 0, 0))

    # 1. Haz volumétrico suave (oscila lentamente sin líneas duras)
    godray = _get_cached_godray_sprite(width, height)
    drift_x = int(round(math.sin(t * 0.55) * (width * 0.035)))
    ov.paste(godray, (drift_x, 0), godray)

    # 2. Motas atmosféricas translúcidas con parpadeo orgánico
    draw = ImageDraw.Draw(ov)
    for p in _DUST_PARTICLES:
        cur_x = int(((p["x"] + t * p["speed_x"] + 0.007 * math.sin(t * 1.6 + p["phase"])) % 1.0) * width)
        cur_y = int(((p["y"] + t * p["speed_y"]) % 1.0) * height)
        pulse = 0.65 + 0.35 * math.sin(t * 2.6 + p["phase"])
        rad = max(1, int(round(p["size"] * pulse)))
        alpha = max(15, int(round(p["alpha"] * pulse)))
        r, g, b = p["color"]
        # Halo exterior suave + núcleo luminoso
        draw.ellipse([cur_x - rad * 2, cur_y - rad * 2, cur_x + rad * 2, cur_y + rad * 2], fill=(r, g, b, alpha // 3))
        draw.ellipse([cur_x - rad, cur_y - rad, cur_x + rad, cur_y + rad], fill=(r, g, b, alpha))

    return Image.alpha_composite(base_rgba, ov).convert("RGB")


def apply_science_sparks(
    img: Image.Image,
    t: float,
    width: int,
    height: int,
) -> Image.Image:
    """Superpone micro-chispas luminosas sutiles (cian/dorado) para escenas de ciencia, espacio o biología."""
    base_rgba = img.convert("RGBA")
    ov = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(ov)
    for idx, p in enumerate(_DUST_PARTICLES[:18]):
        px = int(((p["x"] + t * (p["speed_x"] * 1.45) + 0.015 * math.sin(t * 2.1 + p["phase"])) % 1.0) * width)
        py = int(((p["y"] - t * (abs(p["speed_y"]) * 1.35 + 0.01)) % 1.0) * height)
        pulse = 0.50 + 0.50 * math.sin(t * 3.8 + p["phase"])
        rad = max(2, int(round((p["size"] + 1) * (0.75 + 0.45 * pulse))))
        alpha = max(18, int(round(88 * pulse)))
        col = (56, 189, 248) if idx % 2 == 0 else (250, 204, 21)
        draw.ellipse([px - rad * 2, py - rad * 2, px + rad * 2, py + rad * 2], fill=(*col, alpha // 4))
        draw.ellipse([px - rad, py - rad, px + rad, py + rad], fill=(*col, alpha))
    return Image.alpha_composite(base_rgba, ov).convert("RGB")


def apply_sound_waves(
    img: Image.Image,
    t: float,
    width: int,
    height: int,
    focal_point: Tuple[float, float] = (0.50, 0.45),
) -> Image.Image:
    """Superpone anillos concéntricos translúcidos expansivos para escenas de sonido, telégrafo o latidos."""
    base_rgba = img.convert("RGBA")
    ov = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(ov)
    cx = int(round(width * focal_point[0]))
    cy = int(round(height * focal_point[1]))
    max_r = int(min(width, height) * 0.46)
    for ring in range(3):
        phase = ((t * 0.55) + ring / 3.0) % 1.0
        r = max(12, int(round(max_r * (0.14 + 0.86 * phase))))
        alpha = max(0, int(round(75 * (1.0 - phase) ** 1.4)))
        if alpha > 4:
            draw.ellipse([cx - r, cy - r, cx + r, cy + r], outline=(250, 204, 21, alpha), width=3)
    return Image.alpha_composite(base_rgba, ov).convert("RGB")


def prepare_25d_parallax_layers(
    base_img: Image.Image,
    focal_point: Tuple[float, float] = (0.50, 0.45),
    is_2d_style: bool = True,
) -> dict[str, Any]:
    """Precalcula capa de fondo ligeramente desenfocada y máscara suave de primer plano
    centrada en el protagonista para producir efecto Paralaje 2.5D sin halos."""
    from PIL import ImageFilter

    src_w, src_h = base_img.size
    bg_img = base_img.filter(ImageFilter.GaussianBlur(radius=1.8 if is_2d_style else 2.6))

    # Construir máscara suave de primer plano en baja resolución y escalar para máxima velocidad
    mw, mh = 160, max(90, int(round(160 * (src_h / max(1.0, float(src_w))))))
    fx, fy = focal_point
    x = np.linspace(0.0, 1.0, mw, dtype=np.float32)
    y = np.linspace(0.0, 1.0, mh, dtype=np.float32)
    xx, yy = np.meshgrid(x, y)

    # Ventana elíptica alrededor del punto focal
    dist2 = ((xx - fx) / 0.34) ** 2 + ((yy - fy) / 0.40) ** 2
    radial = np.clip(1.0 - np.maximum(0.0, dist2 - 0.35) / 1.15, 0.0, 1.0) ** 1.4

    # Realce por densidad de bordes/contraste (trazos negros del Stickman y sujeto principal)
    gray = np.asarray(base_img.convert("L").resize((mw, mh), Image.Resampling.BILINEAR), dtype=np.float32)
    gx = np.abs(np.diff(gray, axis=1, prepend=gray[:, :1]))
    gy = np.abs(np.diff(gray, axis=0, prepend=gray[:1, :]))
    edge_map = np.clip((gx + gy) / 42.0, 0.0, 1.0)

    combined = np.clip(radial * 0.78 + radial * edge_map * 0.48, 0.0, 1.0)
    mask_small = Image.fromarray((combined * 255.0).astype(np.uint8), mode="L").filter(
        ImageFilter.GaussianBlur(radius=5.0)
    )
    fg_mask = mask_small.resize((src_w, src_h), Image.Resampling.BILINEAR)
    return {"bg_img": bg_img, "fg_mask": fg_mask}


def render_living_scene_frame(
    base_img: Image.Image,
    t: float,
    scene_duration: float,
    scene_text: str,
    width: int,
    height: int,
    motion_type: str = "zoom_in",
    vignette_overlay: Optional[Image.Image] = None,
    focal_point: Tuple[float, float] = (0.50, 0.44),
    parallax_layers: Optional[dict[str, Any]] = None,
    extra_zoom_boost: float = 0.0,
) -> Image.Image:
    """Renderiza un fotograma en alta precisión sub-píxel desde el lienzo maestro 2K con Smart Focus y Parallax 2.5D."""
    dur = max(0.5, scene_duration)
    p = max(0.0, min(1.0, t / dur))
    smooth_p = p * p * (3.0 - 2.0 * p)

    fx, fy = focal_point
    # Interpolar suavemente desde el encuadre general (0.50, 0.47) hacia el punto focal del sujeto
    if motion_type == "zoom_in":
        zoom = 1.0 + 0.135 * smooth_p
        cx = 0.50 + (fx - 0.50) * (0.35 + 0.65 * smooth_p)
        cy = 0.48 + (fy - 0.48) * (0.35 + 0.65 * smooth_p)
    elif motion_type == "zoom_out":
        zoom = 1.135 - 0.125 * smooth_p
        cx = fx + (0.50 - fx) * smooth_p
        cy = fy + (0.48 - fy) * smooth_p
    elif motion_type == "pan_right":
        zoom = 1.11
        span = 0.055
        cx = max(0.32, min(0.68, (fx - span) + (2.0 * span * smooth_p)))
        cy = 0.47 + (fy - 0.47) * 0.6
    elif motion_type == "pan_left":
        zoom = 1.11
        span = 0.055
        cx = max(0.32, min(0.68, (fx + span) - (2.0 * span * smooth_p)))
        cy = 0.47 + (fy - 0.47) * 0.6
    else:
        zoom = 1.0
        cx, cy = 0.50, 0.50

    motif = classify_living_motif(scene_text)
    if motif == "character_portrait":
        breathe = 1.008 + 0.006 * math.sin(t * 1.85)
        zoom = max(1.0, zoom * breathe)
    elif motion_type != "none":
        breathe = 1.0035 + 0.0035 * math.sin(t * 2.0)
        zoom = max(1.0, zoom * breathe)

    src_w, src_h = base_img.size
    z_boost = max(0.0, float(extra_zoom_boost or 0.0))
    zoom = max(1.0, zoom + z_boost)

    def _crop_box(z_val: float, c_x: float, c_y: float) -> Tuple[float, float, float, float]:
        zv = max(1.0, z_val)
        cw = min(float(src_w), src_w / zv)
        ch = min(float(src_h), src_h / zv)
        lf = max(0.0, min(float(src_w - cw), (src_w * c_x) - (cw / 2.0)))
        tp = max(0.0, min(float(src_h - ch), (src_h * c_y) - (ch / 2.0)))
        return (lf, tp, lf + cw, tp + ch)

    if parallax_layers and motion_type != "none":
        bg_img = parallax_layers.get("bg_img")
        fg_mask = parallax_layers.get("fg_mask")
        if bg_img is not None and fg_mask is not None and bg_img.size == base_img.size:
            bg_zoom = 1.0 + (zoom - 1.0 - z_boost) * 0.58 + z_boost * 0.35
            bg_cx = 0.50 + (cx - 0.50) * 0.58
            bg_cy = 0.48 + (cy - 0.48) * 0.58
            fg_zoom = 1.0 + (zoom - 1.0 - z_boost) * 1.18 + z_boost * 1.10
            fg_cx = 0.50 + (cx - 0.50) * 1.18
            fg_cy = 0.48 + (cy - 0.48) * 1.18

            fg_box = _crop_box(fg_zoom, fg_cx, fg_cy)
            bg_box = _crop_box(bg_zoom, bg_cx, bg_cy)
            bg_frame = bg_img.resize((width, height), resample=Image.Resampling.BILINEAR, box=bg_box)
            fg_frame = base_img.resize((width, height), resample=Image.Resampling.BICUBIC, box=fg_box)
            mask_frame = fg_mask.resize((width, height), resample=Image.Resampling.BILINEAR, box=fg_box)
            framed = Image.composite(fg_frame, bg_frame, mask_frame)
        else:
            framed = base_img.resize((width, height), resample=Image.Resampling.BICUBIC, box=_crop_box(zoom, cx, cy))
    else:
        framed = base_img.resize((width, height), resample=Image.Resampling.BICUBIC, box=_crop_box(zoom, cx, cy))

    if motif == "water_marine":
        framed = apply_water_and_boat_bobbing(framed, t, width, height, focal_point=focal_point)
    elif motif == "speed_kinetic":
        framed = apply_speed_kinetic_lines(framed, t, width, height)
    elif motif == "sound_waves":
        framed = apply_sound_waves(framed, t, width, height, focal_point=focal_point)
    elif motif == "science_sparks":
        framed = apply_science_sparks(framed, t, width, height)
    elif motif == "character_portrait":
        framed = apply_character_portrait_life(
            framed, t, width, height, p_norm=smooth_p, motion_type=motion_type, focal_point=focal_point
        )
    else:
        framed = apply_ancient_dust_and_embers(framed, t, width, height)

    if vignette_overlay is not None:
        framed = Image.alpha_composite(framed.convert("RGBA"), vignette_overlay).convert("RGB")

    return framed
