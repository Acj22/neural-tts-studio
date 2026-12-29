"""Integración oficial con YouTube Data API v3 (OAuth 2.0):
- Conexión segura mediante OAuth 2.0 (sin activar facturación: 10,000 unidades gratis/día de cuota).
- Subida directa con chunking resumible (.MP4 + título + descripción con capítulos + tags + categoría).
- Publicación inmediata (public / unlisted / private) o programación automática (publishAt UTC + privacyStatus='private').
- Subida de miniatura HD con auto-compresión (< 2 MB) y manejo tolerante en canales nuevos.
"""

from __future__ import annotations

import json
import logging
import re
import subprocess
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger("studio.youtube_publisher")

BASE_DIR = Path(__file__).resolve().parent.parent
CLIENT_SECRETS_FILE = BASE_DIR / "youtube_client_secrets.json"
TOKEN_FILE = BASE_DIR / "youtube_token.json"
DEFAULT_REDIRECT_URI = "http://127.0.0.1:7860/api/youtube/oauth/callback"

YOUTUBE_SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.readonly",
    "https://www.googleapis.com/auth/yt-analytics.readonly",
]

_PENDING_FLOWS: dict[str, Any] = {}
_CHANNEL_CACHE: dict[str, Any] = {}


def save_client_secrets(
    raw_json_str: str = "",
    client_id: str = "",
    client_secret: str = "",
    redirect_uri: str = DEFAULT_REDIRECT_URI,
) -> dict[str, Any]:
    """Valida y guarda localmente las credenciales OAuth 2.0 (ignoradas por Git)."""
    payload: Optional[dict[str, Any]] = None
    raw = (raw_json_str or "").strip()
    if raw:
        try:
            data = json.loads(raw)
        except Exception as exc:
            raise ValueError(f"El JSON de OAuth no es válido: {exc}") from exc
        if not isinstance(data, dict) or not any(k in data for k in ("web", "installed")):
            raise ValueError("El JSON debe contener la clave 'web' o 'installed' descargada de Google Cloud Console.")
        key = "web" if "web" in data else "installed"
        inner = dict(data[key] or {})
        if not inner.get("client_id") or not inner.get("client_secret"):
            raise ValueError("Faltan client_id o client_secret dentro del JSON de OAuth.")
        uris = list(inner.get("redirect_uris") or [])
        for r_u in (redirect_uri, "http://localhost:7860/api/youtube/oauth/callback"):
            if r_u and r_u not in uris:
                uris.append(r_u)
        inner["redirect_uris"] = uris
        payload = {key: inner}
    else:
        cid = (client_id or "").strip()
        csec = (client_secret or "").strip()
        if not cid or not csec:
            raise ValueError("Pega el JSON completo de OAuth o ingresa tu Client ID y Client Secret.")
        payload = {
            "web": {
                "client_id": cid,
                "client_secret": csec,
                "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                "token_uri": "https://oauth2.googleapis.com/token",
                "auth_provider_x509_cert_url": "https://www.googleapis.com/oauth2/v1/certs",
                "redirect_uris": [redirect_uri, "http://localhost:7860/api/youtube/oauth/callback"],
            }
        }

    CLIENT_SECRETS_FILE.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    _CHANNEL_CACHE.clear()
    return {"saved": True, "has_client_config": True, "callback_url": redirect_uri}


def _load_valid_credentials():
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    if not TOKEN_FILE.exists():
        return None
    # No exigir YOUTUBE_SCOPES aquí para mantener compatibles tokens existentes creados antes de añadir yt-analytics.readonly
    creds = Credentials.from_authorized_user_file(str(TOKEN_FILE))
    if creds and creds.expired and creds.refresh_token:
        creds.refresh(Request())
        TOKEN_FILE.write_text(creds.to_json(), encoding="utf-8")
    if creds and creds.valid:
        return creds
    return None


def has_analytics_scope() -> bool:
    """Indica si el token OAuth actual incluye el permiso de lectura de YouTube Analytics."""
    try:
        creds = _load_valid_credentials()
        if not creds:
            return False
        scopes = set(creds.scopes or [])
        return "https://www.googleapis.com/auth/yt-analytics.readonly" in scopes
    except Exception:
        return False


