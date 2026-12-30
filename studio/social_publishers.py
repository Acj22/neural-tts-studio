"""Integración oficial de subida para Facebook Page (Reels 9:16 + Videos 16:9 via Meta Graph API v21.0)
y TikTok (Content Posting API v2, OAuth 2.0: Borradores/Inbox o Privado SELF_ONLY).

Todas las credenciales se guardan localmente en archivos ignorados por Git:
- facebook_config.json
- tiktok_config.json
- tiktok_token.json
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import secrets
import time
import urllib.parse
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

import requests

from studio.youtube_publisher import probe_mp4_video_info

logger = logging.getLogger("studio.social_publishers")

BASE_DIR = Path(__file__).resolve().parent.parent
FB_CONFIG_FILE = BASE_DIR / "facebook_config.json"
TT_CONFIG_FILE = BASE_DIR / "tiktok_config.json"
TT_TOKEN_FILE = BASE_DIR / "tiktok_token.json"

META_GRAPH_BASE = "https://graph.facebook.com/v21.0"
META_GRAPH_VIDEO_BASE = "https://graph-video.facebook.com/v21.0"
TIKTOK_AUTH_URL = "https://www.tiktok.com/v2/auth/authorize/"
TIKTOK_API_BASE = "https://open.tiktokapis.com/v2"
TIKTOK_SCOPES = "user.info.basic,video.upload,video.publish"
DEFAULT_TIKTOK_REDIRECT = "http://127.0.0.1:7860/api/tiktok/oauth/callback"

_TT_PENDING_STATES: dict[str, dict[str, Any]] = {}
_PKCE_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~"


# ==============================================================================
# FACEBOOK PAGE (Meta Graph API v21.0 — Reels 9:16 y Videos 16:9)
# ==============================================================================

def _read_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def exchange_facebook_long_lived_page_token(
    page_id: str,
    short_token: str,
    app_id: str,
    app_secret: str,
) -> tuple[str, bool]:
    """Canjea un token corto de Graph Explorer en un Page Access Token de larga duración (permanente).
    Si Meta no devuelve token canjeado o faltan credenciales de app, devuelve (short_token, False)."""
    pid = (page_id or "").strip()
    st = (short_token or "").strip()
    aid = (app_id or "").strip()
    asec = (app_secret or "").strip()
    if not (pid and st and aid and asec):
        return st, False

    try:
        # Paso 1: canjear User Token corto por User Token de larga duración (60 días)
        ex_resp = requests.get(
            f"{META_GRAPH_BASE}/oauth/access_token",
            params={
                "grant_type": "fb_exchange_token",
                "client_id": aid,
                "client_secret": asec,
                "fb_exchange_token": st,
            },
            timeout=15,
        )
        ex_data = ex_resp.json() if ex_resp.content else {}
        long_user_tok = str(ex_data.get("access_token") or "").strip() if ex_resp.status_code < 400 else ""
        if not long_user_tok:
            return st, False

        # Paso 2: pedir el Page Access Token derivado del User Token largo (no caduca)
        pg_resp = requests.get(
            f"{META_GRAPH_BASE}/{pid}",
            params={"fields": "access_token,name", "access_token": long_user_tok},
            timeout=15,
        )
        pg_data = pg_resp.json() if pg_resp.content else {}
        perm_page_tok = str(pg_data.get("access_token") or "").strip() if pg_resp.status_code < 400 else ""
        if perm_page_tok:
            return perm_page_tok, True

        # Fallback: buscar en me/accounts
        acc_resp = requests.get(
            f"{META_GRAPH_BASE}/me/accounts",
            params={"fields": "id,name,access_token", "access_token": long_user_tok},
            timeout=15,
        )
        acc_data = acc_resp.json() if acc_resp.content else {}
        for entry in (acc_data.get("data") or []):
            if str(entry.get("id") or "").strip() == pid and entry.get("access_token"):
                return str(entry["access_token"]).strip(), True
        return long_user_tok, True
    except Exception as exc:
        logger.warning(f"No se pudo canjear token largo de Facebook: {exc}")
        return st, False


def build_facebook_reel_copy(
    title: str,
    seo_description: str = "",
    hashtags: Optional[list[str]] = None,
    pinned_comment: str = "",
    is_reel: bool = True,
) -> tuple[str, str]:
    """Adapta título y descripción específicamente para Facebook Reels/Videos:
    elimina #Shorts y bloques 'Capítulos:', agrega pregunta conversacional y 4–5 hashtags limpios."""
    import re

    clean_title = re.sub(r"\s*#shorts?\b", "", str(title or ""), flags=re.IGNORECASE).strip()
    clean_title = re.sub(r"\s+", " ", clean_title).strip()[:255] or "HistorIAndo"

    # Extraer líneas útiles de seo_description quitando #Shorts, líneas de solo hashtags y bloque de Capítulos
    body_lines: list[str] = []
    for raw_ln in str(seo_description or "").splitlines():
        ln = raw_ln.strip()
        if not ln:
            continue
        if re.match(r"^(?:[\u23f1\U0001f552\u23f0]\ufe0f?\s*)?cap[ií]tulos\s*:", ln, flags=re.IGNORECASE):
            break
        if re.match(r"^\d{1,2}:\d{2}(?::\d{2})?\s+", ln):
            continue
        if ln.startswith("#"):
            continue
        ln_clean = re.sub(r"\s*#shorts?\b", "", ln, flags=re.IGNORECASE).strip()
        if ln_clean and ln_clean.lower() != clean_title.lower():
            body_lines.append(ln_clean)

    hook_body = "\n\n".join(body_lines[:2]).strip()
    question = re.sub(r"\s*#shorts?\b", "", str(pinned_comment or ""), flags=re.IGNORECASE).strip()

    tag_candidates: list[str] = []
    for t in (hashtags or []):
        clean_t = re.sub(r"[^A-Za-z0-9ÁÉÍÓÚÜÑáéíóúüñ]", "", str(t or "").strip().lstrip("#"))
        if not clean_t or clean_t.lower() in ("short", "shorts"):
            continue
        if clean_t.lower() not in {x.lower() for x in tag_candidates}:
            tag_candidates.append(clean_t)
    if not tag_candidates and seo_description:
        for m in re.findall(r"#([A-Za-z0-9ÁÉÍÓÚÜÑáéíóúüñ_]+)", str(seo_description)):
            if m.lower() in ("short", "shorts"):
                continue
            if m.lower() not in {x.lower() for x in tag_candidates}:
                tag_candidates.append(m)

    defaults = ("HistorIAndo", "Reels", "Curiosidades") if is_reel else ("HistorIAndo", "Historia", "Curiosidades")
    for ft in defaults:
        if len(tag_candidates) >= 5:
            break
        if ft.lower() not in {x.lower() for x in tag_candidates}:
            tag_candidates.append(ft)
    tags_line = " ".join(f"#{t}" for t in tag_candidates[:5])

    desc_parts = [p for p in (hook_body, question, tags_line) if p]
    clean_desc = "\n\n".join(desc_parts).strip()[:2200]
    return clean_title, clean_desc


