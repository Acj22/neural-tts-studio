"""Historial ligero de temas creados / subidos / descartados para sincronizar entre 2 máquinas vía Git.

Archivo versionado: `<repo>/created_topics_history.json` (solo títulos, palabras clave, formato y fechas;
cero secretos, cero imágenes ni videos pesados).
"""

from __future__ import annotations

import json
import re
import threading
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

HISTORY_FILE = Path(__file__).resolve().parent.parent / "created_topics_history.json"
_HISTORY_LOCK = threading.Lock()

_STOP_WORDS = {
    "el", "la", "los", "las", "un", "una", "unos", "unas", "de", "del", "en", "por", "para",
    "con", "sin", "sobre", "entre", "desde", "hasta", "donde", "cuando", "como", "que",
    "sus", "tus", "mis", "mas", "este", "esta", "estos", "estas", "pero", "porque", "porqué",
    "existe", "existen", "parece", "parecen", "mexico", "méxico", "cuerpo", "humano",
    "historia", "real", "reales", "dato", "datos", "curioso", "curiosos", "shorts", "short",
    "video", "youtube", "sabias", "nunca", "siempre", "toda", "todo", "todos", "todas",
    "puede", "pueden", "solo", "casi", "hace", "hacen", "anos", "años", "gran", "grandes",
    "mundo", "vida", "durante", "siglos", "siglo", "dentro", "personas", "persona", "parte",
    "partes", "contra", "lugar", "lugares", "unico", "unica", "mayor", "menor", "tiene",
    "tienen", "forma", "veces", "tiempo", "secreto", "secretos", "misterio", "misteriosa",
    "misterioso", "fenomeno", "fenomenos", "ciencia", "cientificos", "cientifico", "naturaleza",
    "mexicano", "mexicana", "mexicanos", "mexicanas", "humanos", "humana", "bajo", "cerca",
    "junto", "tras", "hacia", "algo", "nada", "quien", "cual", "realmente", "verdad", "noche",
    "dias", "tierra", "agua", "ciudad", "pais", "estado", "zona", "gigante", "gigantes",
    "enorme", "pequeno", "pequena", "llama", "llamado", "llamada", "llamaba", "oculto",
    "oculta", "escondido", "escondida", "increible", "sorprendente", "rarisimas", "cosas",
    "pasa", "ocurre", "funciona", "explica", "conoces", "imagina", "alguna", "algunas",
    "algunos", "incluso", "tambien", "mismo", "misma", "antes", "despues", "primera",
    "primero", "segundo", "cuatro", "cinco", "tres", "cien", "cientos", "miles", "millones",
    "estar", "esta", "estaba", "esto", "esos", "esas", "aqui", "alli", "hoy", "ayer",
    "cada", "otros", "otras", "otro", "otra", "mucho", "mucha", "muchos", "muchas",
    "menos", "mejor", "peor", "tanto", "tanta", "tantos", "tantas", "habia", "habian",
    "fueron", "sido", "siendo", "sera", "seria", "tener", "tengo", "tienes", "poder",
    "hacer", "dicen", "dice", "vieron", "llegar", "llego", "salio", "empezo", "convertir",
    "creyeron", "preguntado", "descubres", "descubrio", "descubrieron", "construido",
    "construida", "oficiales", "sistema", "color", "brillante", "rapido", "lento",
}

_GENERIC_GEO_TOKENS = {
    "oaxaca", "yucatan", "chihuahua", "hidalgo", "puebla", "chiapas", "veracruz", "jalisco",
    "tabasco", "nayarit", "sonora", "cdmx", "guerrero", "michoacan", "sinaloa", "guanajuato",
    "campeche", "quintana", "tamaulipas", "coahuila", "durango", "zacatecas", "queretaro",
    "morelos", "tlaxcala", "colima", "aguascalientes", "nuevo", "leon", "california", "baja",
    "potosi", "luis", "mexico", "norte", "sur", "este", "oeste", "centro", "america",
    "americano", "europa", "asia", "africa", "pacifico", "atlantico", "caribe", "golfo",
    "desierto", "selva", "oceano", "mar", "rio", "lago", "montana", "isla", "islas",
    "cueva", "playa", "valle", "ciudad", "pueblo", "castillo", "templo", "piramide",
    "cascada", "volcan", "canon", "parque", "nacional", "historico", "calle",
}

_DISTINCTIVE_SUBJECT_STEMS = {
    "chapultepec", "tolantongo", "socotra", "chetumal", "golondrin", "xochimilc",
    "teotihuacan", "tenochtitlan", "paricutin", "popocatepetl", "cholul", "mariet",
    "mpemb", "bermej", "huasc", "patzcuar", "manialtepec", "mackinac", "cacahuamilp",
    "chichen", "ajolot", "vaquit", "tardigrad", "colibr", "meniqu", "bostez", "estornud",
    "parpade", "monarc", "bioluminesc", "hierv", "tul", "pulp", "achoo", "naic",
    "alacran", "escorpion", "gil", "huastec", "orizab", "calakmul", "palenqu", "uxmal",
    "mitl", "monte", "alban", "tzintzuntzan", "catemac", "cuatrocieneg", "realdelmont",
    "bacalar", "sian", "kaan", "sumider", "barranc", "cobr", "pinacat", "iztaccihuatl",
    "malinch", "tajin", "tula", "cuicuilc", "tlatelolc", "coyoacan", "chalc",
    "taxc", "guanajuat", "sanmiguel", "tepotztlan", "tepoztlan", "bernal", "pena",
}