def _fetch_channel_info(creds) -> dict[str, Any]:
    from googleapiclient.discovery import build

    youtube = build("youtube", "v3", credentials=creds, cache_discovery=False)
    resp = youtube.channels().list(part="snippet,statistics", mine=True).execute()
    items = resp.get("items") or []
    if not items:
        return {}
    ch = items[0]
    snip = ch.get("snippet") or {}
    stats = ch.get("statistics") or {}
    thumbs = snip.get("thumbnails") or {}
    thumb_url = (
        (thumbs.get("default") or {}).get("url")
        or (thumbs.get("medium") or {}).get("url")
        or ""
    )
    return {
        "channel_id": ch.get("id") or "",
        "channel_title": snip.get("title") or "Canal conectado",
        "channel_thumbnail": thumb_url,
        "subscriber_count": stats.get("subscriberCount") or "",
    }


def get_connection_status(callback_url: str = DEFAULT_REDIRECT_URI) -> dict[str, Any]:
    has_client = CLIENT_SECRETS_FILE.exists()
    out: dict[str, Any] = {
        "has_client_config": has_client,
        "connected": False,
        "has_analytics_scope": False,
        "channel_title": "",
        "channel_id": "",
        "channel_thumbnail": "",
        "subscriber_count": "",
        "callback_url": callback_url,
    }
    if not TOKEN_FILE.exists():
        return out

    try:
        creds = _load_valid_credentials()
        if not creds:
            return out
        if not _CHANNEL_CACHE.get("channel_id"):
            info = _fetch_channel_info(creds)
            if info:
                _CHANNEL_CACHE.clear()
                _CHANNEL_CACHE.update(info)
        out["connected"] = True
        out["has_analytics_scope"] = "https://www.googleapis.com/auth/yt-analytics.readonly" in set(creds.scopes or [])
        out["channel_id"] = _CHANNEL_CACHE.get("channel_id", "")
        out["channel_title"] = _CHANNEL_CACHE.get("channel_title", "Canal conectado")
        out["channel_thumbnail"] = _CHANNEL_CACHE.get("channel_thumbnail", "")
        out["subscriber_count"] = _CHANNEL_CACHE.get("subscriber_count", "")
    except Exception as exc:
        logger.debug(f"Error consultando estado de YouTube OAuth: {exc}")
    return out


def start_oauth_flow(redirect_uri: str = DEFAULT_REDIRECT_URI) -> tuple[str, str]:
    from google_auth_oauthlib.flow import Flow

    if not CLIENT_SECRETS_FILE.exists():
        raise FileNotFoundError(
            "Primero guarda tus credenciales OAuth 2.0 de Google Cloud Console en 'Configurar YouTube OAuth'."
        )

    flow = Flow.from_client_secrets_file(
        str(CLIENT_SECRETS_FILE),
        scopes=YOUTUBE_SCOPES,
        redirect_uri=redirect_uri,
    )
    auth_url, state = flow.authorization_url(
        access_type="offline",
        include_granted_scopes="true",
        prompt="consent",
    )
    if len(_PENDING_FLOWS) > 20:
        _PENDING_FLOWS.clear()
    _PENDING_FLOWS[state] = flow
    return auth_url, state


def finish_oauth_flow(
    code: str,
    state: str = "",
    redirect_uri: str = DEFAULT_REDIRECT_URI,
) -> dict[str, Any]:
    from google_auth_oauthlib.flow import Flow

    flow = _PENDING_FLOWS.pop(state, None)
    if flow is None:
        if not CLIENT_SECRETS_FILE.exists():
            raise FileNotFoundError("No existe youtube_client_secrets.json.")
        flow = Flow.from_client_secrets_file(
            str(CLIENT_SECRETS_FILE),
            scopes=YOUTUBE_SCOPES,
            redirect_uri=redirect_uri,
            state=state or None,
        )

    flow.fetch_token(code=code)
    creds = flow.credentials
    TOKEN_FILE.write_text(creds.to_json(), encoding="utf-8")
    _CHANNEL_CACHE.clear()
    return get_connection_status(callback_url=redirect_uri)


