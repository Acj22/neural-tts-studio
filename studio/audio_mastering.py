"""Módulo de Masterización de Audio de Alta Fidelidad para AI Video Studio.

Utiliza Spotify Pedalboard (C++ / JUCE) para una única cadena vocal calibrada
de cabina podcast/documental (sin doble EQ ni saturación agresiva), un bus de mezcla
final transparente y utilidades de piso de sala + respiración sutil humana.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Optional

import numpy as np

logger = logging.getLogger("studio.audio_mastering")

try:
    import pedalboard
    _PEDALBOARD_AVAILABLE = True
except ImportError:
    _PEDALBOARD_AVAILABLE = False


_BRIGHT_VOICE_IDS = {
    "es-VE-SebastianNeural",
    "es-CO-GonzaloNeural",
    "es-AR-TomasNeural",
    "es-ES-AlvaroNeural",
    "es-CL-LorenzoNeural",
    "es-PE-AlexNeural",
}

_VALID_REALISM_PROFILES = {"podcast_natural", "warm_documentary", "clean_studio"}


def _normalize_profile(profile: str) -> str:
    p = (profile or "podcast_natural").strip().lower()
    return p if p in _VALID_REALISM_PROFILES else "podcast_natural"


def _to_mono_float32(data: np.ndarray, expected_len: Optional[int] = None) -> np.ndarray:
    """Convierte audio 1D o 2D (canales-primero o canales-último) a mono 1D float32 limpio."""
    arr = np.asarray(data, dtype=np.float32)
    if arr.ndim == 2:
        # Pedalboard suele devolver (channels, samples)
        if arr.shape[0] <= 8 and arr.shape[1] > arr.shape[0]:
            arr = arr.mean(axis=0)
        else:
            arr = arr.mean(axis=1)
    elif arr.ndim > 2:
        arr = arr.reshape(-1)
    arr = np.nan_to_num(arr, nan=0.0, posinf=0.0, neginf=0.0).astype(np.float32)
    if expected_len is not None and len(arr) != expected_len:
        if len(arr) > expected_len:
            arr = arr[:expected_len]
        else:
            arr = np.pad(arr, (0, expected_len - len(arr)), mode="constant")
    return arr


def _apply_dynamic_deesser(
    samples: np.ndarray,
    sr: int = 24000,
    threshold: float = 0.042,
    max_reduction_db: float = 5.5,
) -> np.ndarray:
    """De-Esser dinámico real en banda sibilante (5.4–8.8 kHz): solo atenúa milisegundos
    donde hay pico real de 's/sh', preservando claridad de consonantes 't/k/ch/f'."""
    arr = np.asarray(samples, dtype=np.float32)
    n = len(arr)
    if n < 256 or sr < 12000:
        return arr

    freqs = np.fft.rfftfreq(n, d=1.0 / float(sr))
    spec = np.fft.rfft(arr)
    hi_cut = min(8800.0, float(sr) * 0.46)
    if hi_cut <= 5600.0:
        return arr
    low_e = np.clip((freqs - 4900.0) / 500.0, 0.0, 1.0)
    hi_e = np.clip((hi_cut + 500.0 - freqs) / 600.0, 0.0, 1.0)
    sib_mask = (low_e * hi_e).astype(np.float32)
    sib_band = np.fft.irfft(spec * sib_mask, n=n).astype(np.float32)
    rest_band = (arr - sib_band).astype(np.float32)

    # Envolvente suavizada de ~12 ms para evitar bombeo o distorsión
    win = max(16, int(round(sr * 0.012)))
    env = np.convolve(np.abs(sib_band), np.ones(win, dtype=np.float32) / float(win), mode="same")
    excess = np.maximum(0.0, env - float(threshold)) / max(1e-4, float(threshold) * 2.5)
    min_gain = float(10.0 ** (-float(max_reduction_db) / 20.0))
    gain = np.clip(1.0 - excess * (1.0 - min_gain), min_gain, 1.0).astype(np.float32)
    return (rest_band + sib_band * gain).astype(np.float32)


def _apply_plosive_pop_guard(
    samples: np.ndarray,
    sr: int = 24000,
    threshold: float = 0.085,
    max_reduction_db: float = 4.5,
) -> np.ndarray:
    """Atenúa suavemente golpes plosivos sub-graves (<125 Hz en 'p/b/t') sin quitar pecho vocal."""
    arr = np.asarray(samples, dtype=np.float32)
    n = len(arr)
    if n < 256 or sr < 8000:
        return arr

    freqs = np.fft.rfftfreq(n, d=1.0 / float(sr))
    spec = np.fft.rfft(arr)
    sub_mask = np.clip((155.0 - freqs) / 45.0, 0.0, 1.0).astype(np.float32)
    sub_band = np.fft.irfft(spec * sub_mask, n=n).astype(np.float32)
    rest_band = (arr - sub_band).astype(np.float32)

    win = max(16, int(round(sr * 0.015)))
    env = np.convolve(np.abs(sub_band), np.ones(win, dtype=np.float32) / float(win), mode="same")
    excess = np.maximum(0.0, env - float(threshold)) / max(1e-4, float(threshold) * 1.8)
    min_gain = float(10.0 ** (-float(max_reduction_db) / 20.0))
    gain = np.clip(1.0 - excess * (1.0 - min_gain), min_gain, 1.0).astype(np.float32)
    return (rest_band + sub_band * gain).astype(np.float32)


def _apply_subtle_tube_warmth(
    samples: np.ndarray,
    sr: int = 24000,
    drive: float = 0.14,
    mix: float = 0.12,
) -> np.ndarray:
    """Añade calidez armónica sutil tipo tubo/cinta exclusivamente en graves-medios (105–280 Hz)
    para dar más cuerpo humano a voces juveniles sin ensuciar la claridad ni introducir aspereza."""
    arr = np.asarray(samples, dtype=np.float32)
    n = len(arr)
    if n < 256:
        return arr

    freqs = np.fft.rfftfreq(n, d=1.0 / float(max(1, sr)))
    spec = np.fft.rfft(arr)
    bp = (np.clip((freqs - 85.0) / 30.0, 0.0, 1.0) * np.clip((330.0 - freqs) / 60.0, 0.0, 1.0)).astype(np.float32)
    low_mid = np.fft.irfft(spec * bp, n=n).astype(np.float32)
    sat = np.tanh(low_mid * (1.0 + float(drive) * 4.0)) / max(1e-4, float(np.tanh(1.0 + float(drive) * 4.0)))
    return (arr + (sat - low_mid) * float(mix)).astype(np.float32)


def build_voice_mastering_board(
    profile: str = "podcast_natural",
    voice_id: str = "",
) -> Optional["pedalboard.Pedalboard"]:
    """Construye una cadena única y musical de masterización vocal tipo cabina SM7B.

    Perfiles:
      - 'podcast_natural': calidez de cabina, de-esser dinámico + micro-corte suave y ambiente cercano.
      - 'warm_documentary': más cuerpo en graves medios y ambiente documental ligeramente más cálido.
      - 'clean_studio': cadena seca y limpia sin reverberación de cabina.
    """
    if not _PEDALBOARD_AVAILABLE:
        return None

    prof = _normalize_profile(profile)
    vid = (voice_id or "").strip()
    is_sebastian = vid == "es-VE-SebastianNeural"
    is_bright = vid in _BRIGHT_VOICE_IDS

    if is_sebastian:
        # Curva dedicada Shure SM7B para Sebastián Juvenil: más pecho, limpia nasalidad y suaviza dureza metálica
        low_shelf_hz = 128.0
        low_shelf_db = 3.2 if prof == "warm_documentary" else (2.0 if prof == "clean_studio" else 2.8)
        mid_cut_hz = 430.0
        mid_cut_db = -1.9
        mid_cut_q = 1.5
        presence_hz = 2350.0
        presence_db = 0.5 if prof == "warm_documentary" else 0.8
        deess_db = -0.9
        air_shelf_db = -1.5
        comp_thresh = -18.5
        comp_ratio = 2.15
        comp_attack = 16.0
        comp_release = 115.0
    else:
        low_shelf_hz = 140.0
        if prof == "warm_documentary":
            low_shelf_db = 3.2 if is_bright else 2.8
            presence_db = 0.3 if is_bright else 0.6
        elif prof == "clean_studio":
            low_shelf_db = 1.6 if is_bright else 1.2
            presence_db = 0.5 if is_bright else 0.9
        else:  # podcast_natural
            low_shelf_db = 2.4 if is_bright else 1.8
            presence_db = 0.5 if is_bright else 0.9
        mid_cut_hz = 420.0
        mid_cut_db = -1.6
        mid_cut_q = 1.4
        presence_hz = 2750.0
        deess_db = -0.9 if is_bright else -0.7
        air_shelf_db = -1.6 if is_bright else -1.2
        comp_thresh = -19.0
        comp_ratio = 2.1
        comp_attack = 18.0
        comp_release = 125.0

    chain: list = [
        # 1. Filtro paso alto limpio contra retumbes (<72 Hz) sin adelgazar el pecho
        pedalboard.HighpassFilter(cutoff_frequency_hz=72.0),
        # 2. Calidez natural de micrófono dinámico broadcast (tipo Shure SM7B)
        pedalboard.LowShelfFilter(cutoff_frequency_hz=low_shelf_hz, gain_db=low_shelf_db, q=0.7),
        # 3. Limpieza de resonancia encajonada / nasal típica de TTS
        pedalboard.PeakFilter(cutoff_frequency_hz=mid_cut_hz, gain_db=mid_cut_db, q=mid_cut_q),
        # 4. Presencia vocal orgánica sin aspereza ni timbre metálico
        pedalboard.PeakFilter(cutoff_frequency_hz=presence_hz, gain_db=presence_db, q=1.1),
    ]
    if is_sebastian:
        # 4b. Suavizar dureza metálica en medios-altos (3.4 kHz) propia de Sebastián Neural
        chain.append(pedalboard.PeakFilter(cutoff_frequency_hz=3400.0, gain_db=-0.8, q=1.4))
    chain.extend([
        # 5. De-esser suave complementario al De-Esser dinámico real
        pedalboard.PeakFilter(cutoff_frequency_hz=6600.0, gain_db=deess_db, q=1.3),
        # 6. Domar fizz sintético del vocoder neuronal en agudos altos
        pedalboard.HighShelfFilter(cutoff_frequency_hz=10200.0, gain_db=air_shelf_db, q=0.7),
        # 7. Compresor transparente (cercanía íntima de cabina podcast)
        pedalboard.Compressor(
            threshold_db=comp_thresh,
            ratio=comp_ratio,
            attack_ms=comp_attack,
            release_ms=comp_release,
        ),
    ])

    # 8. Micro-ambiente de cabina vocal cercana (rompe el audio 100% anecoico/robótico)
    if prof == "podcast_natural":
        chain.append(
            pedalboard.Reverb(
                room_size=0.09,
                damping=0.90,
                wet_level=0.032,
                dry_level=0.97,
                width=0.35,
            )
        )
    elif prof == "warm_documentary":
        chain.append(
            pedalboard.Reverb(
                room_size=0.11,
                damping=0.88,
                wet_level=0.038,
                dry_level=0.965,
                width=0.40,
            )
        )

    chain.extend([
        pedalboard.Gain(gain_db=1.6),
        pedalboard.Limiter(threshold_db=-1.0),
    ])

    try:
        return pedalboard.Pedalboard(chain)
    except Exception as exc:
        logger.warning(f"No se pudo crear cadena Pedalboard vocal: {exc}")
        return None


def build_final_mix_mastering_board() -> Optional["pedalboard.Pedalboard"]:
    """Bus final transparente para la mezcla narración + música + SFX.

    NO vuelve a ecualizar ni añadir presencia en 3.2 kHz ni reverb sobre la voz
    ya masterizada, evitando el sonido metálico por doble/triple procesamiento.
    """
    if not _PEDALBOARD_AVAILABLE:
        return None
    try:
        return pedalboard.Pedalboard([
            pedalboard.HighpassFilter(cutoff_frequency_hz=35.0),
            pedalboard.Compressor(threshold_db=-14.0, ratio=1.55, attack_ms=25.0, release_ms=150.0),
            pedalboard.Gain(gain_db=0.4),
            pedalboard.Limiter(threshold_db=-0.8),
        ])
    except Exception as exc:
        logger.warning(f"No se pudo crear cadena Pedalboard de bus final: {exc}")
        return None


def master_audio_samples(
    samples: np.ndarray,
    sample_rate: int = 24000,
    profile: str = "podcast_natural",
    voice_id: str = "",
) -> np.ndarray:
    """Masteriza una pista vocal en memoria (NumPy 1D float32) con una sola cadena calibrada."""
    if samples is None or len(samples) == 0:
        return np.asarray([] if samples is None else samples, dtype=np.float32)

    orig = _to_mono_float32(samples)
    target_len = len(orig)
    is_sebastian = (voice_id or "").strip() == "es-VE-SebastianNeural"
    # Pre-proceso musical: guardia anti-plosivos (Sebastián), calidez de tubo y De-Esser dinámico real
    try:
        if is_sebastian:
            orig_guarded = _apply_plosive_pop_guard(orig, sr=sample_rate)
            orig_warm = _apply_subtle_tube_warmth(orig_guarded, sr=sample_rate, drive=0.16, mix=0.14)
            orig_clean = _apply_dynamic_deesser(orig_warm, sr=sample_rate, threshold=0.036, max_reduction_db=6.0)
        else:
            orig_warm = _apply_subtle_tube_warmth(orig, sr=sample_rate)
            orig_clean = _apply_dynamic_deesser(orig_warm, sr=sample_rate)
    except Exception:
        orig_clean = orig

    board = build_voice_mastering_board(profile=profile, voice_id=voice_id)
    if board is None:
        return orig_clean

    try:
        data = orig_clean.copy()
        max_val = float(np.max(np.abs(data)))
        if max_val > 1.0:
            data = data / max_val
        mastered = board(data, sample_rate)
        out = _to_mono_float32(mastered, expected_len=target_len)
        peak = float(np.max(np.abs(out)))
        if peak > 0.99:
            out = (out / peak) * 0.96
        return out.astype(np.float32)
    except Exception as exc:
        logger.warning(f"Fallo en master_audio_samples: {exc}, devolviendo original")
        return orig_clean


# Alias para compatibilidad con pipelines
apply_studio_mastering = master_audio_samples


def master_final_mix_samples(samples: np.ndarray, sample_rate: int = 24000) -> np.ndarray:
    """Aplica glue/limitación transparente al bus final sin re-ecualizar la voz."""
    if samples is None or len(samples) == 0:
        return np.asarray([] if samples is None else samples, dtype=np.float32)

    orig = _to_mono_float32(samples)
    target_len = len(orig)
    board = build_final_mix_mastering_board()
    if board is None:
        peak = float(np.max(np.abs(orig)))
        if peak > 0.96:
            orig = (orig / peak) * 0.95
        return orig

    try:
        data = orig.copy()
        max_val = float(np.max(np.abs(data)))
        if max_val > 1.0:
            data = data / max_val
        mastered = board(data, sample_rate)
        out = _to_mono_float32(mastered, expected_len=target_len)
        peak = float(np.max(np.abs(out)))
        if peak > 0.96:
            out = (out / peak) * 0.95
        return out.astype(np.float32)
    except Exception as exc:
        logger.warning(f"Fallo en master_final_mix_samples: {exc}, devolviendo original")
        peak = float(np.max(np.abs(orig)))
        if peak > 0.96:
            orig = (orig / peak) * 0.95
        return orig


def stereoize_background_bed(
    mono: np.ndarray,
    sr: int = 24000,
    width: float = 0.60,
    delay_ms: float = 11.0,
) -> np.ndarray:
    """Convierte una cama musical/ambiental mono en estéreo espacial (N, 2) mono-compatible
    usando micro-retardo Haas suave y componente Side de banda limitada."""
    arr = _to_mono_float32(mono)
    n = len(arr)
    if n == 0:
        return np.zeros((0, 2), dtype=np.float32)

    w = float(np.clip(width, 0.0, 1.0))
    delay_n = max(1, min(n // 4 if n >= 8 else 1, int(round(sr * (float(delay_ms) / 1000.0)))))
    if n <= delay_n + 4:
        return np.stack([arr, arr], axis=1).astype(np.float32)

    delayed = np.zeros(n, dtype=np.float32)
    delayed[delay_n:] = arr[:-delay_n]
    # Componente Side suavemente diferido para apertura natural sin cancelación en mono
    side = (arr - delayed) * (0.42 * w)
    # Quitar graves (<220 Hz) de la señal Side para mantener el sub-grave firme al centro
    if n >= 256:
        freqs = np.fft.rfftfreq(n, d=1.0 / float(max(1, sr)))
        hp = np.clip((freqs - 160.0) / 120.0, 0.0, 1.0).astype(np.float32)
        side = np.fft.irfft(np.fft.rfft(side) * hp, n=n).astype(np.float32)

    left = arr + side
    right = arr - side
    return np.stack([left, right], axis=1).astype(np.float32)


def master_final_mix_stereo(
    stereo_samples: np.ndarray,
    sample_rate: int = 24000,
) -> np.ndarray:
    """Aplica glue/limitación estéreo transparente (N, 2) preservando la separación L/R real."""
    arr = np.asarray(stereo_samples, dtype=np.float32)
    if arr.size == 0:
        return np.zeros((0, 2), dtype=np.float32)
    if arr.ndim == 1:
        arr = np.stack([arr, arr], axis=1)
    elif arr.shape[0] == 2 and arr.shape[1] > 2:
        arr = arr.T
    arr = np.nan_to_num(arr, nan=0.0, posinf=0.0, neginf=0.0).astype(np.float32)
    target_n = arr.shape[0]

    board = build_final_mix_mastering_board()
    if board is None:
        peak = float(np.max(np.abs(arr)))
        if peak > 0.96:
            arr = (arr / peak) * 0.95
        return arr

    try:
        data = arr.copy()
        max_val = float(np.max(np.abs(data)))
        if max_val > 1.0:
            data = data / max_val
        # Pedalboard espera (channels, samples)
        mastered = np.asarray(board(data.T, sample_rate), dtype=np.float32)
        if mastered.ndim == 2 and mastered.shape[0] == 2:
            out = mastered.T
        elif mastered.ndim == 2 and mastered.shape[1] == 2:
            out = mastered
        else:
            m = _to_mono_float32(mastered, expected_len=target_n)
            out = np.stack([m, m], axis=1)
        if out.shape[0] > target_n:
            out = out[:target_n, :]
        elif out.shape[0] < target_n:
            out = np.pad(out, ((0, target_n - out.shape[0]), (0, 0)), mode="constant")
        out = np.nan_to_num(out, nan=0.0, posinf=0.0, neginf=0.0).astype(np.float32)
        peak = float(np.max(np.abs(out)))
        if peak > 0.96:
            out = (out / peak) * 0.95
        return out
    except Exception as exc:
        logger.warning(f"Fallo en master_final_mix_stereo: {exc}, devolviendo original")
        peak = float(np.max(np.abs(arr)))
        if peak > 0.96:
            arr = (arr / peak) * 0.95
        return arr


def generate_studio_room_tone(
    n_samples: int,
    sample_rate: int = 24000,
    level: float = 0.00042,
    seed: Optional[int] = None,
) -> np.ndarray:
    """Genera un piso cálido y ultra-sutil de cabina de estudio para reemplazar silencios digitales muertos."""
    n = int(n_samples)
    if n <= 0:
        return np.zeros(0, dtype=np.float32)
    if n < 32:
        return np.zeros(n, dtype=np.float32)

    rng = np.random.default_rng(seed)
    white = rng.standard_normal(n).astype(np.float32)

    # Inclinación rosa suave + rolloff encima de 1400 Hz para un cuarto cálido e inaudible como "hiss"
    freqs = np.fft.rfftfreq(n, d=1.0 / float(max(1, sample_rate)))
    spec = np.fft.rfft(white)
    pink = 1.0 / np.sqrt(np.maximum(freqs, 45.0) / 45.0)
    lp = 1.0 / (1.0 + (freqs / 1100.0) ** 2)
    hp = np.clip((freqs - 30.0) / 45.0, 0.0, 1.0)
    shaped = np.fft.irfft(spec * pink * lp * hp, n=n).astype(np.float32)

    rms = float(np.sqrt(np.mean(shaped ** 2)))
    if rms > 1e-8:
        shaped = shaped * (float(level) / rms)
    shaped = np.clip(shaped, -0.008, 0.008).astype(np.float32)

    if n > 480:
        fade = min(int(round(sample_rate * 0.010)), n // 6)
        if fade > 4:
            shaped[:fade] *= np.linspace(0.0, 1.0, fade, dtype=np.float32)
            shaped[-fade:] *= np.linspace(1.0, 0.0, fade, dtype=np.float32)

    return shaped


def generate_subtle_human_breath(
    sample_rate: int = 24000,
    duration_sec: float = 0.16,
    amp: float = 0.010,
    seed: Optional[int] = None,
) -> np.ndarray:
    """Genera una inhalación humana sutil y natural de micrófono cercano para transiciones orgánicas."""
    n = max(1, int(round(max(1, sample_rate) * max(0.04, float(duration_sec)))))
    if n < 64:
        return np.zeros(n, dtype=np.float32)

    rng = np.random.default_rng(seed)
    white = rng.standard_normal(n).astype(np.float32)

    # Contorno bandpass aireado (650–2700 Hz centrado ~1350 Hz, sin rumble ni siseo áspero)
    freqs = np.fft.rfftfreq(n, d=1.0 / float(max(1, sample_rate)))
    spec = np.fft.rfft(white)
    band = np.exp(-0.5 * ((freqs - 1350.0) / 520.0) ** 2)
    hp = np.clip((freqs - 520.0) / 220.0, 0.0, 1.0)
    lp = np.clip((3400.0 - freqs) / 800.0, 0.0, 1.0)
    filtered = np.fft.irfft(spec * band * hp * lp, n=n).astype(np.float32)

    # Envolvente asimétrica suave de inhalación (np.maximum evita NaN por -1e-8 en sin(pi))
    t = np.linspace(0.0, 1.0, n, dtype=np.float32)
    env = (np.maximum(0.0, np.sin(np.pi * (t ** 0.75))) ** 1.6).astype(np.float32)
    breath = np.nan_to_num(filtered * env, nan=0.0, posinf=0.0, neginf=0.0)

    peak = float(np.max(np.abs(breath)))
    if peak > 1e-8:
        breath = (breath / peak) * float(amp)
    return np.nan_to_num(breath, nan=0.0, posinf=0.0, neginf=0.0).astype(np.float32)


def level_scene_voice_rms(
    samples: np.ndarray,
    target_rms: float = 0.145,
    max_gain_db: float = 4.5,
) -> np.ndarray:
    """Nivela la sonoridad activa de cada escena individual sin cambiar la longitud (0 deriva de word_timings)."""
    arr = np.nan_to_num(np.asarray(samples, dtype=np.float32), nan=0.0, posinf=0.0, neginf=0.0)
    if arr.size < 128:
        return arr
    active = arr[np.abs(arr) > 0.015]
    if active.size < 64:
        return arr
    cur_rms = float(np.sqrt(np.mean(active * active)))
    if cur_rms < 1e-5:
        return arr
    max_lin = float(10.0 ** (float(max_gain_db) / 20.0))
    min_lin = 1.0 / max_lin
    gain = float(np.clip(float(target_rms) / cur_rms, min_lin, max_lin))
    out = arr * gain
    # Techo suave para evitar clipping si una consonante sobresale
    peak = float(np.max(np.abs(out)))
    if peak > 0.90:
        out = np.where(np.abs(out) > 0.85, np.sign(out) * (0.85 + 0.09 * np.tanh((np.abs(out) - 0.85) / 0.15)), out)
    return np.clip(out, -0.96, 0.96).astype(np.float32)


def master_audio_file(
    input_path: Path,
    output_path: Optional[Path] = None,
    profile: str = "podcast_natural",
    voice_id: str = "",
) -> Path:
    """Lee un archivo de audio (WAV/MP3), aplica la cadena Pedalboard vocal y lo guarda."""
    if output_path is None:
        output_path = input_path

    if not _PEDALBOARD_AVAILABLE:
        return input_path

    try:
        from pedalboard.io import AudioFile
        with AudioFile(str(input_path.resolve())) as f:
            audio = f.read(f.frames)
            sr = f.samplerate

        board = build_voice_mastering_board(profile=profile, voice_id=voice_id)
        if board:
            mastered = board(audio, sr)
            with AudioFile(str(output_path.resolve()), "w", sr, mastered.shape[0]) as out:
                out.write(mastered)
            logger.info(f"Audio masterizado con Spotify Pedalboard ({profile}): {output_path.name}")
            return output_path
    except Exception as exc:
        logger.warning(f"Aviso al masterizar archivo con Pedalboard ({exc}), conservando original.")

    return input_path