def _stem_es_token(tok: str) -> str:
    """Stemmer español determinista y ligero para detectar variantes (ej. bostezar/bostezas/bostezo -> bostez)."""
    w = (tok or "").strip().lower()
    if len(w) < 5 or w.isdigit():
        return w
    for suf in (
        "amientos", "amiento", "aciones", "acion", "iciones", "icion",
        "idades", "idad", "adores", "adoras", "mente", "iendo", "ando",
        "aron", "ieron", "aban", "adas", "idos", "ados", "idas", "anza",
        "encia", "ancia",
    ):
        if w.endswith(suf) and len(w) - len(suf) >= 4:
            return w[: -len(suf)]
    if w.endswith("es") and len(w) >= 6:
        w = w[:-2]
    elif w.endswith("s") and len(w) >= 5:
        w = w[:-1]
    for suf in ("ar", "er", "ir", "an", "en", "as", "os", "ia"):
        if w.endswith(suf) and len(w) - len(suf) >= 4:
            return w[: -len(suf)]
    if w[-1] in ("a", "e", "o") and len(w) >= 6:
        return w[:-1]
    return w


def extract_topic_stems(text: str) -> set[str]:
    """Devuelve raíces semánticas únicas del tema excluyendo palabras vacías."""
    norm = _normalize_title(text)
    stems: set[str] = set()
    for t in norm.split():
        if t in _STOP_WORDS:
            continue
        if len(t) >= 4 or (t.isdigit() and len(t) == 4):
            st = _stem_es_token(t)
            if st and st not in _STOP_WORDS and len(st) >= 4:
                stems.add(st)
    return stems


def _extract_distinctive_stems(raw_title: str, stems: set[str]) -> set[str]:
    """Extrae entidades propias o términos muy específicos que bastan por sí solos para detectar un tema repetido."""
    out: set[str] = set()
    geo_stems = {_stem_es_token(g) for g in _GENERIC_GEO_TOKENS}
    for st in stems:
        if st in geo_stems or st in _GENERIC_GEO_TOKENS:
            continue
        if st in _DISTINCTIVE_SUBJECT_STEMS or len(st) >= 9:
            out.add(st)
    return out


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _normalize_title(text: str) -> str:
    nfkd = unicodedata.normalize("NFKD", (text or "").strip().lower())
    ascii_str = "".join(c for c in nfkd if not unicodedata.combining(c))
    ascii_str = re.sub(r"#shorts?\b", "", ascii_str, flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9\s]", " ", ascii_str)).strip()


def extract_topic_keywords(text: str) -> list[str]:
    norm = _normalize_title(text)
    toks: list[str] = []
    seen: set[str] = set()
    for t in norm.split():
        if t in _STOP_WORDS or t in seen:
            continue
        if len(t) >= 4 or (t.isdigit() and len(t) == 4):
            seen.add(t)
            toks.append(t)
    return toks[:14]


def _empty_history() -> dict[str, Any]:
    return {"version": 1, "updated_at": _utc_now_iso(), "items": []}


def load_history() -> dict[str, Any]:
    with _HISTORY_LOCK:
        if not HISTORY_FILE.exists():
            return _empty_history()
        try:
            data = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or not isinstance(data.get("items"), list):
                return _empty_history()
            return data
        except Exception:
            return _empty_history()


def save_history(data: dict[str, Any]) -> None:
    with _HISTORY_LOCK:
        data["version"] = 1
        data["updated_at"] = _utc_now_iso()
        tmp = HISTORY_FILE.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(HISTORY_FILE)


def record_created_topic(
    title: str,
    format_type: str = "unknown",
    source: str = "project",
    project_id: str = "",
    extra_text: str = "",
) -> bool:
    """Agrega un tema al historial compartido si aún no existe. Devuelve True si se agregó."""
    clean_title = re.sub(r"\s*#shorts?\b", "", (title or "").strip(), flags=re.IGNORECASE).strip()
    if len(clean_title) < 4:
        return False
    norm_t = _normalize_title(clean_title)
    if not norm_t:
        return False

    fmt = format_type if format_type in ("shorts", "long") else "unknown"
    kw_list = extract_topic_keywords(f"{clean_title} {extra_text}")

    data = load_history()
    items: list[dict[str, Any]] = data.get("items") or []
    for it in items:
        if project_id and it.get("project_id") == project_id:
            return False
        if it.get("norm_title") == norm_t:
            if it.get("format") == "unknown" and fmt != "unknown":
                it["format"] = fmt
                save_history(data)
            return False

    items.append({
        "title": clean_title[:160],
        "norm_title": norm_t,
        "keywords": kw_list,
        "format": fmt,
        "source": source,
        "project_id": project_id or "",
        "created_at": _utc_now_iso(),
    })
    data["items"] = items
    save_history(data)
    return True


