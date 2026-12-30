import base64
import io
import random
import json
import os
import re
import threading
import time
import uuid
import wave
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Optional

import numpy as np
import requests
import soundfile as sf
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from kokoro_onnx import Kokoro
from piper import PiperVoice, SynthesisConfig
from pydantic import BaseModel, Field

import video_pipeline
import frutinovela as fruti
from PIL import Image
from video_pipeline import (
    analyze_reference_image,
    build_scene_prompt,
    create_project_zip,
    format_mm_ss,
    generate_image_for_scene,
    generate_srt_content,
    populate_timestamp_visual_prompts,
    render_project_video,
    split_script_into_scenes,
    translate_es_to_en,
)

BASE_DIR = Path(__file__).resolve().parent
MODELS_DIR = BASE_DIR / "models"
STATIC_DIR = BASE_DIR / "static"
PROJECTS_DIR = BASE_DIR / "projects"
MUSIC_LIBRARY_DIR = BASE_DIR / "music_library"
MODELS_DIR.mkdir(exist_ok=True)
STATIC_DIR.mkdir(exist_ok=True)
PROJECTS_DIR.mkdir(exist_ok=True)
MUSIC_LIBRARY_DIR.mkdir(exist_ok=True)
MUSIC_LIBRARY_INDEX = MUSIC_LIBRARY_DIR / "library.json"

SETTINGS_FILE = BASE_DIR / "settings.json"
if SETTINGS_FILE.exists():
    try:
        video_pipeline.IMAGE_SETTINGS.update(json.loads(SETTINGS_FILE.read_text(encoding="utf-8")))
    except Exception as exc:
        print(f"Aviso: no se pudo leer settings.json: {exc}")


from studio.job_queue import ProductionJobManager
from studio.batch_queue import BatchQueueManager

JOB_MANAGER = ProductionJobManager(jobs_file=BASE_DIR / "server_jobs.json")
BATCH_QUEUE = BatchQueueManager(queue_file=BASE_DIR / "batch_queue.json")


def _sync_project_meta_snapshot(project_id: str) -> dict[str, Any]:
    proj_dir = PROJECTS_DIR / project_id
    meta_file = proj_dir / "project.json"
    if not meta_file.exists():
        raise FileNotFoundError(f"Proyecto no encontrado: {project_id}")
    with _get_project_meta_lock(project_id):
        meta = json.loads(meta_file.read_text(encoding="utf-8"))
        if _sync_project_images_from_disk(proj_dir, meta):
            meta_file.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        return meta


def _job_generate_scene(project_id: str, scene_index: int, only_if_missing: bool = True, variation: bool = False) -> dict[str, Any]:
    return generate_scene_image_endpoint(
        project_id,
        scene_index,
        SceneImageRequest(only_if_missing=only_if_missing, variation=variation, auto_qc=True),
    )


def _job_render_project(project_id: str, render_opts: dict[str, Any]) -> dict[str, Any]:
    allowed_fields = set(RenderVideoRequest.model_fields.keys())
    clean_opts = {k: v for k, v in (render_opts or {}).items() if k in allowed_fields and v is not None}
    return render_video_endpoint(project_id, RenderVideoRequest(**clean_opts))


def _job_verify_gemini() -> dict[str, Any]:
    return verify_gemini_pro_session_endpoint()


def _batch_generate_script(item: dict[str, Any]) -> dict[str, Any]:
    from studio.youtube_script_searcher import search_and_generate_youtube_script

    # Si Gemini Pro está caído o sin cookies, pausar de inmediato el lote en vez de generar un guion offline básico
    health = JOB_MANAGER.get_gemini_health(video_pipeline.IMAGE_SETTINGS)
    if health.get("status") == "down":
        raise RuntimeError(
            f"Sesión de Gemini Pro caída: {health.get('message') or 'actualiza tus cookies para continuar.'}"
        )

    res = search_and_generate_youtube_script(
        category=str(item.get("category") or "datos_mexico"),
        query=str(item.get("topic") or ""),
        duration_mode=str(item.get("duration_mode") or "shorts"),
        seamless_loop=str(item.get("duration_mode") or "shorts") in ("shorts", "shorts_58s"),
    )

    # Detectar si Gemini Pro falló silenciosamente por cookies expiradas y cayó a respaldo local
    has_cookies = bool(
        (video_pipeline.IMAGE_SETTINGS.get("gemini_1psid") or "").strip()
        and (video_pipeline.IMAGE_SETTINGS.get("gemini_1psidts") or "").strip()
    )
    if has_cookies and res.get("llm_engine_used") in ("fallback_local", "none", ""):
        vr = _job_verify_gemini()
        if not vr or not vr.get("valid"):
            raise RuntimeError(
                f"Cookies de Gemini Pro expiradas al redactar guion: {(vr or {}).get('message') or 'actualiza tus cookies.'}"
            )
    return res


def _compute_batch_daily_schedule_iso(slot_index: int, hhmm: str = "18:00", tz_offset_minutes: int = 0) -> str:
    """Calcula fechas/horas locales 'YYYY-MM-DDTHH:MM' espaciadas 1 día por video."""
    from datetime import datetime, timedelta, timezone

    m_hm = re.match(r"^(\d{1,2}):(\d{2})$", (hhmm or "18:00").strip())
    hour = max(0, min(23, int(m_hm.group(1)))) if m_hm else 18
    minute = max(0, min(59, int(m_hm.group(2)))) if m_hm else 0
    now_utc = datetime.now(timezone.utc)
    now_local = now_utc - timedelta(minutes=int(tz_offset_minutes or 0))
    base_dt = now_local.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if base_dt <= now_local + timedelta(minutes=20):
        base_dt += timedelta(days=1)
    slot_dt = base_dt + timedelta(days=max(0, int(slot_index)))
    return slot_dt.strftime("%Y-%m-%dT%H:%M")


def _gemini_keep_alive() -> dict[str, Any]:
    from studio.gemini_session_keeper import rotate_gemini_1psidts
    res = rotate_gemini_1psidts(video_pipeline.IMAGE_SETTINGS, settings_file=SETTINGS_FILE)
    if res.get("rotated"):
        _clear_gemini_webapi_cache()
    return res


def _gemini_auto_recapture() -> dict[str, Any]:
    from studio.gemini_session_keeper import recapture_cookies_headless_chrome, rotate_gemini_1psidts
    rot = rotate_gemini_1psidts(video_pipeline.IMAGE_SETTINGS, settings_file=SETTINGS_FILE)
    if rot.get("rotated"):
        _clear_gemini_webapi_cache()
        vr = _job_verify_gemini()
        if vr and vr.get("valid"):
            return {"ok": True, "message": "Sesión renovada via RotateCookies."}
    rec = recapture_cookies_headless_chrome(
        profile_dir=BASE_DIR / ".gemini_pro_browser",
        image_settings=video_pipeline.IMAGE_SETTINGS,
        settings_file=SETTINGS_FILE,
    )
    if rec.get("ok"):
        _clear_gemini_webapi_cache()
    return rec


def _batch_publish_drafts(project_id: str, item: dict[str, Any]) -> dict[str, Any]:
    """Sube automáticamente el video terminado como borrador o programado 1/día a las plataformas conectadas
    (YouTube + Facebook Page + TikTok Inbox si include_tiktok_inbox=True)."""
    from studio.social_publishers import get_facebook_status, get_tiktok_status
    from studio.youtube_publisher import get_connection_status as get_yt_status

    yt_conn = bool(get_yt_status().get("connected"))
    fb_conn = bool(get_facebook_status().get("connected"))
    tt_enabled = bool(item.get("include_tiktok_inbox", True)) and bool(get_tiktok_status().get("connected"))

    if not yt_conn and not fb_conn and not tt_enabled:
        return {
            "summary": {"succeeded": 0, "failed": 0, "skipped": 3},
            "results": {
                "youtube": {"ok": False, "skipped": True, "error": "No conectado"},
                "facebook": {"ok": False, "skipped": True, "error": "No conectado"},
                "tiktok": {"ok": False, "skipped": True, "error": "No conectado / omitido"},
            },
        }

    meta_file = PROJECTS_DIR / project_id / "project.json"
    meta = json.loads(meta_file.read_text(encoding="utf-8")) if meta_file.exists() else {}
    qg = meta.get("quality_gate") or {}
    if isinstance(qg, dict) and qg.get("fatal"):
        reason = "; ".join(qg.get("warnings") or ["MP4 inválido"])
        return {
            "summary": {"succeeded": 0, "failed": 1, "skipped": 2},
            "results": {
                "youtube": {"ok": False, "skipped": False, "error": f"Quality Gate bloqueó subida: {reason}"},
                "facebook": {"ok": False, "skipped": True, "error": "Bloqueado por Quality Gate"},
                "tiktok": {"ok": False, "skipped": True, "error": "Bloqueado por Quality Gate"},
            },
        }
    sched_at = str(item.get("scheduled_publish_at") or "").strip()
    is_sched = item.get("publish_mode") == "schedule_daily" and bool(sched_at)
    tz_off = int(item.get("tz_offset_minutes") or 0)
    is_short_item = (meta.get("aspect_ratio") == "9:16") and float(meta.get("total_duration_sec") or 0.0) <= 180.0
    from studio.social_publishers import build_facebook_reel_copy
    fb_t_auto, fb_d_auto = build_facebook_reel_copy(
        title=str(meta.get("title") or item.get("title") or item.get("topic") or "HistorIAndo"),
        seo_description=str(meta.get("seo_description") or ""),
        hashtags=list(meta.get("hashtags") or []),
        pinned_comment=str(meta.get("pinned_comment") or ""),
        is_reel=is_short_item,
    )

    req = PublishAllPlatformsRequest(
        youtube=yt_conn,
        facebook=fb_conn,
        tiktok=tt_enabled,
        title=str(meta.get("title") or item.get("title") or item.get("topic") or "HistorIAndo")[:255],
        description=str(meta.get("seo_description") or ""),
        tags=list(meta.get("hashtags") or []),
        yt_privacy_status="private",
        yt_publish_at=sched_at if is_sched else None,
        yt_upload_thumbnail=True,
        fb_title=fb_t_auto,
        fb_description=fb_d_auto,
        fb_draft=not is_sched,
        fb_publish_at=sched_at if is_sched else None,
        tt_mode="inbox",
        tz_offset_minutes=tz_off,
    )
    return publish_project_all_platforms_endpoint(project_id, req)


def _batch_create_project(item: dict[str, Any], script_res: dict[str, Any]) -> dict[str, Any]:
    vc = dict(item.get("voice_config") or {})
    rec = dict(script_res.get("recommended_settings") or {})
    dur_mode = str(item.get("duration_mode") or "shorts")
    aspect = str(item.get("aspect_ratio") or rec.get("aspect_ratio") or ("9:16" if dur_mode in ("shorts", "shorts_58s") else "16:9"))
    ro = dict(item.get("render_options") or {})
    req = YouTubeProjectRequest(
        script=str(script_res.get("script") or ""),
        engine=str(vc.get("engine") or "edge"),
        voice=str(vc.get("voice") or "es-VE-SebastianNeural"),
        lang=str(vc.get("lang") or "es"),
        speed=float(vc.get("speed") or 1.0),
        sentence_pause=float(vc.get("sentence_pause") or 0.25),
        pitch_hz=int(vc.get("pitch_hz") if vc.get("pitch_hz") is not None else 2),
        studio_mastering=bool(vc.get("studio_mastering", True)),
        voice_realism_profile=str(vc.get("voice_realism_profile") or "podcast_natural"),
        scene_mode=str(rec.get("scene_mode") or ("paragraph" if dur_mode in ("youtube_4_6m", "youtube_8_10m") else "sentence")),
        style=str(vc.get("style") or rec.get("visual_style") or "custom"),
        custom_style_prompt=vc.get("custom_style_prompt") or rec.get("style_prompt") or "",
        aspect_ratio=aspect,
        transition=str(ro.get("transition") or "smart_mix"),
        subtitle_style=str(ro.get("subtitle_style") or "hormozi_yellow"),
        camera_effect=str(ro.get("camera_effect") or "living_ai_motion"),
        bg_music=str(ro.get("bg_music") or "auto"),
        title=str(script_res.get("best_title") or item.get("topic") or ""),
        seo_description=str(script_res.get("seo_description") or ""),
        hashtags=list(script_res.get("hashtags") or []),
        pinned_comment=str(script_res.get("pinned_comment") or ""),
        chapters=list(script_res.get("chapters") or []),
    )
    return create_youtube_project(req)


def _batch_start_job(project_id: str, render_opts: dict[str, Any]) -> dict[str, Any]:
    return JOB_MANAGER.start_production_job(
        project_id,
        force_all=False,
        auto_render=True,
        render_options=render_opts,
    )


JOB_MANAGER.configure_callbacks(
    generate_scene_fn=_job_generate_scene,
    render_project_fn=_job_render_project,
    sync_project_fn=_sync_project_meta_snapshot,
    verify_gemini_fn=_job_verify_gemini,
    on_gemini_recovered_fn=lambda: BATCH_QUEUE.resume_paused(),
    has_external_paused_fn=BATCH_QUEUE.has_paused_items,
    keep_alive_fn=_gemini_keep_alive,
    auto_recapture_fn=_gemini_auto_recapture,
)
BATCH_QUEUE.configure_callbacks(
    generate_script_fn=_batch_generate_script,
    create_project_fn=_batch_create_project,
    start_job_fn=_batch_start_job,
    get_job_fn=JOB_MANAGER.get_job,
    publish_drafts_fn=_batch_publish_drafts,
    on_gemini_auth_error_fn=lambda msg: JOB_MANAGER.record_gemini_error(msg, is_fatal=True),
)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # Precargar modelos principales en memoria al iniciar el servidor
    try:
        engines.get_kokoro()
        for default_piper in ("es_MX-ald-medium", "es_MX-claude-high"):
            if (MODELS_DIR / f"{default_piper}.onnx").exists():
                engines.get_piper(default_piper)
    except Exception as e:
        print(f"Aviso al precargar modelos: {e}")
    JOB_MANAGER.start_watcher()
    try:
        yield
    finally:
        JOB_MANAGER.stop_watcher()
        BATCH_QUEUE.stop()


app = FastAPI(
    title="Neural TTS Studio API",
    description="Servidor local de Text-to-Speech neuronal con Kokoro-82M y Piper ONNX",
    version="1.1.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# Protección opcional con contraseña (ej. en Hugging Face Spaces): define el secreto APP_PASSWORD
_APP_PASSWORD = os.environ.get("APP_PASSWORD", "").strip()
if _APP_PASSWORD:
    import secrets as _secrets

    @app.middleware("http")
    async def _basic_auth_middleware(request, call_next):
        auth = request.headers.get("authorization", "")
        if auth.lower().startswith("basic "):
            try:
                _user, _, pwd = base64.b64decode(auth[6:]).decode("utf-8").partition(":")
                if _secrets.compare_digest(pwd, _APP_PASSWORD):
                    return await call_next(request)
            except Exception:
                pass
        return Response(
            status_code=401,
            content="Acceso restringido",
            headers={"WWW-Authenticate": 'Basic realm="Neural TTS Studio"'},
        )

# Catálogo de voces de Kokoro (incluye voces puras y perfiles masculinos en español premezclados)
KOKORO_VOICE_CATALOG = {
    # --- ESPAÑOL MASCULINAS ---
    "em_alex": {
        "name": "🇲🇽/🌎 Alex (Español · Masculina Estándar)",
        "lang": "es-mx",
        "gender": "Masculina",
        "accent": "Español Neutro",
    },
    "em_santa": {
        "name": "🇲🇽/🌎 Santa (Español · Masculina Cálida/Profunda)",
        "lang": "es-mx",
        "gender": "Masculina",
        "accent": "Español Profundo",
    },
    "es_m_mateo": {
        "name": "🎙️ Mateo (Español · Masculina Locutor Grave)",
        "lang": "es-mx",
        "gender": "Masculina",
        "accent": "Español Radio / Locución",
        "recipe": ("em_alex", "am_onyx", 0.45),
    },
    "es_m_daniel": {
        "name": "🎬 Daniel (Español · Masculina Narrador Documental)",
        "lang": "es-mx",
        "gender": "Masculina",
        "accent": "Español Documental",
        "recipe": ("em_alex", "bm_daniel", 0.42),
    },
    "es_m_eric": {
        "name": "🎧 Eric (Español · Masculina Podcast / Conversacional)",
        "lang": "es-mx",
        "gender": "Masculina",
        "accent": "Español Natural",
        "recipe": ("em_alex", "am_eric", 0.45),
    },
    "es_m_liam": {
        "name": "⚡ Liam (Español · Masculina Joven / Dinámica)",
        "lang": "es-mx",
        "gender": "Masculina",
        "accent": "Español Juvenil",
        "recipe": ("em_alex", "am_liam", 0.45),
    },
    "es_m_braulio": {
        "name": "🔥 Braulio (Español · Masculina Épica / Tráiler)",
        "lang": "es-mx",
        "gender": "Masculina",
        "accent": "Español Intenso",
        "recipe": ("em_santa", "am_fenrir", 0.50),
    },
    "es_m_marco": {
        "name": "📖 Marco (Español · Masculina Audiolibro Sereno)",
        "lang": "es-mx",
        "gender": "Masculina",
        "accent": "Español Pausado",
        "recipe": ("em_alex", "bm_george", 0.40),
    },
    "im_nicola": {
        "name": "🌊 Nicola (Español · Masculina Timbre Mediterráneo)",
        "lang": "es-mx",
        "gender": "Masculina",
        "accent": "Español Melódico",
    },
    "am_onyx": {
        "name": "🔊 Onyx (Español · Masculina Voz Ultra Grave)",
        "lang": "es-mx",
        "gender": "Masculina",
        "accent": "Español Grave",
    },
    "am_echo": {
        "name": "🌙 Echo (Español · Masculina Suave / Reflexiva)",
        "lang": "es-mx",
        "gender": "Masculina",
        "accent": "Español Suave",
    },
    # --- ESPAÑOL FEMENINAS ---
    "ef_dora": {
        "name": "🇲🇽/🌎 Dora (Español · Femenina Estándar)",
        "lang": "es-mx",
        "gender": "Femenina",
        "accent": "Español Neutro",
    },
    "es_f_valeria": {
        "name": "✨ Valeria (Español · Femenina Cálida / Narrativa)",
        "lang": "es-mx",
        "gender": "Femenina",
        "accent": "Español Expresivo",
        "recipe": ("ef_dora", "af_heart", 0.35),
    },
    "es_f_sofia": {
        "name": "🎙️ Sofía (Español · Femenina Profesional)",
        "lang": "es-mx",
        "gender": "Femenina",
        "accent": "Español Noticias",
        "recipe": ("ef_dora", "af_bella", 0.35),
    },
    # --- INGLÉS ---
    "af_heart": {"name": "🇺🇸 Heart (English US ★)", "lang": "en-us", "gender": "Femenina", "accent": "EE.UU. Expresiva"},
    "af_bella": {"name": "🇺🇸 Bella (English US)", "lang": "en-us", "gender": "Femenina", "accent": "EE.UU. Narrativa"},
    "af_nova": {"name": "🇺🇸 Nova (English US)", "lang": "en-us", "gender": "Femenina", "accent": "EE.UU. Clara"},
    "am_adam": {"name": "🇺🇸 Adam (English US)", "lang": "en-us", "gender": "Masculina", "accent": "EE.UU. Narrador"},
    "am_michael": {"name": "🇺🇸 Michael (English US)", "lang": "en-us", "gender": "Masculina", "accent": "EE.UU. Natural"},
    "am_fenrir": {"name": "🇺🇸 Fenrir (English US)", "lang": "en-us", "gender": "Masculina", "accent": "EE.UU. Enérgica"},
    "bf_emma": {"name": "🇬🇧 Emma (English UK)", "lang": "en-gb", "gender": "Femenina", "accent": "Británico"},
    "bm_george": {"name": "🇬🇧 George (English UK)", "lang": "en-gb", "gender": "Masculina", "accent": "Británico"},
}

PIPER_MODELS_CATALOG = {
    "es_MX-ald-medium": {
        "name": "🇲🇽 Ald (Español México · Masculina)",
        "lang": "es-MX",
        "gender": "Masculina",
        "onnx_url": "https://huggingface.co/rhasspy/piper-voices/resolve/main/es/es_MX/ald/medium/es_MX-ald-medium.onnx",
        "json_url": "https://huggingface.co/rhasspy/piper-voices/resolve/main/es/es_MX/ald/medium/es_MX-ald-medium.onnx.json",
    },
    "es_ES-davefx-medium": {
        "name": "🇪🇸 DaveFX (Español España · Masculina Narrador)",
        "lang": "es-ES",
        "gender": "Masculina",
        "onnx_url": "https://huggingface.co/rhasspy/piper-voices/resolve/main/es/es_ES/davefx/medium/es_ES-davefx-medium.onnx",
        "json_url": "https://huggingface.co/rhasspy/piper-voices/resolve/main/es/es_ES/davefx/medium/es_ES-davefx-medium.onnx.json",
    },
    "es_ES-carlfm-x_low": {
        "name": "🇪🇸 CarlFM (Español España · Masculina Ultrarrápida)",
        "lang": "es-ES",
        "gender": "Masculina",
        "onnx_url": "https://huggingface.co/rhasspy/piper-voices/resolve/main/es/es_ES/carlfm/x_low/es_ES-carlfm-x_low.onnx",
        "json_url": "https://huggingface.co/rhasspy/piper-voices/resolve/main/es/es_ES/carlfm/x_low/es_ES-carlfm-x_low.onnx.json",
    },
    "es_MX-claude-high": {
        "name": "🇲🇽 Claude (Español México · Femenina Alta Calidad)",
        "lang": "es-MX",
        "gender": "Femenina",
        "onnx_url": "https://huggingface.co/rhasspy/piper-voices/resolve/main/es/es_MX/claude/high/es_MX-claude-high.onnx",
        "json_url": "https://huggingface.co/rhasspy/piper-voices/resolve/main/es/es_MX/claude/high/es_MX-claude-high.onnx.json",
    },
    "es_AR-daniela-high": {
        "name": "🇦🇷 Daniela (Español Argentina · Femenina Alta Calidad)",
        "lang": "es-AR",
        "gender": "Femenina",
        "onnx_url": "https://huggingface.co/rhasspy/piper-voices/resolve/main/es/es_AR/daniela/high/es_AR-daniela-high.onnx",
        "json_url": "https://huggingface.co/rhasspy/piper-voices/resolve/main/es/es_AR/daniela/high/es_AR-daniela-high.onnx.json",
    },
    "es_ES-sharvard-medium": {
        "name": "🇪🇸 Sharvard (Español España · Masculina/Femenina)",
        "lang": "es-ES",
        "gender": "Masculina",
        "onnx_url": "https://huggingface.co/rhasspy/piper-voices/resolve/main/es/es_ES/sharvard/medium/es_ES-sharvard-medium.onnx",
        "json_url": "https://huggingface.co/rhasspy/piper-voices/resolve/main/es/es_ES/sharvard/medium/es_ES-sharvard-medium.onnx.json",
    },
    "en_US-lessac-medium": {
        "name": "🇺🇸 Lessac (English US · Femenina Natural)",
        "lang": "en-US",
        "gender": "Femenina",
        "onnx_url": "https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/lessac/medium/en_US-lessac-medium.onnx",
        "json_url": "https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/lessac/medium/en_US-lessac-medium.onnx.json",
    },
}

# Catálogo de voces Ultra-Naturales gratuitas de Microsoft Edge Neural HD (sin cuenta ni suscripción)
EDGE_NEURAL_VOICE_CATALOG = {
    # --- MASCULINAS ESPAÑOL & MULTILINGUAL HD ---
    "es-VE-SebastianNeural": {
        "name": "🇻🇪 Sebastián Neural HD (Latino · Juvenil Predeterminada ★)",
        "lang": "es-VE",
        "gender": "Masculina",
        "accent": "Latino Juvenil",
    },
    "es-MX-JorgeNeural": {
        "name": "🇲🇽 Jorge Neural HD (México · Masculina Cálida YouTube ★)",
        "lang": "es-MX",
        "gender": "Masculina",
        "accent": "México Natural",
    },
    "es-US-AlonsoNeural": {
        "name": "🌎 Alonso Neural HD (Latino Neutro · Locutor Documental ★)",
        "lang": "es-US",
        "gender": "Masculina",
        "accent": "Latino Neutro",
    },
    "en-US-AndrewMultilingualNeural": {
        "name": "🎙️ Andrew Multilingual HD (Masculina Podcast Realista · Español Fluido ★)",
        "lang": "es-MX",
        "gender": "Masculina",
        "accent": "Multilingual Podcast",
    },
    "en-US-BrianMultilingualNeural": {
        "name": "🎧 Brian Multilingual HD (Masculina Joven / Storytelling · Español Fluido)",
        "lang": "es-MX",
        "gender": "Masculina",
        "accent": "Multilingual Joven",
    },
    "es-CO-GonzaloNeural": {
        "name": "🇨🇴 Gonzalo Neural HD (Colombia · Masculina Clara y Natural)",
        "lang": "es-CO",
        "gender": "Masculina",
        "accent": "Colombia",
    },
    "es-AR-TomasNeural": {
        "name": "🇦🇷 Tomás Neural HD (Argentina · Masculina Expresiva / Historias)",
        "lang": "es-AR",
        "gender": "Masculina",
        "accent": "Argentina",
    },
    "es-ES-AlvaroNeural": {
        "name": "🇪🇸 Álvaro Neural HD (España · Masculina Grave Documental/Cine)",
        "lang": "es-ES",
        "gender": "Masculina",
        "accent": "España",
    },
    "es-CL-LorenzoNeural": {
        "name": "🇨🇱 Lorenzo Neural HD (Chile · Masculina Narrador Sereno)",
        "lang": "es-CL",
        "gender": "Masculina",
        "accent": "Chile",
    },
    # --- FEMENINAS ESPAÑOL & MULTILINGUAL HD ---
    "es-MX-DaliaNeural": {
        "name": "🇲🇽 Dalia Neural HD (México · Femenina Cálida y Natural ★)",
        "lang": "es-MX",
        "gender": "Femenina",
        "accent": "México Natural",
    },
    "es-US-PalomaNeural": {
        "name": "🌎 Paloma Neural HD (Latino Neutro · Femenina Narradora Suave ★)",
        "lang": "es-US",
        "gender": "Femenina",
        "accent": "Latino Neutro",
    },
    "en-US-AvaMultilingualNeural": {
        "name": "🎙️ Ava Multilingual HD (Femenina Podcast Expresiva · Español Fluido ★)",
        "lang": "es-MX",
        "gender": "Femenina",
        "accent": "Multilingual Podcast",
    },
    "en-US-EmmaMultilingualNeural": {
        "name": "✨ Emma Multilingual HD (Femenina Cálida Audiolibro · Español Fluido)",
        "lang": "es-MX",
        "gender": "Femenina",
        "accent": "Multilingual Cálida",
    },
    "es-ES-ElviraNeural": {
        "name": "🇪🇸 Elvira Neural HD (España · Femenina Clara Documental)",
        "lang": "es-ES",
        "gender": "Femenina",
        "accent": "España",
    },
    "es-CO-SalomeNeural": {
        "name": "🇨🇴 Salomé Neural HD (Colombia · Femenina Expresiva)",
        "lang": "es-CO",
        "gender": "Femenina",
        "accent": "Colombia",
    },
    "es-AR-ElenaNeural": {
        "name": "🇦🇷 Elena Neural HD (Argentina · Femenina Natural)",
        "lang": "es-AR",
        "gender": "Femenina",
        "accent": "Argentina",
    },
}


def split_text_into_chunks(text: str, max_chars: int = 350) -> list[str]:
    """Divide textos largos (ej. 5,000 - 100,000 caracteres) en fragmentos seguros por oración
    para evitar que el fonemizador u ONNX desborden el límite de tokens por pasada."""
    paragraphs = [p.strip() for p in re.split(r"\n+", text) if p.strip()]
    chunks: list[str] = []

    for para in paragraphs:
        # Separar por fin de oración conservando el signo de puntuación
        sentences = re.split(r"(?<=[.!?…;:])\s+", para)
        current = ""
        for sent in sentences:
            sent = sent.strip()
            if not sent:
                continue
            if len(sent) <= max_chars:
                if not current:
                    current = sent
                elif len(current) + 1 + len(sent) <= max_chars:
                    current = f"{current} {sent}"
                else:
                    chunks.append(current)
                    current = sent
            else:
                if current:
                    chunks.append(current)
                    current = ""
                # Si una sola oración supera max_chars, dividir por comas o palabras
                clauses = re.split(r"(?<=[,،—–-])\s+", sent)
                for clause in clauses:
                    if len(clause) <= max_chars:
                        if not current:
                            current = clause
                        elif len(current) + 1 + len(clause) <= max_chars:
                            current = f"{current} {clause}"
                        else:
                            chunks.append(current)
                            current = clause
                    else:
                        if current:
                            chunks.append(current)
                            current = ""
                        words = clause.split()
                        for w in words:
                            if not current:
                                current = w
                            elif len(current) + 1 + len(w) <= max_chars:
                                current = f"{current} {w}"
                            else:
                                chunks.append(current)
                                current = w
        if current:
            chunks.append(current)

    return chunks if chunks else [text[:max_chars]]


class EngineManager:
    def __init__(self) -> None:
        self.kokoro: Optional[Kokoro] = None
        self.piper_voices: dict[str, PiperVoice] = {}

    def _download_file(self, url: str, dest: Path) -> None:
        if dest.exists() and dest.stat().st_size > 0:
            return
        tmp_path = dest.with_suffix(dest.suffix + ".part")
        with requests.get(url, stream=True, timeout=60) as r:
            r.raise_for_status()
            with open(tmp_path, "wb") as f:
                for chunk in r.iter_content(chunk_size=1024 * 1024):
                    if chunk:
                        f.write(chunk)
        tmp_path.replace(dest)

    def get_kokoro(self) -> Kokoro:
        if self.kokoro is None:
            model_path = MODELS_DIR / "kokoro-v1.0.int8.onnx"
            voices_path = MODELS_DIR / "voices-v1.0.bin"
            self._download_file(
                "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/kokoro-v1.0.int8.onnx",
                model_path,
            )
            self._download_file(
                "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/voices-v1.0.bin",
                voices_path,
            )
            self.kokoro = Kokoro(str(model_path), str(voices_path))
        return self.kokoro

    def resolve_kokoro_voice_style(self, voice_id: str) -> np.ndarray:
        kokoro = self.get_kokoro()
        meta = KOKORO_VOICE_CATALOG.get(voice_id, {})
        if "recipe" in meta:
            v_a, v_b, weight_b = meta["recipe"]
            style_a = kokoro.get_voice_style(v_a)
            style_b = kokoro.get_voice_style(v_b)
            return (1.0 - float(weight_b)) * style_a + float(weight_b) * style_b
        available = set(kokoro.get_voices())
        if voice_id in available:
            return kokoro.get_voice_style(voice_id)
        raise HTTPException(status_code=400, detail=f"Voz '{voice_id}' no disponible en Kokoro.")

    def get_piper(self, voice_id: str) -> PiperVoice:
        if voice_id not in PIPER_MODELS_CATALOG:
            raise ValueError(f"Modelo Piper desconocido: {voice_id}")
        if voice_id not in self.piper_voices:
            info = PIPER_MODELS_CATALOG[voice_id]
            onnx_path = MODELS_DIR / f"{voice_id}.onnx"
            json_path = MODELS_DIR / f"{voice_id}.onnx.json"
            self._download_file(info["onnx_url"], onnx_path)
            self._download_file(info["json_url"], json_path)
            self.piper_voices[voice_id] = PiperVoice.load(
                str(onnx_path), config_path=str(json_path), use_cuda=False
            )
        return self.piper_voices[voice_id]


engines = EngineManager()


class TTSRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=100000, description="Texto a sintetizar (hasta 100,000 caracteres)")
    engine: str = Field("kokoro", description="Motor: 'kokoro' o 'piper'")
    voice: str = Field("em_alex", description="ID de la voz principal")
    lang: Optional[str] = Field(None, description="Código de idioma para fonemización (ej. 'es', 'en-us')")
    speed: float = Field(1.0, ge=0.5, le=2.0, description="Velocidad de lectura (0.5 a 2.0)")
    sentence_pause: float = Field(0.25, ge=0.0, le=1.5, description="Pausa entre oraciones en segundos")
    blend_voice: Optional[str] = Field(None, description="Segunda voz opcional para mezclar en Kokoro")
    blend_weight: float = Field(0.5, ge=0.0, le=1.0, description="Peso de la segunda voz (0.0 a 1.0)")
    noise_scale: float = Field(0.667, ge=0.1, le=1.5, description="Expresividad en Piper (noise_scale)")


@app.get("/api/voices")
def list_voices():
    kokoro_list = []
    for vid, meta in KOKORO_VOICE_CATALOG.items():
        kokoro_list.append(
            {
                "id": vid,
                "name": meta["name"],
                "lang": meta["lang"],
                "gender": meta["gender"],
                "accent": meta["accent"],
            }
        )

    piper_list = []
    for vid, meta in PIPER_MODELS_CATALOG.items():
        installed = (MODELS_DIR / f"{vid}.onnx").exists()
        piper_list.append(
            {
                "id": vid,
                "name": meta["name"],
                "lang": meta["lang"],
                "gender": meta["gender"],
                "installed": installed,
            }
        )

    edge_list = []
    for vid, meta in EDGE_NEURAL_VOICE_CATALOG.items():
        edge_list.append(
            {
                "id": vid,
                "name": meta["name"],
                "lang": meta["lang"],
                "gender": meta["gender"],
                "accent": meta["accent"],
            }
        )

    return {
        "kokoro": kokoro_list,
        "piper": piper_list,
        "edge": edge_list,
    }


