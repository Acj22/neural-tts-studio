"""Integración oficial con YouTube Data API v3 (OAuth 2.0):
- Conexión segura mediante OAuth 2.0 (sin activar facturación: 10,000 unidades gratis/día de cuota).
- Subida directa con chunking resumible (.MP4 + título + descripción con capítulos + tags + categoría).
- Publicación inmediata (public / unlisted / private) o programación automática (publishAt UTC + privacyStatus='private').
- Subida de miniatura HD con auto-compresión (< 2 MB) y manejo tolerante en canales nuevos.
"""

from __future__ import annotations

import json
import logging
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
    creds = Credentials.from_authorized_user_file(str(TOKEN_FILE), YOUTUBE_SCOPES)
    if creds and creds.expired and creds.refresh_token:
        creds.refresh(Request())
        TOKEN_FILE.write_text(creds.to_json(), encoding="utf-8")
    if creds and creds.valid:
        return creds
    return None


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
) -> dict[str, Any]:
    """Sube el video .MP4 (y opcionalmente su miniatura HD) al canal conectado de YouTube."""
    from googleapiclient.discovery import build
    from googleapiclient.http import MediaFileUpload

    if not video_path.exists():
        raise FileNotFoundError("Primero debes renderizar el video (.MP4) antes de subirlo a YouTube.")

    creds = _load_valid_credentials()
    if not creds:
        raise PermissionError("Tu canal de YouTube no está conectado o la sesión expiró. Pulsa '🔐 Conectar YouTube'.")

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

    clean_title = (title or "Video generado con IA").strip()[:100]
    clean_desc = (description or "").strip()[:4950]
    clean_tags = _clean_youtube_tags(tags or [])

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
    if thumbnail_path and thumbnail_path.exists():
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

    return {
        "video_id": video_id,
        "video_url": f"https://www.youtube.com/watch?v={video_id}",
        "studio_url": f"https://studio.youtube.com/video/{video_id}/edit",
        "privacy_status": status_obj["privacyStatus"],
        "publish_at": resolved_publish_at,
        "thumbnail_uploaded": thumb_uploaded,
        "thumbnail_note": thumb_note,
    }