def sync_local_projects_into_history(projects_dir: Path) -> int:
    """Escanea projects/yt_*/project.json y registra cualquier proyecto faltante en created_topics_history.json."""
    if not projects_dir or not projects_dir.exists():
        return 0
    added = 0
    for pdir in sorted(projects_dir.iterdir()):
        if not (pdir.is_dir() and pdir.name.startswith("yt_")):
            continue
        mfile = pdir / "project.json"
        if not mfile.exists():
            continue
        try:
            meta = json.loads(mfile.read_text(encoding="utf-8"))
        except Exception:
            continue
        scenes = meta.get("scenes") or []
        first_txt = " ".join((s.get("text") or "") for s in scenes[:2]).strip()
        raw_title = (meta.get("title") or "").strip()
        if not raw_title and scenes:
            raw_title = (scenes[0].get("text") or "").strip()[:120]
        if not raw_title:
            continue
        fmt = "shorts" if meta.get("aspect_ratio") == "9:16" else "long"
        if record_created_topic(
            title=raw_title,
            format_type=fmt,
            source="project",
            project_id=str(meta.get("project_id") or pdir.name),
            extra_text=first_txt,
        ):
            added += 1
    return added


def get_excluded_history_titles_and_fingerprints(
    projects_dir: Optional[Path] = None,
) -> tuple[list[str], set[str], list[set[str]]]:
    """Devuelve (titles_list, norm_titles_set, keyword_fingerprints) combinando
    created_topics_history.json y los proyectos locales en disco."""
    data = load_history()
    titles: list[str] = []
    norm_set: set[str] = set()
    fingerprints: list[set[str]] = []

    for it in (data.get("items") or []):
        t = str(it.get("title") or "").strip()
        nt = str(it.get("norm_title") or _normalize_title(t)).strip()
        if t:
            titles.append(t)
        if nt:
            norm_set.add(nt)
        kws = {str(k) for k in (it.get("keywords") or []) if k}
        title_stems = extract_topic_stems(t) if t else set()
        if title_stems:
            fingerprints.append(title_stems)
        kw_stems = {_stem_es_token(k) for k in kws if k not in _STOP_WORDS and len(k) >= 4}
        if len(kw_stems) >= 2:
            fingerprints.append(kw_stems)

    if projects_dir and projects_dir.exists():
        for pdir in projects_dir.iterdir():
            if not (pdir.is_dir() and pdir.name.startswith("yt_")):
                continue
            mfile = pdir / "project.json"
            if not mfile.exists():
                continue
            try:
                meta = json.loads(mfile.read_text(encoding="utf-8"))
                scenes = meta.get("scenes") or []
                t_val = (meta.get("title") or "").strip()
                if t_val:
                    nt = _normalize_title(t_val)
                    if nt and nt not in norm_set:
                        norm_set.add(nt)
                        titles.append(t_val)
                    ts = extract_topic_stems(t_val)
                    if ts:
                        fingerprints.append(ts)
                sample_txt = f"{t_val} " + " ".join((s.get("text") or "") for s in scenes[:4])
                fp = extract_topic_stems(sample_txt)
                if len(fp) >= 3:
                    fingerprints.append(fp)
            except Exception:
                continue

    return titles, norm_set, fingerprints


def is_topic_already_covered(
    topic_title: str,
    norm_titles_set: set[str],
    fingerprints: list[set[str]],
) -> bool:
    """Devuelve True si el tema ya existe en el historial (exacto, por raíces compartidas o entidad distintiva)."""
    if not topic_title:
        return False
    nt = _normalize_title(topic_title)
    if nt and nt in norm_titles_set:
        return True
    t_stems = extract_topic_stems(topic_title)
    if not t_stems:
        return False
    distinctive = _extract_distinctive_stems(topic_title, t_stems)
    geo_stems = {_stem_es_token(g) for g in _GENERIC_GEO_TOKENS}
    non_geo_stems = {s for s in t_stems if s not in geo_stems and s not in _GENERIC_GEO_TOKENS}

    for fp in fingerprints:
        fp_stems = fp if all(len(x) <= 18 for x in fp) else {_stem_es_token(x) for x in fp}
        # Normalizar también por si un llamador externo pasó keywords sin stemmer
        norm_fp = {_stem_es_token(x) for x in fp_stems if x and x not in _STOP_WORDS}
        if distinctive and (distinctive & norm_fp):
            return True
        overlap_all = len(t_stems & norm_fp)
        overlap_non_geo = len(non_geo_stems & norm_fp)
        if overlap_all >= 2 and overlap_non_geo >= 1:
            return True
        if len(non_geo_stems) <= 2 and overlap_non_geo >= 1 and (overlap_non_geo / float(max(1, len(non_geo_stems)))) >= 0.5:
            if len(norm_fp) <= 16:
                return True
    return False