def resolve_kokoro_lang_and_text(text: str, lang: Optional[str]) -> tuple[str, str]:
    """Normaliza la pronunciación para Español Mexicano ('es-mx') y Español Latino ('es-419')
    usando el motor de seseo latinoamericano de espeak-ng ('es-419') y adaptando fonética mexicana."""
    code = (lang or "es-mx").strip().lower()
    if code == "es-mx":
        # Adaptar palabras con 'x' de fonética mexicana (/x/ o /s/) antes del fonemizador
        mex_rules = [
            (r"\bM[eé]xico\b", "Méjico"),
            (r"\bmexican([oa]s?)\b", r"mejican\1"),
            (r"\bOaxaca\b", "Guajaca"),
            (r"\boaxaqueñ([oa]s?)\b", r"guajaqueñ\1"),
            (r"\bXochimilco\b", "Sochimilco"),
            (r"\bTlaxcala\b", "Tlascala"),
            (r"\bTexcoco\b", "Tescoco"),
            (r"\bXalapa\b", "Jalapa"),
            (r"\bTexas\b", "Tejas"),
        ]
        norm_text = text
        for pattern, repl in mex_rules:
            norm_text = re.sub(pattern, repl, norm_text, flags=re.IGNORECASE)
        return norm_text, "es-419"
    if code in ("es-419", "es-la", "es-latam"):
        return text, "es-419"
    return text, code


@app.post("/api/tts")
def synthesize_speech(req: TTSRequest):
    text = req.text.strip()
    if not text:
        raise HTTPException(status_code=400, detail="El texto no puede estar vacío.")

    try:
        if req.engine == "kokoro":
            kokoro = engines.get_kokoro()
            start_time = time.perf_counter()

            raw_lang = req.lang or KOKORO_VOICE_CATALOG.get(req.voice, {}).get("lang", "es-mx")
            norm_text, espeak_lang = resolve_kokoro_lang_and_text(text, raw_lang)
            style_a = engines.resolve_kokoro_voice_style(req.voice)

            if req.blend_voice and req.blend_voice != req.voice and req.blend_weight > 0:
                style_b = engines.resolve_kokoro_voice_style(req.blend_voice)
                w = float(req.blend_weight)
                voice_style = (1.0 - w) * style_a + w * style_b
            else:
                voice_style = style_a

            chunks = split_text_into_chunks(norm_text, max_chars=340)
            all_samples: list[np.ndarray] = []
            sample_rate = 24000

            for idx, chunk_text in enumerate(chunks):
                samples, sample_rate = kokoro.create(
                    chunk_text,
                    voice=voice_style,
                    speed=req.speed,
                    lang=espeak_lang,
                    trim=True,
                    sentence_pause=req.sentence_pause,
                )
                if len(samples) > 0:
                    all_samples.append(samples)
                    if idx < len(chunks) - 1 and req.sentence_pause > 0:
                        pause_samples = np.zeros(int(sample_rate * req.sentence_pause), dtype=np.float32)
                        all_samples.append(pause_samples)

            final_samples = np.concatenate(all_samples) if all_samples else np.zeros(2400, dtype=np.float32)

            buf = io.BytesIO()
            sf.write(buf, final_samples, sample_rate, format="WAV", subtype="PCM_16")
            wav_bytes = buf.getvalue()
            audio_duration = len(final_samples) / float(sample_rate)

        elif req.engine == "piper":
            voice = engines.get_piper(req.voice)
            start_time = time.perf_counter()
            syn_cfg = SynthesisConfig(
                length_scale=1.0 / max(req.speed, 0.25),
                noise_scale=req.noise_scale,
            )
            buf = io.BytesIO()
            with wave.open(buf, "wb") as wav_file:
                voice.synthesize_wav(text, wav_file, syn_config=syn_cfg)
            wav_bytes = buf.getvalue()

            with wave.open(io.BytesIO(wav_bytes), "rb") as wav_in:
                frames = wav_in.getnframes()
                rate = wav_in.getframerate()
                audio_duration = frames / float(rate) if rate else 0.0
        else:
            raise HTTPException(status_code=400, detail="Motor inválido. Usa 'kokoro' o 'piper'.")

    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Error al sintetizar voz: {exc}") from exc

    elapsed_ms = int((time.perf_counter() - start_time) * 1000)
    rtf = round((elapsed_ms / 1000.0) / max(audio_duration, 0.01), 3)

    return Response(
        content=wav_bytes,
        media_type="audio/wav",
        headers={
            "X-Inference-Time-Ms": str(elapsed_ms),
            "X-Audio-Duration-Sec": f"{audio_duration:.2f}",
            "X-Real-Time-Factor": str(rtf),
            "Access-Control-Expose-Headers": "X-Inference-Time-Ms, X-Audio-Duration-Sec, X-Real-Time-Factor",
        },
    )


class AnalyzeImageRequest(BaseModel):
    image_b64: str = Field(..., description="Imagen de referencia en base64 (con o sin prefijo data:image/...)")


class YouTubeProjectRequest(BaseModel):
    script: str = Field(..., min_length=5, max_length=100000, description="Guion completo del video de YouTube")
    engine: str = Field("edge", description="Motor TTS: 'edge' (Ultra-Natural Gratis), 'kokoro' o 'piper'")
    voice: str = Field("es-VE-SebastianNeural", description="ID de voz")
    lang: Optional[str] = Field("es-mx", description="Idioma de fonemización")
    speed: float = Field(1.0, ge=0.5, le=2.0)
    sentence_pause: float = Field(0.25, ge=0.0, le=1.5)
    noise_scale: float = Field(0.667, ge=0.1, le=1.5)
    pitch_hz: int = Field(2, ge=-15, le=15, description="Ajuste de tono en Hz para voz de locutor (ej. +2 modo Juvenil Sebastián)")
    studio_mastering: bool = Field(True, description="Aplicar ecualización cálida de estudio, de-esser y prosodia natural")
    voice_realism_profile: str = Field("podcast_natural", description="Perfil de realismo vocal: 'podcast_natural', 'warm_documentary' o 'clean_studio'")
    scene_mode: str = Field("auto", description="'auto', 'paragraph', o 'sentence'")
    style: str = Field("cinematic", description="Estilo visual base para las imágenes")
    custom_style_prompt: Optional[str] = Field(None, description="Prompt maestro de estilo / personajes fijos")
    reference_image_b64: Optional[str] = Field(None, description="Imagen de referencia de estilo en base64")
    color_match_strength: float = Field(0.45, ge=0.0, le=1.0, description="Fuerza de igualación cromática con la imagen de referencia")
    aspect_ratio: str = Field("16:9", description="'16:9' (YouTube) o '9:16' (Shorts/TikTok)")
    transition: str = Field("crossfade", description="Tipo de transición: 'crossfade', 'fade_black', 'fade_white', 'slide_left', 'none'")
    transition_duration: float = Field(0.5, ge=0.1, le=1.5, description="Duración de transición en segundos")
    subtitle_style: str = Field("hormozi_yellow", description="Estilo de subtítulos: 'hormozi_yellow', 'hormozi_cyan', 'hormozi_green', 'cinematic_pop', 'classic_box'")
    camera_effect: str = Field("ken_burns_mix", description="Efecto de movimiento mientras pasa la imagen: 'ken_burns_mix', 'zoom_in_dramatic', 'pan_cinema', 'none'")
    bg_music: str = Field("doc_mystery", description="Música de fondo sin copyright: 'doc_mystery', 'warm_story', 'lofi_chill', 'dark_suspense', 'inspiring_science', 'custom', 'none'")
    bg_music_volume: float = Field(0.14, ge=0.0, le=0.55, description="Volumen de música de fondo (con auto-ducking bajo la voz)")
    custom_music_b64: Optional[str] = Field(None, description="Archivo de música personalizado opcional en base64")
    title: Optional[str] = Field(None, description="Título SEO del video")
    seo_description: Optional[str] = Field(None, description="Descripción SEO del video")
    hashtags: Optional[list[str]] = Field(None, description="Lista de hashtags/etiquetas del guion")
    pinned_comment: Optional[str] = Field(None, description="Comentario fijado sugerido")
    chapters: Optional[list[dict[str, Any]]] = Field(None, description="Lista de capítulos del guion")


class YouTubeVoicePreviewRequest(BaseModel):
    text: str = Field(
        "En las profundidades del océano Pacífico existe un misterio que ningún científico ha logrado explicar.",
        min_length=2,
        max_length=1500,
    )
    engine: str = Field("edge")
    voice: str = Field("es-VE-SebastianNeural")
    lang: Optional[str] = Field("es-mx")
    speed: float = Field(1.0, ge=0.5, le=2.0)
    sentence_pause: float = Field(0.25, ge=0.0, le=1.5)
    noise_scale: float = Field(0.667, ge=0.1, le=1.5)
    pitch_hz: int = Field(2, ge=-15, le=15)
    studio_mastering: bool = Field(True)
    voice_realism_profile: str = Field("podcast_natural", description="Perfil de realismo vocal: 'podcast_natural', 'warm_documentary' o 'clean_studio'")


class UpdateProjectVoiceRequest(BaseModel):
    engine: str = Field("edge")
    voice: str = Field("es-VE-SebastianNeural")
    lang: Optional[str] = Field("es-mx")
    speed: float = Field(1.0, ge=0.5, le=2.0)
    sentence_pause: float = Field(0.25, ge=0.0, le=1.5)
    noise_scale: float = Field(0.667, ge=0.1, le=1.5)
    pitch_hz: int = Field(2, ge=-15, le=15)
    studio_mastering: bool = Field(True)
    voice_realism_profile: str = Field("podcast_natural", description="Perfil de realismo vocal: 'podcast_natural', 'warm_documentary' o 'clean_studio'")


class UpdateProjectStyleRequest(BaseModel):
    style: str = Field("cinematic")
    custom_style_prompt: Optional[str] = Field(None)
    reference_image_b64: Optional[str] = Field(None)
    color_match_strength: float = Field(0.45, ge=0.0, le=1.0)


class SceneImageRequest(BaseModel):
    prompt: Optional[str] = Field(None, description="Prompt personalizado opcional para esta escena")
    color_match_strength: Optional[float] = Field(None, ge=0.0, le=1.0)
    variation: bool = Field(False, description="True para probar otra versión de la escena cambiando su semilla")
    only_if_missing: bool = Field(False, description="True para conservar intacta la imagen si ya existe en disco")
    auto_qc: bool = Field(True, description="Auditoría visual automática con Gemini Vision y autoreparación 1x si detecta texto basura o estilo roto")


class UpdateSceneTextRequest(BaseModel):
    text: str = Field(..., min_length=2, max_length=1200, description="Nuevo texto de narración para esta escena")
    refresh_prompt: bool = Field(True, description="Actualizar también el prompt visual sugerido para esta escena")


class UploadSceneImageRequest(BaseModel):
    image_b64: str = Field(..., description="Imagen subida manualmente en base64 para esta escena")


class GenerateThumbnailRequest(BaseModel):
    hook_text: Optional[str] = Field(None, max_length=60, description="Texto corto de 2 a 4 palabras para la miniatura")
    scene_index: Optional[int] = Field(None, description="Número de escena a usar como fondo (o automático)")


class GenerateAICoverRequest(BaseModel):
    hook_text: Optional[str] = Field(None, max_length=60, description="Texto viral corto de 2 a 5 palabras para la portada (o automático)")
    aspect_ratio: Optional[str] = Field(None, description="'16:9', '9:16' o None para usar el formato del proyecto")
    include_text: bool = Field(True, description="Si True, integra el texto viral directamente con Gemini Pro")
    custom_idea: Optional[str] = Field(None, max_length=400, description="Idea visual opcional adicional para la portada")
    variation: bool = Field(False, description="True para probar una propuesta visual alternativa")


class SettingsRequest(BaseModel):
    provider: Optional[str] = Field(None, description="Motor de imágenes: 'auto', 'gemini_pro', 'gemini', 'runware', 'together', 'fal', 'hf_dev', 'hf_fast', 'pollinations'")
    gemini_api_key: Optional[str] = Field(None, description="API Key gratuita de Google AI Studio")
    gemini_curl: Optional[str] = Field(None, description="Comando cURL (cmd / bash) completo de gemini.google.com")
    gemini_1psid: Optional[str] = Field(None, description="Cookie __Secure-1PSID de gemini.google.com")
    gemini_1psidts: Optional[str] = Field(None, description="Cookie __Secure-1PSIDTS de gemini.google.com")
    gemini_osid: Optional[str] = Field(None, description="Cookie OSID / __Secure-OSID o bloque Copy as cURL de gemini.google.com")
    gemini_sid: Optional[str] = Field(None, description="Cookie maestra SID de Google")
    gemini_ssid: Optional[str] = Field(None, description="Cookie maestra SSID de Google")
    gemini_authuser: Optional[int] = Field(None, ge=0, le=9, description="Índice de cuenta Google multilogin (/u/0/, /u/1/, /u/2/...)")
    runware_api_key: Optional[str] = Field(None, description="API Key de Runware.ai")
    together_api_key: Optional[str] = Field(None, description="API Key de Together AI")
    fal_api_key: Optional[str] = Field(None, description="API Key de Fal.ai")
    hf_token: Optional[str] = Field(None, description="Token gratuito de Hugging Face")
    allow_fallback: Optional[bool] = Field(None, description="Permitir respaldo Pollinations")


class RenderVideoRequest(BaseModel):
    burn_subtitles: bool = Field(True, description="Incrustar subtítulos en el video MP4")
    show_context_badges: bool = Field(True, description="Mostrar tarjetas documentales limpias de ubicación, año y cifras clave")
    transition: str = Field("crossfade", description="Tipo de transición: 'crossfade', 'zoom_through', 'whip_pan', 'film_flash', 'fade_black', 'fade_white', 'slide_left', 'none'")
    transition_duration: float = Field(0.5, ge=0.1, le=1.5, description="Duración de la transición en segundos")
    subtitle_style: str = Field("hormozi_yellow", description="Estilo de subtítulos dinámicos")
    camera_effect: str = Field("living_ai_motion", description="Efecto de cámara o micro-animación en cada escena")
    bg_music: str = Field("doc_mystery", description="Música de fondo sin copyright")
    bg_music_volume: float = Field(0.14, ge=0.0, le=0.55, description="Volumen de música de fondo")
    custom_music_b64: Optional[str] = Field(None, description="Música personalizada opcional en base64")
    fps: int = Field(60, ge=24, le=60, description="Fotogramas por segundo del video (30 o 60 FPS)")
    cinema_mastering: bool = Field(True, description="Acabado Cinema Mastering + Lienzo 2K + Enfoque Inteligente al Sujeto")
    show_progress_bar: bool = Field(True, description="Barra de progreso luminosa minimalista en el borde inferior para Shorts")
    enable_sfx: bool = Field(True, description="Efectos sonoros sutiles en transiciones, tarjetas e impactos")
    show_chapter_banners: bool = Field(True, description="Mostrar banners animados de capítulo en videos horizontales 16:9")
    include_end_screen: bool = Field(True, description="Agregar pantalla final limpia de 6s en videos 16:9")
    show_intro_hook: bool = Field(True, description="Mostrar gancho visual animado en los primeros 2.3 segundos")
    intro_hook_text: Optional[str] = Field(None, description="Texto corto opcional para el gancho visual inicial")
    normalize_scene_color: bool = Field(True, description="Igualar automáticamente exposición y balance tonal entre escenas")
    enable_parallax_25d: bool = Field(True, description="Efecto de profundidad Paralaje 2.5D en escenas 2D Stickman")
    enable_keyword_punch: bool = Field(True, description="Micro zoom-in sincronizado con palabras clave y cifras")
    show_watermark: bool = Field(True, description="Marca discreta del canal HistorIAndo en esquina segura")
    show_closing_cta: bool = Field(True, description="Micro-tarjeta de cierre no invasiva sincronizada con el final")
    auto_publish_package: bool = Field(True, description="Compilar paquete SEO y generar portada IA en segundo plano al terminar el render")


class YouTubeClientConfigRequest(BaseModel):
    client_secrets_json: Optional[str] = Field(None, description="Contenido JSON de OAuth 2.0 descargado de Google Cloud")
    client_id: Optional[str] = Field(None, description="Client ID OAuth 2.0")
    client_secret: Optional[str] = Field(None, description="Client Secret OAuth 2.0")


class YouTubeUploadRequest(BaseModel):
    title: str = Field(..., min_length=2, max_length=100, description="Título del video en YouTube")
    description: str = Field("", max_length=5000, description="Descripción y capítulos 00:00")
    tags: list[str] = Field(default_factory=list, description="Etiquetas para YouTube")
    category_id: str = Field("27", description="Categoría de YouTube (27=Educación, 28=Ciencia y Tec, 24=Entretenimiento)")
    privacy_status: str = Field("private", description="'public', 'unlisted' o 'private'")
    publish_at: Optional[str] = Field(None, description="Fecha/hora local o ISO-8601 para programar publicación")
    tz_offset_minutes: int = Field(0, description="Diferencia minutos UTC - local (JS getTimezoneOffset)")
    made_for_kids: bool = Field(False, description="Si el contenido está creado para niños")
    upload_thumbnail: bool = Field(True, description="Subir también la miniatura/portada HD si existe")


def _decode_b64_image(b64_str: str) -> bytes:
    if "," in b64_str:
        b64_str = b64_str.split(",", 1)[1]
    return base64.b64decode(b64_str)


@app.post("/api/style/analyze-image")
def analyze_style_image_endpoint(req: AnalyzeImageRequest):
    try:
        raw_bytes = _decode_b64_image(req.image_b64)
        return analyze_reference_image(raw_bytes)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"No se pudo analizar la imagen de referencia: {exc}") from exc


_VOICE_NATURAL_CALIBRATION: dict[str, dict[str, Any]] = {
    "es-VE-SebastianNeural": {
        "max_clean_pitch_hz": 0,       # Evita timbre metálico/robótico al subir +2/+3 Hz en voz ya brillante
        "min_clean_pitch_hz": -5,
        "juvenil_speed_boost_pct": 3,  # Mantiene la energía juvenil mediante cadencia ágil en vez de pitch artificial
        "base_rate_offset_pct": 1,
    },
    "es-CO-GonzaloNeural": {
        "max_clean_pitch_hz": 0,
        "min_clean_pitch_hz": -5,
        "juvenil_speed_boost_pct": 3,
        "base_rate_offset_pct": 1,
    },
    "es-AR-TomasNeural": {
        "max_clean_pitch_hz": 0,
        "min_clean_pitch_hz": -5,
        "juvenil_speed_boost_pct": 2,
        "base_rate_offset_pct": 1,
    },
    "es-ES-AlvaroNeural": {
        "max_clean_pitch_hz": 0,
        "min_clean_pitch_hz": -5,
        "juvenil_speed_boost_pct": 2,
        "base_rate_offset_pct": 1,
    },
    "es-MX-JorgeNeural": {
        "max_clean_pitch_hz": 1,
        "min_clean_pitch_hz": -6,
        "juvenil_speed_boost_pct": 2,
        "base_rate_offset_pct": 2,
    },
}


def _resolve_natural_edge_params(
    voice_id: str,
    speed: float,
    pitch_hz: int,
    studio_mastering: bool = True,
) -> tuple[int, int]:
    """Calibra velocidad y pitch efectivos en Edge Neural para evitar artefactos metálicos del vocoder.

    En voces brillantes como 'es-VE-SebastianNeural' (Sebastián), el modo 'Juvenil (+2 Hz)'
    se traduce en pitch natural (0 Hz) + cadencia ágil (+4% total), sonando joven y real sin
    timbre metálico ni formantes forzados.
    """
    raw_rate_pct = int(round((float(speed) - 1.0) * 100))
    raw_pitch = int(round(float(pitch_hz)))
    if not studio_mastering:
        return max(-25, min(25, raw_rate_pct + 2)), raw_pitch

    cal = _VOICE_NATURAL_CALIBRATION.get(
        voice_id,
        {
            "max_clean_pitch_hz": 1,
            "min_clean_pitch_hz": -6,
            "juvenil_speed_boost_pct": 2,
            "base_rate_offset_pct": 1,
        },
    )
    rate_pct = raw_rate_pct + int(cal["base_rate_offset_pct"])
    max_p = int(cal["max_clean_pitch_hz"])
    min_p = int(cal["min_clean_pitch_hz"])

    if raw_pitch > max_p:
        eff_pitch = max_p
        rate_pct += int(cal["juvenil_speed_boost_pct"])
    else:
        eff_pitch = max(min_p, raw_pitch)

    rate_pct = max(-25, min(25, rate_pct))
    return rate_pct, eff_pitch


def _insert_natural_clause_commas(text: str) -> str:
    """Inserta comas suaves de respiración antes de conectores conversacionales en frases largas
    (>= 13 palabras) cuando no existe puntuación previa en al menos 6 palabras.
    No agrega ni quita palabras para mantener 100% intacta la alineación de WordBoundary."""
    words = text.split()
    if len(words) < 13:
        return text

    connectors = {"pero", "aunque", "porque", "mientras"}
    out: list[str] = []
    words_since_punct = 0
    for i, w in enumerate(words):
        low = re.sub(r"[^\wáéíóúüñ]", "", w.lower())
        next_low = re.sub(r"[^\wáéíóúüñ]", "", words[i + 1].lower()) if i + 1 < len(words) else ""
        is_connector = (low in connectors) or (low == "así" and next_low == "que")
        if is_connector and i > 0 and words_since_punct >= 6:
            prev_w = out[-1]
            if not prev_w.endswith((",", ".", ";", ":", "?", "!", "…", "¿", "¡")):
                out[-1] = prev_w + ","
                words_since_punct = 0
        out.append(w)
        if w.endswith((",", ".", ";", ":", "?", "!", "…")):
            words_since_punct = 0
        else:
            words_since_punct += 1
    return " ".join(out)


_ROMAN_NUMERAL_MAP: dict[str, str] = {
    "I": "uno", "II": "dos", "III": "tres", "IV": "cuatro", "V": "cinco",
    "VI": "seis", "VII": "siete", "VIII": "ocho", "IX": "nueve", "X": "diez",
    "XI": "once", "XII": "doce", "XIII": "trece", "XIV": "catorce", "XV": "quince",
    "XVI": "dieciséis", "XVII": "diecisiete", "XVIII": "dieciocho", "XIX": "diecinueve",
    "XX": "veinte", "XXI": "veintiuno",
}

_ROMAN_CONTEXT_RE = re.compile(
    r"\b(siglo|siglos|cap[ií]tulo|rey|papa|carlos|felipe|luis|enrique|p[ií]o|juan\s+pablo)\s+(XXI|XX|XIX|XVIII|XVII|XVI|XV|XIV|XIII|XII|XI|X|IX|VIII|VII|VI|V|IV|III|II|I)\b",
    flags=re.IGNORECASE,
)


def _expand_roman_numerals_for_speech(text: str) -> str:
    def _repl(m: re.Match[str]) -> str:
        prefix = m.group(1)
        roman = m.group(2).upper()
        spoken = _ROMAN_NUMERAL_MAP.get(roman)
        return f"{prefix} {spoken}" if spoken else m.group(0)
    return _ROMAN_CONTEXT_RE.sub(_repl, text)


def enhance_spanish_prosody_for_youtube(text: str, for_local_onnx: bool = False, expressive_mode: bool = True) -> str:
    """Pre-procesa el guion en español únicamente para el motor TTS ('Test de Locución' fonético):
    expande siglas, unidades y números romanos sin alterar los subtítulos originales."""
    t = text.strip()
    if not t:
        return t
    # Normalizar comillas y guiones largos para que el motor haga inflexión natural
    t = re.sub(r"\s*—\s*", ", ", t)
    t = re.sub(r"\s*–\s*", ", ", t)
    # Reemplazar puntos suspensivos internos por coma suave (mantiene cadencia fluida sin cortes robóticos)
    t = re.sub(r"\.\.\.(?=\s+\S)", ", ", t)
    # Expansiones fonéticas naturales (#2 + #7 México/Náhuatl/Ciencia)
    t = _expand_roman_numerals_for_speech(t)
    t = re.sub(r"\ba\.\s*C\.(?=\s|$|[,;:!?])", "antes de Cristo", t)
    t = re.sub(r"\bd\.\s*C\.(?=\s|$|[,;:!?])", "después de Cristo", t)
    t = re.sub(r"\bkm³\b|km³", "kilómetros cúbicos", t, flags=re.IGNORECASE)
    t = re.sub(r"\bm³\b|m³", "metros cúbicos", t, flags=re.IGNORECASE)
    t = re.sub(r"\bcm²\b|cm²", "centímetros cuadrados", t, flags=re.IGNORECASE)
    t = re.sub(r"\bkm²\b|km²", "kilómetros cuadrados", t, flags=re.IGNORECASE)
    t = re.sub(r"\bm²\b|m²", "metros cuadrados", t, flags=re.IGNORECASE)
    t = re.sub(r"\bkm/h\b", "kilómetros por hora", t, flags=re.IGNORECASE)
    t = re.sub(r"\bm/s\b", "metros por segundo", t, flags=re.IGNORECASE)
    t = re.sub(r"[μµ]m\b", "micrómetros", t)
    t = re.sub(r"°\s*F\b", " grados Fahrenheit", t)
    t = re.sub(r"°\s*C\b", " grados centígrados", t)
    t = re.sub(r"\bdBA?\b", "decibelios", t)
    t = re.sub(r"\bpH\b", "pe hache", t)
    t = re.sub(r"\bCO[2₂]\b", "ce o dos", t)
    t = re.sub(r"\bH2O\b", "hache dos o", t)
    t = re.sub(r"\bADN\b", "a de ene", t)
    t = re.sub(r"\bCDMX\b", "Ciudad de México", t)
    t = re.sub(r"\bEE\.?\s*UU\.?(?=\s|$|[.,;:!?])", "Estados Unidos", t)
    t = re.sub(r"\bCONAGUA\b", "Conagua", t)
    t = re.sub(r"\bINEGI\b", "Inegi", t)
    t = re.sub(r"\bUNESCO\b", "Unesco", t)
    t = re.sub(r"\bCINVESTAV\b", "Cinvestav", t)
    t = re.sub(r"\bLiDAR\b|\bLIDAR\b", "Láidar", t)
    t = re.sub(r"\bOMS\b", "O Eme Ese", t)
    t = re.sub(r"\bIPN\b", "I Pe Ene", t)
    t = re.sub(r"\bINAH\b", "Ina", t)
    t = re.sub(r"\bUNAM\b", "Unam", t)
    t = re.sub(r"\bNASA\b", "Nasa", t)
    # Pronunciación mexicana natural de términos náhuatl (1 palabra -> 1 palabra: 0 deriva en word_timings)
    t = re.sub(r"\bXochimilco\b", "Sochimilco", t)
    t = re.sub(r"\bMexicas\b", "Meshicas", t)
    t = re.sub(r"\bMexica\b", "Meshica", t)
    t = re.sub(r"\bmexicas\b", "meshicas", t)
    t = re.sub(r"\bmexica\b", "meshica", t)
    t = re.sub(r"\bTlaxcala\b", "Tlascala", t)
    t = re.sub(r"\bXcaret\b", "Shcaret", t)
    t = re.sub(r"\bIztaccíhuatl\b", "Istacsíhuatl", t)
    t = re.sub(r"(\d+)\s*%", r"\1 por ciento", t)
    t = re.sub(r"\bSr\.\s*", "Señor ", t)
    t = re.sub(r"\bSra\.\s*", "Señora ", t)
    t = re.sub(r"\bDr\.\s*", "Doctor ", t)
    t = re.sub(r"\bDra\.\s*", "Doctora ", t)

    if expressive_mode:
        # Pausas respiratorias naturales en conectores y transiciones narrativas
        t = re.sub(
            r"\b(Sin embargo|Por ejemplo|No obstante|En realidad|De hecho|Por eso|Además|Por lo tanto|En consecuencia)\s+(?!,)",
            r"\1, ",
            t,
            flags=re.IGNORECASE,
        )
        # Inflexión de atención suave (coma natural en vez de '...' robótico)
        t = re.sub(
            r"\b(Observa|Fíjate|Increíblemente|Sorprendentemente|Mira cómo|Presta atención a|Nota cómo)\s+(?!:|,|\.)",
            r"\1, ",
            t,
            flags=re.IGNORECASE,
        )
        # Micro-pausas orgánicas antes de giros narrativos (cero palabras añadidas -> 0 deriva de word_timings)
        t = re.sub(
            r"(?<=[a-záéíóúüñ0-9])\s+(?=(?:lo curioso es que|el resultado|justo antes|lo más sorprendente)\b)",
            ", ",
            t,
            flags=re.IGNORECASE,
        )
        # Separación respiratoria en enumeraciones de tiempos y partes
        t = re.sub(r"\b(Tiempo uno|Tiempo dos|Tiempo tres|Tiempo cuatro):?\s*", r"¡\1!, ", t, flags=re.IGNORECASE)
        t = re.sub(r"\b(Primer tiempo|Segundo tiempo|Tercer tiempo|Cuarto tiempo):?\s*", r"¡\1!, ", t, flags=re.IGNORECASE)
        # Pausas respiratorias orgánicas en cláusulas largas sin alterar el conteo de palabras
        t = _insert_natural_clause_commas(t)

    if for_local_onnx:
        # En Kokoro y Piper (espeak-ng), micro-pausa adicional en conectores
        t = re.sub(
            r"\b(Sin embargo|Por ejemplo|No obstante|En realidad|De hecho|Por eso|Además)\s+(?!,)",
            r"\1, ",
            t,
        )
    t = re.sub(r",\s*,+", ", ", t)
    return re.sub(r"\s{2,}", " ", t).strip()


