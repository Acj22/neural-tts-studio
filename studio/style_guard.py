"""Guardián local y ultrarrápido (<25 ms) de consistencia de estilo 2D / Stickman entre escenas.

Detecta automáticamente si Gemini Pro devolvió accidentalmente una imagen fotorrealista o 3D
ruidosa cuando el proyecto exige estilo cartoon/vectorial 2D plano, para disparar 1x auto-reparación.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

import numpy as np
from PIL import Image


def _estimate_text_artifact_risk(img_rgb_256: np.ndarray) -> float:
    """Detecta en <10 ms bandas horizontales compactas con alta frecuencia de trazos blanco/negro
    (cartelitos, subtítulos o pseudo-letras coladas por el modelo dentro de áreas uniformes)."""
    gray = (
        0.299 * img_rgb_256[:, :, 0].astype(np.float32)
        + 0.587 * img_rgb_256[:, :, 1].astype(np.float32)
        + 0.114 * img_rgb_256[:, :, 2].astype(np.float32)
    )
    h, w = gray.shape
    band_h = 16
    suspicious_bands = 0
    total_bands = max(1, h // band_h)
    max_band_score = 0.0

    for y0 in range(0, h - band_h + 1, band_h):
        band = gray[y0 : y0 + band_h, :]
        # Contraste local horizontal por fila
        diffs = np.abs(np.diff(band, axis=1))
        sharp_transitions = (diffs > 85.0).astype(np.float32)
        # Proporción de píxeles con transición fuerte por fila (texto produce ráfagas regulares)
        row_rates = sharp_transitions.mean(axis=1)
        # Además el área alrededor de texto suele ser muy plana (baja variación vertical global)
        row_stds = band.std(axis=1)
        # Contar filas "tipo renglón de texto": muchos bordes agudos horizontales (>7% ancho) sobre fondo contrastado
        text_like_rows = int(np.sum((row_rates >= 0.075) & (row_rates <= 0.38) & (row_stds >= 35.0)))
        # Una línea de texto de ~10-16 px dentro de una banda de 16 px enciende 6-13 filas similares
        if text_like_rows >= 8:
            # Confirmar periodicidad/compacidad: no contar textura global ruidosa (chequeo de densidad vertical)
            col_hits = (sharp_transitions.sum(axis=0) >= 2).mean()
            if 0.08 <= col_hits <= 0.52:
                # Comprobar que la mayoría de los bordes son realmente blanco-negro o alto contraste uniforme
                high_q = float(np.percentile(band, 90))
                low_q = float(np.percentile(band, 10))
                if (high_q - low_q) >= 135.0:
                    suspicious_bands += 1
                    band_score = min(1.0, (text_like_rows / 12.0) * (0.5 + 0.5 * min(1.0, col_hits / 0.28)))
                    if band_score > max_band_score:
                        max_band_score = band_score

    if suspicious_bands == 0:
        return 0.0
    multi_boost = min(0.35, max(0, suspicious_bands - 1) * 0.14)
    return round(min(1.0, max_band_score * 0.72 + multi_boost), 3)


def analyze_2d_style_consistency(
    image_path: Path,
    reference_path: Optional[Path] = None,
) -> dict[str, Any]:
    """Evalúa si una imagen mantiene estética 2D plana (Stickman/vector), está libre de texto basura
    y conserva paleta consistente comparándola opcionalmente con Escena 1."""
    if not image_path or not image_path.exists():
        return {
            "is_2d_consistent": True,
            "photo_risk_score": 0.0,
            "flat_ratio": 1.0,
            "top16_color_ratio": 1.0,
            "palette_drift": 0.0,
            "palette_drift_ok": True,
            "text_artifact_score": 0.0,
            "has_text_artifact_risk": False,
            "reason": "Archivo ausente",
        }

    img = Image.open(image_path).convert("RGB").resize((256, 256), Image.Resampling.BILINEAR)
    arr_u8 = np.asarray(img, dtype=np.uint8)
    arr = arr_u8.astype(np.int16)

    # 1. Proporción de píxeles planos (sin ruido fotográfico ni micro-textura)
    dx = np.abs(arr[:, 1:, :] - arr[:, :-1, :]).sum(axis=2)
    dy = np.abs(arr[1:, :, :] - arr[:-1, :, :]).sum(axis=2)
    flat_x = float(np.mean(dx < 12))
    flat_y = float(np.mean(dy < 12))
    flat_ratio = (flat_x + flat_y) * 0.5

    # 2. Concentración cromática (top 16 tonos en cuantización 5-bit): 2D vector usa pocos bloques de color
    q = (arr >> 3).astype(np.int32)
    codes = (q[:, :, 0] << 10) | (q[:, :, 1] << 5) | q[:, :, 2]
    _, counts = np.unique(codes, return_counts=True)
    top16_sum = int(np.sort(counts)[-16:].sum()) if counts.size else 0
    top16_ratio = float(top16_sum) / float(codes.size or 1)

    # 3. Riesgo de fotorrealismo / 3D ruidoso
    low_flat_pen = max(0.0, min(1.0, (0.48 - flat_ratio) / 0.30))
    low_pal_pen = max(0.0, min(1.0, (0.50 - top16_ratio) / 0.32))
    photo_risk = round(0.55 * low_flat_pen + 0.45 * low_pal_pen, 3)

    # 4. Riesgo de cartelitos / pseudo-texto basura dentro de la ilustración 2D
    text_risk = _estimate_text_artifact_risk(arr_u8) if photo_risk < 0.72 else 0.0
    has_text_risk = text_risk >= 0.78

    # 5. Deriva de paleta opcional respecto a Escena 1
    palette_drift = 0.0
    if reference_path and reference_path.exists():
        try:
            ref_img = Image.open(reference_path).convert("RGB").resize((128, 128), Image.Resampling.BILINEAR)
            ref_arr = np.asarray(ref_img, dtype=np.float32)
            cur_mean = arr.astype(np.float32).mean(axis=(0, 1))
            ref_mean = ref_arr.mean(axis=(0, 1))
            palette_drift = round(float(np.linalg.norm(cur_mean - ref_mean) / 441.67), 3)
        except Exception:
            palette_drift = 0.0
    palette_drift_ok = palette_drift <= 0.42

    is_ok = (photo_risk < 0.72) and (not has_text_risk)
    if has_text_risk:
        reason = f"Posible texto/cartelito basura detectado en imagen 2D (riesgo_texto={text_risk:.2f})."
    elif photo_risk >= 0.72:
        reason = f"Posible deriva fotorrealista/3D detectada (flat={flat_ratio:.2f}, top16={top16_ratio:.2f}, riesgo={photo_risk:.2f})."
    else:
        reason = "Estilo 2D plano consistente."

    return {
        "is_2d_consistent": is_ok,
        "photo_risk_score": photo_risk,
        "flat_ratio": round(flat_ratio, 3),
        "top16_color_ratio": round(top16_ratio, 3),
        "palette_drift": palette_drift,
        "palette_drift_ok": palette_drift_ok,
        "text_artifact_score": text_risk,
        "has_text_artifact_risk": has_text_risk,
        "reason": reason,
    }