def _resolve_page_access_token(
    page_id: str,
    token: str,
) -> tuple[str, str, bool]:
    """Si el usuario pegó un User Access Token (de Graph Explorer), lo convierte automáticamente
    en el Page Access Token real de `page_id` vía `/{page_id}?fields=id,name,access_token` o `/me/accounts`.
    Devuelve (resolved_token, page_name, was_converted)."""
    pid = (page_id or "").strip()
    tok = (token or "").strip()
    if not (pid and tok):
        return tok, "", False

    page_name = ""
    try:
        r1 = requests.get(
            f"{META_GRAPH_BASE}/{pid}",
            params={"fields": "id,name,access_token", "access_token": tok},
            timeout=15,
        )
        d1 = r1.json() if r1.content else {}
        if r1.status_code < 400 and "error" not in d1:
            page_name = str(d1.get("name") or "")
            p_tok = str(d1.get("access_token") or "").strip()
            if p_tok and p_tok != tok:
                return p_tok, page_name, True
    except Exception:
        pass

    try:
        r2 = requests.get(
            f"{META_GRAPH_BASE}/me/accounts",
            params={"fields": "id,name,access_token", "access_token": tok},
            timeout=15,
        )
        d2 = r2.json() if r2.content else {}
        if r2.status_code < 400 and "error" not in d2:
            for entry in (d2.get("data") or []):
                if str(entry.get("id") or "").strip() == pid:
                    p_tok = str(entry.get("access_token") or "").strip()
                    e_name = str(entry.get("name") or page_name)
                    if p_tok and p_tok != tok:
                        return p_tok, e_name, True
                    page_name = e_name
                    break
    except Exception:
        pass

    return tok, page_name, False