def apply_studio_voice_mastering(
    samples: np.ndarray,
    sr: int = 24000,
    return_trim_offset: bool = False,
    voice_id: str = "",
    realism_profile: str = "podcast_natural",
) -> Any:
    """Cadena única y calibrada de masterización vocal tipo cabina de podcast ('Shure SM7B'):
    1. Recorta silencios muertos al inicio/final (conservando 38ms de aire natural).
    2. Nivelación suave RMS/pico para que el compresor actúe de forma musical y uniforme.
    3. Única pasada Spotify Pedalboard (sin doble EQ FFT ni saturación tanh artificial).
    4. Micro-fades suaves de 14ms / 24ms para empalmes sin chasquidos."""
    if samples is None or len(samples) < 400:
        return (samples, 0.0) if return_trim_offset else samples
    arr = np.asarray(samples, dtype=np.float32)
    if arr.ndim > 1:
        arr = arr.mean(axis=1)
    arr = np.nan_to_num(arr, nan=0.0, posinf=0.0, neginf=0.0).astype(np.float32)

    # 1. Recorte de silencio muerto en extremos (conservando 38ms de aire natural)
    trim_start_sec = 0.0
    abs_arr = np.abs(arr)
    active_idx = np.where(abs_arr > 0.0032)[0]
    if len(active_idx) > 100:
        pad = int(sr * 0.038)
        start_i = max(0, int(active_idx[0]) - pad)
        end_i = min(len(arr), int(active_idx[-1]) + pad)
        trim_start_sec = float(start_i) / float(max(1, sr))
        arr = arr[start_i:end_i]

    n = len(arr)
    if n < 400:
        return (arr, trim_start_sec) if return_trim_offset else arr

    # 2. Pre-nivelación RMS suave (sin distorsión armónica tanh)
    processed = arr.copy()
    rms = float(np.sqrt(np.mean(processed ** 2)))
    if rms > 1e-5:
        gain_rms = float(np.clip(0.14 / rms, 0.55, 2.2))
        processed = processed * gain_rms
    peak_pre = float(np.max(np.abs(processed)))
    if peak_pre > 0.85:
        processed = processed * (0.85 / peak_pre)

    # 3. Única cadena de estudio calibrada con Spotify Pedalboard (C++ / JUCE)
    try:
        from studio.audio_mastering import master_audio_samples
        processed = master_audio_samples(
            processed,
            sample_rate=sr,
            profile=realism_profile,
            voice_id=voice_id,
        )
    except Exception:
        peak_fb = float(np.max(np.abs(processed)))
        if peak_fb > 1e-5:
            processed = (processed / peak_fb) * 0.88

    # 4. Micro-fades suaves (14ms entrada, 24ms salida) tras el procesamiento
    n_out = len(processed)
    fade_in = min(int(sr * 0.014), n_out // 4)
    fade_out = min(int(sr * 0.024), n_out // 4)
    if fade_in > 8:
        processed[:fade_in] *= np.linspace(0.0, 1.0, fade_in, dtype=np.float32)
    if fade_out > 8:
        processed[-fade_out:] *= np.linspace(1.0, 0.0, fade_out, dtype=np.float32)

    return (processed.astype(np.float32), trim_start_sec) if return_trim_offset else processed.astype(np.float32)


def _align_original_tokens_with_word_boundaries(
    original_text: str,
    raw_boundaries: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Empareja los tokens originales del guion (conservando ¿?, ¡!, comas, tildes, siglas y símbolos)
    con las marcas de tiempo exactas emitidas por WordBoundary de Edge Neural, incluso cuando el TTS
    expande un token en varias palabras (ej. 'CDMX' -> 'Ciudad de México', 'km/h' -> 'kilómetros por hora')."""
    orig_tokens = [tok for tok in (original_text or "").strip().split() if tok]
    if not orig_tokens or not raw_boundaries:
        return []

    def _norm(s: str) -> str:
        return re.sub(r"[^\wáéíóúüñÁÉÍÓÚÜÑ0-9]", "", s).lower()

    _MULTI_WORD_EXPANSIONS: dict[str, list[str]] = {
        "cdmx": ["ciudad", "de", "mexico"],
        "km2": ["kilometros", "cuadrados"],
        "km²": ["kilometros", "cuadrados"],
        "km3": ["kilometros", "cubicos"],
        "km³": ["kilometros", "cubicos"],
        "m2": ["metros", "cuadrados"],
        "m²": ["metros", "cuadrados"],
        "m3": ["metros", "cubicos"],
        "m³": ["metros", "cubicos"],
        "cm2": ["centimetros", "cuadrados"],
        "cm²": ["centimetros", "cuadrados"],
        "kmh": ["kilometros", "por", "hora"],
        "ms": ["metros", "por", "segundo"],
        "eeuu": ["estados", "unidos"],
        "adn": ["a", "de", "ene"],
        "co2": ["ce", "o", "dos"],
        "h2o": ["hache", "dos", "o"],
        "ph": ["pe", "hache"],
        "c": ["grados", "centigrados"],
        "f": ["grados", "fahrenheit"],
        "oms": ["o", "eme", "ese"],
        "ipn": ["i", "pe", "ene"],
        "ac": ["antes", "de", "cristo"],
        "dc": ["despues", "de", "cristo"],
        "inah": ["ina"],
        "unam": ["unam"],
        "nasa": ["nasa"],
    }

    def _strip_accents(s: str) -> str:
        return (
            s.replace("á", "a").replace("é", "e").replace("í", "i")
            .replace("ó", "o").replace("ú", "u").replace("ü", "u")
        )

    aligned: list[dict[str, Any]] = []
    b_idx = 0
    n_b = len(raw_boundaries)

    for t_pos, tok in enumerate(orig_tokens):
        norm_tok = _norm(tok)
        tok_low_clean = _strip_accents(tok.lower().strip(".,;:!?¿¡()\"'"))
        if b_idx >= n_b:
            last_end = aligned[-1]["end"] if aligned else 0.0
            aligned.append({"word": tok, "start": last_end, "end": last_end + 0.12})
            continue

        # Detectar si el token actual tiene expansión multi-palabra conocida (o es romano / % / °C)
        is_multi = (
            ("%" in tok)
            or ("°" in tok)
            or ("²" in tok)
            or ("/" in tok)
            or (norm_tok in _MULTI_WORD_EXPANSIONS)
            or (tok.strip(".,;:!?¿¡").upper() in _ROMAN_NUMERAL_MAP and len(tok.strip(".,;:!?¿¡")) >= 1)
        )

        matched_i = None
        if not is_multi:
            for look in range(b_idx, min(n_b, b_idx + 4)):
                nb = _norm(str(raw_boundaries[look].get("text", "")))
                if nb and norm_tok and (nb == norm_tok or norm_tok.startswith(nb) or nb.startswith(norm_tok)):
                    matched_i = look
                    break
        if matched_i is None:
            matched_i = b_idx

        start_s = float(raw_boundaries[matched_i]["start"])
        end_s = float(raw_boundaries[matched_i]["end"])
        consumed_end_i = matched_i

        # Si el token se expandió a varias palabras en TTS, buscar dónde empieza el SIGUIENTE token original
        if is_multi and t_pos + 1 < len(orig_tokens):
            next_norm = _norm(orig_tokens[t_pos + 1])
            next_found_i = None
            for look in range(matched_i + 1, min(n_b, matched_i + 7)):
                nb = _norm(str(raw_boundaries[look].get("text", "")))
                if nb and next_norm and (nb == next_norm or next_norm.startswith(nb) or nb.startswith(next_norm)):
                    next_found_i = look
                    break
            if next_found_i is not None and next_found_i > matched_i:
                consumed_end_i = next_found_i - 1
                end_s = float(raw_boundaries[consumed_end_i]["end"])
        elif "%" in tok and matched_i + 2 < n_b:
            next1 = _norm(str(raw_boundaries[matched_i + 1].get("text", "")))
            next2 = _norm(str(raw_boundaries[matched_i + 2].get("text", "")))
            if next1 == "por" and next2.startswith("cient"):
                consumed_end_i = matched_i + 2
                end_s = float(raw_boundaries[consumed_end_i]["end"])
        elif tok_low_clean in _MULTI_WORD_EXPANSIONS:
            exp_len = len(_MULTI_WORD_EXPANSIONS[tok_low_clean])
            consumed_end_i = min(n_b - 1, matched_i + exp_len - 1)
            end_s = float(raw_boundaries[consumed_end_i]["end"])

        aligned.append({"word": tok, "start": round(start_s, 4), "end": round(max(start_s + 0.04, end_s), 4)})
        b_idx = consumed_end_i + 1

    return aligned


def _synthesize_with_edge_neural(
    text: str,
    voice_id: str,
    speed: float = 1.0,
    pitch_hz: int = 2,
    volume: str = "+10%",
    return_word_timings: bool = False,
    studio_mastering: bool = True,
) -> Any:
    """Sintetiza voz ultra-natural y expresiva con Microsoft Edge Neural HD y captura WordBoundary exactos."""
    import asyncio
    import inspect
    import edge_tts

    target_voice = voice_id if voice_id in EDGE_NEURAL_VOICE_CATALOG else "es-VE-SebastianNeural"
    rate_pct, pitch_val = _resolve_natural_edge_params(
        voice_id=target_voice,
        speed=speed,
        pitch_hz=pitch_hz,
        studio_mastering=studio_mastering,
    )
    rate_str = f"{rate_pct:+d}%"
    pitch_str = f"{pitch_val:+d}Hz"

    clean_text = enhance_spanish_prosody_for_youtube(text, for_local_onnx=False, expressive_mode=True)
    supports_boundary = "boundary" in inspect.signature(edge_tts.Communicate.__init__).parameters

    async def _run_edge() -> tuple[bytes, list[dict[str, Any]]]:
        last_err: Optional[Exception] = None
        for attempt in range(1, 6):
            try:
                comm_kwargs: dict[str, Any] = {
                    "rate": rate_str,
                    "pitch": pitch_str,
                    "volume": volume,
                }
                if supports_boundary:
                    comm_kwargs["boundary"] = "WordBoundary"
                comm = edge_tts.Communicate(clean_text, target_voice, **comm_kwargs)
                audio_buf = bytearray()
                boundaries: list[dict[str, Any]] = []
                async for chunk in comm.stream():
                    ctype = chunk.get("type")
                    if ctype == "audio":
                        audio_buf.extend(chunk["data"])
                    elif ctype == "WordBoundary":
                        off_s = float(chunk.get("offset", 0)) / 1e7
                        dur_s = float(chunk.get("duration", 0)) / 1e7
                        boundaries.append(
                            {
                                "text": str(chunk.get("text", "")),
                                "start": off_s,
                                "end": off_s + max(0.03, dur_s),
                            }
                        )
                if audio_buf:
                    return bytes(audio_buf), boundaries
            except Exception as exc:
                last_err = exc
            await asyncio.sleep(0.45 * attempt)
        if last_err is not None:
            raise last_err
        return b"", []

    box: list[Optional[bytes]] = [None]
    bounds_box: list[list[dict[str, Any]]] = [[]]
    err_box: list[Optional[Exception]] = [None]

    def _thread_target():
        try:
            audio_b, b_list = asyncio.run(_run_edge())
            box[0] = audio_b
            bounds_box[0] = b_list
        except Exception as e:
            err_box[0] = e

    import threading

    t = threading.Thread(target=_thread_target, daemon=True)
    t.start()
    t.join(timeout=60)
    if err_box[0] is not None:
        raise RuntimeError(f"Error en Edge Neural HD: {err_box[0]}")
    if not box[0]:
        raise RuntimeError("Edge Neural HD no devolvió audio.")

    samples, sr = sf.read(io.BytesIO(box[0]), dtype="float32")
    if samples.ndim > 1:
        samples = samples.mean(axis=1)
    out_samples = samples.astype(np.float32)
    if return_word_timings:
        aligned_words = _align_original_tokens_with_word_boundaries(text, bounds_box[0])
        return out_samples, int(sr), aligned_words
    return out_samples, int(sr)


def _synthesize_segment_with_word_timings(
    text: str,
    engine: str = "edge",
    voice_id: str = "es-VE-SebastianNeural",
    lang: Optional[str] = None,
    speed: float = 1.0,
    sentence_pause: float = 0.15,
    noise_scale: float = 0.667,
    pitch_hz: int = 2,
    studio_mastering: bool = True,
    realism_profile: str = "podcast_natural",
) -> tuple[np.ndarray, int, list[dict[str, Any]]]:
    """Sintetiza un segmento de escena devolviendo (samples, sample_rate, word_timings_relativos_al_audio)."""
    if engine == "edge":
        try:
            samples, sr, word_timings = _synthesize_with_edge_neural(
                text=text,
                voice_id=voice_id,
                speed=speed,
                pitch_hz=pitch_hz,
                return_word_timings=True,
                studio_mastering=studio_mastering,
            )
            trim_sec = 0.0
            if studio_mastering:
                samples, trim_sec = apply_studio_voice_mastering(
                    samples,
                    sr,
                    return_trim_offset=True,
                    voice_id=voice_id,
                    realism_profile=realism_profile,
                )
            dur_after = len(samples) / float(max(1, sr))
            adjusted: list[dict[str, Any]] = []
            for wt in word_timings:
                st = max(0.0, float(wt["start"]) - trim_sec)
                en = min(dur_after, max(st + 0.035, float(wt["end"]) - trim_sec))
                adjusted.append({"word": wt["word"], "start": round(st, 4), "end": round(en, 4)})
            return samples, sr, adjusted
        except Exception as exc:
            print(f"Aviso: fallo temporal en Edge Neural HD ({exc}), usando Kokoro local como respaldo...")
            engine = "kokoro"
            if voice_id not in KOKORO_VOICE_CATALOG:
                voice_id = "es_m_mateo"

    samples, sr = _synthesize_segment_samples(
        text=text,
        engine=engine,
        voice_id=voice_id,
        lang=lang,
        speed=speed,
        sentence_pause=sentence_pause,
        noise_scale=noise_scale,
        pitch_hz=pitch_hz,
        studio_mastering=studio_mastering,
        realism_profile=realism_profile,
    )
    return samples, sr, []


def _synthesize_segment_samples(
    text: str,
    engine: str = "edge",
    voice_id: str = "es-VE-SebastianNeural",
    lang: Optional[str] = None,
    speed: float = 1.0,
    sentence_pause: float = 0.15,
    noise_scale: float = 0.667,
    pitch_hz: int = 2,
    studio_mastering: bool = True,
    realism_profile: str = "podcast_natural",
) -> tuple[np.ndarray, int]:
    if engine == "edge":
        try:
            samples, sr = _synthesize_with_edge_neural(
                text=text,
                voice_id=voice_id,
                speed=speed,
                pitch_hz=pitch_hz,
                studio_mastering=studio_mastering,
            )
            if studio_mastering:
                samples = apply_studio_voice_mastering(
                    samples,
                    sr,
                    voice_id=voice_id,
                    realism_profile=realism_profile,
                )
            return samples, sr
        except Exception as exc:
            print(f"Aviso: fallo temporal en Edge Neural HD ({exc}), usando Kokoro local como respaldo...")
            engine = "kokoro"
            if voice_id not in KOKORO_VOICE_CATALOG:
                voice_id = "es_m_mateo"

    if engine == "kokoro":
        kokoro = engines.get_kokoro()
        raw_lang = lang or KOKORO_VOICE_CATALOG.get(voice_id, {}).get("lang", "es-mx")
        prosody_text = enhance_spanish_prosody_for_youtube(text, for_local_onnx=True) if studio_mastering else text
        norm_text, espeak_lang = resolve_kokoro_lang_and_text(prosody_text, raw_lang)
        voice_style = engines.resolve_kokoro_voice_style(voice_id)
        chunks = split_text_into_chunks(norm_text, max_chars=340)
        parts: list[np.ndarray] = []
        sr = 24000
        for idx, ch in enumerate(chunks):
            samples, sr = kokoro.create(
                ch,
                voice=voice_style,
                speed=speed,
                lang=espeak_lang,
                trim=True,
                sentence_pause=sentence_pause,
            )
            if len(samples) > 0:
                if studio_mastering:
                    samples = apply_studio_voice_mastering(
                        samples,
                        sr,
                        voice_id=voice_id,
                        realism_profile=realism_profile,
                    )
                parts.append(samples)
                if idx < len(chunks) - 1 and sentence_pause > 0:
                    parts.append(np.zeros(int(sr * sentence_pause), dtype=np.float32))
        merged = np.concatenate(parts) if parts else np.zeros(2400, dtype=np.float32)
        return merged, sr

    elif engine == "piper":
        pvoice = engines.get_piper(voice_id)
        prosody_text = enhance_spanish_prosody_for_youtube(text, for_local_onnx=True) if studio_mastering else text
        syn_cfg = SynthesisConfig(length_scale=1.0 / max(speed, 0.25), noise_scale=noise_scale)
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wav_file:
            pvoice.synthesize_wav(prosody_text, wav_file, syn_config=syn_cfg)
        buf.seek(0)
        samples, sr = sf.read(buf, dtype="float32")
        if studio_mastering:
            samples = apply_studio_voice_mastering(
                samples,
                int(sr),
                voice_id=voice_id,
                realism_profile=realism_profile,
            )
        return samples, int(sr)
    else:
        raise HTTPException(status_code=400, detail="Motor inválido.")


@app.post("/api/youtube/voice-preview")
def preview_youtube_voice_endpoint(req: YouTubeVoicePreviewRequest):
    """Permite escuchar en 1 clic cómo suena la voz elegida en el Creador de Videos de YouTube."""
    try:
        samples, sr = _synthesize_segment_samples(
            text=req.text,
            engine=req.engine,
            voice_id=req.voice,
            lang=req.lang,
            speed=req.speed,
            sentence_pause=req.sentence_pause,
            noise_scale=req.noise_scale,
            pitch_hz=req.pitch_hz,
            studio_mastering=req.studio_mastering,
            realism_profile=req.voice_realism_profile,
        )
        buf = io.BytesIO()
        sf.write(buf, samples, sr, format="WAV", subtype="PCM_16")
        return Response(content=buf.getvalue(), media_type="audio/wav")
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Error en vista previa de voz: {exc}") from exc


@app.get("/api/youtube/music-preview")
def preview_youtube_music_endpoint(style: str = "doc_mystery"):
    """Permite escuchar una muestra de 16 segundos de cualquiera de las pistas de música sin copyright integradas."""
    try:
        sr = 24000
        samples = video_pipeline.generate_royalty_free_music(style=style, duration_sec=16.0, sr=sr)
        buf = io.BytesIO()
        sf.write(buf, samples, sr, format="WAV", subtype="PCM_16")
        return Response(content=buf.getvalue(), media_type="audio/wav")
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Error generando vista previa de música: {exc}") from exc


_MUSIC_MOOD_LABELS: dict[str, str] = {
    "misterio_mexico": "🇲🇽 Misterio México",
    "ciencia_dinamica": "🧬 Ciencia Dinámica",
    "historia_epica": "📜 Historia Épica",
    "storytelling_calido": "🌅 Storytelling Cálido",
    "suspenso": "🌑 Suspenso / Tensión",
}


class MusicLibraryUploadRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=80)
    mood: str = Field("misterio_mexico")
    filename: str = Field("pista.mp3", max_length=140)
    audio_b64: str = Field(..., min_length=16)


def _read_music_library_index() -> list[dict[str, Any]]:
    try:
        if MUSIC_LIBRARY_INDEX.exists():
            data = json.loads(MUSIC_LIBRARY_INDEX.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return [item for item in data if isinstance(item, dict) and item.get("id")]
    except Exception:
        pass
    return []


def _write_music_library_index(items: list[dict[str, Any]]) -> None:
    MUSIC_LIBRARY_DIR.mkdir(parents=True, exist_ok=True)
    MUSIC_LIBRARY_INDEX.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")


def _detect_script_music_mood(scenes: Optional[list[dict[str, Any]]]) -> tuple[str, str]:
    """Analiza automáticamente la emoción del guion para elegir la mejor música de la biblioteca local
    o del sintetizador integrado: devuelve (mood_biblioteca, estilo_integrado)."""
    text = " ".join(str(s.get("text") or "") for s in (scenes or [])).lower()
    if not text.strip():
        return "misterio_mexico", "doc_mystery"

    scores: dict[str, tuple[int, str]] = {
        "suspenso": (
            sum(len(re.findall(p, text)) for p in (r"\bmisteri", r"\bpeligr", r"\bocult", r"\bsecret", r"\bdesaparec", r"\bmort", r"\bvenen", r"\bsilenci", r"\boscuro")),
            "dark_suspense",
        ),
        "ciencia_dinamica": (
            sum(len(re.findall(p, text)) for p in (r"\bcerebr", r"\bcoraz[oó]n", r"\bneurona", r"\bc[eé]lul", r"\b[aá]tom", r"\bf[ií]sic", r"\bqu[ií]mic", r"\bciencia", r"\badn\b", r"\bluz\b", r"\bespaci", r"\bgalax")),
            "inspiring_science",
        ),
        "historia_epica": (
            sum(len(re.findall(p, text)) for p in (r"\bimperi", r"\bguerra", r"\bconquist", r"\bsiglo", r"\btenochtitl", r"\bmexic", r"\bpir[aá]mid", r"\bmonument", r"\bhistoria", r"\bdique", r"\bingeni")),
            "doc_mystery",
        ),
        "storytelling_calido": (
            sum(len(re.findall(p, text)) for p in (r"\bcotid", r"\bcocina", r"\bmiel", r"\bmariposa", r"\b[aá]rbol", r"\bflor", r"\bm[uú]sic", r"\bcanci[oó]n", r"\baliment", r"\bcacao", r"\bdormir")),
            "warm_story",
        ),
    }
    best_mood = "misterio_mexico"
    best_style = "doc_mystery"
    best_score = 0
    for mood_k, (sc_val, style_k) in scores.items():
        if sc_val > best_score:
            best_score = sc_val
            best_mood = mood_k
            best_style = style_k
    return best_mood, best_style


def _resolve_music_selection(
    bg_music: str,
    fallback_custom_path: Optional[Path],
    scenes: Optional[list[dict[str, Any]]] = None,
) -> tuple[str, Optional[Path]]:
    val = (bg_music or "auto").strip()
    if val == "auto":
        lib_mood, builtin_style = _detect_script_music_mood(scenes)
        for item in _read_music_library_index():
            if str(item.get("mood") or "") == lib_mood:
                fpath = MUSIC_LIBRARY_DIR / str(item.get("filename") or "")
                if fpath.exists() and fpath.stat().st_size > 1024:
                    return "custom", fpath
        return builtin_style, None
    if val.startswith("lib:"):
        track_id = val[4:].strip()
        for item in _read_music_library_index():
            if item.get("id") == track_id:
                fpath = MUSIC_LIBRARY_DIR / str(item.get("filename") or "")
                if fpath.exists() and fpath.stat().st_size > 1024:
                    return "custom", fpath
        return "doc_mystery", None
    return val, fallback_custom_path


@app.get("/api/music-library")
def list_music_library_endpoint():
    """Lista las pistas de música reales guardadas en la biblioteca local del usuario."""
    tracks = []
    for item in _read_music_library_index():
        fname = str(item.get("filename") or "")
        fpath = MUSIC_LIBRARY_DIR / fname
        if not fname or not fpath.exists():
            continue
        mood_k = str(item.get("mood") or "misterio_mexico")
        tracks.append({
            "id": item["id"],
            "name": str(item.get("name") or fname),
            "mood": mood_k,
            "mood_label": _MUSIC_MOOD_LABELS.get(mood_k, mood_k),
            "size_kb": max(1, int(round(fpath.stat().st_size / 1024.0))),
            "url": f"/api/music-library/{item['id']}/file",
        })
    return {"tracks": tracks, "moods": _MUSIC_MOOD_LABELS}


@app.post("/api/music-library/upload")
def upload_music_library_track_endpoint(req: MusicLibraryUploadRequest):
    """Guarda una pista MP3/WAV/M4A/OGG en la biblioteca local reutilizable."""
    raw_bytes = _decode_b64_image(req.audio_b64)
    if len(raw_bytes) < 512:
        raise HTTPException(status_code=400, detail="El archivo de audio está vacío o es inválido.")
    if len(raw_bytes) > 25 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="La pista supera el límite de 25 MB.")

    ext = Path(req.filename or "pista.mp3").suffix.lower()
    if ext not in (".mp3", ".wav", ".m4a", ".ogg", ".flac", ".aac"):
        ext = ".mp3"
    track_id = f"trk_{int(time.time())}_{uuid.uuid4().hex[:6]}"
    safe_filename = f"{track_id}{ext}"
    MUSIC_LIBRARY_DIR.mkdir(parents=True, exist_ok=True)
    (MUSIC_LIBRARY_DIR / safe_filename).write_bytes(raw_bytes)

    mood_k = req.mood if req.mood in _MUSIC_MOOD_LABELS else "misterio_mexico"
    items = _read_music_library_index()
    entry = {
        "id": track_id,
        "name": req.name.strip()[:80],
        "mood": mood_k,
        "filename": safe_filename,
        "created_at": int(time.time()),
    }
    items.append(entry)
    _write_music_library_index(items)
    return {
        "track": {
            **entry,
            "mood_label": _MUSIC_MOOD_LABELS[mood_k],
            "size_kb": max(1, int(round(len(raw_bytes) / 1024.0))),
            "url": f"/api/music-library/{track_id}/file",
        }
    }


@app.get("/api/music-library/{track_id}/file")
def get_music_library_file_endpoint(track_id: str):
    for item in _read_music_library_index():
        if item.get("id") == track_id:
            fpath = MUSIC_LIBRARY_DIR / str(item.get("filename") or "")
            if fpath.exists():
                return FileResponse(path=fpath)
    raise HTTPException(status_code=404, detail="Pista no encontrada.")


@app.delete("/api/music-library/{track_id}")
def delete_music_library_track_endpoint(track_id: str):
    items = _read_music_library_index()
    kept = []
    removed = False
    for item in items:
        if item.get("id") == track_id:
            fpath = MUSIC_LIBRARY_DIR / str(item.get("filename") or "")
            try:
                fpath.unlink(missing_ok=True)
            except Exception:
                pass
            removed = True
        else:
            kept.append(item)
    if not removed:
        raise HTTPException(status_code=404, detail="Pista no encontrada.")
    _write_music_library_index(kept)
    return {"status": "deleted", "id": track_id}


def _build_scene_audio_with_natural_gaps(
    samples: np.ndarray,
    sample_rate: int,
    pre_pause_s: float,
    post_pause_s: float,
    sc_role: str,
    sc_index: int,
    total_scenes: int,
    studio_mastering: bool = True,
    realism_profile: str = "podcast_natural",
) -> np.ndarray:
    """Empalma una escena preservando EXACTAMENTE los largos de pre_pause y post_pause
    (para que los word_timings queden clavados al milisegundo), reemplazando los ceros digitales
    muertos por piso de sala de cabina y respiraciones sutiles orgánicas."""
    prof = (realism_profile or "podcast_natural").strip().lower()
    use_organic_room = bool(studio_mastering and prof != "clean_studio")
    parts_sc: list[np.ndarray] = []

    if use_organic_room:
        from studio.audio_mastering import generate_studio_room_tone, generate_subtle_human_breath

    if pre_pause_s > 0.01:
        n_pre = int(sample_rate * pre_pause_s)
        if use_organic_room and n_pre > 0:
            gap_pre = generate_studio_room_tone(n_pre, sample_rate=sample_rate, seed=sc_index * 31 + 3)
            if sc_role == "twist" and pre_pause_s >= 0.19:
                breath = generate_subtle_human_breath(
                    sample_rate=sample_rate,
                    duration_sec=0.15,
                    amp=0.0095,
                    seed=sc_index * 97 + 13,
                )
                b_len = min(len(breath), max(0, n_pre - int(sample_rate * 0.025)))
                if b_len > 64:
                    end_pos = n_pre - int(sample_rate * 0.018)
                    start_pos = max(0, end_pos - b_len)
                    gap_pre[start_pos : start_pos + b_len] += breath[:b_len]
            parts_sc.append(gap_pre)
        else:
            parts_sc.append(np.zeros(n_pre, dtype=np.float32))

    voice_arr = np.asarray(samples, dtype=np.float32)
    if studio_mastering:
        try:
            from studio.audio_mastering import level_scene_voice_rms
            voice_arr = level_scene_voice_rms(voice_arr)
        except Exception:
            pass
    parts_sc.append(voice_arr)

    n_post = int(sample_rate * post_pause_s)
    if n_post > 0:
        if use_organic_room:
            gap_post = generate_studio_room_tone(n_post, sample_rate=sample_rate, seed=sc_index * 53 + 7)
            if post_pause_s >= 0.18 and sc_index < total_scenes and (sc_index % 3 == 1):
                breath = generate_subtle_human_breath(
                    sample_rate=sample_rate,
                    duration_sec=0.145,
                    amp=0.0085,
                    seed=sc_index * 97 + 29,
                )
                b_len = min(len(breath), max(0, n_post - int(sample_rate * 0.03)))
                if b_len > 64:
                    end_pos = n_post - int(sample_rate * 0.015)
                    start_pos = max(0, end_pos - b_len)
                    gap_post[start_pos : start_pos + b_len] += breath[:b_len]
            parts_sc.append(gap_post)
        else:
            parts_sc.append(np.zeros(n_post, dtype=np.float32))

    return np.concatenate(parts_sc)


def _compute_scene_dynamic_prosody(
    idx: int,
    total_scenes: int,
    sc_text: str,
    base_speed: float,
    base_pitch_hz: int,
    base_pause: float,
    dynamic_enabled: bool = True,
) -> tuple[float, int, float, float, str]:
    """Calcula ajustes dinámicos de velocidad, tono y silencios narrativos según el rol dramático
    y la estructura de cada frase (evita monotonía robótica en las escenas intermedias):
    - Escena 1 (Hook 0-3s): ataque ágil (+5% velocidad) y cero retraso inicial.
    - Escena de Giro / Revelación: pausa dramática previa (0.26s) y voz con más peso (-4% velocidad, -1 Hz).
    - Escenas de Desarrollo (body): micro-variación orgánica según pregunta, dato/exclamación y longitud.
    - Escena Final (Cierre / Loop): cadencia fluida (+3% velocidad) y cierre corto (0.12s)."""
    if not dynamic_enabled or total_scenes < 2:
        return base_speed, base_pitch_hz, 0.0, max(0.18, base_pause), "body"

    raw = (sc_text or "").strip()
    low = raw.lower()
    is_twist_cue = bool(
        idx >= 3
        and re.match(
            r"^(sin embargo|pero lo m[aá]s|el verdadero|lo sorprendente|lo inquietante|nadie imaginaba|aqu[ií] ocurre|lo incre[ií]ble)",
            low,
        )
    )
    is_penultimate_twist = total_scenes >= 5 and idx == total_scenes - 1
    # Cuando el usuario usa el modo Juvenil (+2), el pitch efectivo limpio se ancla en 0 Hz;
    # bajamos dinámicamente entre 0, -1 y -2 Hz para dar naturalidad humana sin saturar el vocoder.
    is_juv = int(base_pitch_hz) >= 2
    hook_p = 0 if is_juv else min(15, int(base_pitch_hz) + (1 if int(base_pitch_hz) < 0 else 0))
    twist_p = -2 if is_juv else max(-15, int(base_pitch_hz) - 1)
    key_p = -1 if is_juv else int(base_pitch_hz)
    body_even_p = 0 if is_juv else int(base_pitch_hz)
    body_odd_p = -1 if is_juv else int(base_pitch_hz)

    if idx == 1:
        return (
            min(1.45, round(base_speed * 1.05, 3)),
            hook_p,
            0.0,
            max(0.12, min(base_pause, 0.16)),
            "hook",
        )
    if is_twist_cue or is_penultimate_twist:
        return (
            max(0.75, round(base_speed * 0.96, 3)),
            twist_p,
            0.26,
            max(0.20, base_pause),
            "twist",
        )
    if idx == total_scenes:
        return (
            min(1.40, round(base_speed * 1.03, 3)),
            0 if is_juv else int(base_pitch_hz),
            0.0,
            0.12,
            "outro_loop",
        )

    # #6 Micro-pausa adaptativa de suspenso antes de cifras o revelaciones clave
    has_key_metric = bool(
        re.search(
            r"\b\d[\d.,]*\s*(?:%|metros|kil[oó]metros|km²|km/h|km|millones|mil|toneladas|a[ñn]os|grados|siglos|decibelios|dB)\b",
            raw,
            flags=re.IGNORECASE,
        )
    )
    has_revelation_cue = bool(re.match(r"^(en realidad|de hecho|lo m[aá]s|el dato|la verdad|pero en realidad)", low))
    if idx >= 2 and (has_key_metric or has_revelation_cue):
        return (
            max(0.80, min(1.38, round(base_speed * 0.99, 3))),
            key_p,
            0.14,
            max(base_pause, 0.21),
            "key_fact",
        )

    # Micro-variación humana natural en escenas intermedias ('body')
    words_n = len(raw.split())
    if "?" in raw:
        return (
            min(1.40, round(base_speed * 1.015, 3)),
            0 if is_juv else int(base_pitch_hz),
            0.0,
            max(base_pause, 0.22),
            "body",
        )
    if "!" in raw or re.search(r"\b\d{2,}\b", raw):
        return (
            min(1.40, round(base_speed * 1.02, 3)),
            0 if is_juv else int(base_pitch_hz),
            0.0,
            max(base_pause, 0.20),
            "body",
        )
    if words_n >= 18:
        return (
            max(0.78, round(base_speed * 0.975, 3)),
            body_odd_p,
            0.0,
            max(0.18, base_pause),
            "body",
        )
    if words_n <= 8:
        return (
            min(1.42, round(base_speed * 1.03, 3)),
            body_even_p,
            0.0,
            max(0.15, min(max(0.18, base_pause), 0.19)),
            "body",
        )
    alt_factor = 1.012 if idx % 2 == 0 else 0.988
    return (
        min(1.40, max(0.78, round(base_speed * alt_factor, 3))),
        body_even_p if idx % 2 == 0 else body_odd_p,
        0.0,
        max(0.18, base_pause),
        "body",
    )


@app.post("/api/project/{project_id}/update-voice")
def update_project_voice_endpoint(project_id: str, req: UpdateProjectVoiceRequest):
    """Regenera únicamente la narración y los timestamps de un proyecto de YouTube existente
    CONSERVANDO todas las imágenes IA que ya fueron generadas."""
    proj_dir = PROJECTS_DIR / project_id
    meta_file = proj_dir / "project.json"
    if not meta_file.exists():
        raise HTTPException(status_code=404, detail="Proyecto no encontrado.")

    meta = json.loads(meta_file.read_text(encoding="utf-8"))
    audio_dir = proj_dir / "audio"
    audio_dir.mkdir(parents=True, exist_ok=True)

    master_samples_list: list[np.ndarray] = []
    current_time_sec = 0.0
    sample_rate = 24000
    cache_bust = int(time.time())
    scenes_list = meta.get("scenes", [])
    total_sc_count = len(scenes_list)

    for sc in scenes_list:
        idx = int(sc["index"])
        sc_text = sc.get("text", "")
        sc_speed, sc_pitch, pre_pause_s, post_pause_s, sc_role = _compute_scene_dynamic_prosody(
            idx=idx,
            total_scenes=total_sc_count,
            sc_text=sc_text,
            base_speed=req.speed,
            base_pitch_hz=req.pitch_hz,
            base_pause=req.sentence_pause,
            dynamic_enabled=req.studio_mastering,
        )
        samples, sample_rate, sc_word_timings = _synthesize_segment_with_word_timings(
            text=sc_text,
            engine=req.engine,
            voice_id=req.voice,
            lang=req.lang,
            speed=sc_speed,
            sentence_pause=req.sentence_pause,
            noise_scale=req.noise_scale,
            pitch_hz=sc_pitch,
            studio_mastering=req.studio_mastering,
            realism_profile=req.voice_realism_profile,
        )
        lead_trim_sec = 0.0
        if idx == 1 and len(samples) > 400:
            # Ataque inmediato en el Hook (recortar aire inicial a <8ms para atrapar en el segundo 0.0)
            active_h = np.where(np.abs(samples) > 0.008)[0]
            if len(active_h) > 10:
                lead_keep = max(0, int(active_h[0]) - int(sample_rate * 0.008))
                lead_trim_sec = float(lead_keep) / float(max(1, sample_rate))
                samples = samples[lead_keep:]

        scene_full_samples = _build_scene_audio_with_natural_gaps(
            samples=samples,
            sample_rate=sample_rate,
            pre_pause_s=pre_pause_s,
            post_pause_s=post_pause_s,
            sc_role=sc_role,
            sc_index=idx,
            total_scenes=total_sc_count,
            studio_mastering=req.studio_mastering,
            realism_profile=req.voice_realism_profile,
        )

        scene_wav_path = audio_dir / f"scene_{idx:03d}.wav"
        sf.write(scene_wav_path, scene_full_samples, sample_rate, format="WAV", subtype="PCM_16")
        master_samples_list.append(scene_full_samples)

        dur_sec = round(len(scene_full_samples) / float(sample_rate), 3)
        start_sec = round(current_time_sec, 3)
        end_sec = round(current_time_sec + dur_sec, 3)
        current_time_sec = end_sec

        final_word_timings = []
        for wt in sc_word_timings:
            wst = max(0.0, float(wt["start"]) - lead_trim_sec + (pre_pause_s if pre_pause_s > 0.01 else 0.0))
            wen = min(dur_sec, max(wst + 0.035, float(wt["end"]) - lead_trim_sec + (pre_pause_s if pre_pause_s > 0.01 else 0.0)))
            final_word_timings.append({"word": wt["word"], "start": round(wst, 4), "end": round(wen, 4)})

        sc["start_sec"] = start_sec
        sc["end_sec"] = end_sec
        sc["duration_sec"] = dur_sec
        sc["narrative_role"] = sc_role
        sc["word_timings"] = final_word_timings
        sc["timestamp_label"] = f"{format_mm_ss(start_sec)} → {format_mm_ss(end_sec)}"
        sc["audio_url"] = f"/projects/{project_id}/audio/scene_{idx:03d}.wav?t={cache_bust}"

    master_samples = np.concatenate(master_samples_list) if master_samples_list else np.zeros(2400, dtype=np.float32)
    master_wav_path = proj_dir / "narracion_completa.wav"
    sf.write(master_wav_path, master_samples, sample_rate, format="WAV", subtype="PCM_16")

    srt_content = generate_srt_content(meta.get("scenes", []))
    srt_path = proj_dir / "subtitulos_timestamps.srt"
    srt_path.write_text(srt_content, encoding="utf-8")

    meta["engine"] = req.engine
    meta["voice"] = req.voice
    meta["pitch_hz"] = req.pitch_hz
    meta["speed"] = req.speed
    meta["sentence_pause"] = req.sentence_pause
    meta["studio_mastering"] = req.studio_mastering
    meta["voice_realism_profile"] = req.voice_realism_profile
    meta["total_duration_sec"] = round(current_time_sec, 2)
    meta["master_audio_url"] = f"/projects/{project_id}/narracion_completa.wav?t={cache_bust}"
    meta["srt_url"] = f"/projects/{project_id}/subtitulos_timestamps.srt?t={cache_bust}"

    with _get_project_meta_lock(project_id):
        _sync_project_images_from_disk(proj_dir, meta)
        meta_file.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return meta


@app.post("/api/project/create")
def create_youtube_project(req: YouTubeProjectRequest):
    raw_scenes = split_script_into_scenes(req.script, mode=req.scene_mode)
    if not raw_scenes:
        raise HTTPException(status_code=400, detail="El guion no contiene escenas válidas.")

    project_id = f"yt_{int(time.time())}_{uuid.uuid4().hex[:6]}"
    proj_dir = PROJECTS_DIR / project_id
    audio_dir = proj_dir / "audio"
    images_dir = proj_dir / "images"
    audio_dir.mkdir(parents=True, exist_ok=True)
    images_dir.mkdir(parents=True, exist_ok=True)

    width, height = (1920, 1080) if req.aspect_ratio == "16:9" else (1080, 1920)

    # Procesar imagen de referencia de estilo si se proporcionó
    ref_style_descriptor: Optional[str] = None
    ref_image_url: Optional[str] = None
    if req.reference_image_b64:
        try:
            ref_bytes = _decode_b64_image(req.reference_image_b64)
            ref_path = proj_dir / "reference_style.png"
            ref_path.write_bytes(ref_bytes)
            ref_analysis = analyze_reference_image(ref_bytes)
            ref_style_descriptor = ref_analysis["extracted_prompt"]
            ref_image_url = f"/projects/{project_id}/reference_style.png?t={int(time.time())}"
        except Exception as exc:
            print(f"Aviso al guardar imagen de referencia: {exc}")

    scenes_meta: list[dict[str, Any]] = []
    master_samples_list: list[np.ndarray] = []
    current_time_sec = 0.0
    sample_rate = 24000

    # PASO 1: Sintetizar la narración con dirección de voz dinámica por escena y obtener los Timestamps exactos
    total_raw_scenes = len(raw_scenes)
    for idx, sc_text in enumerate(raw_scenes, start=1):
        sc_speed, sc_pitch, pre_pause_s, post_pause_s, sc_role = _compute_scene_dynamic_prosody(
            idx=idx,
            total_scenes=total_raw_scenes,
            sc_text=sc_text,
            base_speed=req.speed,
            base_pitch_hz=req.pitch_hz,
            base_pause=req.sentence_pause,
            dynamic_enabled=req.studio_mastering,
        )
        samples, sample_rate, sc_word_timings = _synthesize_segment_with_word_timings(
            text=sc_text,
            engine=req.engine,
            voice_id=req.voice,
            lang=req.lang,
            speed=sc_speed,
            sentence_pause=req.sentence_pause,
            noise_scale=req.noise_scale,
            pitch_hz=sc_pitch,
            studio_mastering=req.studio_mastering,
            realism_profile=req.voice_realism_profile,
        )
        lead_trim_sec = 0.0
        if idx == 1 and len(samples) > 400:
            active_h = np.where(np.abs(samples) > 0.008)[0]
            if len(active_h) > 10:
                lead_keep = max(0, int(active_h[0]) - int(sample_rate * 0.008))
                lead_trim_sec = float(lead_keep) / float(max(1, sample_rate))
                samples = samples[lead_keep:]

        scene_full_samples = _build_scene_audio_with_natural_gaps(
            samples=samples,
            sample_rate=sample_rate,
            pre_pause_s=pre_pause_s,
            post_pause_s=post_pause_s,
            sc_role=sc_role,
            sc_index=idx,
            total_scenes=total_raw_scenes,
            studio_mastering=req.studio_mastering,
            realism_profile=req.voice_realism_profile,
        )

        scene_wav_path = audio_dir / f"scene_{idx:03d}.wav"
        sf.write(scene_wav_path, scene_full_samples, sample_rate, format="WAV", subtype="PCM_16")
        master_samples_list.append(scene_full_samples)

        dur_sec = round(len(scene_full_samples) / float(sample_rate), 3)
        start_sec = round(current_time_sec, 3)
        end_sec = round(current_time_sec + dur_sec, 3)
        current_time_sec = end_sec

        final_word_timings = []
        for wt in sc_word_timings:
            wst = max(0.0, float(wt["start"]) - lead_trim_sec + (pre_pause_s if pre_pause_s > 0.01 else 0.0))
            wen = min(dur_sec, max(wst + 0.035, float(wt["end"]) - lead_trim_sec + (pre_pause_s if pre_pause_s > 0.01 else 0.0)))
            final_word_timings.append({"word": wt["word"], "start": round(wst, 4), "end": round(wen, 4)})

        scenes_meta.append(
            {
                "index": idx,
                "text": sc_text,
                "start_sec": start_sec,
                "end_sec": end_sec,
                "duration_sec": dur_sec,
                "narrative_role": sc_role,
                "word_timings": final_word_timings,
                "timestamp_label": f"{format_mm_ss(start_sec)} → {format_mm_ss(end_sec)}",
                "audio_url": f"/projects/{project_id}/audio/scene_{idx:03d}.wav",
                "translated_en": "",
                "image_prompt": "",
                "image_url": None,
            }
        )

    master_samples = np.concatenate(master_samples_list) if master_samples_list else np.zeros(2400, dtype=np.float32)
    master_wav_path = proj_dir / "narracion_completa.wav"
    sf.write(master_wav_path, master_samples, sample_rate, format="WAV", subtype="PCM_16")

    srt_content = generate_srt_content(scenes_meta)
    srt_path = proj_dir / "subtitulos_timestamps.srt"
    srt_path.write_text(srt_content, encoding="utf-8")

    # PASO 2: Extraer Biblia Visual del guion completo y generar storyboard literal por escena
    visual_bible = video_pipeline.extract_video_visual_bible(
        [sc["text"] for sc in scenes_meta],
        style_key=req.style,
        custom_style_prompt=req.custom_style_prompt,
    )
    populate_timestamp_visual_prompts(
        scenes_meta=scenes_meta,
        style_key=req.style,
        custom_style_prompt=req.custom_style_prompt,
        ref_style_descriptor=ref_style_descriptor,
        visual_bible=visual_bible,
    )

    if req.custom_music_b64:
        try:
            music_bytes = _decode_b64_image(req.custom_music_b64)
            (proj_dir / "custom_bg_music.bin").write_bytes(music_bytes)
        except Exception as exc:
            print(f"Aviso al guardar música personalizada: {exc}")

    from studio.video_quality_extras import compute_project_chapters
    yt_chapters, yt_chapters_txt = compute_project_chapters(scenes_meta, req.chapters)

    project_data = {
        "project_id": project_id,
        "engine": req.engine,
        "voice": req.voice,
        "pitch_hz": req.pitch_hz,
        "speed": req.speed,
        "sentence_pause": req.sentence_pause,
        "studio_mastering": req.studio_mastering,
        "voice_realism_profile": req.voice_realism_profile,
        "width": width,
        "height": height,
        "aspect_ratio": req.aspect_ratio,
        "style": req.style,
        "seed": random.randint(1000, 9_999_999),
        "custom_style_prompt": req.custom_style_prompt or "",
        "ref_style_descriptor": ref_style_descriptor or "",
        "visual_bible": visual_bible,
        "reference_image_url": ref_image_url,
        "color_match_strength": req.color_match_strength,
        "transition": req.transition,
        "transition_duration": req.transition_duration,
        "subtitle_style": req.subtitle_style,
        "camera_effect": req.camera_effect,
        "bg_music": req.bg_music,
        "bg_music_volume": req.bg_music_volume,
        "title": (req.title or "").strip(),
        "seo_description": (req.seo_description or "").strip(),
        "hashtags": req.hashtags or [],
        "pinned_comment": (req.pinned_comment or "").strip(),
        "chapters": req.chapters or [],
        "youtube_chapters": yt_chapters,
        "youtube_chapters_text": yt_chapters_txt,
        "total_duration_sec": round(current_time_sec, 2),
        "master_audio_url": f"/projects/{project_id}/narracion_completa.wav",
        "srt_url": f"/projects/{project_id}/subtitulos_timestamps.srt",
        "video_url": None,
        "zip_url": f"/api/project/{project_id}/zip",
        "scenes": scenes_meta,
    }

    (proj_dir / "project.json").write_text(json.dumps(project_data, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        from studio.topic_history import record_created_topic
        first_txt = " ".join((s.get("text") or "") for s in scenes_meta[:2]).strip()
        hist_title = (project_data.get("title") or "").strip() or (scenes_meta[0].get("text", "")[:120] if scenes_meta else "")
        record_created_topic(
            title=hist_title,
            format_type="shorts" if req.aspect_ratio == "9:16" else "long",
            source="project",
            project_id=project_id,
            extra_text=first_txt,
        )
    except Exception:
        pass
    return project_data


@app.post("/api/project/{project_id}/update-style")
def update_project_style_endpoint(project_id: str, req: UpdateProjectStyleRequest):
    proj_dir = PROJECTS_DIR / project_id
    meta_file = proj_dir / "project.json"
    if not meta_file.exists():
        raise HTTPException(status_code=404, detail="Proyecto no encontrado.")

    meta = json.loads(meta_file.read_text(encoding="utf-8"))
    meta["style"] = req.style
    meta["custom_style_prompt"] = req.custom_style_prompt or ""
    meta["color_match_strength"] = req.color_match_strength

    if req.reference_image_b64:
        try:
            ref_bytes = _decode_b64_image(req.reference_image_b64)
            ref_path = proj_dir / "reference_style.png"
            ref_path.write_bytes(ref_bytes)
            ref_analysis = analyze_reference_image(ref_bytes)
            meta["ref_style_descriptor"] = ref_analysis["extracted_prompt"]
            meta["reference_image_url"] = f"/projects/{project_id}/reference_style.png?t={int(time.time())}"
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Error en imagen de referencia: {exc}") from exc

    texts_es = [s.get("text", "") for s in meta.get("scenes", [])]
    gemini_scenes = video_pipeline._generate_storyboard_descriptions_with_gemini_llm(
        texts_es,
        style_key=meta["style"],
        custom_style_prompt=meta.get("custom_style_prompt"),
        ref_style_descriptor=meta.get("ref_style_descriptor"),
    )
    if gemini_scenes and len(gemini_scenes) == len(texts_es):
        translations_en = gemini_scenes
        for sc, g_en in zip(meta["scenes"], gemini_scenes):
            sc["translated_en"] = g_en
    else:
        translations_en = [s.get("translated_en") or s.get("text", "") for s in meta.get("scenes", [])]

    global_context_en = video_pipeline._extract_visual_setting_anchor(translations_en)
    total_sc = len(meta["scenes"])
    for idx_i, sc in enumerate(meta["scenes"]):
        prev_en = translations_en[idx_i - 1] if idx_i > 0 else None
        next_en = translations_en[idx_i + 1] if idx_i + 1 < total_sc else None
        sc["image_prompt"] = build_scene_prompt(
            sc["text"],
            style_key=meta["style"],
            custom_style_prompt=meta.get("custom_style_prompt"),
            ref_style_descriptor=meta.get("ref_style_descriptor"),
            translated_en=sc.get("translated_en"),
            global_context_en=global_context_en,
            timestamp_label=sc.get("timestamp_label"),
            prev_translated_en=prev_en,
            next_translated_en=next_en,
        )

    with _get_project_meta_lock(project_id):
        _sync_project_images_from_disk(proj_dir, meta)
        meta_file.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return meta


_PROJECT_META_LOCKS: dict[str, threading.Lock] = {}
_PROJECT_META_LOCKS_MUTEX = threading.Lock()


def _get_project_meta_lock(project_id: str) -> threading.Lock:
    with _PROJECT_META_LOCKS_MUTEX:
        if project_id not in _PROJECT_META_LOCKS:
            _PROJECT_META_LOCKS[project_id] = threading.Lock()
        return _PROJECT_META_LOCKS[project_id]


def _sync_project_images_from_disk(proj_dir: Path, meta: dict[str, Any]) -> bool:
    """Sincroniza project.json con los archivos PNG reales en images/ para que ninguna imagen generada se pierda o se marque como faltante."""
    changed = False
    project_id = meta.get("project_id") or proj_dir.name
    for sc in meta.get("scenes", []):
        try:
            idx = int(sc["index"])
        except Exception:
            continue
        img_file = proj_dir / "images" / f"scene_{idx:03d}.png"
        if img_file.exists() and img_file.stat().st_size > 1024:
            if not sc.get("image_url"):
                sc["image_url"] = f"/projects/{project_id}/images/scene_{idx:03d}.png?t={int(img_file.stat().st_mtime)}"
                changed = True
        elif sc.get("image_url") and not img_file.exists():
            sc["image_url"] = None
            changed = True
    return changed


@app.get("/api/projects")
def list_youtube_projects_endpoint():
    """Lista todos los proyectos de YouTube guardados en disco para poder cargarlos y cambiarles la voz."""
    if not PROJECTS_DIR.exists():
        return {"projects": []}
    candidates = sorted(
        [p / "project.json" for p in PROJECTS_DIR.iterdir() if p.name.startswith("yt_") and (p / "project.json").exists()],
        key=lambda f: f.stat().st_mtime,
        reverse=True,
    )
    items = []
    for fpath in candidates:
        try:
            data = json.loads(fpath.read_text(encoding="utf-8"))
            if _sync_project_images_from_disk(fpath.parent, data):
                fpath.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            scenes = data.get("scenes", [])
            first_text = (scenes[0].get("text", "") if scenes else "").strip()
            preview = (first_text[:52] + "...") if len(first_text) > 52 else (first_text or data.get("project_id", ""))
            img_count = sum(1 for s in scenes if s.get("image_url"))
            items.append(
                {
                    "project_id": data.get("project_id", fpath.parent.name),
                    "preview": preview,
                    "scenes_count": len(scenes),
                    "images_count": img_count,
                    "total_duration_sec": data.get("total_duration_sec", 0),
                    "has_video": bool(data.get("video_url")),
                    "voice": data.get("voice", ""),
                }
            )
        except Exception:
            pass
    return {"projects": items}


@app.get("/api/project/latest")
def get_latest_project_endpoint():
    if not PROJECTS_DIR.exists():
        raise HTTPException(status_code=404, detail="No hay proyectos.")
    candidates = sorted(
        [p / "project.json" for p in PROJECTS_DIR.iterdir() if (p / "project.json").exists()],
        key=lambda f: f.stat().st_mtime,
        reverse=True,
    )
    if not candidates:
        raise HTTPException(status_code=404, detail="No hay proyectos.")
    meta_file = candidates[0]
    proj_dir = meta_file.parent
    with _get_project_meta_lock(proj_dir.name):
        data = json.loads(meta_file.read_text(encoding="utf-8"))
        if _sync_project_images_from_disk(proj_dir, data):
            meta_file.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        return data


class YouTubeScriptSearchRequest(BaseModel):
    category: str = Field("datos_mexico", description="datos_mexico | cuerpo_humano | historia_mexico | curiosidades | ...")
    query: str = Field("", max_length=500, description="Tema o pregunta específica a investigar o vacío para tema sugerido")
    duration_mode: str = Field("shorts", description="'shorts' (60-78s 9:16), 'youtube_2_3m' (2-3 min 16:9), 'youtube_4_6m' (4-6 min 16:9) o 'youtube_8_10m' (8-10 min 16:9)")
    seamless_loop: bool = Field(True, description="Enlazar final con inicio en Shorts para bucle infinito")
    hook_style: str = Field("auto", description="auto | myth_contrast | personal_body | impossible_stat | hidden_secret | high_stakes_question | in_media_res")


class YouTubeScriptPolishRequest(BaseModel):
    script: str = Field(..., min_length=20, max_length=25000, description="Texto completo del guion a auditar y pulir")
    topic: str = Field("", max_length=500, description="Tema o título del video")
    category: str = Field("datos_mexico")
    duration_mode: str = Field("shorts")
    hook_style: str = Field("auto")
    seamless_loop: bool = Field(True)


@app.get("/api/youtube/script-search-catalog")
def get_youtube_script_search_catalog():
    """Devuelve las categorías de búsqueda de guiones y los estilos de gancho disponibles."""
    from studio.youtube_script_searcher import YOUTUBE_SEARCH_CATEGORIES, HOOK_STYLE_PRESETS
    return {"categories": YOUTUBE_SEARCH_CATEGORIES, "hook_styles": HOOK_STYLE_PRESETS}


def _collect_created_project_keywords() -> list[set[str]]:
    """Extrae huellas léxicas de los proyectos ya creados en disco para detectar qué temas sugeridos ya hizo el creador."""
    stop_w = {
        "el", "la", "los", "las", "un", "una", "de", "del", "en", "por", "que", "qué", "como", "cómo",
        "para", "con", "sin", "sus", "tus", "mas", "más", "sobre", "este", "esta", "pero", "donde",
        "cuando", "existe", "existen", "parece", "parecen", "mexico", "méxico", "cuerpo", "humano",
    }
    fingerprints: list[set[str]] = []
    if not PROJECTS_DIR.exists():
        return fingerprints
    for pdir in PROJECTS_DIR.iterdir():
        if not (pdir.is_dir() and pdir.name.startswith("yt_")):
            continue
        mfile = pdir / "project.json"
        if not mfile.exists():
            continue
        try:
            data = json.loads(mfile.read_text(encoding="utf-8"))
            scenes = data.get("scenes") or []
            sample_txt = " ".join((s.get("text") or "") for s in scenes[:5]).lower()
            toks = {t for t in re.findall(r"\b[a-záéíóúüñ]{4,}\b", sample_txt) if t not in stop_w}
            if len(toks) >= 3:
                fingerprints.append(toks)
        except Exception:
            continue
    return fingerprints


def _sync_topic_history_startup() -> None:
    try:
        from studio.topic_history import sync_local_projects_into_history
        sync_local_projects_into_history(PROJECTS_DIR)
    except Exception:
        pass


_sync_topic_history_startup()


def _sanitize_download_filename(raw_title: str, ext: str = "mp4", fallback: str = "video_historiando.mp4") -> str:
    """Construye un nombre de archivo seguro para Windows a partir del Mejor Título del video."""
    t = re.sub(r"\s*#shorts?\b", "", (raw_title or "").strip(), flags=re.IGNORECASE)
    # Quitar caracteres ilegales en Windows/macOS/Linux y signos de puntuación de apertura/cierre sueltos
    t = re.sub(r'[<>:"/\\|?*\x00-\x1f¿¡]+', " ", t)
    t = re.sub(r"\s+", " ", t).strip(" .-_")
    if len(t) > 92:
        t = t[:92].rsplit(" ", 1)[0].strip(" .-_")
    if not t:
        return fallback
    clean_ext = ext.lstrip(".")
    return f"{t}.{clean_ext}"


class DismissTopicRequest(BaseModel):
    title: str = Field(..., min_length=2, max_length=220)
    format: str = Field("unknown")


@app.post("/api/topics/dismiss")
def dismiss_topic_endpoint(req: DismissTopicRequest):
    """Marca un tema como ya hecho/descartado en created_topics_history.json (sincronizable vía Git entre 2 máquinas)."""
    from studio.topic_history import record_created_topic, load_history
    added = record_created_topic(
        title=req.title,
        format_type=req.format if req.format in ("shorts", "long") else "unknown",
        source="dismissed",
    )
    total = len((load_history().get("items") or []))
    return {"status": "ok", "added": added, "total_history": total}


@app.post("/api/topics/sync-youtube")
def sync_youtube_channel_topics_endpoint():
    """Importa automáticamente los títulos ya subidos/programados del canal conectado de YouTube al historial compartido."""
    from studio.youtube_publisher import fetch_channel_video_titles
    from studio.topic_history import record_created_topic, load_history

    ch_videos = fetch_channel_video_titles(max_results=80)
    synced = 0
    for item in ch_videos:
        t_val = item.get("title") or ""
        fmt = "shorts" if "#short" in t_val.lower() else "unknown"
        if record_created_topic(title=t_val, format_type=fmt, source="youtube", project_id=item.get("video_id", "")):
            synced += 1
    total = len((load_history().get("items") or []))
    return {"status": "ok", "checked": len(ch_videos), "synced": synced, "total_history": total}


@app.get("/api/topics/diverse")
def get_diverse_topics_endpoint(
    category: Optional[str] = None,
    count: int = 8,
    refresh: bool = False,
    duration_mode: Optional[str] = None,
):
    """Devuelve SOLO ideas nuevas (oculta automáticamente temas ya creados en cualquiera de tus 2 máquinas o descartados)."""
    from studio.dynamic_topic_service import get_diverse_topics, get_more_fresh_topics
    from studio.topic_history import get_excluded_history_titles_and_fingerprints, is_topic_already_covered

    hist_titles, norm_set, fingerprints = get_excluded_history_titles_and_fingerprints(PROJECTS_DIR)
    raw_topics = get_diverse_topics(
        category=category,
        count=max(count + 10, 18),
        refresh=refresh,
        duration_mode=duration_mode,
        exclude_titles=hist_titles,
    )
    fresh_list: list[dict[str, Any]] = []
    seen_local_norm: set[str] = set()
    for item in raw_topics:
        title_str = item.get("title", "") if isinstance(item, dict) else str(item)
        if is_topic_already_covered(title_str, norm_set, fingerprints):
            continue
        t_low = title_str.strip().lower()
        if not t_low or t_low in seen_local_norm:
            continue
        seen_local_norm.add(t_low)
        obj = dict(item) if isinstance(item, dict) else {"title": title_str}
        obj["already_created"] = False
        fresh_list.append(obj)
        if len(fresh_list) >= count:
            break

    # Si al ocultar los ya creados quedaron menos de `count`, rellenar con ideas nuevas (curado/Wiki primero; IA si urge)
    if len(fresh_list) < count:
        needed = count - len(fresh_list)
        all_excl = hist_titles + [x.get("title", "") for x in fresh_list]
        extra = get_more_fresh_topics(
            category=category,
            count=needed + 4,
            duration_mode=duration_mode,
            exclude_titles=all_excl,
            allow_ai=(len(fresh_list) < 3),
        )
        for item in extra:
            title_str = item.get("title", "") if isinstance(item, dict) else str(item)
            if is_topic_already_covered(title_str, norm_set, fingerprints):
                continue
            t_low = title_str.strip().lower()
            if not t_low or t_low in seen_local_norm:
                continue
            seen_local_norm.add(t_low)
            obj = dict(item) if isinstance(item, dict) else {"title": title_str}
            obj["already_created"] = False
            obj["is_new"] = False
            fresh_list.append(obj)
            if len(fresh_list) >= count:
                break

    return {"status": "success", "duration_mode": duration_mode or "all", "topics": fresh_list[:count]}


class MoreTopicsRequest(BaseModel):
    category: Optional[str] = None
    duration_mode: Optional[str] = "shorts"
    count: int = Field(6, ge=1, le=20)
    exclude_titles: list[str] = Field(default_factory=list)
    allow_ai: bool = True


@app.post("/api/topics/more")
def get_more_topics_endpoint(req: MoreTopicsRequest):
    """Devuelve exclusivamente ideas NUEVAS no creadas (ni en esta PC ni en la otra) y no repetidas en pantalla."""
    from studio.dynamic_topic_service import get_more_fresh_topics
    from studio.topic_history import get_excluded_history_titles_and_fingerprints, is_topic_already_covered

    hist_titles, norm_set, fingerprints = get_excluded_history_titles_and_fingerprints(PROJECTS_DIR)
    combined_exclude = list(req.exclude_titles or []) + hist_titles

    raw_topics = get_more_fresh_topics(
        category=req.category,
        count=req.count + 6,
        duration_mode=req.duration_mode,
        exclude_titles=combined_exclude,
        allow_ai=req.allow_ai,
    )
    fresh_list: list[dict[str, Any]] = []
    seen_screen = {t.strip().lower() for t in (req.exclude_titles or []) if t}
    for item in raw_topics:
        title_str = item.get("title", "") if isinstance(item, dict) else str(item)
        if is_topic_already_covered(title_str, norm_set, fingerprints):
            continue
        t_low = title_str.strip().lower()
        if not t_low or t_low in seen_screen:
            continue
        seen_screen.add(t_low)
        obj = dict(item) if isinstance(item, dict) else {"title": title_str}
        obj["already_created"] = False
        obj["is_new"] = True
        fresh_list.append(obj)
        if len(fresh_list) >= req.count:
            break

    channel_top_cat = ""
    try:
        from studio.youtube_analytics import get_cached_analytics_hint
        channel_top_cat = str(get_cached_analytics_hint().get("top_category") or "")
    except Exception:
        pass

    return {
        "status": "success",
        "duration_mode": req.duration_mode or "all",
        "topics": fresh_list,
        "added_count": len(fresh_list),
        "channel_top_category": channel_top_cat,
    }


@app.get("/api/topics/categories")
def get_topic_categories_endpoint():
    """Devuelve las 8 grandes categorías temáticas disponibles con sus iconos y descripciones."""
    from studio.dynamic_topic_service import DEEP_TOPICS_POOL
    cats = []
    for cid, cdata in DEEP_TOPICS_POOL.items():
        cats.append({
            "id": cid,
            "name": cdata["name"],
            "icon": cdata["icon"],
            "badge": cdata["badge"],
            "total_topics": len(cdata["topics"]),
        })
    return {"status": "success", "categories": cats}


@app.post("/api/youtube/search-script")
def search_youtube_script_endpoint(req: YouTubeScriptSearchRequest):
    """Investiga en tiempo real el tema o categoría elegida y genera el guion + mejor título + alternativas + auditoría de retención."""
    from studio.youtube_script_searcher import search_and_generate_youtube_script
    try:
        return search_and_generate_youtube_script(
            category=req.category,
            query=req.query,
            duration_mode=req.duration_mode,
            seamless_loop=req.seamless_loop,
            hook_style=req.hook_style,
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Error al buscar y generar el guion: {exc}") from exc


@app.post("/api/youtube/polish-script")
def polish_youtube_script_endpoint(req: YouTubeScriptPolishRequest):
    """Audita coherencia, elimina repeticiones y refuerza el gancho y retención de un guion existente."""
    from studio.youtube_script_searcher import polish_youtube_script
    try:
        return polish_youtube_script(
            script_text=req.script,
            topic=req.topic,
            category=req.category,
            duration_mode=req.duration_mode,
            hook_style=req.hook_style,
            seamless_loop=req.seamless_loop,
        )
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Error al pulir el guion: {exc}") from exc


@app.get("/api/project/{project_id}")
def get_project_endpoint(project_id: str):
    proj_dir = PROJECTS_DIR / project_id
    meta_file = proj_dir / "project.json"
    if not meta_file.exists():
        raise HTTPException(status_code=404, detail="Proyecto no encontrado.")
    with _get_project_meta_lock(project_id):
        meta = json.loads(meta_file.read_text(encoding="utf-8"))
        if _sync_project_images_from_disk(proj_dir, meta):
            meta_file.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        return meta


@app.post("/api/project/{project_id}/scene/{scene_index}/update-text")
def update_single_scene_text_endpoint(project_id: str, scene_index: int, req: UpdateSceneTextRequest):
    """Edita el texto de UNA SOLA escena, regenera únicamente su voz y WordBoundary,
    recompone el audio maestro y recalcula los timestamps del proyecto CONSERVANDO TODAS las imágenes."""
    proj_dir = PROJECTS_DIR / project_id
    meta_file = proj_dir / "project.json"
    if not meta_file.exists():
        raise HTTPException(status_code=404, detail="Proyecto no encontrado.")

    new_text = req.text.strip()
    if not new_text:
        raise HTTPException(status_code=400, detail="El texto de la escena no puede estar vacío.")

    with _get_project_meta_lock(project_id):
        meta = json.loads(meta_file.read_text(encoding="utf-8"))
        _sync_project_images_from_disk(proj_dir, meta)
        scenes = meta.get("scenes") or []
        target_sc = next((s for s in scenes if int(s.get("index", 0)) == scene_index), None)
        if not target_sc:
            raise HTTPException(status_code=404, detail="Escena no encontrada.")
        engine_used = meta.get("engine") or "edge"
        voice_used = meta.get("voice") or "es-VE-SebastianNeural"
        saved_pitch_hz = int(meta.get("pitch_hz", 2))
        saved_speed = float(meta.get("speed", 1.0))
        saved_pause = float(meta.get("sentence_pause", 0.20))
        saved_mastering = bool(meta.get("studio_mastering", True))
        saved_realism_profile = str(meta.get("voice_realism_profile") or "podcast_natural")
        total_sc = len(scenes)
        style_key = meta.get("style") or "none"
        custom_style = meta.get("custom_style_prompt") or ""
        ref_desc = meta.get("ref_style_descriptor") or ""

    # 1. Sintetizar únicamente la escena editada con prosodia dinámica y WordBoundary exactos
    sc_speed, sc_pitch, pre_pause_s, post_pause_s, sc_role = _compute_scene_dynamic_prosody(
        idx=scene_index,
        total_scenes=total_sc,
        sc_text=new_text,
        base_speed=saved_speed,
        base_pitch_hz=saved_pitch_hz,
        base_pause=saved_pause,
        dynamic_enabled=saved_mastering,
    )
    samples, sample_rate, sc_word_timings = _synthesize_segment_with_word_timings(
        text=new_text,
        engine=engine_used,
        voice_id=voice_used,
        speed=sc_speed,
        sentence_pause=saved_pause,
        pitch_hz=sc_pitch,
        studio_mastering=saved_mastering,
        realism_profile=saved_realism_profile,
    )
    lead_trim_sec = 0.0
    if scene_index == 1 and len(samples) > 400:
        active_h = np.where(np.abs(samples) > 0.008)[0]
        if len(active_h) > 10:
            lead_keep = max(0, int(active_h[0]) - int(sample_rate * 0.008))
            lead_trim_sec = float(lead_keep) / float(max(1, sample_rate))
            samples = samples[lead_keep:]

    scene_full_samples = _build_scene_audio_with_natural_gaps(
        samples=samples,
        sample_rate=sample_rate,
        pre_pause_s=pre_pause_s,
        post_pause_s=post_pause_s,
        sc_role=sc_role,
        sc_index=scene_index,
        total_scenes=total_sc,
        studio_mastering=saved_mastering,
        realism_profile=saved_realism_profile,
    )

    audio_dir = proj_dir / "audio"
    audio_dir.mkdir(parents=True, exist_ok=True)
    scene_wav_path = audio_dir / f"scene_{scene_index:03d}.wav"
    sf.write(scene_wav_path, scene_full_samples, sample_rate, format="WAV", subtype="PCM_16")

    new_dur_sec = round(len(scene_full_samples) / float(sample_rate), 3)
    final_word_timings = []
    for wt in sc_word_timings:
        wst = max(0.0, float(wt["start"]) - lead_trim_sec + (pre_pause_s if pre_pause_s > 0.01 else 0.0))
        wen = min(new_dur_sec, max(wst + 0.035, float(wt["end"]) - lead_trim_sec + (pre_pause_s if pre_pause_s > 0.01 else 0.0)))
        final_word_timings.append({"word": wt["word"], "start": round(wst, 4), "end": round(wen, 4)})

    # 2. Actualizar prompt visual literal de esa escena si se pidió refresh_prompt
    new_translated_en: Optional[str] = None
    if req.refresh_prompt:
        prev_txt = ""
        next_txt = ""
        for pos, s_item in enumerate(scenes):
            if int(s_item.get("index", 0)) == scene_index:
                prev_txt = scenes[pos - 1].get("text", "") if pos > 0 else ""
                next_txt = scenes[pos + 1].get("text", "") if pos + 1 < len(scenes) else ""
                break
        lit_tr, _ = video_pipeline.generate_single_scene_literal_prompt(
            scene_text=new_text,
            prev_text=prev_txt,
            next_text=next_txt,
            visual_bible=meta.get("visual_bible"),
            style_key=style_key,
            custom_style_prompt=custom_style,
            ref_style_descriptor=ref_desc,
        )
        new_translated_en = lit_tr

    # 3. Recomponer narracion_completa.wav desde los WAV individuales y recalcular timestamps bajo lock
    cache_bust = int(time.time())
    with _get_project_meta_lock(project_id):
        fresh_meta = json.loads(meta_file.read_text(encoding="utf-8"))
        _sync_project_images_from_disk(proj_dir, fresh_meta)

        master_chunks: list[np.ndarray] = []
        master_sr = sample_rate
        running_t = 0.0

        for sc in fresh_meta.get("scenes", []):
            idx_i = int(sc["index"])
            wav_i = audio_dir / f"scene_{idx_i:03d}.wav"
            if wav_i.exists():
                arr_i, sr_i = sf.read(wav_i, dtype="float32")
                if arr_i.ndim > 1:
                    arr_i = arr_i.mean(axis=1)
                if sr_i != master_sr and len(arr_i) > 10:
                    # Re-muestreo lineal rápido si alguna escena antigua tenía otro sample rate
                    new_len = int(round(len(arr_i) * (master_sr / float(sr_i))))
                    arr_i = np.interp(
                        np.linspace(0.0, 1.0, new_len, dtype=np.float32),
                        np.linspace(0.0, 1.0, len(arr_i), dtype=np.float32),
                        arr_i,
                    ).astype(np.float32)
                master_chunks.append(arr_i)
                dur_i = round(len(arr_i) / float(master_sr), 3)
            else:
                dur_i = float(sc.get("duration_sec", 2.0))
                master_chunks.append(np.zeros(int(master_sr * dur_i), dtype=np.float32))

            st_i = round(running_t, 3)
            en_i = round(running_t + dur_i, 3)
            running_t = en_i

            sc["start_sec"] = st_i
            sc["end_sec"] = en_i
            sc["duration_sec"] = dur_i
            sc["timestamp_label"] = f"{format_mm_ss(st_i)} → {format_mm_ss(en_i)}"

            if idx_i == scene_index:
                sc["text"] = new_text
                sc["narrative_role"] = sc_role
                sc["word_timings"] = final_word_timings
                sc["audio_url"] = f"/projects/{project_id}/audio/scene_{idx_i:03d}.wav?t={cache_bust}"
                if new_translated_en:
                    sc["translated_en"] = new_translated_en
                    sc["image_prompt"] = build_scene_prompt(
                        scene_text=new_text,
                        style_key=style_key,
                        custom_style_prompt=custom_style,
                        ref_style_descriptor=ref_desc,
                        translated_en=new_translated_en,
                        timestamp_label=sc["timestamp_label"],
                    )

        full_master = np.concatenate(master_chunks) if master_chunks else np.zeros(2400, dtype=np.float32)
        sf.write(proj_dir / "narracion_completa.wav", full_master, master_sr, format="WAV", subtype="PCM_16")

        srt_txt = generate_srt_content(fresh_meta.get("scenes", []))
        (proj_dir / "subtitulos_timestamps.srt").write_text(srt_txt, encoding="utf-8")

        fresh_meta["total_duration_sec"] = round(running_t, 2)
        fresh_meta["master_audio_url"] = f"/projects/{project_id}/narracion_completa.wav?t={cache_bust}"
        fresh_meta["srt_url"] = f"/projects/{project_id}/subtitulos_timestamps.srt?t={cache_bust}"
        meta_file.write_text(json.dumps(fresh_meta, ensure_ascii=False, indent=2), encoding="utf-8")
        return fresh_meta


@app.post("/api/project/{project_id}/scene/{scene_index}/upload-image")
def upload_single_scene_image_endpoint(project_id: str, scene_index: int, req: UploadSceneImageRequest):
    """Permite subir o reemplazar manualmente la imagen de cualquier escena sin afectar las demás."""
    proj_dir = PROJECTS_DIR / project_id
    meta_file = proj_dir / "project.json"
    if not meta_file.exists():
        raise HTTPException(status_code=404, detail="Proyecto no encontrado.")

    try:
        raw_bytes = _decode_b64_image(req.image_b64)
        uploaded_im = Image.open(io.BytesIO(raw_bytes)).convert("RGB")
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Archivo de imagen no válido: {exc}") from exc

    with _get_project_meta_lock(project_id):
        meta = json.loads(meta_file.read_text(encoding="utf-8"))
        target_w = int(meta.get("width", 1080))
        target_h = int(meta.get("height", 1920))
        target_sc = next((s for s in meta.get("scenes", []) if int(s.get("index", 0)) == scene_index), None)
        if not target_sc:
            raise HTTPException(status_code=404, detail="Escena no encontrada.")

        fitted = video_pipeline._crop_and_resize_to_target(uploaded_im, target_w, target_h)
        images_dir = proj_dir / "images"
        images_dir.mkdir(parents=True, exist_ok=True)
        dest_img = images_dir / f"scene_{scene_index:03d}.png"
        tmp_img = images_dir / f".tmp_upload_{scene_index:03d}_{uuid.uuid4().hex[:6]}.png"
        fitted.save(tmp_img, format="PNG")
        tmp_img.replace(dest_img)

        ts = int(time.time())
        target_sc["image_url"] = f"/projects/{project_id}/images/scene_{scene_index:03d}.png?t={ts}"
        _sync_project_images_from_disk(proj_dir, meta)
        meta_file.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        return target_sc


@app.post("/api/project/{project_id}/thumbnail")
def generate_project_thumbnail_endpoint(project_id: str, req: GenerateThumbnailRequest):
    """Genera miniatura viral HD (1280x720) y portada de Short (1080x1920) listas para descargar."""
    from studio.thumbnail_generator import generate_project_thumbnails

    proj_dir = PROJECTS_DIR / project_id
    meta_file = proj_dir / "project.json"
    if not meta_file.exists():
        raise HTTPException(status_code=404, detail="Proyecto no encontrado.")

    with _get_project_meta_lock(project_id):
        meta = json.loads(meta_file.read_text(encoding="utf-8"))
        _sync_project_images_from_disk(proj_dir, meta)
        thumb_info = generate_project_thumbnails(
            proj_dir=proj_dir,
            meta=meta,
            hook_text=req.hook_text,
            scene_index=req.scene_index,
        )
        meta["thumbnail_hook"] = thumb_info["hook_text"]
        meta["thumbnail_16_9_url"] = thumb_info["thumbnail_16_9_url"]
        meta["cover_9_16_url"] = thumb_info["cover_9_16_url"]
        meta["thumbnail_primary_url"] = thumb_info["primary_url"]
        create_project_zip(proj_dir, meta)
        meta_file.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        return thumb_info


@app.post("/api/project/{project_id}/ai-cover")
def generate_project_ai_cover_endpoint(project_id: str, req: GenerateAICoverRequest):
    """Genera una portada viral personalizada directamente con Gemini Pro (Nano Banana / Imagen 3)."""
    from studio.thumbnail_generator import _derive_auto_hook_from_scenes

    proj_dir = PROJECTS_DIR / project_id
    meta_file = proj_dir / "project.json"
    if not meta_file.exists():
        raise HTTPException(status_code=404, detail="Proyecto no encontrado.")

    meta = json.loads(meta_file.read_text(encoding="utf-8"))
    scenes = meta.get("scenes") or []
    resolved_aspect = req.aspect_ratio if req.aspect_ratio in ("16:9", "9:16") else (meta.get("aspect_ratio") or "16:9")

    full_script_text = " ".join((s.get("text") or "").strip() for s in scenes).strip()
    manual_hook = (req.hook_text or "").strip()
    concept = video_pipeline.design_viral_cover_concept_from_script(
        full_script_text=full_script_text,
        style_prompt=meta.get("custom_style_prompt") or "",
        avoid_headline=(meta.get("thumbnail_hook") or "") if req.variation else "",
        variation=req.variation,
    )

    if not req.include_text:
        resolved_hook = ""
    elif manual_hook:
        resolved_hook = manual_hook
    else:
        resolved_hook = (concept.get("headline") or "").strip() or _derive_auto_hook_from_scenes(scenes)

    topic_context = full_script_text[:500]
    ref_path = proj_dir / "reference_image.png"

    im, cover_prompt, err_msg = video_pipeline.generate_viral_cover_with_gemini_pro(
        topic_context=topic_context,
        hook_text=resolved_hook,
        aspect_ratio=resolved_aspect,
        style_key=meta.get("style", "none"),
        custom_style_prompt=meta.get("custom_style_prompt") or "",
        reference_image_path=ref_path if ref_path.exists() else None,
        include_text=req.include_text,
        custom_idea=req.custom_idea or "",
        variation=req.variation,
        visual_concept_en=concept.get("visual_concept_en") or "",
    )
    if im is None:
        raise HTTPException(status_code=500, detail=err_msg or "No se pudo generar la portada con Gemini Pro.")

    p_raw = proj_dir / "portada_ia_gemini.png"
    p_16_9 = proj_dir / "miniatura_youtube_1280x720.png"
    p_9_16 = proj_dir / "portada_short_1080x1920.png"
    im.save(p_raw, format="PNG", optimize=True)
    video_pipeline._crop_and_resize_to_target(im, 1280, 720).save(p_16_9, format="PNG", optimize=True)
    video_pipeline._crop_and_resize_to_target(im, 1080, 1920).save(p_9_16, format="PNG", optimize=True)

    ts = int(time.time())
    ai_cover_url = f"/projects/{project_id}/portada_ia_gemini.png?t={ts}"
    thumb_16_9_url = f"/projects/{project_id}/miniatura_youtube_1280x720.png?t={ts}"
    cover_9_16_url = f"/projects/{project_id}/portada_short_1080x1920.png?t={ts}"

    with _get_project_meta_lock(project_id):
        fresh_meta = json.loads(meta_file.read_text(encoding="utf-8"))
        _sync_project_images_from_disk(proj_dir, fresh_meta)
        fresh_meta["thumbnail_hook"] = resolved_hook
        fresh_meta["ai_cover_url"] = ai_cover_url
        fresh_meta["thumbnail_16_9_url"] = thumb_16_9_url
        fresh_meta["cover_9_16_url"] = cover_9_16_url
        fresh_meta["thumbnail_primary_url"] = ai_cover_url
        fresh_meta["ai_cover_prompt"] = cover_prompt
        create_project_zip(proj_dir, fresh_meta)
        meta_file.write_text(json.dumps(fresh_meta, ensure_ascii=False, indent=2), encoding="utf-8")

    return {
        "hook_text": resolved_hook,
        "auto_generated_hook": not bool(manual_hook),
        "aspect_ratio": resolved_aspect,
        "ai_cover_url": ai_cover_url,
        "thumbnail_16_9_url": thumb_16_9_url,
        "cover_9_16_url": cover_9_16_url,
        "primary_url": ai_cover_url,
        "cover_prompt": cover_prompt,
    }


@app.post("/api/project/{project_id}/scene/{scene_index}/image")
def generate_scene_image_endpoint(project_id: str, scene_index: int, req: SceneImageRequest):
    proj_dir = PROJECTS_DIR / project_id
    meta_file = proj_dir / "project.json"
    if not meta_file.exists():
        raise HTTPException(status_code=404, detail="Proyecto no encontrado.")

    dest_img = proj_dir / "images" / f"scene_{scene_index:03d}.png"
    dest_img.parent.mkdir(parents=True, exist_ok=True)

    with _get_project_meta_lock(project_id):
        meta = json.loads(meta_file.read_text(encoding="utf-8"))
        if _sync_project_images_from_disk(proj_dir, meta):
            meta_file.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")

        target_scene = None
        for sc in meta["scenes"]:
            if sc["index"] == scene_index:
                target_scene = sc
                break
        if not target_scene:
            raise HTTPException(status_code=404, detail="Escena no encontrada.")

        # Si se pidió solo generar faltantes (only_if_missing) y la imagen ya existe en disco, NO regenerar ni sobreescribir
        if req.only_if_missing and dest_img.exists() and dest_img.stat().st_size > 1024:
            if not target_scene.get("image_url"):
                target_scene["image_url"] = f"/projects/{project_id}/images/scene_{scene_index:03d}.png?t={int(dest_img.stat().st_mtime)}"
                meta_file.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
            return target_scene

        legacy_markers = (
            "PRIMARY SCENE TO ILLUSTRATE:",
            "Story setting & environment continuity:",
            "world map display",
            "MAIN SUBJECT & ACTION IN FOREGROUND:",
        )
        if req.prompt and req.prompt.strip():
            candidate_p = req.prompt.strip()
            if not any(m in candidate_p for m in legacy_markers):
                target_scene["image_prompt"] = candidate_p

        if any(m in (target_scene.get("image_prompt") or "") for m in legacy_markers):
            target_scene["image_prompt"] = build_scene_prompt(
                scene_text=target_scene["text"],
                style_key=meta.get("style", "cinematic"),
                custom_style_prompt=meta.get("custom_style_prompt"),
                ref_style_descriptor=meta.get("ref_style_descriptor"),
                translated_en=target_scene.get("translated_en"),
            )

        ref_img_path = proj_dir / "reference_style.png"
        strength = req.color_match_strength if req.color_match_strength is not None else float(meta.get("color_match_strength", 0.45))

        # Consistencia automática del personaje Stickman (#5): si no hay imagen de referencia manual,
        # usar la Escena 1 (o la primera escena válida existente) como referencia visual silenciosa.
        effective_ref_path: Optional[Path] = None
        effective_strength = strength
        if ref_img_path.exists() and ref_img_path.stat().st_size > 1024:
            effective_ref_path = ref_img_path
        elif scene_index > 1:
            images_dir_chk = proj_dir / "images"
            candidates = sorted(
                p for p in images_dir_chk.glob("scene_*.png")
                if p.name != f"scene_{scene_index:03d}.png" and p.stat().st_size > 2048
            )
            if candidates:
                effective_ref_path = candidates[0]
                effective_strength = min(strength, 0.22)

        # Semilla derivada por escena para que cada timestamp tenga una composición propia sin repetir encuadres
        base_seed = int(meta.get("seed") or random.randint(1000, 9_999_999))
        meta["seed"] = base_seed
        new_variation = int(target_scene.get("variation", 0)) + (1 if req.variation else 0)
        target_scene["variation"] = new_variation
        scene_seed = base_seed + (scene_index * 137) + 7919 * new_variation
        prompt_to_use = target_scene["image_prompt"]
        narration_to_use = target_scene.get("text") or ""
        visual_bible_copy = meta.get("visual_bible")
        style_key_copy = meta.get("style", "cinematic")
        custom_style_copy = meta.get("custom_style_prompt") or ""
        ref_desc_copy = meta.get("ref_style_descriptor") or ""
        vb_summary = video_pipeline.format_visual_bible_summary(visual_bible_copy)
        width_to_use = meta["width"]
        height_to_use = meta["height"]

    # Generar primero en un archivo temporal para nunca borrar ni corromper una imagen existente si falla la petición
    tmp_dest_img = proj_dir / "images" / f".tmp_scene_{scene_index:03d}_{uuid.uuid4().hex[:6]}.png"
    auto_audit_record: Optional[dict[str, Any]] = None
    try:
        generate_image_for_scene(
            prompt=prompt_to_use,
            width=width_to_use,
            height=height_to_use,
            dest_path=tmp_dest_img,
            seed=scene_seed,
            reference_image_path=effective_ref_path,
            color_match_strength=effective_strength,
            narration_es=narration_to_use,
            visual_bible_summary=vb_summary,
        )
        if not tmp_dest_img.exists() or tmp_dest_img.stat().st_size <= 512:
            raise RuntimeError("El archivo de imagen generado está vacío.")

        # Auto-QC visual en 1 clic silencioso (#4): guardián 2D local + auditoría Gemini Vision (auto-reparar 1x si rompe estilo)
        style_guard_repaired = False
        if req.auto_qc:
            try:
                from studio.style_guard import analyze_2d_style_consistency
                from studio.video_quality_extras import _is_2d_prompt_text
                if _is_2d_prompt_text(f"{style_key_copy} {custom_style_copy} {prompt_to_use}"):
                    sg = analyze_2d_style_consistency(tmp_dest_img, effective_ref_path)
                    if not sg.get("is_2d_consistent", True):
                        if sg.get("has_text_artifact_risk"):
                            strict_prefix = (
                                "STRICTLY ZERO LETTERS, ZERO TEXT, ZERO LABELS, ZERO SIGNS, "
                                "PURE VISUAL METAPHOR ONLY. "
                            )
                        else:
                            strict_prefix = (
                                "STRICT FLAT 2D VECTOR CARTOON ONLY, NO PHOTOGRAPHY, NO 3D RENDER, "
                                "THICK CLEAN BLACK OUTLINES, FLAT MUTED COLORS. "
                            )
                        strict_prompt = strict_prefix + prompt_to_use
                        tmp_sg_img = proj_dir / "images" / f".tmp_sg_{scene_index:03d}_{uuid.uuid4().hex[:6]}.png"
                        try:
                            generate_image_for_scene(
                                prompt=strict_prompt,
                                width=width_to_use,
                                height=height_to_use,
                                dest_path=tmp_sg_img,
                                seed=scene_seed + 541,
                                reference_image_path=effective_ref_path,
                                color_match_strength=effective_strength,
                                narration_es=narration_to_use,
                                visual_bible_summary=vb_summary,
                            )
                            if tmp_sg_img.exists() and tmp_sg_img.stat().st_size > 512:
                                tmp_sg_img.replace(tmp_dest_img)
                                prompt_to_use = strict_prompt
                                style_guard_repaired = True
                                auto_audit_record = {
                                    "match_score": 85,
                                    "aligned": True,
                                    "style_consistent": True,
                                    "has_unwanted_text": False,
                                    "reason_es": f"Guardián 2D auto-reparó deriva de estilo ({sg.get('reason')})",
                                    "auto_repaired": True,
                                }
                        except Exception:
                            tmp_sg_img.unlink(missing_ok=True)
            except Exception:
                pass

        has_gemini_cookies = bool(
            (video_pipeline.IMAGE_SETTINGS.get("gemini_1psid") or "").strip()
            and (video_pipeline.IMAGE_SETTINGS.get("gemini_1psidts") or "").strip()
        )
        if req.auto_qc and has_gemini_cookies and not style_guard_repaired:
            try:
                audit_res = video_pipeline.audit_scene_image_alignment_with_gemini_pro(
                    image_path=tmp_dest_img,
                    narration_es=narration_to_use,
                    current_prompt=prompt_to_use,
                    visual_bible=visual_bible_copy,
                    custom_style_prompt=custom_style_copy,
                )
                if not audit_res.get("error") and not audit_res.get("auth_error"):
                    score_val = int(audit_res.get("match_score", 100))
                    auto_audit_record = {
                        "match_score": score_val,
                        "aligned": bool(audit_res.get("aligned", score_val >= 75)),
                        "style_consistent": bool(audit_res.get("style_consistent", True)),
                        "has_unwanted_text": bool(audit_res.get("has_unwanted_text", False)),
                        "reason_es": str(audit_res.get("reason_es") or "").strip(),
                        "auto_repaired": False,
                    }
                    needs_repair = bool(
                        audit_res.get("has_unwanted_text")
                        or (not audit_res.get("style_consistent", True))
                        or score_val < 68
                    )
                    improved_en = str(audit_res.get("improved_scene_en") or "").strip()
                    if needs_repair and improved_en:
                        repaired_prompt = build_scene_prompt(
                            scene_text=narration_to_use,
                            style_key=style_key_copy,
                            custom_style_prompt=custom_style_copy,
                            ref_style_descriptor=ref_desc_copy,
                            translated_en=improved_en,
                            global_context_en=vb_summary or None,
                        )
                        tmp_repair_img = proj_dir / "images" / f".tmp_repair_{scene_index:03d}_{uuid.uuid4().hex[:6]}.png"
                        try:
                            generate_image_for_scene(
                                prompt=repaired_prompt,
                                width=width_to_use,
                                height=height_to_use,
                                dest_path=tmp_repair_img,
                                seed=scene_seed + 997,
                                reference_image_path=effective_ref_path,
                                color_match_strength=effective_strength,
                                narration_es=narration_to_use,
                                visual_bible_summary=vb_summary,
                            )
                            if tmp_repair_img.exists() and tmp_repair_img.stat().st_size > 512:
                                tmp_repair_img.replace(tmp_dest_img)
                                prompt_to_use = repaired_prompt
                                auto_audit_record["auto_repaired"] = True
                        except Exception:
                            tmp_repair_img.unlink(missing_ok=True)
            except Exception:
                pass

        tmp_dest_img.replace(dest_img)
        JOB_MANAGER.record_gemini_ok()
    except Exception as exc:
        try:
            tmp_dest_img.unlink(missing_ok=True)
        except Exception:
            pass
        JOB_MANAGER.record_gemini_error(str(exc))
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    # Re-leer project.json fresco bajo lock para nunca pisar otras escenas generadas mientras tanto
    with _get_project_meta_lock(project_id):
        fresh_meta = json.loads(meta_file.read_text(encoding="utf-8"))
        _sync_project_images_from_disk(proj_dir, fresh_meta)
        fresh_meta["seed"] = base_seed
        updated_scene = None
        for sc in fresh_meta["scenes"]:
            if sc["index"] == scene_index:
                sc["image_prompt"] = prompt_to_use
                sc["variation"] = new_variation
                sc["image_url"] = f"/projects/{project_id}/images/scene_{scene_index:03d}.png?t={int(time.time())}"
                if auto_audit_record is not None:
                    sc["visual_audit"] = auto_audit_record
                else:
                    sc.pop("visual_audit", None)
                updated_scene = sc
                break
        meta_file.write_text(json.dumps(fresh_meta, ensure_ascii=False, indent=2), encoding="utf-8")
        return updated_scene or target_scene


def _mask_key(val: str) -> str:
    val = (val or "").strip()
    return (val[:4] + "…" + val[-3:]) if len(val) > 8 else ""


def _sanitize_gemini_api_key(raw_val: str) -> str:
    """Extrae únicamente una API Key real de Google AI Studio (AIza...), evitando que un comando cURL pegado por error rompa las URLs."""
    m = re.search(r"\b(AIza[0-9A-Za-z_-]{28,48})\b", (raw_val or "").strip())
    return m.group(1) if m else ""


# Limpiar al arranque si settings.json tenía un cURL pegado por error en gemini_api_key
if video_pipeline.IMAGE_SETTINGS.get("gemini_api_key"):
    _cleaned_startup_key = _sanitize_gemini_api_key(str(video_pipeline.IMAGE_SETTINGS.get("gemini_api_key") or ""))
    if _cleaned_startup_key != video_pipeline.IMAGE_SETTINGS.get("gemini_api_key"):
        video_pipeline.IMAGE_SETTINGS["gemini_api_key"] = _cleaned_startup_key
        try:
            SETTINGS_FILE.write_text(json.dumps(video_pipeline.IMAGE_SETTINGS, indent=2), encoding="utf-8")
        except Exception:
            pass


@app.get("/api/settings")
def get_settings_endpoint():
    s = video_pipeline.IMAGE_SETTINGS
    tok = s.get("hf_token") or ""
    gem = _sanitize_gemini_api_key(str(s.get("gemini_api_key") or ""))
    psid = s.get("gemini_1psid") or ""
    psidts = s.get("gemini_1psidts") or ""
    osid = s.get("gemini_osid") or ""
    clist = s.get("gemini_cookies_list") or []
    if not osid and clist:
        for c in clist:
            if c.get("name") in ("OSID", "__Secure-OSID") and c.get("value"):
                osid = c["value"]
                break
    rw = s.get("runware_api_key") or ""
    tog = s.get("together_api_key") or ""
    fal = s.get("fal_api_key") or ""
    cnames = [c.get("name") for c in clist if c.get("name")]
    return {
        "provider": "gemini_pro",
        "has_gemini_pro": bool(psid and psidts),
        "has_gemini_pro_psid": bool(psid),
        "has_gemini_pro_psidts": bool(psidts),
        "has_gemini_pro_osid": bool(osid),
        "has_gemini_pro_sid": bool("SID" in cnames),
        "has_gemini_pro_ssid": bool("SSID" in cnames),
        "gemini_pro_hint": _mask_key(psid),
        "gemini_pro_ts_hint": _mask_key(psidts),
        "gemini_pro_osid_hint": _mask_key(osid),
        "gemini_cookies_count": len(clist),
        "gemini_cookies_names": cnames,
        "gemini_authuser": max(0, min(9, int(s.get("gemini_authuser") or 0))),
        "has_gemini": bool(gem),
        "gemini_hint": _mask_key(gem),
        "has_token": bool(tok),
        "token_hint": _mask_key(tok),
        "has_runware": bool(rw),
        "runware_hint": _mask_key(rw),
        "has_together": bool(tog),
        "together_hint": _mask_key(tog),
        "has_fal": bool(fal),
        "fal_hint": _mask_key(fal),
        "allow_fallback": False,
    }


def _clear_gemini_webapi_cache() -> None:
    import tempfile
    for cdir in (
        Path(tempfile.gettempdir()) / "gemini_webapi",
        Path(os.path.expandvars(r"%TEMP%\gemini_webapi")),
    ):
        try:
            if cdir.exists():
                for f in cdir.glob(".cached_cookies_*.json"):
                    try:
                        f.unlink(missing_ok=True)
                    except Exception:
                        pass
        except Exception:
            pass


def _parse_cookie_block(raw_text: str) -> list[dict[str, str]]:
    """Extrae TODAS las cookies desde cualquier formato de F12:
    - Copy as cURL (cmd / bash)
    - Copy as PowerShell
    - Copy as fetch / Node.js
    - Copy request headers (cookie: ...)
    - Tabla de Application -> Cookies
    """
    raw = (raw_text or "").strip()
    if not raw:
        return []

    by_name: dict[str, dict[str, str]] = {}

    def _add_cookie(name: str, val: str, dom: str = "") -> None:
        n = name.strip().strip("\"'^\\`")
        v = val.strip().strip("\"'^\\")
        # Limpiar escapes de PowerShell (`$ -> $, `" -> ") y de Windows CMD (^$ -> $, ^& -> &, ^^ -> ^)
        v = (
            v.replace("`$", "$")
            .replace('`"', '"')
            .replace("^$", "$")
            .replace("^&", "&")
            .replace("^%", "%")
            .replace("^^", "^")
        )
        if not n or not v or n.lower() in ("cookie", "path", "domain", "expires", "max-age", "secure", "httponly", "samesite"):
            return
        if "cookie:" in n.lower():
            n = re.split(r"cookie:\s*", n, flags=re.IGNORECASE)[-1].strip()
        n = re.sub(r"^[^a-zA-Z0-9_-]+", "", n).strip()
        if not n:
            return
        if not dom:
            dom = "gemini.google.com" if n in ("OSID", "__Secure-OSID", "COMPASS") else ".google.com"
        by_name[n] = {"name": n, "value": v, "domain": dom}

    # 1. Formato 'Copy as PowerShell': New-Object System.Net.Cookie("NAME", "VALUE", "/", "DOMAIN")
    ps_matches = re.findall(
        r'System\.Net\.Cookie\(\s*["\']([^"\']+)["\']\s*,\s*["\']([^"\']+)["\']\s*,\s*["\'][^"\']*["\']\s*,\s*["\']([^"\']+)["\']\s*\)',
        raw,
    )
    for n, v, d in ps_matches:
        _add_cookie(n, v, d)
    if by_name:
        return list(by_name.values())

    # Limpiar escapes de Windows CMD (Copy as cURL cmd usa ^" y ^\^" y ^&, y <input> elimina saltos de línea dejando ^ sueltos)
    cleaned = re.sub(r"\^\r?\n\s*", " ", raw)
    cleaned = cleaned.replace('^\\^"', '"').replace('^"', '"').replace("^'", "'")
    cleaned = re.sub(r"\^([&%|<>$=;:{}^ ])", r"\1", cleaned)

    # 2. Formato 'Copy as cURL' (-H "cookie: ..." / -b "..." / --cookie "...") o 'Copy as fetch' o headers
    cookie_strings: list[str] = []
    for pat in (
        r'(?i)(?:-H|--header)\s+["\']cookie:\s*([^"\']+)["\']',
        r'(?i)(?:-b|--cookie)\s+["\']([^"\']+)["\']',
        r'["\']?cookie["\']?\s*:\s*["\']([^"\']+)["\']',
        r'(?im)^cookie\s*:\s*(.+)$',
        r'(?im)\bcookie:\s*([^\r\n"\']+)',
    ):
        for m in re.finditer(pat, cleaned):
            cookie_strings.append(m.group(1).strip())

    if cookie_strings:
        for c_str in cookie_strings:
            for pair in c_str.split(";"):
                if "=" in pair:
                    k, v = pair.split("=", 1)
                    _add_cookie(k, v)
        if by_name:
            return list(by_name.values())

    # 3. Formato Tabla F12 (separado por tabuladores)
    if "\t" in raw:
        for line in raw.splitlines():
            parts = [p.strip() for p in line.split("\t") if p.strip()]
            if len(parts) >= 2:
                name, val = parts[0], parts[1]
                dom = ".google.com"
                for p in parts[2:]:
                    if "google.com" in p:
                        dom = p
                        break
                if name in ("OSID", "__Secure-OSID", "COMPASS") and dom == ".google.com":
                    dom = "gemini.google.com"
                _add_cookie(name, val, dom)
        if by_name:
            return list(by_name.values())

    # 4. Formato cadena directa k1=v1; k2=v2
    if ";" in cleaned and "=" in cleaned:
        for pair in cleaned.split(";"):
            if "=" in pair:
                k, v = pair.split("=", 1)
                _add_cookie(k, v)
        if by_name:
            return list(by_name.values())

    return []


@app.post("/api/settings")
def save_settings_endpoint(req: SettingsRequest):
    # Exigir Gemini Pro exclusivamente para generación de imágenes/portadas
    video_pipeline.IMAGE_SETTINGS["provider"] = "gemini_pro"
    video_pipeline.IMAGE_SETTINGS["allow_fallback"] = False
    routed_curl_from_gem: Optional[str] = None
    if req.gemini_api_key is not None:
        val_gem = req.gemini_api_key.strip()
        if val_gem.startswith("hf_"):
            video_pipeline.IMAGE_SETTINGS["hf_token"] = val_gem
            video_pipeline._EXHAUSTED_HF_TOKENS.clear()
        elif not val_gem:
            video_pipeline.IMAGE_SETTINGS["gemini_api_key"] = ""
        else:
            clean_aiza = _sanitize_gemini_api_key(val_gem)
            if clean_aiza:
                video_pipeline.IMAGE_SETTINGS["gemini_api_key"] = clean_aiza
            elif _parse_cookie_block(val_gem):
                # El usuario pegó su comando cURL / PowerShell en la caja de API Key: redirigirlo a las cookies de Gemini Pro
                routed_curl_from_gem = val_gem
                video_pipeline.IMAGE_SETTINGS["gemini_api_key"] = _sanitize_gemini_api_key(
                    str(video_pipeline.IMAGE_SETTINGS.get("gemini_api_key") or "")
                )

    cookie_updated = False
    prev_psid = str(video_pipeline.IMAGE_SETTINGS.get("gemini_1psid") or "").strip()
    if req.gemini_authuser is not None:
        video_pipeline.IMAGE_SETTINGS["gemini_authuser"] = max(0, min(9, int(req.gemini_authuser)))
        _clear_gemini_webapi_cache()
    existing = {
        c.get("name"): c
        for c in (video_pipeline.IMAGE_SETTINGS.get("gemini_cookies_list") or [])
        if c.get("name") and c.get("value")
    }

    # 1. Si se envía comando cURL completo o bloque de cookies, tiene prioridad máxima
    curl_candidates = [req.gemini_curl, routed_curl_from_gem, req.gemini_osid, req.gemini_1psid, req.gemini_1psidts]
    for raw_field in curl_candidates:
        if raw_field:
            val = raw_field.strip()
            multi = _parse_cookie_block(val)
            if multi and len(multi) >= 2:
                new_psid = next((c["value"] for c in multi if c.get("name") == "__Secure-1PSID" and c.get("value")), "")
                same_session = bool(not new_psid or not prev_psid or new_psid == prev_psid)
                # Conservar OSID, __Secure-OSID y COMPASS previos solo si pertenece a la misma sesión de navegador
                prev_osid_plain = existing.get("OSID") if same_session else None
                prev_osid_secure = existing.get("__Secure-OSID") if same_session else None
                prev_compass_cookie = existing.get("COMPASS") if same_session else None
                if not same_session:
                    video_pipeline.IMAGE_SETTINGS["gemini_osid"] = ""
                existing.clear()
                if prev_osid_plain:
                    existing["OSID"] = {"name": "OSID", "value": prev_osid_plain["value"], "domain": "gemini.google.com"}
                if prev_osid_secure:
                    existing["__Secure-OSID"] = {"name": "__Secure-OSID", "value": prev_osid_secure["value"], "domain": "gemini.google.com"}
                if prev_compass_cookie:
                    existing["COMPASS"] = prev_compass_cookie
                for c in multi:
                    existing[c["name"]] = c
                    if c["name"] == "__Secure-1PSID":
                        video_pipeline.IMAGE_SETTINGS["gemini_1psid"] = c["value"]
                    elif c["name"] == "__Secure-1PSIDTS":
                        video_pipeline.IMAGE_SETTINGS["gemini_1psidts"] = c["value"]
                    elif c["name"] == "__Secure-OSID":
                        video_pipeline.IMAGE_SETTINGS["gemini_osid"] = c["value"]
                    elif c["name"] == "OSID" and not video_pipeline.IMAGE_SETTINGS.get("gemini_osid"):
                        video_pipeline.IMAGE_SETTINGS["gemini_osid"] = c["value"]
                if req.gemini_authuser is None:
                    m_u = re.search(r"gemini\.google\.com/u/(\d+)/", val) or re.search(r"[?&]authuser=(\d+)", val)
                    if m_u:
                        video_pipeline.IMAGE_SETTINGS["gemini_authuser"] = max(0, min(9, int(m_u.group(1))))
                    elif "gemini.google.com/" in val:
                        video_pipeline.IMAGE_SETTINGS["gemini_authuser"] = 0
                cookie_updated = True
                break

    # 2. Procesar campos individuales si no venían en bloque multi-cookie
    if not cookie_updated:
        for raw_field, target_key in (
            (req.gemini_1psid, "gemini_1psid"),
            (req.gemini_1psidts, "gemini_1psidts"),
            (req.gemini_osid, "gemini_osid"),
        ):
            if raw_field is not None:
                val = raw_field.strip()
                if not val:
                    continue
                multi = _parse_cookie_block(val)
                if multi:
                    for c in multi:
                        existing[c["name"]] = c
                        if c["name"] == "__Secure-1PSID":
                            video_pipeline.IMAGE_SETTINGS["gemini_1psid"] = c["value"]
                        elif c["name"] == "__Secure-1PSIDTS":
                            video_pipeline.IMAGE_SETTINGS["gemini_1psidts"] = c["value"]
                        elif c["name"] == "__Secure-OSID":
                            video_pipeline.IMAGE_SETTINGS["gemini_osid"] = c["value"]
                    cookie_updated = True
                else:
                    if val.startswith("sidts-"):
                        video_pipeline.IMAGE_SETTINGS["gemini_1psidts"] = val
                        existing["__Secure-1PSIDTS"] = {"name": "__Secure-1PSIDTS", "value": val, "domain": ".google.com"}
                        existing["__Secure-3PSIDTS"] = {"name": "__Secure-3PSIDTS", "value": val, "domain": ".google.com"}
                    elif target_key == "gemini_osid":
                        if "ACgYKARoS" in val:
                            existing["OSID"] = {"name": "OSID", "value": val, "domain": "gemini.google.com"}
                        else:
                            video_pipeline.IMAGE_SETTINGS["gemini_osid"] = val
                            existing["__Secure-OSID"] = {"name": "__Secure-OSID", "value": val, "domain": "gemini.google.com"}
                    elif target_key == "gemini_1psid":
                        if "ACgYKAWcS" in val:
                            existing["__Secure-3PSID"] = {"name": "__Secure-3PSID", "value": val, "domain": ".google.com"}
                        else:
                            video_pipeline.IMAGE_SETTINGS["gemini_1psid"] = val
                            existing["__Secure-1PSID"] = {"name": "__Secure-1PSID", "value": val, "domain": ".google.com"}
                    else:
                        video_pipeline.IMAGE_SETTINGS[target_key] = val
                    cookie_updated = True

    # 3. Soporte para SID y SSID explícitos si se proporcionan por separado
    if req.gemini_sid is not None and req.gemini_sid.strip():
        existing["SID"] = {"name": "SID", "value": req.gemini_sid.strip(), "domain": ".google.com"}
        cookie_updated = True
    if req.gemini_ssid is not None and req.gemini_ssid.strip():
        existing["SSID"] = {"name": "SSID", "value": req.gemini_ssid.strip(), "domain": ".google.com"}
        cookie_updated = True

    if cookie_updated:
        # Asegurar concordancia de las claves raíz SIN borrar OSID ni sobreescribir __Secure-3PSID
        if video_pipeline.IMAGE_SETTINGS.get("gemini_1psid"):
            existing["__Secure-1PSID"] = {"name": "__Secure-1PSID", "value": video_pipeline.IMAGE_SETTINGS["gemini_1psid"], "domain": ".google.com"}
        if video_pipeline.IMAGE_SETTINGS.get("gemini_1psidts"):
            existing["__Secure-1PSIDTS"] = {"name": "__Secure-1PSIDTS", "value": video_pipeline.IMAGE_SETTINGS["gemini_1psidts"], "domain": ".google.com"}
        osid_root = video_pipeline.IMAGE_SETTINGS.get("gemini_osid") or ""
        if osid_root:
            if "ACgYKARoS" in osid_root:
                existing["OSID"] = {"name": "OSID", "value": osid_root, "domain": "gemini.google.com"}
            else:
                existing["__Secure-OSID"] = {"name": "__Secure-OSID", "value": osid_root, "domain": "gemini.google.com"}
        video_pipeline.IMAGE_SETTINGS["gemini_cookies_list"] = list(existing.values())
        _clear_gemini_webapi_cache()

    if req.runware_api_key is not None:
        video_pipeline.IMAGE_SETTINGS["runware_api_key"] = req.runware_api_key.strip()
    if req.together_api_key is not None:
        video_pipeline.IMAGE_SETTINGS["together_api_key"] = req.together_api_key.strip()
    if req.fal_api_key is not None:
        video_pipeline.IMAGE_SETTINGS["fal_api_key"] = req.fal_api_key.strip()
    if req.hf_token is not None:
        video_pipeline.IMAGE_SETTINGS["hf_token"] = req.hf_token.strip()
        video_pipeline._EXHAUSTED_HF_TOKENS.clear()
    video_pipeline.IMAGE_SETTINGS["provider"] = "gemini_pro"
    video_pipeline.IMAGE_SETTINGS["allow_fallback"] = False

    SETTINGS_FILE.write_text(json.dumps(video_pipeline.IMAGE_SETTINGS, indent=2), encoding="utf-8")
    if cookie_updated:
        JOB_MANAGER.notify_gemini_cookies_updated()
    return get_settings_endpoint()


@app.post("/api/gemini-pro/verify-session")
def verify_gemini_pro_session_endpoint():
    """Verifica en tiempo real con Google si las cookies guardadas de Gemini Pro siguen activas y válidas."""
    import curl_cffi.requests as requests

    s = video_pipeline.IMAGE_SETTINGS
    psid = (s.get("gemini_1psid") or "").strip()
    psidts = (s.get("gemini_1psidts") or "").strip()
    osid = (s.get("gemini_osid") or "").strip()
    clist = s.get("gemini_cookies_list") or []
    authuser = max(0, min(9, int(s.get("gemini_authuser") or 0)))

    def _extract_gemini_email(html_text: str) -> str:
        m = re.search(r'"oPEP7c"\s*:\s*"([^"@\s]+@[^"\s]+)"', html_text or "")
        if m:
            return m.group(1)
        for cand in re.findall(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}", html_text or ""):
            dom = cand.rsplit("@", 1)[-1].lower()
            if dom not in ("google.com", "example.com", "gstatic.com"):
                return cand
        return ""

    if not psid:
        return {
            "valid": False,
            "status": "missing_cookies",
            "authuser": authuser,
            "active_email": "",
            "available_accounts": [],
            "message": "Falta guardar las cookies de sesión de Gemini Pro. Pega el comando cURL cmd copiado de F12.",
            "cookies_count": len(clist),
        }

    c_names = {c.get("name") for c in clist if c.get("name")}
    has_sid = "SID" in c_names
    has_ssid = "SSID" in c_names

    session = requests.Session(impersonate="chrome124")
    for c in clist:
        n = c.get("name")
        v = c.get("value")
        d = c.get("domain", ".google.com")
        if n and v:
            session.cookies.set(n, v, domain=d)

    if psid:
        session.cookies.set("__Secure-1PSID", psid, domain=".google.com")
    if psidts:
        session.cookies.set("__Secure-1PSIDTS", psidts, domain=".google.com")
    if osid:
        if "ACgYKARoS" in osid:
            session.cookies.set("OSID", osid, domain="gemini.google.com")
        else:
            session.cookies.set("__Secure-OSID", osid, domain="gemini.google.com")

    def _probe_available_accounts(prefetched_idx: Optional[int] = None, prefetched_resp: Any = None) -> list[dict[str, Any]]:
        avail: list[dict[str, Any]] = []
        for idx in range(4):
            try:
                if prefetched_idx == idx and prefetched_resp is not None:
                    resp = prefetched_resp
                else:
                    u_url = f"https://gemini.google.com/u/{idx}/app" if idx > 0 else "https://gemini.google.com/app"
                    resp = session.get(u_url, timeout=8, allow_redirects=False)
                if resp.status_code == 200 and '"SNlM0e"' in resp.text:
                    avail.append({"authuser": idx, "email": _extract_gemini_email(resp.text)})
                elif idx > 0 and resp.status_code in (301, 302, 303, 307, 308):
                    break
            except Exception:
                if idx > 0:
                    break
        return avail

    try:
        target_url = f"https://gemini.google.com/u/{authuser}/app" if authuser > 0 else "https://gemini.google.com/app"
        r = session.get(target_url, timeout=12, allow_redirects=False)
        # Si devuelve redirección HTTP hacia accounts.google.com / ServiceLogin o fuera de la ranura /u/N/:
        if r.status_code in (301, 302, 303, 307, 308):
            loc = r.headers.get("location", "")
            if "accounts.google.com" in loc or "ServiceLogin" in loc:
                missing_note = ""
                if not has_sid or not has_ssid:
                    missing_note = " (Faltan las cookies maestras SID y SSID. Al copiar solo 3 cookies sueltas, Google rechaza la sesión. Usa 'Copy as cURL (cmd)' desde Network/Red para capturar las 18 cookies en 1 clic)."
                return {
                    "valid": False,
                    "status": "unauthenticated",
                    "authuser": authuser,
                    "active_email": "",
                    "available_accounts": [],
                    "message": f"Google rechazó la sesión y redirigió al login{missing_note}",
                    "cookies_count": len(clist),
                }
            if authuser > 0 and ("gemini.google.com/u/0" in loc or "gemini.google.com/app" in loc or loc.startswith("/u/0")):
                avail = _probe_available_accounts()
                if not avail:
                    return {
                        "valid": False,
                        "status": "rotated_or_guest",
                        "authuser": authuser,
                        "active_email": "",
                        "available_accounts": [],
                        "message": (
                            "⚠️ La cookie temporal __Secure-1PSIDTS rotó en el navegador. "
                            "Solución: En gemini.google.com abre F12 → Network (Red), haz clic derecho en la última fila ('batchexecute', 'StreamGenerate' o 'log') → Copy → Copy as PowerShell (o Copy as cURL cmd), pégalo arriba y pulsa ⚡ Sincronizar Sesión."
                        ),
                        "cookies_count": len(clist),
                    }
                return {
                    "valid": False,
                    "status": "invalid_authuser",
                    "authuser": authuser,
                    "active_email": "",
                    "available_accounts": avail,
                    "message": f"⚠️ La ranura /u/{authuser}/ no está abierta en esta sesión de Chrome (Google redirigió a {loc}). Selecciona una de las cuentas disponibles arriba.",
                    "cookies_count": len(clist),
                }

        # Si Google rotó __Secure-1PSIDTS en la respuesta Set-Cookie, guardarla inmediatamente
        live_ts = session.cookies.get("__Secure-1PSIDTS")
        if live_ts and live_ts != psidts:
            s["gemini_1psidts"] = live_ts
            for c in clist:
                if c.get("name") in ("__Secure-1PSIDTS", "__Secure-3PSIDTS"):
                    c["value"] = live_ts
            SETTINGS_FILE.write_text(json.dumps(s, indent=2), encoding="utf-8")

        # Si responde HTTP 200 pero Google rechazó __Secure-1PSIDTS o muestra Sign in (sin token autenticado SNlM0e):
        has_snlm0e = '"SNlM0e"' in r.text
        is_guest = (
            not has_snlm0e
            or ">Sign in<" in r.text
            or ">Iniciar sesión<" in r.text
        )
        if is_guest:
            msg_guest = (
                "⚠️ La cookie temporal __Secure-1PSIDTS rotó en el navegador. "
                "Solución: En gemini.google.com abre F12 → Network (Red), haz clic derecho en la última fila ('batchexecute', 'StreamGenerate' o 'log') → Copy → Copy as PowerShell (o Copy as cURL cmd), pégalo arriba y pulsa ⚡ Sincronizar Sesión."
            )
            JOB_MANAGER.record_gemini_error(msg_guest, is_fatal=True)
            return {
                "valid": False,
                "status": "rotated_or_guest",
                "authuser": authuser,
                "active_email": "",
                "available_accounts": [],
                "message": msg_guest,
                "cookies_count": len(clist),
            }

        active_email = _extract_gemini_email(r.text)
        available_accounts = _probe_available_accounts(prefetched_idx=authuser, prefetched_resp=r)
        acct_label = active_email or f"/u/{authuser}/"
        JOB_MANAGER.record_gemini_ok(email=active_email)
        return {
            "valid": True,
            "status": "authenticated",
            "authuser": authuser,
            "active_email": active_email,
            "available_accounts": available_accounts,
            "message": f"✅ ¡Sesión de Gemini Pro verificada y activa con Google! Cuenta: {acct_label} (/u/{authuser}/ · {len(clist)} cookies sincronizadas · Token SNlM0e confirmado).",
            "cookies_count": len(clist),
        }
    except Exception as e:
        return {
            "valid": False,
            "status": "network_error",
            "authuser": authuser,
            "active_email": "",
            "available_accounts": [],
            "message": f"Error verificando cookies con Google: {e}",
            "cookies_count": len(clist),
        }


@app.post("/api/gemini-pro/login-browser")
def gemini_pro_login_browser_endpoint():
    """Abre una ventana de Chrome/Edge en https://gemini.google.com/app y captura automáticamente
    TODAS las cookies de sesión (__Secure-1PSID, __Secure-1PSIDTS, OSID, SID, etc.) en cuanto el usuario inicia sesión."""
    import subprocess
    import curl_cffi.requests

    browser_exe = None
    for candidate in (
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    ):
        if Path(candidate).exists():
            browser_exe = candidate
            break
    if not browser_exe:
        raise HTTPException(status_code=500, detail="No se encontró Google Chrome ni Microsoft Edge instalado.")

    profile_dir = (BASE_DIR / ".gemini_pro_browser").resolve()
    profile_dir.mkdir(parents=True, exist_ok=True)
    port = 9234

    # Forzar ventana visible (SW_SHOWNORMAL = 1) aunque el servidor corra en segundo plano
    si = None
    if os.name == "nt":
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        si.wShowWindow = 1  # SW_SHOWNORMAL

    proc = subprocess.Popen(
        [
            browser_exe,
            f"--user-data-dir={profile_dir}",
            f"--remote-debugging-port={port}",
            "--remote-allow-origins=*",
            "--no-first-run",
            "--no-default-browser-check",
            "--new-window",
            "https://gemini.google.com/app",
        ],
        startupinfo=si,
    )

    # Traer la ventana de Chrome al frente del escritorio en Windows
    if os.name == "nt":
        try:
            import ctypes
            time.sleep(1.2)
            user32 = ctypes.windll.user32
            WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
            def _bring_to_front(hwnd, lparam):
                length = user32.GetWindowTextLengthW(hwnd)
                if length > 0:
                    buf = ctypes.create_unicode_buffer(length + 1)
                    user32.GetWindowTextW(hwnd, buf, length + 1)
                    if "Gemini" in buf.value or "accounts.google" in buf.value.lower():
                        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
                        user32.SetForegroundWindow(hwnd)
                return True
            user32.EnumWindows(WNDENUMPROC(_bring_to_front), 0)
        except Exception:
            pass

    found_psid = ""
    found_psidts = ""
    found_osid = ""
    found_cookies_list: list[dict[str, str]] = []
    deadline = time.time() + 180.0

    try:
        while time.time() < deadline:
            if proc.poll() is not None:
                break
            try:
                tabs_resp = requests.get(f"http://127.0.0.1:{port}/json", timeout=2)
                if tabs_resp.status_code == 200:
                    tabs = tabs_resp.json()
                    ws_url = None
                    on_gemini_app = False
                    for tb in tabs:
                        tb_url = tb.get("url") or ""
                        if tb.get("webSocketDebuggerUrl") and tb_url.startswith("https://gemini.google.com") and "accounts.google.com" not in tb_url:
                            ws_url = tb["webSocketDebuggerUrl"]
                            on_gemini_app = True
                            break

                    if ws_url and on_gemini_app:
                        with curl_cffi.requests.Session() as sess:
                            ws = sess.ws_connect(ws_url)
                            # Verificar en el DOM vivo que la página tiene sesión autenticada real (WIZ_global_data.SNlM0e presente y sin botón Sign in)
                            ws.send_json({
                                "id": 1,
                                "method": "Runtime.evaluate",
                                "params": {
                                    "expression": "Boolean(window.WIZ_global_data && window.WIZ_global_data.SNlM0e && !document.querySelector('a[href*=\"ServiceLogin\"]'))",
                                    "returnByValue": True,
                                },
                            })
                            eval_msg = ws.recv_json()
                            is_live_auth = bool(((eval_msg.get("result") or {}).get("result") or {}).get("value"))
                            if is_live_auth:
                                # Esperar 2.5s a que RotateCookiesPage termine su rotación inicial de __Secure-1PSIDTS
                                time.sleep(2.5)
                                ws.send_json({"id": 2, "method": "Network.getAllCookies"})
                                msg = ws.recv_json()
                            else:
                                msg = {}
                            ws.close()

                        cookies = (msg.get("result") or {}).get("cookies") or []
                        cmap = {
                            c.get("name"): c.get("value")
                            for c in cookies
                            if "google.com" in (c.get("domain") or "")
                        }
                        has_gemini_osid = bool(cmap.get("OSID") or cmap.get("__Secure-OSID"))
                        if is_live_auth and cmap.get("__Secure-1PSID") and has_gemini_osid and (cmap.get("SID") or cmap.get("__Secure-1PAPISID") or cmap.get("SSID")):
                            found_psid = cmap["__Secure-1PSID"]
                            found_psidts = cmap.get("__Secure-1PSIDTS", "")
                            found_osid = cmap.get("__Secure-OSID") or cmap.get("OSID") or ""
                            found_cookies_list = [
                                {
                                    "name": str(c.get("name")),
                                    "value": str(c.get("value")),
                                    "domain": str(c.get("domain") or ".google.com"),
                                }
                                for c in cookies
                                if "google.com" in (c.get("domain") or "") and c.get("name") and c.get("value")
                            ]
                            break
            except Exception:
                pass
            time.sleep(1.5)
    finally:
        try:
            proc.terminate()
        except Exception:
            pass

    if not found_psid:
        raise HTTPException(
            status_code=400,
            detail="No se detectó inicio de sesión completo en gemini.google.com antes de cerrar la ventana. Inténtalo de nuevo y espera a que cargue el chat de Gemini con tu cuenta iniciada.",
        )

    _clear_gemini_webapi_cache()
    video_pipeline.IMAGE_SETTINGS["gemini_1psid"] = found_psid
    video_pipeline.IMAGE_SETTINGS["gemini_1psidts"] = found_psidts
    if found_osid:
        video_pipeline.IMAGE_SETTINGS["gemini_osid"] = found_osid
    video_pipeline.IMAGE_SETTINGS["gemini_cookies_list"] = found_cookies_list
    video_pipeline.IMAGE_SETTINGS["provider"] = "gemini_pro"
    SETTINGS_FILE.write_text(json.dumps(video_pipeline.IMAGE_SETTINGS, indent=2), encoding="utf-8")
    JOB_MANAGER.notify_gemini_cookies_updated()
    return get_settings_endpoint()


_PROJECT_RENDER_LOCKS: dict[str, threading.Lock] = {}
_PROJECT_RENDER_LOCKS_MUTEX = threading.Lock()


def _get_project_render_lock(project_id: str) -> threading.Lock:
    with _PROJECT_RENDER_LOCKS_MUTEX:
        if project_id not in _PROJECT_RENDER_LOCKS:
            _PROJECT_RENDER_LOCKS[project_id] = threading.Lock()
        return _PROJECT_RENDER_LOCKS[project_id]


@app.post("/api/project/{project_id}/render")
def render_video_endpoint(project_id: str, req: RenderVideoRequest):
    proj_dir = PROJECTS_DIR / project_id
    meta_file = proj_dir / "project.json"
    if not meta_file.exists():
        raise HTTPException(status_code=404, detail="Proyecto no encontrado.")

    lock = _get_project_render_lock(project_id)
    if not lock.acquire(blocking=False):
        raise HTTPException(status_code=409, detail="Ya se está renderizando este video. Por favor espera a que termine.")

    try:
        with _get_project_meta_lock(project_id):
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
            _sync_project_images_from_disk(proj_dir, meta)
            meta["transition"] = req.transition
            meta["transition_duration"] = req.transition_duration
            meta["subtitle_style"] = req.subtitle_style
            meta["camera_effect"] = req.camera_effect
            meta["bg_music"] = req.bg_music
            meta["bg_music_volume"] = req.bg_music_volume

        custom_music_file = proj_dir / "custom_bg_music.bin"
        if req.custom_music_b64:
            try:
                custom_music_file.write_bytes(_decode_b64_image(req.custom_music_b64))
            except Exception as exc:
                print(f"Aviso al guardar música personalizada en render: {exc}")

        eff_bg_music, eff_custom_music = _resolve_music_selection(
            req.bg_music,
            custom_music_file if custom_music_file.exists() else None,
            scenes=meta.get("scenes"),
        )

        render_project_video(
            project_dir=proj_dir,
            scenes=meta["scenes"],
            width=meta["width"],
            height=meta["height"],
            burn_subtitles=req.burn_subtitles,
            transition=req.transition,
            transition_duration=req.transition_duration,
            subtitle_style=req.subtitle_style,
            camera_effect=req.camera_effect,
            bg_music=eff_bg_music,
            bg_music_volume=req.bg_music_volume,
            custom_music_path=eff_custom_music,
            show_context_badges=req.show_context_badges,
            fps=req.fps,
            cinema_mastering=req.cinema_mastering,
            show_progress_bar=req.show_progress_bar,
            style_hint=f"{meta.get('style', '')} {meta.get('custom_style_prompt', '')}",
            enable_sfx=req.enable_sfx,
            show_chapter_banners=req.show_chapter_banners,
            include_end_screen=req.include_end_screen,
            chapters=meta.get("chapters"),
            project_title=meta.get("title") or "",
            show_intro_hook=req.show_intro_hook,
            intro_hook_text=(req.intro_hook_text or meta.get("thumbnail_hook") or "").strip(),
            normalize_scene_color=req.normalize_scene_color,
            enable_parallax_25d=req.enable_parallax_25d,
            enable_keyword_punch=req.enable_keyword_punch,
            show_watermark=req.show_watermark,
            show_closing_cta=req.show_closing_cta,
        )

        # Re-leer project.json fresco bajo lock para NO borrar imágenes que se hayan generado mientras se renderizaba el video
        from studio.video_quality_extras import compute_project_chapters, validate_rendered_mp4_quality
        quality_gate_res = validate_rendered_mp4_quality(
            proj_dir / "video_youtube.mp4",
            expected_duration_sec=float(meta.get("total_duration_sec") or 0.0),
            require_stereo=True,
        )
        with _get_project_meta_lock(project_id):
            fresh_meta = json.loads(meta_file.read_text(encoding="utf-8"))
            _sync_project_images_from_disk(proj_dir, fresh_meta)
            yt_ch, yt_ch_txt = compute_project_chapters(fresh_meta.get("scenes") or [], fresh_meta.get("chapters"))
            fresh_meta["quality_gate"] = quality_gate_res
            fresh_meta["transition"] = req.transition
            fresh_meta["transition_duration"] = req.transition_duration
            fresh_meta["subtitle_style"] = req.subtitle_style
            fresh_meta["camera_effect"] = req.camera_effect
            fresh_meta["bg_music"] = req.bg_music
            fresh_meta["bg_music_volume"] = req.bg_music_volume
            fresh_meta["fps"] = req.fps
            fresh_meta["cinema_mastering"] = req.cinema_mastering
            fresh_meta["show_progress_bar"] = req.show_progress_bar
            fresh_meta["enable_sfx"] = req.enable_sfx
            fresh_meta["show_chapter_banners"] = req.show_chapter_banners
            fresh_meta["include_end_screen"] = req.include_end_screen
            fresh_meta["show_watermark"] = req.show_watermark
            fresh_meta["show_closing_cta"] = req.show_closing_cta
            fresh_meta["youtube_chapters"] = yt_ch
            fresh_meta["youtube_chapters_text"] = yt_ch_txt
            fresh_meta["video_url"] = f"/projects/{project_id}/video_youtube.mp4?t={int(time.time())}"
            is_short_rendered = (
                fresh_meta.get("aspect_ratio") == "9:16"
                and float(fresh_meta.get("total_duration_sec") or 0.0) <= 180.0
            )
            dl_name = _sanitize_download_filename(
                fresh_meta.get("title") or (fresh_meta.get("scenes") or [{}])[0].get("text", ""),
                "mp4",
                f"{project_id}.mp4",
            )
            fresh_meta["download_filename"] = dl_name
            fresh_meta["download_video_url"] = f"/api/project/{project_id}/download-video?t={int(time.time())}"
            sc_list = fresh_meta.get("scenes") or []
            fresh_meta["quality_report"] = {
                "is_short": is_short_rendered,
                "format_label": "📱 Short" if is_short_rendered else "🎬 Video 16:9",
                "resolution": f"{fresh_meta.get('width', 1080)}×{fresh_meta.get('height', 1920)}",
                "duration_sec": round(float(fresh_meta.get("total_duration_sec") or 0.0), 1),
                "scenes_total": len(sc_list),
                "auto_repaired_scenes": sum(
                    1 for s in sc_list if (s.get("visual_audit") or {}).get("auto_repaired")
                ),
                "word_synced_scenes": sum(
                    1 for s in sc_list if isinstance(s.get("word_timings"), list) and len(s["word_timings"]) > 0
                ),
                "music_used": str(eff_bg_music or req.bg_music),
                "loudnorm": "-14 LUFS lineal",
            }
            if req.auto_publish_package:
                fresh_meta["publish_kit"] = _build_publish_kit_dict(fresh_meta)
                fresh_meta["auto_cover_started"] = _start_background_ai_cover_if_missing(project_id)
            create_project_zip(proj_dir, fresh_meta)
            meta_file.write_text(json.dumps(fresh_meta, ensure_ascii=False, indent=2), encoding="utf-8")
            return fresh_meta
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    finally:
        lock.release()


@app.post("/api/project/{project_id}/audit-scenes")
def audit_project_scenes_endpoint(project_id: str):
    """Audita imágenes faltantes, ritmo lento y desviaciones de estilo en las escenas antes de renderizar."""
    from studio.video_quality_extras import audit_project_scenes

    proj_dir = PROJECTS_DIR / project_id
    meta_file = proj_dir / "project.json"
    if not meta_file.exists():
        raise HTTPException(status_code=404, detail="Proyecto no encontrado.")
    meta = json.loads(meta_file.read_text(encoding="utf-8"))
    return audit_project_scenes(proj_dir, meta)


class VisualAlignmentAuditRequest(BaseModel):
    scene_indices: Optional[list[int]] = Field(None, description="Opcional: índices de escenas específicos a auditar")


@app.post("/api/project/{project_id}/scene/{scene_index}/refresh-prompt")
def refresh_single_scene_prompt_endpoint(project_id: str, scene_index: int):
    """Reconstruye un prompt 100% literal y detallado para una escena usando la Biblia Visual del proyecto."""
    proj_dir = PROJECTS_DIR / project_id
    meta_file = proj_dir / "project.json"
    if not meta_file.exists():
        raise HTTPException(status_code=404, detail="Proyecto no encontrado.")

    with _get_project_meta_lock(project_id):
        meta = json.loads(meta_file.read_text(encoding="utf-8"))
        scenes = meta.get("scenes") or []
        pos = next((i for i, s in enumerate(scenes) if int(s.get("index", 0)) == scene_index), None)
        if pos is None:
            raise HTTPException(status_code=404, detail="Escena no encontrada.")
        visual_bible = meta.get("visual_bible")
        if not visual_bible and len(scenes) >= 2:
            visual_bible = video_pipeline.extract_video_visual_bible(
                [s.get("text", "") for s in scenes],
                style_key=meta.get("style", "cinematic"),
                custom_style_prompt=meta.get("custom_style_prompt"),
            )
            meta["visual_bible"] = visual_bible
        sc = scenes[pos]
        prev_txt = scenes[pos - 1].get("text", "") if pos > 0 else ""
        next_txt = scenes[pos + 1].get("text", "") if pos + 1 < len(scenes) else ""
        style_key = meta.get("style", "cinematic")
        custom_style = meta.get("custom_style_prompt") or ""
        ref_desc = meta.get("ref_style_descriptor") or ""

    vis_en, full_prompt = video_pipeline.generate_single_scene_literal_prompt(
        scene_text=sc.get("text", ""),
        prev_text=prev_txt,
        next_text=next_txt,
        visual_bible=visual_bible,
        style_key=style_key,
        custom_style_prompt=custom_style,
        ref_style_descriptor=ref_desc,
    )

    with _get_project_meta_lock(project_id):
        fresh_meta = json.loads(meta_file.read_text(encoding="utf-8"))
        if visual_bible:
            fresh_meta["visual_bible"] = visual_bible
        updated_sc = None
        for item in fresh_meta.get("scenes", []):
            if int(item.get("index", 0)) == scene_index:
                item["translated_en"] = vis_en
                item["image_prompt"] = full_prompt
                item.pop("visual_audit", None)
                updated_sc = item
                break
        meta_file.write_text(json.dumps(fresh_meta, ensure_ascii=False, indent=2), encoding="utf-8")
        return {
            "scene_index": scene_index,
            "translated_en": vis_en,
            "image_prompt": full_prompt,
            "visual_bible": fresh_meta.get("visual_bible") or {},
            "scene": updated_sc,
        }


@app.post("/api/project/{project_id}/audit-visual-alignment")
def audit_visual_alignment_endpoint(project_id: str, req: Optional[VisualAlignmentAuditRequest] = None):
    """Usa Gemini Pro Vision para verificar escena por escena si cada imagen coincide 100% con lo que dice el narrador."""
    proj_dir = PROJECTS_DIR / project_id
    meta_file = proj_dir / "project.json"
    if not meta_file.exists():
        raise HTTPException(status_code=404, detail="Proyecto no encontrado.")

    meta = json.loads(meta_file.read_text(encoding="utf-8"))
    scenes = meta.get("scenes") or []
    visual_bible = meta.get("visual_bible")
    style_key = meta.get("style", "cinematic")
    custom_style = meta.get("custom_style_prompt") or ""
    ref_desc = meta.get("ref_style_descriptor") or ""
    vb_summary = video_pipeline.format_visual_bible_summary(visual_bible)

    wanted = set(int(x) for x in req.scene_indices) if (req and req.scene_indices) else None
    results: list[dict[str, Any]] = []
    audits_by_idx: dict[int, dict[str, Any]] = {}

    for sc in scenes:
        idx = int(sc.get("index", 0))
        if wanted is not None and idx not in wanted:
            continue
        img_path = proj_dir / "images" / f"scene_{idx:03d}.png"
        if not img_path.exists() or img_path.stat().st_size <= 512:
            continue

        res = video_pipeline.audit_scene_image_alignment_with_gemini_pro(
            image_path=img_path,
            narration_es=sc.get("text", ""),
            current_prompt=sc.get("image_prompt", ""),
            visual_bible=visual_bible,
            custom_style_prompt=custom_style,
        )
        if res.get("auth_error"):
            raise HTTPException(status_code=503, detail=res.get("error") or "Sesión de Gemini Pro expirada.")

        if res.get("error"):
            entry = {
                "scene_index": idx,
                "match_score": 0,
                "aligned": False,
                "style_consistent": True,
                "has_unwanted_text": False,
                "reason_es": res["error"],
                "improved_scene_en": "",
                "improved_full_prompt": "",
                "error": res["error"],
            }
            results.append(entry)
            continue

        improved_en = (res.get("improved_scene_en") or "").strip()
        improved_full = ""
        if not res.get("aligned") and improved_en:
            improved_full = build_scene_prompt(
                scene_text=sc.get("text", ""),
                style_key=style_key,
                custom_style_prompt=custom_style,
                ref_style_descriptor=ref_desc,
                translated_en=improved_en,
                global_context_en=vb_summary or None,
            )
        entry = {
            "scene_index": idx,
            "match_score": res["match_score"],
            "aligned": bool(res["aligned"]),
            "style_consistent": bool(res["style_consistent"]),
            "has_unwanted_text": bool(res["has_unwanted_text"]),
            "reason_es": res.get("reason_es", ""),
            "improved_scene_en": improved_en,
            "improved_full_prompt": improved_full,
        }
        results.append(entry)
        audits_by_idx[idx] = {
            "match_score": entry["match_score"],
            "aligned": entry["aligned"],
            "style_consistent": entry["style_consistent"],
            "has_unwanted_text": entry["has_unwanted_text"],
            "reason_es": entry["reason_es"],
            "improved_scene_en": improved_en,
            "improved_full_prompt": improved_full,
        }

    if not results:
        raise HTTPException(status_code=400, detail="Genera al menos una imagen de escena antes de auditar coincidencia visual.")

    if audits_by_idx:
        with _get_project_meta_lock(project_id):
            fresh_meta = json.loads(meta_file.read_text(encoding="utf-8"))
            for item in fresh_meta.get("scenes", []):
                i_idx = int(item.get("index", 0))
                if i_idx in audits_by_idx:
                    item["visual_audit"] = audits_by_idx[i_idx]
            meta_file.write_text(json.dumps(fresh_meta, ensure_ascii=False, indent=2), encoding="utf-8")

    scored = [r["match_score"] for r in results if not r.get("error")]
    avg_score = int(round(sum(scored) / max(1, len(scored)))) if scored else 0
    misaligned_count = sum(1 for r in results if not r.get("aligned"))
    return {
        "average_score": avg_score,
        "total_checked": len(results),
        "misaligned_count": misaligned_count,
        "results": results,
    }


def _build_publish_kit_dict(meta: dict[str, Any]) -> dict[str, Any]:
    """Construye el paquete SEO completo (título, descripción, capítulos 00:00, tags y comentario fijado)."""
    from studio.video_quality_extras import compute_project_chapters

    scenes = meta.get("scenes") or []
    _, computed_ch_txt = compute_project_chapters(scenes, meta.get("chapters"))
    chapters_text = (meta.get("youtube_chapters_text") or computed_ch_txt or "").strip()

    first_line = (scenes[0].get("text") or "").strip() if scenes else ""
    fallback_title = (first_line[:68].rsplit(" ", 1)[0] + "…") if len(first_line) > 70 else (first_line or "Video de Curiosidades")
    title = (meta.get("title") or "").strip() or fallback_title

    is_short = (
        meta.get("aspect_ratio") == "9:16"
        and float(meta.get("total_duration_sec") or 0.0) <= 180.0
    )

    hashtags = [str(h).strip() for h in (meta.get("hashtags") or []) if str(h).strip()]
    if not hashtags:
        hashtags = ["#Curiosidades", "#DatosReales", "#Mexico" if "méxico" in first_line.lower() else "#Ciencia"]
    if is_short:
        if not any(h.lower() in ("#shorts", "#short") for h in hashtags):
            hashtags.append("#Shorts")
    else:
        hashtags = [h for h in hashtags if h.lower() not in ("#shorts", "#short")]

    tags = [h.lstrip("#") for h in hashtags]
    base_desc = (meta.get("seo_description") or "").strip() or (
        f"{title}\n\n{first_line}\n\n{' '.join(hashtags)}"
    )
    if is_short:
        # En Shorts omitir bloque de capítulos y asegurar #Shorts
        description = re.sub(r"\n*⏱️?\s*Cap[ií]tulos?:[\s\S]*$", "", base_desc, flags=re.IGNORECASE).strip()
        if "#short" not in description.lower():
            description = f"{description}\n\n#Shorts".strip()
    else:
        description = re.sub(r"(?:^|\s)#shorts?\b", "", base_desc, flags=re.IGNORECASE).strip()
        if chapters_text and "00:00" not in description:
            description = f"{description}\n\n⏱️ Capítulos:\n{chapters_text}".strip()

    pinned_comment = (meta.get("pinned_comment") or "").strip() or "¿Ya conocías este dato real? Cuéntame qué tema te gustaría ver en el siguiente video 👇"
    full_copy_text = (
        f"📌 TÍTULO:\n{title}\n\n"
        f"📝 DESCRIPCIÓN{' + CAPÍTULOS' if (not is_short and chapters_text) else ''}:\n{description}\n\n"
        f"🏷️ TAGS:\n{', '.join(tags)}\n\n"
        f"💬 COMENTARIO FIJADO:\n{pinned_comment}"
    )
    return {
        "is_short": is_short,
        "format_label": "📱 YouTube Short" if is_short else "🎬 Video de YouTube",
        "title": title,
        "description": description,
        "chapters_text": "" if is_short else chapters_text,
        "tags": tags,
        "pinned_comment": pinned_comment,
        "full_copy_text": full_copy_text,
    }


_COVER_THREAD_LOCK = threading.Lock()
_ACTIVE_AI_COVER_THREADS: dict[str, threading.Thread] = {}


def _start_background_ai_cover_if_missing(project_id: str) -> bool:
    """Si aún no existe portada IA con Gemini Pro y hay sesión conectada, la genera automáticamente en segundo plano."""
    proj_dir = PROJECTS_DIR / project_id
    meta_file = proj_dir / "project.json"
    if not meta_file.exists():
        return False
    if (proj_dir / "portada_ia_gemini.png").exists():
        return False
    psid = str(video_pipeline.IMAGE_SETTINGS.get("gemini_1psid") or "").strip()
    psidts = str(video_pipeline.IMAGE_SETTINGS.get("gemini_1psidts") or "").strip()
    if not (psid and psidts):
        return False

    with _COVER_THREAD_LOCK:
        existing_th = _ACTIVE_AI_COVER_THREADS.get(project_id)
        if existing_th is not None and existing_th.is_alive():
            return False

    def _bg_worker() -> None:
        try:
            from studio.thumbnail_generator import _derive_auto_hook_from_scenes
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
            scenes = meta.get("scenes") or []
            if not scenes:
                return
            resolved_aspect = meta.get("aspect_ratio") if meta.get("aspect_ratio") in ("16:9", "9:16") else "16:9"
            full_script_text = " ".join((s.get("text") or "").strip() for s in scenes).strip()
            concept = video_pipeline.design_viral_cover_concept_from_script(
                full_script_text=full_script_text,
                style_prompt=meta.get("custom_style_prompt") or "",
            )
            resolved_hook = (concept.get("headline") or "").strip() or _derive_auto_hook_from_scenes(scenes)
            ref_path = proj_dir / "reference_style.png"
            if not ref_path.exists():
                sc1 = proj_dir / "images" / "scene_001.png"
                ref_path = sc1 if sc1.exists() else ref_path

            im, cover_prompt, _err = video_pipeline.generate_viral_cover_with_gemini_pro(
                topic_context=full_script_text[:500],
                hook_text=resolved_hook,
                aspect_ratio=resolved_aspect,
                style_key=meta.get("style", "none"),
                custom_style_prompt=meta.get("custom_style_prompt") or "",
                reference_image_path=ref_path if ref_path.exists() else None,
                include_text=True,
                visual_concept_en=concept.get("visual_concept_en") or "",
            )
            if im is None:
                return
            p_raw = proj_dir / "portada_ia_gemini.png"
            p_16_9 = proj_dir / "miniatura_youtube_1280x720.png"
            p_9_16 = proj_dir / "portada_short_1080x1920.png"
            im.save(p_raw, format="PNG", optimize=True)
            video_pipeline._crop_and_resize_to_target(im, 1280, 720).save(p_16_9, format="PNG", optimize=True)
            video_pipeline._crop_and_resize_to_target(im, 1080, 1920).save(p_9_16, format="PNG", optimize=True)

            ts = int(time.time())
            variant_b_url = ""
            if resolved_aspect == "16:9":
                try:
                    im_b, _, _ = video_pipeline.generate_viral_cover_with_gemini_pro(
                        topic_context=full_script_text[:500],
                        hook_text=resolved_hook,
                        aspect_ratio="16:9",
                        style_key=meta.get("style", "none"),
                        custom_style_prompt=meta.get("custom_style_prompt") or "",
                        reference_image_path=ref_path if ref_path.exists() else None,
                        include_text=True,
                        variation=True,
                        visual_concept_en=concept.get("visual_concept_en") or "",
                    )
                    if im_b is not None:
                        p_raw_b = proj_dir / "portada_ia_gemini_b.png"
                        p_16_9_b = proj_dir / "miniatura_youtube_1280x720_b.png"
                        im_b.save(p_raw_b, format="PNG", optimize=True)
                        video_pipeline._crop_and_resize_to_target(im_b, 1280, 720).save(p_16_9_b, format="PNG", optimize=True)
                        variant_b_url = f"/projects/{project_id}/miniatura_youtube_1280x720_b.png?t={ts}"
                except Exception as exc_b:
                    print(f"Aviso en portada variante B ({project_id}): {exc_b}")

            with _get_project_meta_lock(project_id):
                fresh = json.loads(meta_file.read_text(encoding="utf-8"))
                _sync_project_images_from_disk(proj_dir, fresh)
                fresh["thumbnail_hook"] = resolved_hook
                fresh["ai_cover_url"] = f"/projects/{project_id}/portada_ia_gemini.png?t={ts}"
                fresh["thumbnail_16_9_url"] = f"/projects/{project_id}/miniatura_youtube_1280x720.png?t={ts}"
                fresh["cover_9_16_url"] = f"/projects/{project_id}/portada_short_1080x1920.png?t={ts}"
                fresh["thumbnail_primary_url"] = fresh["ai_cover_url"]
                fresh["ai_cover_prompt"] = cover_prompt
                if variant_b_url:
                    fresh["ai_cover_variant_b_url"] = variant_b_url
                    fresh["download_cover_b_url"] = f"/api/project/{project_id}/download-cover-b?t={ts}"
                create_project_zip(proj_dir, fresh)
                meta_file.write_text(json.dumps(fresh, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception as exc:
            print(f"Aviso en portada automática en segundo plano ({project_id}): {exc}")
        finally:
            with _COVER_THREAD_LOCK:
                if _ACTIVE_AI_COVER_THREADS.get(project_id) is threading.current_thread():
                    _ACTIVE_AI_COVER_THREADS.pop(project_id, None)

    th = threading.Thread(target=_bg_worker, daemon=True, name=f"ai-cover-{project_id}")
    with _COVER_THREAD_LOCK:
        _ACTIVE_AI_COVER_THREADS[project_id] = th
    th.start()
    return True


def _ensure_16_9_thumbnail_ready_before_upload(project_id: str, timeout_sec: float = 95.0) -> Optional[Path]:
    """Garantiza que un video 16:9 tenga una miniatura 1280×720 lista ANTES de subir a YouTube:
    1. Si ya existe miniatura_youtube_1280x720.png o portada_ia_gemini.png en disco, la devuelve al instante.
    2. Si el hilo de portada IA sigue corriendo (o arranca uno si hay cookies), espera hasta timeout_sec
       a que se guarde la Portada A (sin bloquear esperando la Variante B).
    3. Como respaldo garantizado si Gemini no generó la portada IA, crea la miniatura local HD 1280×720."""
    proj_dir = PROJECTS_DIR / project_id
    if not proj_dir.exists():
        return None

    def _find_existing() -> Optional[Path]:
        for cname in ("miniatura_youtube_1280x720.png", "portada_ia_gemini.png"):
            cp = proj_dir / cname
            if cp.exists() and cp.stat().st_size > 1024:
                return cp
        return None

    found = _find_existing()
    if found is not None:
        return found

    with _COVER_THREAD_LOCK:
        th = _ACTIVE_AI_COVER_THREADS.get(project_id)
    if th is None or not th.is_alive():
        _start_background_ai_cover_if_missing(project_id)
        with _COVER_THREAD_LOCK:
            th = _ACTIVE_AI_COVER_THREADS.get(project_id)

    deadline = time.time() + max(0.0, float(timeout_sec))
    while time.time() < deadline:
        found = _find_existing()
        if found is not None:
            return found
        with _COVER_THREAD_LOCK:
            th_live = _ACTIVE_AI_COVER_THREADS.get(project_id)
        if th_live is None or not th_live.is_alive():
            break
        time.sleep(0.5)

    found = _find_existing()
    if found is not None:
        return found

    # Respaldo local HD 1280x720 para que un video 16:9 nunca suba sin portada
    meta_file = proj_dir / "project.json"
    if meta_file.exists():
        try:
            from studio.thumbnail_generator import generate_project_thumbnails
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
            res_th = generate_project_thumbnails(proj_dir, meta)
            with _get_project_meta_lock(project_id):
                fresh = json.loads(meta_file.read_text(encoding="utf-8"))
                fresh.setdefault("thumbnail_hook", res_th.get("hook_text") or "")
                fresh["thumbnail_16_9_url"] = res_th.get("thumbnail_16_9_url") or fresh.get("thumbnail_16_9_url")
                fresh["cover_9_16_url"] = res_th.get("cover_9_16_url") or fresh.get("cover_9_16_url")
                meta_file.write_text(json.dumps(fresh, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception as exc_fb:
            print(f"Aviso en respaldo local de miniatura 16:9 ({project_id}): {exc_fb}")

    return _find_existing()


@app.get("/api/project/{project_id}/publish-kit")
def get_project_publish_kit_endpoint(project_id: str):
    """Genera el Kit de Publicación listo para YouTube Studio (título, descripción SEO, capítulos 00:00, tags y comentario fijado)."""
    proj_dir = PROJECTS_DIR / project_id
    meta_file = proj_dir / "project.json"
    if not meta_file.exists():
        raise HTTPException(status_code=404, detail="Proyecto no encontrado.")
    meta = json.loads(meta_file.read_text(encoding="utf-8"))
    return _build_publish_kit_dict(meta)


@app.get("/api/youtube/auth/status")
def youtube_auth_status_endpoint(request: Request):
    from studio.youtube_publisher import get_connection_status
    cb = f"{str(request.base_url).rstrip('/')}/api/youtube/oauth/callback"
    return get_connection_status(callback_url=cb)


@app.post("/api/youtube/auth/config")
def youtube_auth_config_endpoint(req: YouTubeClientConfigRequest, request: Request):
    from studio.youtube_publisher import save_client_secrets
    cb = f"{str(request.base_url).rstrip('/')}/api/youtube/oauth/callback"
    try:
        return save_client_secrets(
            raw_json_str=req.client_secrets_json or "",
            client_id=req.client_id or "",
            client_secret=req.client_secret or "",
            redirect_uri=cb,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/youtube/auth/start")
def youtube_auth_start_endpoint(request: Request):
    from studio.youtube_publisher import start_oauth_flow
    cb = f"{str(request.base_url).rstrip('/')}/api/youtube/oauth/callback"
    try:
        auth_url, _ = start_oauth_flow(redirect_uri=cb)
        return RedirectResponse(url=auth_url)
    except FileNotFoundError as exc:
        return HTMLResponse(
            f"<html><body style='font-family:sans-serif;background:#0f172a;color:#f8fafc;padding:2rem;'>"
            f"<h2>Falta configurar credenciales OAuth 2.0 de YouTube</h2><p>{exc}</p>"
            f"<button onclick='window.close()' style='padding:8px 16px;border-radius:8px;cursor:pointer;'>Cerrar</button></body></html>",
            status_code=400,
        )


@app.get("/api/youtube/oauth/callback")
def youtube_oauth_callback_endpoint(request: Request, code: Optional[str] = None, state: str = "", error: Optional[str] = None):
    from studio.youtube_publisher import finish_oauth_flow
    if error or not code:
        msg = error or "Autorización cancelada por el usuario."
        return HTMLResponse(
            f"<html><body style='font-family:sans-serif;background:#0f172a;color:#fecaca;padding:2rem;'>"
            f"<h3>No se completó la conexión con YouTube</h3><p>{msg}</p>"
            f"<script>if(window.opener){{window.opener.postMessage({{type:'yt_oauth_complete',ok:false,error:{json.dumps(msg)}}},'*');}}setTimeout(()=>window.close(),1500);</script>"
            f"</body></html>",
            status_code=400,
        )

    cb = f"{str(request.base_url).rstrip('/')}/api/youtube/oauth/callback"
    try:
        status = finish_oauth_flow(code=code, state=state, redirect_uri=cb)
        ch_name = status.get("channel_title") or "Canal conectado"
        payload_js = json.dumps({"type": "yt_oauth_complete", "ok": True, "channel_title": ch_name})
        return HTMLResponse(
            f"<html><body style='font-family:sans-serif;background:#0f172a;color:#a7f3d0;padding:2rem;'>"
            f"<h2>✅ Canal conectado: {ch_name}</h2>"
            f"<p>Ya puedes cerrar esta ventana y volver a AI Video Studio.</p>"
            f"<script>if(window.opener){{window.opener.postMessage({payload_js},'*');}}setTimeout(()=>window.close(),900);</script>"
            f"</body></html>"
        )
    except Exception as exc:
        err_js = json.dumps({"type": "yt_oauth_complete", "ok": False, "error": str(exc)})
        return HTMLResponse(
            f"<html><body style='font-family:sans-serif;background:#0f172a;color:#fecaca;padding:2rem;'>"
            f"<h3>Error al conectar YouTube</h3><p>{exc}</p>"
            f"<script>if(window.opener){{window.opener.postMessage({err_js},'*');}}</script></body></html>",
            status_code=400,
        )


@app.post("/api/youtube/auth/disconnect")
def youtube_auth_disconnect_endpoint():
    from studio.youtube_publisher import disconnect_youtube
    disconnect_youtube()
    return {"connected": False}


@app.get("/api/youtube/video/{video_id}/short-status")
def youtube_video_short_status_endpoint(video_id: str):
    """Consulta en vivo si YouTube ya clasificó el video subido como Short."""
    from studio.youtube_publisher import check_youtube_video_short_status
    try:
        return check_youtube_video_short_status(video_id)
    except (ValueError, PermissionError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Error verificando estado Short en YouTube: {exc}") from exc


@app.post("/api/project/{project_id}/youtube/upload")
def upload_project_to_youtube_endpoint(project_id: str, req: YouTubeUploadRequest):
    """Sube el video .MP4 renderizado y su miniatura directamente a YouTube (publicar ahora o programar)."""
    from studio.youtube_publisher import upload_project_video_to_youtube

    proj_dir = PROJECTS_DIR / project_id
    meta_file = proj_dir / "project.json"
    if not meta_file.exists():
        raise HTTPException(status_code=404, detail="Proyecto no encontrado.")

    meta = json.loads(meta_file.read_text(encoding="utf-8"))
    video_path = proj_dir / "video_youtube.mp4"
    if not video_path.exists():
        raise HTTPException(status_code=400, detail="Primero renderiza el video (.MP4) antes de subirlo a YouTube.")

    is_short = (
        meta.get("aspect_ratio") == "9:16"
        and float(meta.get("total_duration_sec") or 0.0) <= 180.0
    )

    thumb_path: Optional[Path] = None
    if req.upload_thumbnail and not is_short:
        thumb_path = _ensure_16_9_thumbnail_ready_before_upload(project_id)

    try:
        res = upload_project_video_to_youtube(
            video_path=video_path,
            title=req.title,
            description=req.description,
            tags=req.tags,
            category_id=req.category_id,
            privacy_status=req.privacy_status,
            publish_at=req.publish_at,
            tz_offset_minutes=req.tz_offset_minutes,
            made_for_kids=req.made_for_kids,
            thumbnail_path=thumb_path,
            is_short=is_short,
        )
    except (ValueError, PermissionError, FileNotFoundError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Error subiendo a YouTube: {exc}") from exc

    try:
        from studio.topic_history import record_created_topic
        record_created_topic(
            title=req.title,
            format_type="shorts" if res.get("is_short") else "long",
            source="youtube",
            project_id=project_id,
        )
    except Exception:
        pass

    with _get_project_meta_lock(project_id):
        fresh_meta = json.loads(meta_file.read_text(encoding="utf-8"))
        fresh_meta["youtube_upload"] = res
        meta_file.write_text(json.dumps(fresh_meta, ensure_ascii=False, indent=2), encoding="utf-8")

    return res


@app.get("/api/project/{project_id}/download-video")
def download_project_video_endpoint(project_id: str):
    """Descarga el .MP4 renderizado nombrado automáticamente con el Mejor Título del proyecto."""
    proj_dir = PROJECTS_DIR / project_id
    meta_file = proj_dir / "project.json"
    video_path = proj_dir / "video_youtube.mp4"
    if not video_path.exists():
        raise HTTPException(status_code=404, detail="Video MP4 aún no renderizado.")
    raw_title = ""
    if meta_file.exists():
        try:
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
            raw_title = (meta.get("title") or "").strip() or (meta.get("scenes") or [{}])[0].get("text", "")
        except Exception:
            pass
    clean_name = _sanitize_download_filename(raw_title, "mp4", f"{project_id}.mp4")
    return FileResponse(video_path, media_type="video/mp4", filename=clean_name)


@app.get("/api/project/{project_id}/download-cover")
def download_project_cover_endpoint(project_id: str):
    """Descarga la portada/miniatura nombrada automáticamente con el Mejor Título del proyecto."""
    proj_dir = PROJECTS_DIR / project_id
    meta_file = proj_dir / "project.json"
    cover_path = next(
        (proj_dir / n for n in ("portada_ia_gemini.png", "miniatura_youtube_1280x720.png", "portada_short_1080x1920.png") if (proj_dir / n).exists()),
        None,
    )
    if cover_path is None:
        raise HTTPException(status_code=404, detail="Portada no encontrada.")
    raw_title = ""
    if meta_file.exists():
        try:
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
            raw_title = (meta.get("title") or "").strip()
        except Exception:
            pass
    base_name = _sanitize_download_filename(raw_title, "png", f"{project_id}_portada.png").removesuffix(".png")
    return FileResponse(cover_path, media_type="image/png", filename=f"{base_name}_portada.png")


@app.get("/api/project/{project_id}/download-cover-b")
def download_project_cover_b_endpoint(project_id: str):
    """Descarga la variante B de portada A/B (16:9) nombrada con el Mejor Título."""
    proj_dir = PROJECTS_DIR / project_id
    meta_file = proj_dir / "project.json"
    cover_path = next(
        (proj_dir / n for n in ("miniatura_youtube_1280x720_b.png", "portada_ia_gemini_b.png") if (proj_dir / n).exists()),
        None,
    )
    if cover_path is None:
        raise HTTPException(status_code=404, detail="Portada variante B no encontrada.")
    raw_title = ""
    if meta_file.exists():
        try:
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
            raw_title = (meta.get("title") or "").strip()
        except Exception:
            pass
    base_name = _sanitize_download_filename(raw_title, "png", f"{project_id}_portada_B.png").removesuffix(".png")
    return FileResponse(cover_path, media_type="image/png", filename=f"{base_name}_portada_B.png")


@app.get("/api/project/{project_id}/zip")
def download_project_zip_endpoint(project_id: str):
    proj_dir = PROJECTS_DIR / project_id
    meta_file = proj_dir / "project.json"
    if not meta_file.exists():
        raise HTTPException(status_code=404, detail="Proyecto no encontrado.")
    meta = json.loads(meta_file.read_text(encoding="utf-8"))
    zip_path = create_project_zip(proj_dir, meta)
    clean_zip_name = _sanitize_download_filename(meta.get("title") or "", "zip", f"{project_id}_paquete_youtube.zip")
    return FileResponse(
        zip_path,
        media_type="application/zip",
        filename=clean_zip_name,
    )


# ==============================================================================
# PUNTO 1 & 2: COLA DE PRODUCCIÓN EN SERVIDOR + SALUD GEMINI PRO + AUTO-REANUDE
# ==============================================================================

class ProduceJobRequest(BaseModel):
    force_all: bool = False
    auto_render: bool = True
    render_options: Optional[dict[str, Any]] = None


class ShortSpinOffRequest(BaseModel):
    auto_produce: bool = True
    render_options: Optional[dict[str, Any]] = None


class BatchQueueAddRequest(BaseModel):
    topics: list[str] = Field(..., min_length=1)
    category: str = "datos_mexico"
    duration_mode: str = "shorts"
    auto_produce: bool = True
    auto_publish_drafts: bool = True
    include_tiktok_inbox: bool = True
    publish_mode: str = "drafts"
    schedule_time: str = "18:00"
    tz_offset_minutes: int = 0
    voice_config: Optional[dict[str, Any]] = None
    render_options: Optional[dict[str, Any]] = None


class BatchQueueAutoAddRequest(BaseModel):
    count: int = Field(5, ge=1, le=15)
    categories: list[str] = Field(
        default_factory=lambda: ["datos_mexico", "historia_mexico", "cuerpo_humano", "curiosidades"]
    )
    duration_mode: str = "shorts_58s"
    auto_produce: bool = True
    auto_publish_drafts: bool = True
    include_tiktok_inbox: bool = True
    publish_mode: str = "drafts"
    schedule_time: str = "18:00"
    tz_offset_minutes: int = 0
    auto_start: bool = True
    voice_config: Optional[dict[str, Any]] = None
    render_options: Optional[dict[str, Any]] = None


class FacebookConfigRequest(BaseModel):
    page_id: str
    page_access_token: str
    verify: bool = True
    app_id: str = ""
    app_secret: str = ""


class FacebookUploadRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=255)
    description: str = Field("", max_length=5000)
    is_reel: Optional[bool] = None
    publish_at: Optional[str] = None
    tz_offset_minutes: int = 0
    draft: bool = False


class TikTokConfigRequest(BaseModel):
    client_key: str
    client_secret: str


class TikTokUploadRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=2200)
    mode: str = "public"


@app.get("/api/gemini/health")
def get_gemini_health_endpoint():
    return JOB_MANAGER.get_gemini_health(video_pipeline.IMAGE_SETTINGS)


@app.post("/api/project/{project_id}/jobs/produce")
def start_project_produce_job_endpoint(project_id: str, req: ProduceJobRequest):
    if not (PROJECTS_DIR / project_id / "project.json").exists():
        raise HTTPException(status_code=404, detail="Proyecto no encontrado.")
    job = JOB_MANAGER.start_production_job(
        project_id,
        force_all=req.force_all,
        auto_render=req.auto_render,
        render_options=req.render_options or {},
    )
    return {"status": "started", "job": job}


@app.get("/api/project/{project_id}/jobs/active")
def get_active_project_job_endpoint(project_id: str):
    return {"job": JOB_MANAGER.get_active_job_for_project(project_id)}


@app.get("/api/jobs")
def list_server_jobs_endpoint():
    return {"jobs": JOB_MANAGER.list_jobs(limit=30)}


@app.post("/api/jobs/{job_id}/cancel")
def cancel_server_job_endpoint(job_id: str):
    job = JOB_MANAGER.cancel_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Trabajo no encontrado.")
    return {"job": job}


# ==============================================================================
# PUNTO 3: YOUTUBE ANALYTICS (VISTAS, RETENCIÓN Y TEMAS LÍDERES)
# ==============================================================================

@app.get("/api/youtube/analytics/insights")
def get_youtube_analytics_insights_endpoint():
    from studio.youtube_analytics import fetch_channel_analytics_insights
    try:
        return fetch_channel_analytics_insights(force_refresh=False)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Error leyendo YouTube Analytics: {exc}") from exc


@app.post("/api/youtube/analytics/refresh")
def refresh_youtube_analytics_insights_endpoint():
    from studio.youtube_analytics import fetch_channel_analytics_insights
    try:
        return fetch_channel_analytics_insights(force_refresh=True)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Error actualizando YouTube Analytics: {exc}") from exc


# ==============================================================================
# PUNTO 4: AUTO SHORT SPIN-OFF (16:9 -> 9:16) + COLA MULTI-TEMA EN LOTE
# ==============================================================================

@app.post("/api/project/{project_id}/create-short-spin-off")
def create_short_spinoff_endpoint(project_id: str, req: ShortSpinOffRequest):
    from studio.youtube_script_searcher import extract_short_spinoff_script

    src_dir = PROJECTS_DIR / project_id
    src_meta_file = src_dir / "project.json"
    if not src_meta_file.exists():
        raise HTTPException(status_code=404, detail="Proyecto base no encontrado.")

    src_meta = json.loads(src_meta_file.read_text(encoding="utf-8"))
    spin = extract_short_spinoff_script(
        title=str(src_meta.get("title") or ""),
        scenes=list(src_meta.get("scenes") or []),
        category="datos_mexico",
        use_ai=True,
    )
    new_req = YouTubeProjectRequest(
        script=spin["script"],
        engine=str(src_meta.get("engine") or "edge"),
        voice=str(src_meta.get("voice") or "es-VE-SebastianNeural"),
        speed=float(src_meta.get("speed") or 1.0),
        sentence_pause=float(src_meta.get("sentence_pause") or 0.25),
        pitch_hz=int(src_meta.get("pitch_hz") if src_meta.get("pitch_hz") is not None else 1),
        studio_mastering=bool(src_meta.get("studio_mastering", True)),
        voice_realism_profile=str(src_meta.get("voice_realism_profile") or "podcast_natural"),
        scene_mode="sentence",
        style=str(src_meta.get("style") or "custom"),
        custom_style_prompt=str(src_meta.get("custom_style_prompt") or ""),
        color_match_strength=float(src_meta.get("color_match_strength") or 0.45),
        aspect_ratio="9:16",
        transition=str(src_meta.get("transition") or "smart_mix"),
        subtitle_style=str(src_meta.get("subtitle_style") or "hormozi_yellow"),
        camera_effect=str(src_meta.get("camera_effect") or "living_ai_motion"),
        bg_music="auto",
        title=spin["title"],
        hashtags=list(spin.get("hashtags") or ["Shorts", "HistorIAndo"]),
    )
    short_proj = create_youtube_project(new_req)
    short_id = short_proj["project_id"]

    # Enlazar padre <-> spin-off en disco
    short_meta_file = PROJECTS_DIR / short_id / "project.json"
    with _get_project_meta_lock(short_id):
        sm = json.loads(short_meta_file.read_text(encoding="utf-8"))
        sm["parent_project_id"] = project_id
        short_meta_file.write_text(json.dumps(sm, ensure_ascii=False, indent=2), encoding="utf-8")
        short_proj = sm

    with _get_project_meta_lock(project_id):
        pm = json.loads(src_meta_file.read_text(encoding="utf-8"))
        pm["spin_off_short_id"] = short_id
        src_meta_file.write_text(json.dumps(pm, ensure_ascii=False, indent=2), encoding="utf-8")

    job = None
    if req.auto_produce:
        job = JOB_MANAGER.start_production_job(
            short_id,
            force_all=False,
            auto_render=True,
            render_options=req.render_options or {},
        )
    return {"short_project": short_proj, "job": job, "spinoff_source": spin.get("source_mode")}


@app.get("/api/batch-queue")
def get_batch_queue_endpoint():
    return BATCH_QUEUE.list_state()


@app.post("/api/batch-queue/add")
def add_batch_queue_endpoint(req: BatchQueueAddRequest):
    existing_sched = sum(
        1
        for it in (BATCH_QUEUE.list_state().get("items") or [])
        if it.get("publish_mode") == "schedule_daily" and it.get("status") not in ("completed", "failed", "cancelled")
    )
    payloads = [
        {
            "topic": t.strip(),
            "category": req.category,
            "duration_mode": req.duration_mode,
            "aspect_ratio": "9:16" if req.duration_mode in ("shorts", "shorts_58s") else "16:9",
            "auto_produce": req.auto_produce,
            "auto_publish_drafts": req.auto_publish_drafts,
            "include_tiktok_inbox": req.include_tiktok_inbox,
            "publish_mode": req.publish_mode,
            "scheduled_publish_at": (
                _compute_batch_daily_schedule_iso(existing_sched + i, req.schedule_time, req.tz_offset_minutes)
                if req.publish_mode == "schedule_daily"
                else ""
            ),
            "tz_offset_minutes": req.tz_offset_minutes,
            "voice_config": req.voice_config or {},
            "render_options": req.render_options or {},
        }
        for i, t in enumerate(req.topics)
        if t and t.strip()
    ]
    if not payloads:
        raise HTTPException(status_code=400, detail="Agrega al menos un tema válido.")
    added = BATCH_QUEUE.add_items(payloads)
    return {"added": added, "state": BATCH_QUEUE.list_state()}


@app.post("/api/batch-queue/add-auto")
def add_auto_batch_queue_endpoint(req: BatchQueueAutoAddRequest):
    """Genera automáticamente temas variados e inéditos de múltiples categorías y los encola sin repetir
    ninguno ya generado (ni en disco, ni en historial Git, ni en el canal de YouTube, ni entre sí)."""
    from studio.dynamic_topic_service import get_more_fresh_topics
    from studio.topic_history import (
        _normalize_title,
        extract_topic_stems,
        get_excluded_history_titles_and_fingerprints,
        is_topic_already_covered,
        record_created_topic,
    )

    # Sincronizar primero los últimos videos del canal de YouTube si está conectado
    try:
        from studio.youtube_publisher import fetch_channel_video_titles
        yt_vids = fetch_channel_video_titles(max_results=120)
        for v in (yt_vids or []):
            vt = str(v.get("title") or "").strip()
            if vt:
                record_created_topic(title=vt, format_type="unknown", source="youtube")
    except Exception:
        pass

    cats = [c.strip() for c in (req.categories or []) if c and c.strip()] or [
        "datos_mexico",
        "historia_mexico",
        "cuerpo_humano",
        "curiosidades",
    ]
    hist_titles, norm_set, fingerprints = get_excluded_history_titles_and_fingerprints(PROJECTS_DIR)
    existing_q = [
        str(it.get("topic") or "")
        for it in (BATCH_QUEUE.list_state().get("items") or [])
        if it.get("topic")
    ]
    exclude_pool = list(hist_titles) + existing_q
    seen_low = {t.strip().lower() for t in existing_q if t}
    for qt in existing_q:
        nq = _normalize_title(qt)
        if nq:
            norm_set.add(nq)
        qs = extract_topic_stems(qt)
        if qs:
            fingerprints.append(qs)

    chosen: list[dict[str, Any]] = []
    per_cat_pools: dict[str, list[dict[str, Any]]] = {c: [] for c in cats}

    def _fill_candidates(cat: str, ask_count: int) -> None:
        raw_list = get_more_fresh_topics(
            category=cat,
            count=ask_count,
            duration_mode=req.duration_mode,
            exclude_titles=exclude_pool,
            allow_ai=True,
        )
        for item in raw_list:
            t_str = str(item.get("title") if isinstance(item, dict) else item).strip()
            if not t_str:
                continue
            if t_str.lower() in seen_low:
                continue
            if is_topic_already_covered(t_str, norm_set, fingerprints):
                continue
            # Registrar inmediatamente para que ningún otro tema del mismo lote se repita o solape
            nt = _normalize_title(t_str)
            if nt:
                norm_set.add(nt)
            st = extract_topic_stems(t_str)
            if st:
                fingerprints.append(st)
            exclude_pool.append(t_str)
            seen_low.add(t_str.lower())
            per_cat_pools[cat].append({"topic": t_str, "category": cat})

    per_cat_need = max(3, (req.count + len(cats) - 1) // len(cats) + 2)
    for cat in cats:
        _fill_candidates(cat, max(8, per_cat_need * 2))

    def _drain_round_robin() -> None:
        round_idx = 0
        while len(chosen) < req.count:
            added_this_round = False
            for cat in cats:
                pool = per_cat_pools.get(cat) or []
                if round_idx < len(pool):
                    chosen.append(pool[round_idx])
                    added_this_round = True
                    if len(chosen) >= req.count:
                        break
            if not added_this_round:
                break
            round_idx += 1

    _drain_round_robin()

    # Segunda pasada con IA si el filtrado estricto dejó menos de req.count temas
    if len(chosen) < req.count:
        already_chosen = {c["topic"] for c in chosen}
        for cat in cats:
            per_cat_pools[cat] = [x for x in per_cat_pools[cat] if x["topic"] not in already_chosen]
            _fill_candidates(cat, max(4, req.count - len(chosen) + 2))
        _drain_round_robin()

    if not chosen:
        raise HTTPException(status_code=400, detail="No se encontraron temas nuevos disponibles en este momento.")

    existing_sched = sum(
        1
        for it in (BATCH_QUEUE.list_state().get("items") or [])
        if it.get("publish_mode") == "schedule_daily" and it.get("status") not in ("completed", "failed", "cancelled")
    )
    payloads = [
        {
            "topic": ch["topic"],
            "category": ch["category"],
            "duration_mode": req.duration_mode,
            "aspect_ratio": "9:16" if req.duration_mode in ("shorts", "shorts_58s") else "16:9",
            "auto_produce": req.auto_produce,
            "auto_publish_drafts": req.auto_publish_drafts,
            "include_tiktok_inbox": req.include_tiktok_inbox,
            "publish_mode": req.publish_mode,
            "scheduled_publish_at": (
                _compute_batch_daily_schedule_iso(existing_sched + i, req.schedule_time, req.tz_offset_minutes)
                if req.publish_mode == "schedule_daily"
                else ""
            ),
            "tz_offset_minutes": req.tz_offset_minutes,
            "voice_config": req.voice_config or {},
            "render_options": req.render_options or {},
        }
        for i, ch in enumerate(chosen)
    ]
    added = BATCH_QUEUE.add_items(payloads)
    state = BATCH_QUEUE.start() if req.auto_start else BATCH_QUEUE.list_state()
    return {"added": added, "state": state}


@app.post("/api/batch-queue/start")
def start_batch_queue_endpoint():
    return BATCH_QUEUE.start()


@app.post("/api/batch-queue/stop")
def stop_batch_queue_endpoint():
    return BATCH_QUEUE.stop()


@app.delete("/api/batch-queue/{item_id}")
def delete_batch_queue_item_endpoint(item_id: str):
    BATCH_QUEUE.remove_item(item_id)
    return BATCH_QUEUE.list_state()


class BatchRetryFacebookRequest(BaseModel):
    item_id: Optional[str] = None


@app.post("/api/batch-queue/retry-facebook-drafts")
def retry_batch_facebook_drafts_endpoint(req: BatchRetryFacebookRequest = BatchRetryFacebookRequest()):
    """Sube como borradores a Facebook Page los videos completados de la cola que aún no tengan FB ✓."""
    from studio.social_publishers import (
        build_facebook_reel_copy,
        get_facebook_status,
        upload_video_to_facebook,
    )

    fb_st = get_facebook_status()
    if not fb_st.get("connected"):
        raise HTTPException(
            status_code=400,
            detail="Facebook Page no está conectado. Guarda tu Page ID y Access Token primero.",
        )

    items = list((BATCH_QUEUE.list_state() or {}).get("items") or [])
    uploaded = 0
    failed = 0
    skipped = 0
    details: list[dict[str, Any]] = []
    token_expired = False

    for it in items:
        it_id = str(it.get("item_id") or "")
        if req.item_id and it_id != req.item_id:
            continue
        if it.get("status") != "completed":
            if req.item_id:
                skipped += 1
                details.append({"item_id": it_id, "status": "skipped", "reason": "El video aún no está completado."})
            continue
        proj_id = str(it.get("project_id") or "").strip()
        if not proj_id:
            skipped += 1
            continue
        fb_prev = (((it.get("publish_summary") or {}).get("results") or {}).get("facebook") or {})
        if fb_prev.get("ok"):
            skipped += 1
            continue

        proj_dir = PROJECTS_DIR / proj_id
        mp4_path = proj_dir / "video_youtube.mp4"
        meta_file = proj_dir / "project.json"
        if not mp4_path.exists():
            skipped += 1
            details.append({"item_id": it_id, "project_id": proj_id, "status": "skipped", "reason": "No existe video_youtube.mp4"})
            continue

        if token_expired:
            skipped += 1
            details.append({"item_id": it_id, "project_id": proj_id, "status": "skipped", "reason": "Detenido por token de Facebook expirado."})
            continue

        meta = json.loads(meta_file.read_text(encoding="utf-8")) if meta_file.exists() else {}
        is_short_item = (meta.get("aspect_ratio") == "9:16") and float(meta.get("total_duration_sec") or 0.0) <= 180.0
        fb_t, fb_d = build_facebook_reel_copy(
            title=str(meta.get("title") or it.get("title") or it.get("topic") or "HistorIAndo"),
            seo_description=str(meta.get("seo_description") or ""),
            hashtags=list(meta.get("hashtags") or []),
            pinned_comment=str(meta.get("pinned_comment") or ""),
            is_reel=is_short_item,
        )
        try:
            fb_data = upload_video_to_facebook(
                video_path=mp4_path,
                title=fb_t[:255] or "HistorIAndo",
                description=fb_d,
                draft=True,
            )
            if meta_file.exists():
                with _get_project_meta_lock(proj_id):
                    fresh_meta = json.loads(meta_file.read_text(encoding="utf-8"))
                    social = dict(fresh_meta.get("social_uploads") or {})
                    social["facebook"] = fb_data
                    fresh_meta["social_uploads"] = social
                    meta_file.write_text(json.dumps(fresh_meta, ensure_ascii=False, indent=2), encoding="utf-8")
            BATCH_QUEUE.update_item_platform_result(it_id, "facebook", {"ok": True, "skipped": False, "data": fb_data})
            uploaded += 1
            details.append({"item_id": it_id, "project_id": proj_id, "title": fb_t, "status": "uploaded", "video_id": fb_data.get("video_id")})
        except Exception as exc:
            err_str = str(exc)
            BATCH_QUEUE.update_item_platform_result(it_id, "facebook", {"ok": False, "skipped": False, "error": err_str})
            failed += 1
            details.append({"item_id": it_id, "project_id": proj_id, "title": fb_t, "status": "failed", "error": err_str})
            if "code': 190" in err_str or '"code": 190' in err_str or "Session has expired" in err_str:
                token_expired = True

    return {
        "uploaded": uploaded,
        "failed": failed,
        "skipped": skipped,
        "token_expired": token_expired,
        "details": details,
        "state": BATCH_QUEUE.list_state(),
    }


@app.post("/api/batch-queue/clear-done")
def clear_done_batch_queue_endpoint():
    removed = BATCH_QUEUE.clear_finished()
    return {"removed": removed, "state": BATCH_QUEUE.list_state()}


# ==============================================================================
# PUNTO 5: FACEBOOK PAGE (REELS / VIDEOS) & TIKTOK (BORRADORES / PRIVADO)
# ==============================================================================

@app.get("/api/facebook/status")
def facebook_status_endpoint():
    from studio.social_publishers import get_facebook_status
    return get_facebook_status()


@app.post("/api/facebook/config")
def facebook_config_endpoint(req: FacebookConfigRequest):
    from studio.social_publishers import save_facebook_config
    try:
        return save_facebook_config(
            req.page_id,
            req.page_access_token,
            verify=req.verify,
            app_id=req.app_id,
            app_secret=req.app_secret,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Error validando Facebook Page: {exc}") from exc


@app.post("/api/facebook/disconnect")
def facebook_disconnect_endpoint():
    from studio.social_publishers import disconnect_facebook
    disconnect_facebook()
    return {"connected": False}


@app.post("/api/project/{project_id}/facebook/upload")
def upload_project_to_facebook_endpoint(project_id: str, req: FacebookUploadRequest):
    from studio.social_publishers import upload_video_to_facebook
    proj_dir = PROJECTS_DIR / project_id
    video_path = proj_dir / "video_youtube.mp4"
    if not video_path.exists():
        raise HTTPException(status_code=400, detail="Primero renderiza el video (.MP4).")
    try:
        res = upload_video_to_facebook(
            video_path=video_path,
            title=req.title,
            description=req.description,
            is_reel=req.is_reel,
            publish_at=req.publish_at,
            tz_offset_minutes=req.tz_offset_minutes,
            draft=req.draft,
        )
        return res
    except (ValueError, PermissionError, FileNotFoundError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Error subiendo a Facebook: {exc}") from exc


@app.get("/api/tiktok/auth/status")
def tiktok_auth_status_endpoint(request: Request):
    from studio.social_publishers import get_tiktok_status
    cb = f"{str(request.base_url).rstrip('/')}/api/tiktok/oauth/callback"
    return get_tiktok_status(callback_url=cb)


@app.post("/api/tiktok/auth/config")
def tiktok_auth_config_endpoint(req: TikTokConfigRequest):
    from studio.social_publishers import save_tiktok_config
    try:
        return save_tiktok_config(req.client_key, req.client_secret)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/tiktok/auth/start")
def tiktok_auth_start_endpoint(request: Request):
    from studio.social_publishers import start_tiktok_oauth_flow
    cb = f"{str(request.base_url).rstrip('/')}/api/tiktok/oauth/callback"
    try:
        auth_url, _ = start_tiktok_oauth_flow(redirect_uri=cb)
        return RedirectResponse(url=auth_url)
    except FileNotFoundError as exc:
        return HTMLResponse(
            f"<html><body style='font-family:sans-serif;background:#0f172a;color:#f8fafc;padding:2rem;'>"
            f"<h2>Faltan credenciales de TikTok</h2><p>{exc}</p></body></html>",
            status_code=400,
        )


@app.get("/api/tiktok/oauth/callback")
def tiktok_oauth_callback_endpoint(request: Request, code: Optional[str] = None, state: str = "", error: Optional[str] = None):
    from studio.social_publishers import finish_tiktok_oauth_flow
    if error or not code:
        msg = error or "Autorización cancelada."
        return HTMLResponse(
            f"<html><body style='font-family:sans-serif;background:#0f172a;color:#fecaca;padding:2rem;'>"
            f"<h3>No se completó la conexión con TikTok</h3><p>{msg}</p>"
            f"<script>if(window.opener){{window.opener.postMessage({{type:'tiktok_oauth_complete',ok:false,error:{json.dumps(msg)}}},'*');}}setTimeout(()=>window.close(),1500);</script>"
            f"</body></html>",
            status_code=400,
        )
    cb = f"{str(request.base_url).rstrip('/')}/api/tiktok/oauth/callback"
    try:
        finish_tiktok_oauth_flow(code=code, state=state, redirect_uri=cb)
        return HTMLResponse(
            "<html><body style='font-family:sans-serif;background:#0f172a;color:#a7f3d0;padding:2rem;'>"
            "<h2>✅ TikTok conectado correctamente</h2><p>Ya puedes cerrar esta ventana.</p>"
            "<script>if(window.opener){window.opener.postMessage({type:'tiktok_oauth_complete',ok:true},'*');}setTimeout(()=>window.close(),900);</script>"
            "</body></html>"
        )
    except Exception as exc:
        return HTMLResponse(
            f"<html><body style='font-family:sans-serif;background:#0f172a;color:#fecaca;padding:2rem;'>"
            f"<h3>Error al conectar TikTok</h3><p>{exc}</p>"
            f"<script>if(window.opener){{window.opener.postMessage({{type:'tiktok_oauth_complete',ok:false,error:{json.dumps(str(exc))}}},'*');}}</script></body></html>",
            status_code=400,
        )


@app.post("/api/tiktok/auth/disconnect")
def tiktok_auth_disconnect_endpoint():
    from studio.social_publishers import disconnect_tiktok
    disconnect_tiktok()
    return {"connected": False}


@app.post("/api/project/{project_id}/tiktok/upload")
def upload_project_to_tiktok_endpoint(project_id: str, req: TikTokUploadRequest):
    from studio.social_publishers import build_short_tiktok_caption, upload_video_to_tiktok
    proj_dir = PROJECTS_DIR / project_id
    video_path = proj_dir / "video_youtube.mp4"
    if not video_path.exists():
        raise HTTPException(status_code=400, detail="Primero renderiza el video (.MP4).")
    caption = (req.title or "").strip()
    meta_file = proj_dir / "project.json"
    if "#" not in caption and meta_file.exists():
        try:
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
            caption = build_short_tiktok_caption(
                title=caption or str(meta.get("title") or ""),
                seo_description=str(meta.get("seo_description") or ""),
                hashtags=list(meta.get("hashtags") or []),
            )
        except Exception:
            pass
    try:
        return upload_video_to_tiktok(video_path=video_path, title=caption, mode=req.mode)
    except (ValueError, PermissionError, FileNotFoundError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Error subiendo a TikTok: {exc}") from exc


class PublishAllPlatformsRequest(BaseModel):
    youtube: bool = True
    facebook: bool = True
    tiktok: bool = True
    title: str = Field("", max_length=255)
    description: str = Field("", max_length=5000)
    tags: list[str] = Field(default_factory=list)
    category_id: str = "27"
    yt_privacy_status: str = "private"
    yt_publish_at: Optional[str] = None
    yt_upload_thumbnail: bool = True
    yt_made_for_kids: bool = False
    fb_title: str = ""
    fb_description: str = ""
    fb_publish_at: Optional[str] = None
    fb_draft: bool = False
    tt_title: str = ""
    tt_mode: str = "public"
    tz_offset_minutes: int = 0


@app.post("/api/project/{project_id}/publish-all")
def publish_project_all_platforms_endpoint(project_id: str, req: PublishAllPlatformsRequest):
    """Sube el video .MP4 en paralelo a YouTube, Facebook Page y TikTok con aislamiento de errores por plataforma."""
    from concurrent.futures import ThreadPoolExecutor
    from studio.social_publishers import (
        build_short_tiktok_caption,
        upload_video_to_facebook,
        upload_video_to_tiktok,
    )
    from studio.youtube_publisher import upload_project_video_to_youtube

    proj_dir = PROJECTS_DIR / project_id
    meta_file = proj_dir / "project.json"
    if not meta_file.exists():
        raise HTTPException(status_code=404, detail="Proyecto no encontrado.")
    video_path = proj_dir / "video_youtube.mp4"
    if not video_path.exists():
        raise HTTPException(status_code=400, detail="Primero renderiza el video (.MP4) antes de subirlo.")

    meta = json.loads(meta_file.read_text(encoding="utf-8"))
    base_title = (req.title or str(meta.get("title") or "HistorIAndo")).strip()
    base_desc = (req.description or str(meta.get("seo_description") or "")).strip()
    base_tags = list(req.tags or meta.get("hashtags") or [])
    is_short = (
        meta.get("aspect_ratio") == "9:16"
        and float(meta.get("total_duration_sec") or 0.0) <= 180.0
    )

    thumb_path: Optional[Path] = None
    if req.youtube and req.yt_upload_thumbnail and not is_short:
        thumb_path = _ensure_16_9_thumbnail_ready_before_upload(project_id)

    def _run_youtube() -> dict[str, Any]:
        res = upload_project_video_to_youtube(
            video_path=video_path,
            title=base_title[:100],
            description=base_desc,
            tags=base_tags,
            category_id=req.category_id,
            privacy_status=req.yt_privacy_status,
            publish_at=req.yt_publish_at,
            tz_offset_minutes=req.tz_offset_minutes,
            made_for_kids=req.yt_made_for_kids,
            thumbnail_path=thumb_path,
            is_short=is_short,
        )
        try:
            from studio.topic_history import record_created_topic
            record_created_topic(
                title=base_title,
                format_type="shorts" if res.get("is_short") else "long",
                source="youtube",
                project_id=project_id,
            )
        except Exception:
            pass
        return res

    def _run_facebook() -> dict[str, Any]:
        from studio.social_publishers import build_facebook_reel_copy
        if (req.fb_title or "").strip() or (req.fb_description or "").strip():
            fb_t = (req.fb_title or re.sub(r"\s*#shorts?\b", "", base_title, flags=re.IGNORECASE)).strip()
            fb_d = (req.fb_description or re.sub(r"\s*#shorts?\b", "", base_desc, flags=re.IGNORECASE)).strip()
        else:
            fb_t, fb_d = build_facebook_reel_copy(
                title=base_title,
                seo_description=base_desc,
                hashtags=base_tags,
                pinned_comment=str(meta.get("pinned_comment") or ""),
                is_reel=is_short,
            )
        return upload_video_to_facebook(
            video_path=video_path,
            title=fb_t[:255] or "HistorIAndo",
            description=fb_d,
            publish_at=req.fb_publish_at,
            tz_offset_minutes=req.tz_offset_minutes,
            draft=req.fb_draft,
        )

    def _run_tiktok() -> dict[str, Any]:
        tt_cap = (req.tt_title or "").strip()
        if not tt_cap or "#" not in tt_cap:
            tt_cap = build_short_tiktok_caption(
                title=tt_cap or base_title,
                seo_description=base_desc,
                hashtags=base_tags,
            )
        return upload_video_to_tiktok(video_path=video_path, title=tt_cap, mode=req.tt_mode)

    results: dict[str, dict[str, Any]] = {}
    tasks: dict[str, Any] = {}
    enabled_map = {
        "youtube": (bool(req.youtube), _run_youtube),
        "facebook": (bool(req.facebook), _run_facebook),
        "tiktok": (bool(req.tiktok), _run_tiktok),
    }

    with ThreadPoolExecutor(max_workers=3) as pool:
        for plat, (enabled, fn) in enabled_map.items():
            if not enabled:
                results[plat] = {"ok": False, "skipped": True, "error": "Omitida"}
            else:
                tasks[plat] = pool.submit(fn)
        for plat, fut in tasks.items():
            try:
                data = fut.result()
                results[plat] = {"ok": True, "skipped": False, "data": data}
            except Exception as exc:
                results[plat] = {"ok": False, "skipped": False, "error": str(exc)}

    with _get_project_meta_lock(project_id):
        fresh_meta = json.loads(meta_file.read_text(encoding="utf-8"))
        if results.get("youtube", {}).get("ok"):
            fresh_meta["youtube_upload"] = results["youtube"]["data"]
        social = dict(fresh_meta.get("social_uploads") or {})
        if results.get("facebook", {}).get("ok"):
            social["facebook"] = results["facebook"]["data"]
        if results.get("tiktok", {}).get("ok"):
            social["tiktok"] = results["tiktok"]["data"]
        if social:
            fresh_meta["social_uploads"] = social
        meta_file.write_text(json.dumps(fresh_meta, ensure_ascii=False, indent=2), encoding="utf-8")

    succeeded = sum(1 for r in results.values() if r.get("ok"))
    failed = sum(1 for r in results.values() if (not r.get("ok") and not r.get("skipped")))
    skipped = sum(1 for r in results.values() if r.get("skipped"))
    return {
        "summary": {"succeeded": succeeded, "failed": failed, "skipped": skipped},
        "results": results,
    }


@app.get("/")
def serve_index():
    return FileResponse(
        STATIC_DIR / "index.html",
        headers={"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0"},
    )


# ==============================================================================================
# 🍓 FRUTINOVELAS: Guion de diálogos multi-voz + animación local de personajes
# ==============================================================================================

class FrutiParseRequest(BaseModel):
    script: str = Field(..., min_length=3, max_length=100000)


class FrutiCharacterIn(BaseModel):
    name: str
    slug: str
    voice: str = "es_m_eric"
    speed: float = Field(1.0, ge=0.6, le=1.6)
    description: str = ""
    fruit: str = Field("", description="Fruta o verdura del personaje en español (ej. 'fresa')")
    gender: str = "M"
    color: str = "#ffffff"
    is_narrator: bool = False


class FrutiCreateRequest(BaseModel):
    script: str = Field(..., min_length=3, max_length=100000)
    characters: list[FrutiCharacterIn]
    style_prompt: str = Field("", description="Estilo visual (vacío = estilo 3D Pixar de frutinovela)")
    setting: str = Field("", description="Escenario / locación en español")
    aspect_ratio: str = Field("9:16")
    line_pause: float = Field(0.35, ge=0.0, le=2.0)
    lang: str = Field("es-mx")


class FrutiImageRequest(BaseModel):
    prompt: Optional[str] = None
    variation: bool = False


class FrutiUploadRequest(BaseModel):
    image_b64: str


class FrutiMouthRequest(BaseModel):
    x: float = Field(0.5, ge=0.0, le=1.0)
    y: float = Field(0.6, ge=0.0, le=1.0)
    w: float = Field(0.14, ge=0.02, le=0.6)
    enabled: bool = True


class FrutiLineRequest(BaseModel):
    emotion: str = "normal"


class FrutiRenderRequest(BaseModel):
    burn_subtitles: bool = True
    intensity: float = Field(1.0, ge=0.0, le=2.0)
    music_b64: Optional[str] = Field(None, description="Música de fondo opcional (mp3/wav en base64)")
    music_ext: str = Field("mp3")
    music_volume: float = Field(0.15, ge=0.0, le=1.0)
    remove_music: bool = False


def _fruti_meta(project_id: str) -> tuple[Path, Path, dict[str, Any]]:
    proj_dir = PROJECTS_DIR / project_id
    meta_file = proj_dir / "project.json"
    if not meta_file.exists():
        raise HTTPException(status_code=404, detail="Frutinovela no encontrada.")
    return proj_dir, meta_file, json.loads(meta_file.read_text(encoding="utf-8"))


def _fruit_to_en(fruit_es: str, fallback: str) -> str:
    f = (fruit_es or "").strip()
    if not f:
        return fallback
    detected = fruti.detect_fruit(f)
    return detected or translate_es_to_en(f) or fallback


@app.post("/api/fruti/parse")
def fruti_parse_endpoint(req: FrutiParseRequest):
    lines = fruti.parse_dialogue_script(req.script)
    if not lines:
        raise HTTPException(status_code=400, detail="No se detectaron diálogos. Usa el formato  [Personaje]: texto")
    chars = fruti.default_character_profiles(lines)
    fruit_es_by_en = {v: k for k, v in fruti.FRUIT_MAP.items()}
    for c in chars:
        c["fruit"] = fruit_es_by_en.get(c.get("fruit_en", ""), "")
    return {"characters": chars, "lines": lines, "emotions": fruti.EMOTIONS}


@app.post("/api/fruti/create")
def fruti_create_endpoint(req: FrutiCreateRequest):
    lines = fruti.parse_dialogue_script(req.script)
    if not lines:
        raise HTTPException(status_code=400, detail="El guion no contiene diálogos válidos.")

    chars_in = {c.slug: c for c in req.characters}
    defaults = {c["slug"]: c for c in fruti.default_character_profiles(lines)}

    project_id = f"fruti_{int(time.time())}_{uuid.uuid4().hex[:6]}"
    proj_dir = PROJECTS_DIR / project_id
    (proj_dir / "audio").mkdir(parents=True, exist_ok=True)
    (proj_dir / "images").mkdir(parents=True, exist_ok=True)
    width, height = (720, 1280) if req.aspect_ratio == "9:16" else (1280, 720)

    characters: list[dict[str, Any]] = []
    for slug, d in defaults.items():
        c_in = chars_in.get(slug)
        ch = dict(d)
        if c_in:
            ch.update(
                voice=c_in.voice,
                speed=c_in.speed,
                description=c_in.description,
                gender=c_in.gender or d["gender"],
                color=c_in.color or d["color"],
                fruit=c_in.fruit,
            )
            ch["fruit_en"] = _fruit_to_en(c_in.fruit, d.get("fruit_en") or "fruit")
        if ch["voice"] not in KOKORO_VOICE_CATALOG:
            ch["voice"] = d["voice"]
        ch["mouth"] = {"x": 0.5, "y": 0.58, "w": 0.14, "enabled": True}
        ch["image_url"] = None
        ch["variation"] = 0
        characters.append(ch)
    by_slug = {c["slug"]: c for c in characters}

    # PASO 1: Sintetizar cada diálogo con la voz de su personaje y calcular timestamps
    master: list[np.ndarray] = []
    t = 0.0
    sr = 24000
    for idx, ln in enumerate(lines, start=1):
        ch = by_slug[ln["slug"]]
        speed = float(ch["speed"]) * fruti.EMOTION_SPEED.get(ln["emotion"], 1.0)
        samples, sr = _synthesize_segment_samples(
            text=ln["text"], engine="kokoro", voice_id=ch["voice"], lang=req.lang,
            speed=max(0.5, min(2.0, speed)), sentence_pause=0.15, noise_scale=0.667,
        )
        samples = samples.astype(np.float32)
        if ln["emotion"] == "susurro":
            samples *= 0.7
        speech_dur = len(samples) / float(sr)
        pause = np.zeros(int(sr * req.line_pause), dtype=np.float32)
        full = np.concatenate([samples, pause])
        sf.write(proj_dir / "audio" / f"line_{idx:03d}.wav", full, sr, format="WAV", subtype="PCM_16")
        master.append(full)
        dur = len(full) / float(sr)
        ln.update(
            index=idx,
            start_sec=round(t, 3),
            speech_end_sec=round(t + speech_dur, 3),
            end_sec=round(t + dur, 3),
            duration_sec=round(dur, 3),
            timestamp_label=fruti.timestamp_label(t, t + speech_dur),
            audio_url=f"/projects/{project_id}/audio/line_{idx:03d}.wav",
        )
        t += dur

    master_samples = np.concatenate(master) if master else np.zeros(2400, dtype=np.float32)
    sf.write(proj_dir / "narracion_completa.wav", master_samples, sr, format="WAV", subtype="PCM_16")
    (proj_dir / "subtitulos.srt").write_text(fruti.generate_fruti_srt(lines), encoding="utf-8")

    # PASO 2: Prompts visuales (1 retrato por personaje + 1 toma grupal para el narrador)
    setting_en = translate_es_to_en(req.setting) if req.setting.strip() else ""
    style = req.style_prompt.strip() or fruti.DEFAULT_FRUTI_STYLE
    for ch in characters:
        if not ch["is_narrator"]:
            ch["prompt"] = fruti.build_character_prompt(ch, style, setting_en)
    group = {
        "slug": "_group",
        "name": "Toma grupal (Narrador)",
        "prompt": fruti.build_group_prompt(characters, style, setting_en),
        "image_url": None,
        "variation": 0,
    }

    meta = {
        "type": "fruti",
        "project_id": project_id,
        "width": width,
        "height": height,
        "aspect_ratio": req.aspect_ratio,
        "style_prompt": style,
        "setting": req.setting,
        "seed": random.randint(1000, 9_999_999),
        "characters": characters,
        "group": group,
        "lines": lines,
        "total_duration_sec": round(t, 2),
        "master_audio_url": f"/projects/{project_id}/narracion_completa.wav",
        "srt_url": f"/projects/{project_id}/subtitulos.srt",
        "video_url": None,
        "has_music": False,
        "emotions": fruti.EMOTIONS,
    }
    (proj_dir / "project.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return meta


@app.get("/api/fruti/{project_id}")
def fruti_get_endpoint(project_id: str):
    return _fruti_meta(project_id)[2]


def _fruti_target(meta: dict[str, Any], slug: str) -> dict[str, Any]:
    if slug == "_group":
        return meta["group"]
    for ch in meta["characters"]:
        if ch["slug"] == slug and not ch.get("is_narrator"):
            return ch
    raise HTTPException(status_code=404, detail="Personaje no encontrado.")


@app.post("/api/fruti/{project_id}/character/{slug}/image")
def fruti_character_image_endpoint(project_id: str, slug: str, req: FrutiImageRequest):
    proj_dir, meta_file, meta = _fruti_meta(project_id)
    target = _fruti_target(meta, slug)
    if req.prompt and req.prompt.strip():
        target["prompt"] = req.prompt.strip()
    if req.variation:
        target["variation"] = int(target.get("variation", 0)) + 1
    seed = int(meta["seed"]) + 7919 * int(target.get("variation", 0)) + (sum(map(ord, slug)) * 31)
    dest = proj_dir / "images" / f"char_{slug}.png"
    try:
        generate_image_for_scene(prompt=target["prompt"], width=meta["width"], height=meta["height"], dest_path=dest, seed=seed)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    target["image_url"] = f"/projects/{project_id}/images/char_{slug}.png?t={int(time.time())}"
    meta_file.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return meta


@app.post("/api/fruti/{project_id}/character/{slug}/upload")
def fruti_character_upload_endpoint(project_id: str, slug: str, req: FrutiUploadRequest):
    """Permite usar una imagen propia (hecha en Gemini, Bing, Midjourney, etc.) para el personaje."""
    proj_dir, meta_file, meta = _fruti_meta(project_id)
    target = _fruti_target(meta, slug)
    try:
        img = Image.open(io.BytesIO(_decode_b64_image(req.image_b64))).convert("RGB")
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Imagen inválida: {exc}") from exc
    img.save(proj_dir / "images" / f"char_{slug}.png", format="PNG")
    target["image_url"] = f"/projects/{project_id}/images/char_{slug}.png?t={int(time.time())}"
    meta_file.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return meta


@app.post("/api/fruti/{project_id}/character/{slug}/mouth")
def fruti_character_mouth_endpoint(project_id: str, slug: str, req: FrutiMouthRequest):
    _, meta_file, meta = _fruti_meta(project_id)
    target = _fruti_target(meta, slug)
    target["mouth"] = {"x": req.x, "y": req.y, "w": req.w, "enabled": req.enabled}
    meta_file.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return meta


@app.post("/api/fruti/{project_id}/line/{index}")
def fruti_line_endpoint(project_id: str, index: int, req: FrutiLineRequest):
    _, meta_file, meta = _fruti_meta(project_id)
    if req.emotion not in fruti.EMOTIONS:
        raise HTTPException(status_code=400, detail="Emoción inválida.")
    for ln in meta["lines"]:
        if ln["index"] == index:
            ln["emotion"] = req.emotion
    meta_file.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return meta


@app.post("/api/fruti/{project_id}/render")
def fruti_render_endpoint(project_id: str, req: FrutiRenderRequest):
    proj_dir, meta_file, meta = _fruti_meta(project_id)
    music_path = None
    for old in proj_dir.glob("musica_fondo.*"):
        if req.remove_music or req.music_b64:
            old.unlink(missing_ok=True)
        else:
            music_path = old
    if req.music_b64 and not req.remove_music:
        ext = re.sub(r"[^a-z0-9]", "", req.music_ext.lower())[:4] or "mp3"
        music_path = proj_dir / f"musica_fondo.{ext}"
        music_path.write_bytes(_decode_b64_image(req.music_b64))
    try:
        fruti.render_frutinovela_video(
            proj_dir, meta, burn_subtitles=req.burn_subtitles, intensity=req.intensity,
            music_path=music_path, music_volume=req.music_volume,
        )
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    meta["has_music"] = bool(music_path)
    meta["video_url"] = f"/projects/{project_id}/frutinovela.mp4?t={int(time.time())}"
    meta_file.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return meta


from studio.api import init_studio_router
from studio.opuscar.api import router as opuscar_router
from studio.animated_shorts.api import router as animated_shorts_router
from studio.omni_bridge import (
    OMNI_TOPIC_PRESETS,
    generate_omni_hybrid_script,
    render_omni_hybrid_video,
)

class OmniScriptRequest(BaseModel):
    topic: str = ""

class OmniRenderRequest(BaseModel):
    title: str
    acts: list[dict[str, Any]]
    voice: str = "es-VE-SebastianNeural"
    format: str = "vertical"

class OpuscarToYouTubeRequest(BaseModel):
    title: str
    scenes: list[dict[str, Any]]
    style: str = "cinematic"
    voice: str = "es-VE-SebastianNeural"

@app.get("/api/omni/topics")
def get_omni_topics():
    return {"status": "success", "topics": OMNI_TOPIC_PRESETS}

@app.post("/api/omni/script")
def get_omni_script(req: OmniScriptRequest):
    return generate_omni_hybrid_script(req.topic)

@app.post("/api/omni/render")
async def render_omni_video_endpoint(req: OmniRenderRequest):
    try:
        mp4_path, dur = await render_omni_hybrid_video(
            title=req.title,
            acts=req.acts,
            voice=req.voice,
            format_type=req.format,
        )
        proj_name = mp4_path.parent.name
        return {
            "status": "success",
            "title": req.title,
            "duration": dur,
            "video_url": f"/projects/{proj_name}/video_youtube.mp4",
            "zip_url": f"/projects/{proj_name}/paquete_youtube.zip",
            "project_id": proj_name,
        }
    except Exception as exc:
        print(f"Error al compilar video Omni-Studio: {exc}")
        raise HTTPException(status_code=500, detail=str(exc))

@app.post("/api/opuscar/export-to-youtube")
def export_opuscar_to_youtube(req: OpuscarToYouTubeRequest):
    slug = re.sub(r"[^a-zA-Z0-9_]", "", req.title.lower().replace(" ", "_"))[:25]
    project_id = f"yt_{int(time.time())}_{slug}"
    p_dir = PROJECTS_DIR / project_id
    p_dir.mkdir(parents=True, exist_ok=True)
    (p_dir / "images").mkdir(parents=True, exist_ok=True)
    (p_dir / "audio").mkdir(parents=True, exist_ok=True)
    
    yt_scenes = []
    accum_t = 0.0
    for idx, sc in enumerate(req.scenes, start=1):
        dur = float(sc.get("duration", 8.0))
        text = sc.get("narration") or sc.get("text") or sc.get("title", f"Escena {idx}")
        yt_scenes.append({
            "index": idx,
            "text": text,
            "start_sec": accum_t,
            "end_sec": accum_t + dur,
            "duration_sec": dur,
            "timestamp_label": f"{video_pipeline.format_mm_ss(accum_t)} - {video_pipeline.format_mm_ss(accum_t + dur)}",
            "image_prompt": f"Cinematic photorealistic 8k render, {req.title}, {text[:100]}, no text",
            "image_url": None,
        })
        accum_t += dur
        
    meta = {
        "project_id": project_id,
        "title": req.title,
        "style": req.style,
        "width": 1920,
        "height": 1080,
        "voice": req.voice,
        "scenes": yt_scenes,
        "created_at": time.time(),
    }
    (p_dir / "project.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
    return {"status": "success", "project_id": project_id, "meta": meta}

app.include_router(init_studio_router(PROJECTS_DIR, _synthesize_segment_samples))
app.include_router(opuscar_router)
app.include_router(animated_shorts_router)

app.mount("/projects", StaticFiles(directory=str(PROJECTS_DIR)), name="projects")
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


if __name__ == "__main__":
    import uvicorn

    port = int(os.environ.get("PORT", "7860"))
    host = os.environ.get("HOST", "127.0.0.1")
    uvicorn.run("app:app", host=host, port=port, reload=False)
