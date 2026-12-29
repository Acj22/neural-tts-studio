"""Integración con YouTube Analytics API v2 + fallback automático a YouTube Data API v3.

Analiza los videos reales del canal conectado para detectar qué categorías, formatos (Short vs 16:9)
y estilos de gancho obtienen más vistas y retención, guiando automáticamente las ideas y guiones de HistorIAndo.
"""

from __future__ import annotations

import json
import logging
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger("studio.youtube_analytics")

BASE_DIR = Path(__file__).resolve().parent.parent
CACHE_FILE = BASE_DIR / "channel_analytics_cache.json"
CACHE_TTL_SEC = 6 * 3600

CATEGORY_LABELS = {
    "datos_mexico": "🇲🇽 Datos de México",
    "historia_mexico": "🏛️ Historia de México",
    "cuerpo_humano": "🧠 Cuerpo Humano",
    "curiosidades": "✨ Curiosidades y Ciencia",
}

_CATEGORY_KEYWORDS: dict[str, tuple[str, ...]] = {
    "historia_mexico": (
        "tenochtitlan", "azteca", "mexica", "maya", "olmeca", "teotihuac", "porfirio",
        "independencia", "revolucion", "revolución", "virreinato", "conquista", "hernán",
        "hernan", "cortés", "cortes", "moctezuma", "benito juárez", "juarez", "zapata",
        "pancho villa", "siglo", "imperio", "guerra", "historia", "1810", "1910", "1521",
    ),
    "datos_mexico": (
        "méxico", "mexico", "cdmx", "yucatán", "yucatan", "chiapas", "oaxaca", "tabasco",
        "veracruz", "jalisco", "monterrey", "cancún", "cancun", "popocatépetl", "cenote",
        "ajolote", "taco", "chocolate", "ciudad de méxico", "sonora", "chihuahua", "tequila",
        "puebla", "michoacán", "acapulco", "baja california", "vaquita marina", "juil",
    ),
    "cuerpo_humano": (
        "cuerpo", "cerebro", "corazón", "corazon", "sangre", "hueso", "ojo", "estómago",
        "estomago", "sueño", "dormir", "piel", "pulmón", "pulmon", "adn", "neurona",
        "célula", "celula", "hígado", "higado", "músculo", "musculo", "humano", "órgano",
        "organo", "memoria", "lágrima", "lagrima", "bostezo", "hipo", "sistema inmune",
    ),
}


def parse_iso8601_duration(dur_str: str) -> float:
    """Convierte duración ISO-8601 de YouTube (ej. 'PT1M12S', 'PT45S', 'PT1H2M3S') a segundos."""
    s = str(dur_str or "").strip().upper()
    if not s:
        return 0.0
    m = re.match(r"^P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?$", s)
    if not m:
        return 0.0
    days = int(m.group(1) or 0)
    hours = int(m.group(2) or 0)
    mins = int(m.group(3) or 0)
    secs = int(m.group(4) or 0)
    return float(days * 86400 + hours * 3600 + mins * 60 + secs)


def classify_video_category(title: str, description: str = "", tags: Optional[list[str]] = None) -> str:
    """Clasifica un video del canal en uno de los 4 pilares de HistorIAndo."""
    blob = " ".join([str(title or ""), str(description or ""), " ".join(str(t) for t in (tags or []))]).lower()
    scores = {k: 0 for k in _CATEGORY_KEYWORDS}
    for cat, words in _CATEGORY_KEYWORDS.items():
        for w in words:
            if w in blob:
                scores[cat] += 1
    best_cat, best_score = max(scores.items(), key=lambda x: x[1])
    if best_score <= 0:
        return "curiosidades"
    return best_cat