def save_facebook_config(
    page_id: str,
    page_access_token: str,
    verify: bool = True,
    app_id: str = "",
    app_secret: str = "",
) -> dict[str, Any]:
    pid = (page_id or "").strip()
    token = (page_access_token or "").strip()
    if not pid or not token:
        raise ValueError("Debes ingresar el Page ID y el Page Access Token de Facebook.")

    exchanged = False
    if (app_id or "").strip() and (app_secret or "").strip():
        token, exchanged = exchange_facebook_long_lived_page_token(pid, token, app_id, app_secret)

    resolved_name = ""
    if verify:
        token, resolved_name, _was_conv = _resolve_page_access_token(pid, token)

    page_name = resolved_name
    if verify and not page_name:
        resp = requests.get(
            f"{META_GRAPH_BASE}/{pid}",
            params={"fields": "id,name", "access_token": token},
            timeout=15,
        )
        data = resp.json() if resp.content else {}
        if resp.status_code >= 400 or "error" in data:
            err_msg = ((data.get("error") or {}).get("message")) or f"HTTP {resp.status_code}"
            raise ValueError(f"Meta rechazó el token o Page ID: {err_msg}")
        page_name = str(data.get("name") or "")

    payload = {
        "page_id": pid,
        "page_access_token": token,
        "page_name": page_name or f"Página {pid}",
        "is_long_lived": bool(exchanged),
        "saved_at": time.time(),
    }
    FB_CONFIG_FILE.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    st = get_facebook_status()
    st["is_long_lived"] = bool(exchanged)
    return st


def get_facebook_status() -> dict[str, Any]:
    cfg = _read_json(FB_CONFIG_FILE)
    connected = bool(cfg.get("page_id") and cfg.get("page_access_token"))
    return {
        "connected": connected,
        "page_id": str(cfg.get("page_id") or ""),
        "page_name": str(cfg.get("page_name") or ""),
        "is_long_lived": bool(cfg.get("is_long_lived")),
    }


def disconnect_facebook() -> None:
    try:
        FB_CONFIG_FILE.unlink(missing_ok=True)
    except Exception:
        pass


def normalize_facebook_schedule_timestamp(publish_at: str, tz_offset_minutes: int = 0) -> int:
    """Convierte fecha/hora local o ISO a Unix timestamp válido para Meta (10 min a 75 días)."""
    raw = (publish_at or "").strip()
    if not raw:
        raise ValueError("Debes indicar fecha y hora para programar en Facebook.")
    if raw.endswith("Z"):
        dt = datetime.fromisoformat(raw[:-1]).replace(tzinfo=timezone.utc)
    else:
        parsed = datetime.fromisoformat(raw)
        if parsed.tzinfo is not None:
            dt = parsed.astimezone(timezone.utc)
        else:
            dt = (parsed + timedelta(minutes=int(tz_offset_minutes or 0))).replace(tzinfo=timezone.utc)

    now = datetime.now(timezone.utc)
    if dt < now + timedelta(minutes=10):
        raise ValueError("Facebook exige programar publicaciones al menos 10 minutos en el futuro.")
    if dt > now + timedelta(days=75):
        raise ValueError("Facebook solo permite programar publicaciones hasta 75 días en el futuro.")
    return int(dt.timestamp())


