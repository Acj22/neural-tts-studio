"""Guardián local y ultrarrápido (<25 ms) de consistencia de estilo 2D / Stickman entre escenas.

Detecta automáticamente si Gemini Pro devolvió accidentalmente una imagen fotorrealista o 3D
ruidosa cuando el proyecto exige estilo cartoon/vectorial 2D plano, para disparar 1x auto-reparación.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

import numpy as np
from PIL import Image


def analyze_2d_style_consistency(
    image_path: Path,
    reference_path: Optional[Path] = None,
) -> dict[str, Any]:
    """Evalúa si una imagen mantiene estética 2D plana (Stickman/vector) comparándola opcionalmente con Escena 1."""
    if not image_path or not image_path.exists():
        return {
            "is_2d_consistent": True,
            "photo_risk_score": 0.0,
            "flat_ratio": 1.0,
            "top16_color_ratio": 1.0,
            "palette_drift": 0.0,
            "reason": "Archivo ausente",
        }

    img = Image.open(image_path).convert("RGB").resize((256, 256), Image.Resampling.BILINEAR)
    arr = np.asarray(img, dtype=np.int16)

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

    # 4. Deriva de paleta opcional respecto a Escena 1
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

    is_ok = photo_risk < 0.72
    reason = (
        "Estilo 2D plano consistente."
        if is_ok
        else f"Posible deriva fotorrealista/3D detectada (flat={flat_ratio:.2f}, top16={top16_ratio:.2f}, riesgo={photo_risk:.2f})."
    )
    return {
        "is_2d_consistent": is_ok,
        "photo_risk_score": photo_risk,
        "flat_ratio": round(flat_ratio, 3),
        "top16_color_ratio": round(top16_ratio, 3),
        "palette_drift": palette_drift,
        "reason": reason,
    }