def disconnect_youtube() -> None:
    _CHANNEL_CACHE.clear()
    _PENDING_FLOWS.clear()
    try:
        TOKEN_FILE.unlink(missing_ok=True)
    except Exception:
        pass


def normalize_publish_at_utc(publish_at: str, tz_offset_minutes: int = 0) -> str:
    """Convierte fecha/hora local o ISO-8601 a UTC 'YYYY-MM-DDTHH:MM:SSZ' requerido por YouTube Data API v3."""
    raw = (publish_at or "").strip()
    if not raw:
        raise ValueError("Debes indicar fecha y hora para programar la publicación.")

    if raw.endswith("Z"):
        dt = datetime.fromisoformat(raw[:-1]).replace(tzinfo=timezone.utc)
    else:
        parsed = datetime.fromisoformat(raw)
        if parsed.tzinfo is not None:
            dt = parsed.astimezone(timezone.utc)
        else:
            # En JS, Date.getTimezoneOffset() = (UTC - local) en minutos (ej. México UTC-6 -> +360)
            dt = (parsed + timedelta(minutes=int(tz_offset_minutes or 0))).replace(tzinfo=timezone.utc)

    min_allowed = datetime.now(timezone.utc) + timedelta(minutes=5)
    if dt < min_allowed:
        raise ValueError("La fecha y hora programada debe estar al menos 5 minutos en el futuro.")

    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _clean_youtube_tags(tags: list[str]) -> list[str]:
    out: list[str] = []
    total_chars = 0
    for t in tags:
        clean = str(t or "").strip().lstrip("#")
        if not clean or clean.lower() in {x.lower() for x in out}:
            continue
        if total_chars + len(clean) + 1 > 450:
            break
        out.append(clean[:45])
        total_chars += len(clean) + 1
    return out