def compute_channel_insights_from_videos(
    videos: list[dict[str, Any]],
    analytics_rows: Optional[dict[str, dict[str, float]]] = None,
    analytics_scope_active: bool = False,
) -> dict[str, Any]:
    """Agrega métricas reales del canal en insights accionables (puro y 100% testeable)."""
    analytics_map = analytics_rows or {}
    enriched: list[dict[str, Any]] = []

    for v in videos:
        vid_id = str(v.get("video_id") or "")
        title = str(v.get("title") or "").strip()
        if not title:
            continue
        views = max(0, int(v.get("views") or 0))
        likes = max(0, int(v.get("likes") or 0))
        comments = max(0, int(v.get("comments") or 0))
        dur = float(v.get("duration_sec") or 0.0)
        is_short = bool(v.get("is_short")) if "is_short" in v else (0 < dur <= 180.0 or "#short" in title.lower())
        cat = str(v.get("category") or "") or classify_video_category(title, str(v.get("description") or ""), v.get("tags"))
        arow = analytics_map.get(vid_id) or {}
        avg_view_pct = float(arow.get("average_view_percentage") or 0.0)
        avg_view_dur = float(arow.get("average_view_duration") or 0.0)
        like_rate = round((likes / views) * 100.0, 2) if views > 0 else 0.0
        enriched.append(
            {
                "video_id": vid_id,
                "title": title,
                "views": views,
                "likes": likes,
                "comments": comments,
                "like_rate_pct": like_rate,
                "duration_sec": round(dur, 1),
                "is_short": is_short,
                "category": cat,
                "category_label": CATEGORY_LABELS.get(cat, cat),
                "avg_view_pct": round(avg_view_pct, 1),
                "avg_view_duration_sec": round(avg_view_dur, 1),
                "published_at": str(v.get("published_at") or ""),
            }
        )

    total_vids = len(enriched)
    total_views = sum(x["views"] for x in enriched)
    avg_views = round(total_views / total_vids, 1) if total_vids else 0.0
    like_rates = [x["like_rate_pct"] for x in enriched if x["views"] >= 10]
    avg_like_rate = round(sum(like_rates) / len(like_rates), 2) if like_rates else 0.0

    def _group_stats(items: list[dict[str, Any]]) -> dict[str, Any]:
        if not items:
            return {"count": 0, "avg_views": 0.0, "avg_retention_pct": 0.0}
        ret_vals = [x["avg_view_pct"] for x in items if x["avg_view_pct"] > 0]
        return {
            "count": len(items),
            "avg_views": round(sum(x["views"] for x in items) / len(items), 1),
            "avg_retention_pct": round(sum(ret_vals) / len(ret_vals), 1) if ret_vals else 0.0,
        }

    shorts_stats = _group_stats([x for x in enriched if x["is_short"]])
    long_stats = _group_stats([x for x in enriched if not x["is_short"]])

    by_cat: dict[str, list[dict[str, Any]]] = {}
    for x in enriched:
        by_cat.setdefault(x["category"], []).append(x)

    top_categories: list[dict[str, Any]] = []
    for cat_key, cat_items in by_cat.items():
        gs = _group_stats(cat_items)
        # Puntuación combinada: promedio de vistas + bono por retención cuando está disponible
        score = gs["avg_views"] * (1.0 + (gs["avg_retention_pct"] / 100.0) * 0.5)
        top_categories.append(
            {
                "category": cat_key,
                "label": CATEGORY_LABELS.get(cat_key, cat_key),
                "count": gs["count"],
                "avg_views": gs["avg_views"],
                "avg_retention_pct": gs["avg_retention_pct"],
                "score": round(score, 1),
            }
        )
    top_categories.sort(key=lambda c: c["score"], reverse=True)

    top_videos = sorted(
        enriched,
        key=lambda x: (x["views"] * (1.0 + x["avg_view_pct"] / 200.0), x["likes"]),
        reverse=True,
    )[:5]

    recommendations: list[str] = []
    top_cat_key = top_categories[0]["category"] if top_categories else "datos_mexico"
    if top_categories:
        best_c = top_categories[0]
        recommendations.append(
            f"Prioriza '{best_c['label']}': promedia {best_c['avg_views']:.0f} vistas/video ({best_c['count']} analizados)."
        )
    if shorts_stats["count"] and long_stats["count"]:
        if shorts_stats["avg_views"] > long_stats["avg_views"] * 1.2:
            recommendations.append(
                f"Tus Shorts promedian {shorts_stats['avg_views']:.0f} vistas vs {long_stats['avg_views']:.0f} en videos largos: extrae un Short spin-off de cada video largo."
            )
        elif long_stats["avg_views"] > shorts_stats["avg_views"]:
            recommendations.append(
                f"Tus videos largos destacan ({long_stats['avg_views']:.0f} vistas promedio vs {shorts_stats['avg_views']:.0f} en Shorts): mantén estructura narrativa profunda."
            )
    if analytics_scope_active:
        ret_all = [x["avg_view_pct"] for x in enriched if x["avg_view_pct"] > 0]
        if ret_all:
            avg_ret = sum(ret_all) / len(ret_all)
            if avg_ret < 45.0:
                recommendations.append(
                    f"Retención media de {avg_ret:.1f}%: refuerza los primeros 3 segundos con pregunta intrigante o dato contraintuitivo."
                )
            else:
                recommendations.append(
                    f"Excelente retención media ({avg_ret:.1f}%): replica el ritmo progresivo de tus 3 videos líderes."
                )
    else:
        recommendations.append(
            "Consejo: pulsa 'Desconectar' y vuelve a '🔐 Conectar YouTube' para activar curvas de retención % reales de YouTube Analytics API."
        )

    top_title_examples = [v["title"] for v in top_videos[:3]]
    if top_categories and total_vids > 0:
        best_lbl = top_categories[0]["label"]
        ex_str = "; ".join(f'"{t[:55]}"' for t in top_title_examples[:2])
        hint_parts = [f"Basado en el rendimiento real del canal, la temática líder es {best_lbl}."]
        if ex_str:
            hint_parts.append(f"Videos con mayor respuesta reciente: {ex_str}.")
        analytics_hint = " ".join(hint_parts)
    else:
        analytics_hint = ""

    return {
        "connected": True,
        "analytics_scope_active": bool(analytics_scope_active),
        "total_videos_analyzed": total_vids,
        "total_views": total_views,
        "avg_views": avg_views,
        "avg_like_rate_pct": avg_like_rate,
        "shorts_stats": shorts_stats,
        "long_stats": long_stats,
        "top_category": top_cat_key,
        "top_categories": top_categories,
        "top_videos": top_videos,
        "recommendations": recommendations,
        "analytics_hint": analytics_hint,
        "fetched_at": time.time(),
    }