def upload_video_to_facebook(
    video_path: Path,
    title: str,
    description: str,
    *,
    is_reel: Optional[bool] = None,
    publish_at: Optional[str] = None,
    tz_offset_minutes: int = 0,
    draft: bool = False,
) -> dict[str, Any]:
    """Sube un video .MP4 a la Página de Facebook como Reel (9:16 <=90s) o Video estándar.
    Si draft=True, lo guarda como Borrador (video_state='DRAFT' para Reels o published=false + unpublished_content_type='DRAFT' para Videos)."""
    if not video_path.exists():
        raise FileNotFoundError("Primero renderiza el video (.MP4) antes de subirlo a Facebook.")
    cfg = _read_json(FB_CONFIG_FILE)
    page_id = str(cfg.get("page_id") or "").strip()
    token = str(cfg.get("page_access_token") or "").strip()
    if not page_id or not token:
        raise PermissionError("Facebook Page no está conectado. Configura tu Page ID y Token.")

    mp4_info = probe_mp4_video_info(video_path)
    resolved_reel = bool(mp4_info["is_vertical"] and 0 < mp4_info["duration_sec"] <= 90.0) if is_reel is None else bool(is_reel)

    scheduled_ts: Optional[int] = None
    if (not draft) and publish_at and publish_at.strip():
        scheduled_ts = normalize_facebook_schedule_timestamp(publish_at, tz_offset_minutes=tz_offset_minutes)

    clean_title = (title or "HistorIAndo").strip()[:255]
    clean_desc = (description or clean_title).strip()[:5000]

    if resolved_reel:
        # Paso 1: iniciar sesión de Reel
        start_resp = requests.post(
            f"{META_GRAPH_BASE}/{page_id}/video_reels",
            data={"upload_phase": "start", "access_token": token},
            timeout=30,
        )
        start_data = start_resp.json() if start_resp.content else {}
        err_obj = start_data.get("error") if isinstance(start_data, dict) else None
        if isinstance(err_obj, dict) and err_obj.get("code") == 200:
            # Si facebook_config.json tenía un User Token en vez de Page Access Token, resolverlo y reintentar 1 vez
            page_tok, p_name, converted = _resolve_page_access_token(page_id, token)
            if converted and page_tok:
                token = page_tok
                cfg["page_access_token"] = page_tok
                if p_name:
                    cfg["page_name"] = p_name
                cfg["saved_at"] = time.time()
                try:
                    FB_CONFIG_FILE.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")
                except Exception:
                    pass
                start_resp = requests.post(
                    f"{META_GRAPH_BASE}/{page_id}/video_reels",
                    data={"upload_phase": "start", "access_token": token},
                    timeout=30,
                )
                start_data = start_resp.json() if start_resp.content else {}
        if start_resp.status_code >= 400 or "error" in start_data:
            raise RuntimeError(f"Error iniciando Reel en Facebook: {start_data.get('error') or start_resp.text}")
        video_id = str(start_data.get("video_id") or "")
        upload_url = str(start_data.get("upload_url") or "")
        if not video_id or not upload_url:
            raise RuntimeError(f"Facebook no devolvió video_id/upload_url para el Reel: {start_data}")

        # Paso 2: subir binario del MP4
        file_bytes = video_path.read_bytes()
        up_resp = requests.post(
            upload_url,
            headers={
                "Authorization": f"OAuth {token}",
                "offset": "0",
                "file_size": str(len(file_bytes)),
                "Content-Type": "application/octet-stream",
            },
            data=file_bytes,
            timeout=300,
        )
        if up_resp.status_code >= 400:
            raise RuntimeError(f"Error subiendo archivo de Reel a Facebook: HTTP {up_resp.status_code} {up_resp.text[:250]}")

        # Paso 3: publicar, programar o guardar borrador
        finish_payload: dict[str, Any] = {
            "upload_phase": "finish",
            "video_id": video_id,
            "description": f"{clean_title}\n\n{clean_desc}".strip()[:2200],
            "access_token": token,
        }
        if draft:
            finish_payload["video_state"] = "DRAFT"
        elif scheduled_ts is not None:
            finish_payload["video_state"] = "SCHEDULED"
            finish_payload["scheduled_publish_time"] = str(scheduled_ts)
        else:
            finish_payload["video_state"] = "PUBLISHED"

        fin_resp = requests.post(f"{META_GRAPH_BASE}/{page_id}/video_reels", data=finish_payload, timeout=60)
        fin_data = fin_resp.json() if fin_resp.content else {}
        if fin_resp.status_code >= 400 or "error" in fin_data:
            raise RuntimeError(f"Error finalizando Reel en Facebook: {fin_data.get('error') or fin_resp.text}")

        return {
            "video_id": video_id,
            "is_reel": True,
            "is_draft": bool(draft),
            "format_label": "📘 Borrador Facebook Reel (9:16)" if draft else "📘 Facebook Reel (9:16)",
            "post_url": "" if draft else f"https://www.facebook.com/reel/{video_id}",
            "scheduled_at": datetime.fromtimestamp(scheduled_ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if scheduled_ts else "",
        }

    # Video estándar 16:9 (o >90s)
    form_data: dict[str, Any] = {
        "title": clean_title,
        "description": clean_desc,
        "access_token": token,
    }
    if draft:
        form_data["published"] = "false"
        form_data["unpublished_content_type"] = "DRAFT"
    elif scheduled_ts is not None:
        form_data["published"] = "false"
        form_data["scheduled_publish_time"] = str(scheduled_ts)
    else:
        form_data["published"] = "true"

    with video_path.open("rb") as fh:
        vid_resp = requests.post(
            f"{META_GRAPH_VIDEO_BASE}/{page_id}/videos",
            data=form_data,
            files={"source": (video_path.name, fh, "video/mp4")},
            timeout=300,
        )
    vid_data = vid_resp.json() if vid_resp.content else {}
    if vid_resp.status_code >= 400 or "error" in vid_data:
        raise RuntimeError(f"Error subiendo Video a Facebook: {vid_data.get('error') or vid_resp.text}")

    video_id = str(vid_data.get("id") or "")
    return {
        "video_id": video_id,
        "is_reel": False,
        "is_draft": bool(draft),
        "format_label": "📘 Borrador Video Facebook (16:9)" if draft else "📘 Video de Facebook (16:9)",
        "post_url": "" if draft else (f"https://www.facebook.com/{page_id}/videos/{video_id}" if video_id else ""),
        "scheduled_at": datetime.fromtimestamp(scheduled_ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if scheduled_ts else "",
    }


# ==============================================================================
# TIKTOK (Content Posting API v2 — OAuth 2.0, Inbox/Borradores o Privado SELF_ONLY)
# ==============================================================================

def save_tiktok_config(client_key: str, client_secret: str) -> dict[str, Any]:
    ck = (client_key or "").strip()
    cs = (client_secret or "").strip()
    if not ck or not cs:
        raise ValueError("Debes ingresar tu Client Key y Client Secret de TikTok for Developers.")
    payload = {"client_key": ck, "client_secret": cs, "saved_at": time.time()}
    TT_CONFIG_FILE.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return get_tiktok_status()


def get_tiktok_status(callback_url: str = DEFAULT_TIKTOK_REDIRECT) -> dict[str, Any]:
    cfg = _read_json(TT_CONFIG_FILE)
    tok = _read_json(TT_TOKEN_FILE)
    has_cfg = bool(cfg.get("client_key") and cfg.get("client_secret"))
    connected = bool(tok.get("access_token"))
    return {
        "has_client_config": has_cfg,
        "connected": connected,
        "open_id": str(tok.get("open_id") or ""),
        "display_name": str(tok.get("display_name") or ("Cuenta conectada" if connected else "")),
        "callback_url": callback_url,
    }


def disconnect_tiktok() -> None:
    try:
        TT_TOKEN_FILE.unlink(missing_ok=True)
    except Exception:
        pass


def start_tiktok_oauth_flow(redirect_uri: str = DEFAULT_TIKTOK_REDIRECT) -> tuple[str, str]:
    cfg = _read_json(TT_CONFIG_FILE)
    client_key = str(cfg.get("client_key") or "").strip()
    if not client_key:
        raise FileNotFoundError("Primero guarda tu Client Key y Client Secret de TikTok Developers.")
    state = secrets.token_urlsafe(16)
    # TikTok Login Kit for Desktop exige PKCE con SHA-256 en hexadecimal (NO base64url)
    code_verifier = "".join(secrets.choice(_PKCE_ALPHABET) for _ in range(60))
    code_challenge = hashlib.sha256(code_verifier.encode("utf-8")).hexdigest()
    if len(_TT_PENDING_STATES) > 20:
        _TT_PENDING_STATES.clear()
    _TT_PENDING_STATES[state] = {
        "created_at": time.time(),
        "code_verifier": code_verifier,
    }
    params = {
        "client_key": client_key,
        "scope": TIKTOK_SCOPES,
        "response_type": "code",
        "redirect_uri": redirect_uri,
        "state": state,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
    }
    return f"{TIKTOK_AUTH_URL}?{urllib.parse.urlencode(params)}", state


def finish_tiktok_oauth_flow(
    code: str,
    state: str = "",
    redirect_uri: str = DEFAULT_TIKTOK_REDIRECT,
) -> dict[str, Any]:
    pending_entry = _TT_PENDING_STATES.pop(state, None) if state else None
    code_verifier = str((pending_entry or {}).get("code_verifier") or "")
    cfg = _read_json(TT_CONFIG_FILE)
    client_key = str(cfg.get("client_key") or "").strip()
    client_secret = str(cfg.get("client_secret") or "").strip()
    if not client_key or not client_secret:
        raise FileNotFoundError("Faltan credenciales en tiktok_config.json.")

    token_data = {
        "client_key": client_key,
        "client_secret": client_secret,
        "code": code,
        "grant_type": "authorization_code",
        "redirect_uri": redirect_uri,
    }
    if code_verifier:
        token_data["code_verifier"] = code_verifier

    resp = requests.post(
        f"{TIKTOK_API_BASE}/oauth/token/",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        data=token_data,
        timeout=20,
    )
    data = resp.json() if resp.content else {}
    if resp.status_code >= 400 or not data.get("access_token"):
        raise RuntimeError(f"TikTok rechazó el código OAuth: {data}")

    expires_in = int(data.get("expires_in") or 86400)
    tok_payload = {
        "access_token": data["access_token"],
        "refresh_token": data.get("refresh_token") or "",
        "open_id": data.get("open_id") or "",
        "scope": data.get("scope") or "",
        "expires_at": time.time() + expires_in - 60,
        "display_name": "Cuenta TikTok conectada",
    }
    TT_TOKEN_FILE.write_text(json.dumps(tok_payload, indent=2), encoding="utf-8")
    return get_tiktok_status(callback_url=redirect_uri)


def _ensure_valid_tiktok_token() -> str:
    tok = _read_json(TT_TOKEN_FILE)
    access = str(tok.get("access_token") or "").strip()
    if not access:
        raise PermissionError("TikTok no está conectado. Pulsa '🔐 Conectar TikTok'.")
    if float(tok.get("expires_at") or 0.0) > time.time():
        return access
    refresh = str(tok.get("refresh_token") or "").strip()
    cfg = _read_json(TT_CONFIG_FILE)
    if not refresh or not cfg.get("client_key") or not cfg.get("client_secret"):
        return access
    resp = requests.post(
        f"{TIKTOK_API_BASE}/oauth/token/",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        data={
            "client_key": cfg["client_key"],
            "client_secret": cfg["client_secret"],
            "grant_type": "refresh_token",
            "refresh_token": refresh,
        },
        timeout=20,
    )
    data = resp.json() if resp.content else {}
    if resp.status_code < 400 and data.get("access_token"):
        tok["access_token"] = data["access_token"]
        tok["refresh_token"] = data.get("refresh_token") or refresh
        tok["expires_at"] = time.time() + int(data.get("expires_in") or 86400) - 60
        TT_TOKEN_FILE.write_text(json.dumps(tok, indent=2), encoding="utf-8")
        return str(tok["access_token"])
    return access


def build_short_tiktok_caption(
    title: str,
    seo_description: str = "",
    hashtags: Optional[list[str]] = None,
    max_len: int = 220,
) -> str:
    """Construye una descripción corta y natural para TikTok (hook/título + 4–5 hashtags limpios, sin #Shorts)."""
    import re

    raw_title = re.sub(r"\s*#shorts?\b", "", str(title or ""), flags=re.IGNORECASE).strip()
    raw_title = re.sub(r"\s+", " ", raw_title).strip()
    if not raw_title and seo_description:
        first_line = next((ln.strip() for ln in str(seo_description).splitlines() if ln.strip() and not ln.strip().startswith("#")), "")
        raw_title = re.sub(r"\s*#shorts?\b", "", first_line, flags=re.IGNORECASE).strip()
    if len(raw_title) > 115:
        raw_title = raw_title[:112].rstrip(" ,.;:-") + "..."
    if not raw_title:
        raw_title = "Dato real de HistorIAndo"

    tag_candidates: list[str] = []
    for t in (hashtags or []):
        clean = re.sub(r"[^A-Za-z0-9ÁÉÍÓÚÜÑáéíóúüñ]", "", str(t or "").strip().lstrip("#"))
        if not clean or clean.lower() in ("short", "shorts"):
            continue
        if clean.lower() not in {x.lower() for x in tag_candidates}:
            tag_candidates.append(clean)
    if not tag_candidates and seo_description:
        for m in re.findall(r"#([A-Za-z0-9ÁÉÍÓÚÜÑáéíóúüñ_]+)", str(seo_description)):
            if m.lower() in ("short", "shorts"):
                continue
            if m.lower() not in {x.lower() for x in tag_candidates}:
                tag_candidates.append(m)

    for fallback_tag in ("HistorIAndo", "Curiosidades", "AprendeEnTikTok"):
        if len(tag_candidates) >= 5:
            break
        if fallback_tag.lower() not in {x.lower() for x in tag_candidates}:
            tag_candidates.append(fallback_tag)

    tags_str = " ".join(f"#{t}" for t in tag_candidates[:5])
    caption = f"{raw_title} {tags_str}".strip()
    if len(caption) > max_len:
        avail = max(40, max_len - len(tags_str) - 4)
        caption = f"{raw_title[:avail].rstrip()}... {tags_str}".strip()
    return caption[:max_len]


def upload_video_to_tiktok(
    video_path: Path,
    title: str,
    *,
    mode: str = "public",
    fallback_to_private_if_unaudited: bool = True,
) -> dict[str, Any]:
    """Sube un video .MP4 a TikTok como Público ('public' con fallback a SELF_ONLY si la app está en Sandbox/no auditada),
    Privado ('private' / SELF_ONLY) o Borrador en Inbox ('inbox')."""
    if not video_path.exists():
        raise FileNotFoundError("Primero renderiza el video (.MP4) antes de subirlo a TikTok.")
    access_token = _ensure_valid_tiktok_token()
    file_size = video_path.stat().st_size
    if file_size <= 0:
        raise ValueError("El archivo de video está vacío.")

    # Para archivos <= 64 MB usar 1 solo chunk (más simple y confiable); si es mayor, chunks de 10 MB
    if file_size <= 64 * 1024 * 1024:
        chunk_size = file_size
        total_chunks = 1
    else:
        chunk_size = 10 * 1024 * 1024
        total_chunks = math.ceil(file_size / chunk_size)

    raw_mode = str(mode or "public").strip().lower()
    if raw_mode in ("public", "everyone", "public_to_everyone", "direct"):
        resolved_mode = "public"
    elif raw_mode in ("private", "self_only"):
        resolved_mode = "private"
    else:
        resolved_mode = "inbox"

    clean_caption = (title or "HistorIAndo #HistorIAndo").strip()[:2200]
    headers = {
        "Authorization": f"Bearer {access_token}",
        "Content-Type": "application/json; charset=UTF-8",
    }

    def _build_init(target_mode: str) -> tuple[str, dict[str, Any]]:
        if target_mode == "inbox":
            return (
                f"{TIKTOK_API_BASE}/post/publish/inbox/video/init/",
                {
                    "source_info": {
                        "source": "FILE_UPLOAD",
                        "video_size": file_size,
                        "chunk_size": chunk_size,
                        "total_chunk_count": total_chunks,
                    }
                },
            )
        privacy = "PUBLIC_TO_EVERYONE" if target_mode == "public" else "SELF_ONLY"
        return (
            f"{TIKTOK_API_BASE}/post/publish/video/init/",
            {
                "post_info": {
                    "title": clean_caption,
                    "privacy_level": privacy,
                    "disable_duet": False,
                    "disable_comment": False,
                    "disable_stitch": False,
                },
                "source_info": {
                    "source": "FILE_UPLOAD",
                    "video_size": file_size,
                    "chunk_size": chunk_size,
                    "total_chunk_count": total_chunks,
                },
            },
        )

    fallback_used = False
    endpoint, init_body = _build_init(resolved_mode)
    init_resp = requests.post(endpoint, headers=headers, json=init_body, timeout=30)
    init_data = init_resp.json() if init_resp.content else {}
    err_code = str(((init_data.get("error") or {}).get("code")) or "")

    # TikTok bloquea PUBLIC_TO_EVERYONE en apps no auditadas / Sandbox:
    # 1) Intentar primero SELF_ONLY (funciona si la cuenta de TikTok es privada).
    if (
        resolved_mode == "public"
        and fallback_to_private_if_unaudited
        and err_code in ("unaudited_client_can_only_post_to_private_accounts", "privacy_level_option_mismatch")
    ):
        fallback_used = True
        resolved_mode = "private"
        endpoint, init_body = _build_init("private")
        init_resp = requests.post(endpoint, headers=headers, json=init_body, timeout=30)
        init_data = init_resp.json() if init_resp.content else {}
        err_code = str(((init_data.get("error") or {}).get("code")) or "")

    # 2) Si la cuenta es PÚBLICA y TikTok sigue rechazando Direct Post por app no auditada, enviar a Bandeja / Inbox.
    if (
        resolved_mode == "private"
        and fallback_to_private_if_unaudited
        and err_code == "unaudited_client_can_only_post_to_private_accounts"
    ):
        fallback_used = True
        resolved_mode = "inbox"
        endpoint, init_body = _build_init("inbox")
        init_resp = requests.post(endpoint, headers=headers, json=init_body, timeout=30)
        init_data = init_resp.json() if init_resp.content else {}
        err_code = str(((init_data.get("error") or {}).get("code")) or "")

    if init_resp.status_code >= 400 or (err_code and err_code != "ok"):
        raise RuntimeError(f"TikTok rechazó iniciar la subida: {init_data.get('error') or init_resp.text}")

    data_obj = init_data.get("data") or {}
    publish_id = str(data_obj.get("publish_id") or "")
    upload_url = str(data_obj.get("upload_url") or "")
    if not upload_url:
        raise RuntimeError(f"TikTok no devolvió upload_url: {init_data}")

    with video_path.open("rb") as fh:
        for idx in range(total_chunks):
            start = idx * chunk_size
            chunk = fh.read(chunk_size)
            if not chunk:
                break
            end = start + len(chunk) - 1
            put_resp = requests.put(
                upload_url,
                headers={
                    "Content-Range": f"bytes {start}-{end}/{file_size}",
                    "Content-Length": str(len(chunk)),
                    "Content-Type": "video/mp4",
                },
                data=chunk,
                timeout=300,
            )
            if put_resp.status_code not in (200, 201, 206):
                raise RuntimeError(f"Error subiendo chunk {idx + 1}/{total_chunks} a TikTok: HTTP {put_resp.status_code}")

    if resolved_mode == "public":
        status_label = "🌍 ¡Publicado directamente en TikTok (Público)!"
        note = f"Descripción enviada: {clean_caption[:140]}"
    elif resolved_mode == "inbox" and fallback_used:
        status_label = "📥 Enviado a tu Bandeja de TikTok (límite Sandbox en cuenta pública)"
        note = (
            "TikTok bloquea Direct Post en cuentas públicas mientras tu app esté en Sandbox (sin auditoría de Producción). "
            "El video ya se subió a tu Bandeja de entrada de TikTok: copia la descripción con hashtags abajo, pégala y publica en 1 toque."
        )
    elif resolved_mode == "inbox":
        status_label = "📥 Enviado a Borradores / Inbox de TikTok"
        note = "Abre la app de TikTok → Bandeja de entrada → pega la descripción con hashtags y publica en 1 toque."
    elif fallback_used:
        status_label = "🔒 Subido en Privado con descripción y hashtags (límite Sandbox de TikTok)"
        note = (
            "TikTok bloquea publicaciones públicas directas mientras la app está en Sandbox (sin auditoría de Producción). "
            "Ya quedó en tu perfil como Privado con su descripción y #hashtags listos para cambiar a Público en 1 toque."
        )
    else:
        status_label = "🔒 Subido en Privado (SELF_ONLY) con descripción y hashtags"
        note = f"Descripción enviada: {clean_caption[:140]}"

    return {
        "publish_id": publish_id,
        "mode": resolved_mode,
        "fallback_used": fallback_used,
        "caption_used": clean_caption,
        "status_label": status_label,
        "note": note,
    }