def probe_mp4_video_info(video_path: Path) -> dict[str, Any]:
    """Obtiene resolución real y duración de un .MP4 usando FFmpeg integrado."""
    info = {"width": 0, "height": 0, "duration_sec": 0.0, "is_vertical": False, "is_short_eligible": False}
    if not video_path or not video_path.exists():
        return info
    try:
        import imageio_ffmpeg
        ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
        res = subprocess.run(
            [ffmpeg_exe, "-i", str(video_path)],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        stderr_txt = res.stderr or ""
        m_dur = re.search(r"Duration:\s*(\d{2}):(\d{2}):(\d{2}\.\d+)", stderr_txt)
        if m_dur:
            info["duration_sec"] = round(
                int(m_dur.group(1)) * 3600 + int(m_dur.group(2)) * 60 + float(m_dur.group(3)),
                2,
            )
        m_res = re.search(r"Video:.*?\b(\d{3,4})x(\d{3,4})\b", stderr_txt)
        if m_res:
            w, h = int(m_res.group(1)), int(m_res.group(2))
            info["width"] = w
            info["height"] = h
            info["is_vertical"] = h >= w
        info["is_short_eligible"] = bool(info["is_vertical"] and 0 < info["duration_sec"] <= 180.0)
    except Exception as exc:
        logger.debug(f"No se pudo inspeccionar MP4 {video_path}: {exc}")
    return info


def fetch_channel_video_titles(max_results: int = 80) -> list[dict[str, str]]:
    """Obtiene los títulos ya subidos o programados del canal conectado de YouTube (youtube.readonly)."""
    creds = _load_valid_credentials()
    if not creds:
        return []
    try:
        from googleapiclient.discovery import build
        youtube = build("youtube", "v3", credentials=creds, cache_discovery=False)
        ch_resp = youtube.channels().list(part="contentDetails", mine=True).execute()
        items = ch_resp.get("items") or []
        if not items:
            return []
        uploads_id = (((items[0].get("contentDetails") or {}).get("relatedPlaylists") or {}).get("uploads") or "")
        if not uploads_id:
            return []

        results: list[dict[str, str]] = []
        page_token: Optional[str] = None
        while len(results) < max_results:
            pl_resp = youtube.playlistItems().list(
                part="snippet",
                playlistId=uploads_id,
                maxResults=min(50, max_results - len(results)),
                pageToken=page_token,
            ).execute()
            for entry in (pl_resp.get("items") or []):
                snip = entry.get("snippet") or {}
                t_val = str(snip.get("title") or "").strip()
                vid_id = str(((snip.get("resourceId") or {}).get("videoId")) or "")
                pub_at = str(snip.get("publishedAt") or "")
                if t_val:
                    results.append({"title": t_val, "video_id": vid_id, "published_at": pub_at})
            page_token = pl_resp.get("nextPageToken")
            if not page_token:
                break
        return results
    except Exception as exc:
        logger.warning(f"No se pudieron leer los videos del canal YouTube: {exc}")
        return []


def upload_project_video_to_youtube(
    video_path: Path,
    title: str,
    description: str,
    tags: Optional[list[str]] = None,
    category_id: str = "27",
    privacy_status: str = "private",
    publish_at: Optional[str] = None,
    tz_offset_minutes: int = 0,
    made_for_kids: bool = False,
    thumbnail_path: Optional[Path] = None,
    is_short: Optional[bool] = None,
) -> dict[str, Any]:
    """Sube el video .MP4 distinguiendo automáticamente entre YouTube Short (9:16, <=3 min)
    y Video estándar (16:9 o >3 min)."""
    from googleapiclient.discovery import build
    from googleapiclient.http import MediaFileUpload

    if not video_path.exists():
        raise FileNotFoundError("Primero debes renderizar el video (.MP4) antes de subirlo a YouTube.")

    creds = _load_valid_credentials()
    if not creds:
        raise PermissionError("Tu canal de YouTube no está conectado o la sesión expiró. Pulsa '🔐 Conectar YouTube'.")

    mp4_info = probe_mp4_video_info(video_path)
    resolved_is_short = bool(mp4_info["is_short_eligible"]) if is_short is None else bool(is_short)

    resolved_privacy = (privacy_status or "private").strip().lower()
    if resolved_privacy not in ("public", "unlisted", "private"):
        resolved_privacy = "private"

    resolved_publish_at = ""
    status_obj: dict[str, Any] = {
        "privacyStatus": resolved_privacy,
        "selfDeclaredMadeForKids": bool(made_for_kids),
    }
    if publish_at and publish_at.strip():
        resolved_publish_at = normalize_publish_at_utc(publish_at, tz_offset_minutes=tz_offset_minutes)
        # Regla estricta de YouTube Data API v3: publishAt exige privacyStatus='private'
        status_obj["privacyStatus"] = "private"
        status_obj["publishAt"] = resolved_publish_at

    clean_title = (title or "Video generado con IA").strip()
    clean_desc = (description or "").strip()
    raw_tags = list(tags or [])

    if resolved_is_short:
        # Eliminar bloque de capítulos en Shorts (los capítulos son para videos largos)
        clean_desc = re.sub(r"\n*⏱️?\s*Cap[ií]tulos?:[\s\S]*$", "", clean_desc, flags=re.IGNORECASE).strip()
        if "#short" not in clean_title.lower() and len(clean_title) + 8 <= 100:
            clean_title = f"{clean_title} #Shorts"
        if "#short" not in clean_desc.lower():
            clean_desc = f"{clean_desc}\n\n#Shorts".strip()
        if not any(str(t).strip().lstrip("#").lower() in ("short", "shorts") for t in raw_tags):
            raw_tags.append("Shorts")
        if mp4_info["duration_sec"] > 180.0:
            classification_note = (
                f"Advertencia: el video dura {mp4_info['duration_sec']:.1f}s (supera el límite de 3:00 min de Shorts); "
                "YouTube lo clasificará como video normal."
            )
        else:
            classification_note = (
                f"Subido en formato vertical {mp4_info['width']}×{mp4_info['height']} ({mp4_info['duration_sec']:.1f}s) "
                "con etiqueta #Shorts. Nota: YouTube procesa primero el archivo estándar y puede tardar 1–10 min "
                "en moverlo automáticamente a la pestaña Shorts (la API oficial no expone un botón manual para Shorts)."
            )
    else:
        # Video estándar: quitar #Shorts para evitar clasificación errónea
        clean_title = re.sub(r"\s*#shorts?\b", "", clean_title, flags=re.IGNORECASE).strip()
        clean_desc = re.sub(r"(?:^|\s)#shorts?\b", "", clean_desc, flags=re.IGNORECASE).strip()
        raw_tags = [t for t in raw_tags if str(t).strip().lstrip("#").lower() not in ("short", "shorts")]
        classification_note = (
            f"Subido en formato horizontal {mp4_info['width']}×{mp4_info['height']} como Video estándar de YouTube."
            if mp4_info["width"]
            else "Subido como Video estándar de YouTube."
        )

    clean_title = clean_title[:100]
    clean_desc = clean_desc[:4950]
    clean_tags = _clean_youtube_tags(raw_tags)

    body: dict[str, Any] = {
        "snippet": {
            "title": clean_title,
            "description": clean_desc,
            "tags": clean_tags,
            "categoryId": str(category_id or "27"),
            "defaultLanguage": "es",
            "defaultAudioLanguage": "es",
        },
        "status": status_obj,
    }

    youtube = build("youtube", "v3", credentials=creds, cache_discovery=False)
    media = MediaFileUpload(str(video_path), chunksize=4 * 1024 * 1024, resumable=True, mimetype="video/mp4")
    request = youtube.videos().insert(part="snippet,status", body=body, media_body=media)

    response = None
    while response is None:
        _, response = request.next_chunk()

    video_id = str((response or {}).get("id") or "")
    if not video_id:
        raise RuntimeError(f"YouTube no devolvió el ID del video subido: {response}")

    thumb_uploaded = False
    thumb_note = ""
    if resolved_is_short:
        thumb_note = "Short 9:16: YouTube selecciona el fotograma de portada directamente en YouTube Studio."
    elif thumbnail_path and thumbnail_path.exists():
        tmp_jpg_path: Optional[Path] = None
        try:
            upload_thumb = thumbnail_path
            if thumbnail_path.stat().st_size > int(1.9 * 1024 * 1024):
                from PIL import Image
                with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as tf:
                    tmp_jpg_path = Path(tf.name)
                Image.open(thumbnail_path).convert("RGB").save(tmp_jpg_path, format="JPEG", quality=92, optimize=True)
                upload_thumb = tmp_jpg_path

            thumb_media = MediaFileUpload(str(upload_thumb), mimetype="image/jpeg" if upload_thumb.suffix.lower() in (".jpg", ".jpeg") else "image/png")
            youtube.thumbnails().set(videoId=video_id, media_body=thumb_media).execute()
            thumb_uploaded = True
            thumb_note = "Miniatura HD subida correctamente."
        except Exception as exc_thumb:
            thumb_note = f"El video subió, pero YouTube rechazó la miniatura personalizada (verifica que tu canal tenga funciones intermedias activadas): {exc_thumb}"
        finally:
            if tmp_jpg_path and tmp_jpg_path.exists():
                try:
                    tmp_jpg_path.unlink(missing_ok=True)
                except Exception:
                    pass

    watch_url = f"https://www.youtube.com/watch?v={video_id}"
    return {
        "video_id": video_id,
        "is_short": resolved_is_short,
        "format_label": "📱 YouTube Short" if resolved_is_short else "🎬 Video de YouTube",
        "video_url": f"https://www.youtube.com/shorts/{video_id}" if resolved_is_short else watch_url,
        "watch_url": watch_url,
        "studio_url": f"https://studio.youtube.com/video/{video_id}/edit",
        "privacy_status": status_obj["privacyStatus"],
        "publish_at": resolved_publish_at,
        "thumbnail_uploaded": thumb_uploaded,
        "thumbnail_note": thumb_note,
        "classification_note": classification_note,
        "video_info": mp4_info,
    }