def _read_cache() -> Optional[dict[str, Any]]:
    if not CACHE_FILE.exists():
        return None
    try:
        data = json.loads(CACHE_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def get_cached_analytics_hint() -> dict[str, Any]:
    """Lectura rápida y sin red del insight guardado del canal para guiar guiones/ideas."""
    data = _read_cache()
    if not data or not data.get("connected"):
        return {}
    return {
        "analytics_hint": str(data.get("analytics_hint") or ""),
        "top_category": str(data.get("top_category") or ""),
        "top_titles": [str(v.get("title") or "") for v in (data.get("top_videos") or [])[:3] if v.get("title")],
    }


def fetch_channel_analytics_insights(max_videos: int = 50, force_refresh: bool = False) -> dict[str, Any]:
    """Consulta métricas reales del canal conectado (Data API v3 + Analytics API v2 si el scope está activo)."""
    from studio.youtube_publisher import _load_valid_credentials, has_analytics_scope

    if not force_refresh:
        cached = _read_cache()
        if cached and (time.time() - float(cached.get("fetched_at") or 0.0)) < CACHE_TTL_SEC:
            cached["from_cache"] = True
            return cached

    creds = _load_valid_credentials()
    if not creds:
        return {
            "connected": False,
            "analytics_scope_active": False,
            "message": "Conecta tu canal de YouTube para analizar vistas, retención y categorías líderes.",
            "top_categories": [],
            "top_videos": [],
            "recommendations": [],
        }

    from googleapiclient.discovery import build

    youtube = build("youtube", "v3", credentials=creds, cache_discovery=False)
    ch_resp = youtube.channels().list(part="contentDetails,snippet,statistics", mine=True).execute()
    ch_items = ch_resp.get("items") or []
    if not ch_items:
        return {"connected": True, "total_videos_analyzed": 0, "top_categories": [], "top_videos": [], "recommendations": []}

    uploads_id = (((ch_items[0].get("contentDetails") or {}).get("relatedPlaylists") or {}).get("uploads") or "")
    video_ids: list[str] = []
    page_token: Optional[str] = None
    while uploads_id and len(video_ids) < max_videos:
        pl_resp = youtube.playlistItems().list(
            part="contentDetails",
            playlistId=uploads_id,
            maxResults=min(50, max_videos - len(video_ids)),
            pageToken=page_token,
        ).execute()
        for item in (pl_resp.get("items") or []):
            vid_id = str(((item.get("contentDetails") or {}).get("videoId")) or "")
            if vid_id:
                video_ids.append(vid_id)
        page_token = pl_resp.get("nextPageToken")
        if not page_token:
            break

    videos_raw: list[dict[str, Any]] = []
    for i in range(0, len(video_ids), 50):
        chunk = video_ids[i : i + 50]
        if not chunk:
            continue
        vr = youtube.videos().list(part="snippet,statistics,contentDetails", id=",".join(chunk)).execute()
        for it in (vr.get("items") or []):
            sn = it.get("snippet") or {}
            st = it.get("statistics") or {}
            cd = it.get("contentDetails") or {}
            videos_raw.append(
                {
                    "video_id": str(it.get("id") or ""),
                    "title": str(sn.get("title") or ""),
                    "description": str(sn.get("description") or ""),
                    "tags": list(sn.get("tags") or []),
                    "published_at": str(sn.get("publishedAt") or ""),
                    "duration_sec": parse_iso8601_duration(str(cd.get("duration") or "")),
                    "views": int(st.get("viewCount") or 0),
                    "likes": int(st.get("likeCount") or 0),
                    "comments": int(st.get("commentCount") or 0),
                }
            )

    analytics_rows: dict[str, dict[str, float]] = {}
    analytics_active = False
    if has_analytics_scope():
        try:
            yt_analytics = build("youtubeAnalytics", "v2", credentials=creds, cache_discovery=False)
            end_dt = datetime.now(timezone.utc).date()
            start_dt = end_dt - timedelta(days=90)
            rep = yt_analytics.reports().query(
                ids="channel==MINE",
                startDate=start_dt.isoformat(),
                endDate=end_dt.isoformat(),
                metrics="views,estimatedMinutesWatched,averageViewDuration,averageViewPercentage",
                dimensions="video",
                sort="-views",
                maxResults=50,
            ).execute()
            for row in (rep.get("rows") or []):
                if len(row) >= 5:
                    analytics_rows[str(row[0])] = {
                        "views": float(row[1] or 0.0),
                        "estimated_minutes": float(row[2] or 0.0),
                        "average_view_duration": float(row[3] or 0.0),
                        "average_view_percentage": float(row[4] or 0.0),
                    }
            analytics_active = True
        except Exception as exc:
            logger.info(f"YouTube Analytics API v2 no disponible aún (usando Data API v3): {exc}")

    insights = compute_channel_insights_from_videos(
        videos=videos_raw,
        analytics_rows=analytics_rows,
        analytics_scope_active=analytics_active,
    )
    insights["channel_title"] = str(((ch_items[0].get("snippet") or {}).get("title")) or "")
    insights["from_cache"] = False
    try:
        CACHE_FILE.write_text(json.dumps(insights, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception as exc:
        logger.debug(f"No se pudo guardar {CACHE_FILE}: {exc}")
    return insights
