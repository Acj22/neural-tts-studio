"""Buscador e Investigador Inteligente de Guiones Virales y Educativos para YouTube y Shorts.

Optimizado específicamente para el contenido y estilo narrativo del canal:
1. 🇲🇽 Datos Asombrosos y Maravillas de México (geografía, naturaleza, ciencia, biodiversidad, lugares únicos)
2. 🧬 Datos Increíbles del Cuerpo Humano (fisiología, cerebro, órganos y procesos invisibles con analogías visuales)
3. 📜 Historia y Secretos Reales de México (ingeniería prehispánica, vida cotidiana, hallazgos y crónicas verificadas)
4. 🧠 Curiosidades Asombrosas y Ciencia Cotidiana (fenómenos físicos, animales extremos y preguntas fascinantes)

Características clave:
- Investigación previa real en Wikipedia (ES + EN) extrayendo conceptos clave incluso desde preguntas coloquiales.
- Cadena triple de IA gratuita (Google AI Studio AIza -> Pollinations OpenAI -> Gemini Pro Web) para que NUNCA falle ni entregue plantillas vacías.
- Tono ágil, claro, cercano y ultra-visual (pensado para ilustrarse escena por escena con Cartoon Stickman 2D):
  apertura con contraste ("Parece X… pero en realidad Y"), analogías visuales claras, cifras verificadas y remate memorable.
- Soporta 4 duraciones reales: Shorts (60-78s), Video Corto 2-3 min (16:9), Video Largo 4-6 min (16:9) y Monetizable 8-10 min (16:9) por capítulos.
"""

from __future__ import annotations

import json
import random
import re
import unicodedata
from typing import Any, Optional

import requests

import video_pipeline
from studio.dynamic_topic_service import DEEP_TOPICS_POOL, classify_topic_format_fit

USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) StudioScriptResearcher/4.0"

STICKMAN_DEFAULT_STYLE_PROMPT = (
    "2D digital cartoon illustration, minimalist white stickman characters with round heads, "
    "thick clean black outlines, expressive cartoon eyes and eyebrows, no nose, flat 2D vector background "
    "with soft muted colors, warm lighting, clean composition, high contrast, simple cel-shading, "
    "consistent line weight, no text, no watermarks."
)

# ==============================================================================
# 1. CATÁLOGO DE CATEGORÍAS DEL GENERADOR DE GUIONES
# ==============================================================================

YOUTUBE_SEARCH_CATEGORIES: dict[str, dict[str, Any]] = {
    "datos_mexico": {
        "id": "datos_mexico",
        "name": "🇲🇽 Datos Asombrosos y Maravillas de México",
        "focus_guide": (
            "Enfócate en maravillas naturales, geografía sorprendente, biodiversidad única, récords reales "
            "y fenómenos físicos o biológicos que ocurren en territorio mexicano. Menciona siempre el estado o región exacta de México."
        ),
        "recommended_visual_style": "none",
        "recommended_bg_music": "warm_story",
        "recommended_style_prompt": STICKMAN_DEFAULT_STYLE_PROMPT,
        "default_hashtags": ["#DatosDeMexico", "#Mexico", "#Curiosidades", "#SabiasQue"],
        "suggested_topics": DEEP_TOPICS_POOL["datos_mexico"]["topics"],
    },
    "cuerpo_humano": {
        "id": "cuerpo_humano",
        "name": "🧬 Datos Increíbles del Cuerpo Humano",
        "focus_guide": (
            "Explica procesos sorprendentes del cuerpo humano, órganos, células y cerebro de forma clara, cercana y muy visual. "
            "Usa analogías físicas concretas (como 'equipo de demolición microscópico', 'arquitectos celulares', 'escudo protector' o 'marcapasos interno') "
            "que sean fáciles de imaginar y dibujar con personajes caricaturescos."
        ),
        "recommended_visual_style": "none",
        "recommended_bg_music": "warm_story",
        "recommended_style_prompt": STICKMAN_DEFAULT_STYLE_PROMPT,
        "default_hashtags": ["#CuerpoHumano", "#Ciencia", "#Curiosidades", "#SabiasQue"],
        "suggested_topics": DEEP_TOPICS_POOL["cuerpo_humano"]["topics"],
    },
    "historia_mexico": {
        "id": "historia_mexico",
        "name": "📜 Historia y Secretos Reales de México",
        "focus_guide": (
            "Narra episodios fascinantes, ingeniería prehispánica, hallazgos bajo ciudades mexicanas y datos históricos reales "
            "poco conocidos pero 100% documentados (INAH, crónicas históricas, arqueología), con ritmo ágil y sin tono acartonado de libro escolar."
        ),
        "recommended_visual_style": "none",
        "recommended_bg_music": "doc_mystery",
        "recommended_style_prompt": STICKMAN_DEFAULT_STYLE_PROMPT,
        "default_hashtags": ["#HistoriaDeMexico", "#Mexico", "#DatosHistoricos", "#Curiosidades"],
        "suggested_topics": DEEP_TOPICS_POOL["historia_mexico"]["topics"],
    },
    "curiosidades": {
        "id": "curiosidades",
        "name": "🧠 Curiosidades Asombrosas y Ciencia Cotidiana",
        "focus_guide": (
            "Responde preguntas fascinantes de la naturaleza, física cotidiana, química y animales extremos con explicaciones "
            "causa-efecto claras, sorprendentes y fáciles de visualizar paso a paso."
        ),
        "recommended_visual_style": "none",
        "recommended_bg_music": "inspiring_science",
        "recommended_style_prompt": STICKMAN_DEFAULT_STYLE_PROMPT,
        "default_hashtags": ["#Curiosidades", "#DatosCuriosos", "#Ciencia", "#SabiasQue"],
        "suggested_topics": DEEP_TOPICS_POOL["curiosidades"]["topics"],
    },
    "arqueologia_enigma": {
        "id": "arqueologia_enigma",
        "name": "🏛️ Arqueología y Civilizaciones Antiguas",
        "focus_guide": "Explora construcciones antiguas, ciudades ocultas y descubrimientos arqueológicos comprobados con medidas y lugares reales.",
        "recommended_visual_style": "none",
        "recommended_bg_music": "doc_mystery",
        "recommended_style_prompt": STICKMAN_DEFAULT_STYLE_PROMPT,
        "default_hashtags": ["#Arqueologia", "#Historia", "#Curiosidades", "#SabiasQue"],
        "suggested_topics": DEEP_TOPICS_POOL["arqueologia_enigma"]["topics"],
    },
    "anomalias_tierra": {
        "id": "anomalias_tierra",
        "name": "🌋 Fenómenos Extremos del Planeta",
        "focus_guide": "Explica lugares y fenómenos geológicos extremos de la Tierra con profundidades, temperaturas y causas físicas reales.",
        "recommended_visual_style": "none",
        "recommended_bg_music": "doc_mystery",
        "recommended_style_prompt": STICKMAN_DEFAULT_STYLE_PROMPT,
        "default_hashtags": ["#PlanetaTierra", "#Naturaleza", "#Curiosidades", "#Ciencia"],
        "suggested_topics": DEEP_TOPICS_POOL["anomalias_tierra"]["topics"],
    },
    "ingenieria_extrema": {
        "id": "ingenieria_extrema",
        "name": "⚙️ Megaestructuras e Ingeniería Increíble",
        "focus_guide": "Explica cómo funcionan obras de ingeniería colosales con comparaciones claras de escala y física.",
        "recommended_visual_style": "none",
        "recommended_bg_music": "inspiring_science",
        "recommended_style_prompt": STICKMAN_DEFAULT_STYLE_PROMPT,
        "default_hashtags": ["#Ingenieria", "#Curiosidades", "#Ciencia", "#SabiasQue"],
        "suggested_topics": DEEP_TOPICS_POOL["ingenieria_extrema"]["topics"],
    },
    "espacio_profundo": {
        "id": "espacio_profundo",
        "name": "🪐 Espacio y Curiosidades del Universo",
        "focus_guide": "Explica fenómenos del espacio y planetas con comparaciones claras y datos astronómicos reales.",
        "recommended_visual_style": "none",
        "recommended_bg_music": "inspiring_science",
        "recommended_style_prompt": STICKMAN_DEFAULT_STYLE_PROMPT,
        "default_hashtags": ["#Espacio", "#Universo", "#Ciencia", "#Curiosidades"],
        "suggested_topics": DEEP_TOPICS_POOL["espacio_profundo"]["topics"],
    },
    "misterios_maritimos": {
        "id": "misterios_maritimos",
        "name": "🚢 Océanos y Misterios del Mar",
        "focus_guide": "Explora fenómenos oceánicos reales, profundidades marinas e historias marítimas documentadas.",
        "recommended_visual_style": "none",
        "recommended_bg_music": "doc_mystery",
        "recommended_style_prompt": STICKMAN_DEFAULT_STYLE_PROMPT,
        "default_hashtags": ["#Oceano", "#Misterios", "#Curiosidades", "#SabiasQue"],
        "suggested_topics": DEEP_TOPICS_POOL["misterios_maritimos"]["topics"],
    },
    "ciencia_tecnologia": {
        "id": "ciencia_tecnologia",
        "name": "🔬 Ciencia Disruptiva y Materiales",
        "focus_guide": "Explica materiales sorprendentes y fenómenos físicos reales con ejemplos cotidianos fáciles de visualizar.",
        "recommended_visual_style": "none",
        "recommended_bg_music": "inspiring_science",
        "recommended_style_prompt": STICKMAN_DEFAULT_STYLE_PROMPT,
        "default_hashtags": ["#Ciencia", "#Fisica", "#Curiosidades", "#SabiasQue"],
        "suggested_topics": DEEP_TOPICS_POOL["ciencia_tecnologia"]["topics"],
    },
    "expedientes_secretos": {
        "id": "expedientes_secretos",
        "name": "🕵️ Casos Reales y Enigmas Históricos",
        "focus_guide": "Narra casos históricos reales y enigmas documentados distinguiendo con claridad la evidencia comprobada.",
        "recommended_visual_style": "none",
        "recommended_bg_music": "doc_mystery",
        "recommended_style_prompt": STICKMAN_DEFAULT_STYLE_PROMPT,
        "default_hashtags": ["#CasosReales", "#Historia", "#Misterio", "#Curiosidades"],
        "suggested_topics": DEEP_TOPICS_POOL["expedientes_secretos"]["topics"],
    },
}

# Alias de compatibilidad hacia atrás por si la UI o llamadas antiguas envían claves previas
_LEGACY_CATEGORY_ALIASES = {
    "misterio": "expedientes_secretos",
    "terror": "expedientes_secretos",
    "lugares_mundo": "datos_mexico",
}


# ==============================================================================
# 2. INVESTIGACIÓN INTELIGENTE EN WIKIPEDIA (ES + EN) DESDE PREGUNTAS NATURALES
# ==============================================================================

_CONVERSATIONAL_STOPWORDS = {
    "el", "la", "los", "las", "un", "una", "unos", "unas", "de", "del", "en",
    "que", "qué", "y", "o", "a", "al", "por", "para", "con", "sin", "sobre", "como", "cómo",
    "cuando", "cuándo", "donde", "dónde", "quien", "quién", "cual", "cuál", "cuanto", "cuánto",
    "cuanta", "cuánta", "cuantos", "cuántos", "este", "esta", "estos", "estas", "ese", "esa",
    "tu", "tus", "su", "sus", "mi", "mis", "nuestro", "nuestra", "nuestros", "te", "se", "lo", "le",
    "es", "son", "esta", "está", "estan", "están", "fue", "era", "ser", "tiene", "tienen",
    "puede", "pueden", "hace", "hacen", "hacer", "hacerte", "pasa", "ocurre", "existe", "existen",
    "parece", "parecen", "sino", "pero", "aunque", "porque", "gracias", "hasta", "desde", "entre",
    "cada", "todo", "toda", "todos", "todas", "solo", "sólo", "mas", "más", "menos", "muy", "tan",
    "casi", "dia", "días", "dias", "año", "años", "ano", "anos", "vez", "veces", "parte", "partes",
    "verdadera", "verdadero", "razon", "razón", "dato", "datos", "increible", "increíble",
    "increibles", "increíbles", "asombroso", "asombrosos", "curioso", "curiosos", "secreto",
    "secretos", "misterio", "real", "reales", "realmente", "exactamente", "completamente",
    "sabias", "sabías", "conocias", "conocías", "mundo", "capaz", "capaces", "unico", "único",
}

# Mapeo rápido de temas coloquiales frecuentes hacia artículos científicos/históricos precisos en Wikipedia
_TOPIC_WIKI_HINTS: list[tuple[str, list[str]]] = [
    (r"hueso|esqueleto|osteoclasto|osteoblasto", ["Remodelación ósea", "Tejido óseo"]),
    (r"est[oó]mago|[aá]cido clorh[ií]drico|jugo g[aá]strico", ["Jugo gástrico", "Mucosa gástrica"]),
    (r"arruga.*dedo|dedo.*agua", ["Arrugas por agua", "Sistema nervioso simpático"]),
    (r"cosquilla", ["Cosquillas", "Cerebelo"]),
    (r"c[oó]rnea.*sangre|ojo.*ox[ií]geno", ["Córnea"]),
    (r"h[ií]gado.*regener", ["Regeneración hepática", "Hígado"]),
    (r"caes.*dormid|miocl[oó]nic|hipnag[oó]gic", ["Sacudida hipnagógica"]),
    (r"o[ií]do.*cristal|otolito|equilibrio", ["Otolito", "Sistema vestibular"]),
    (r"gl[oó]bulo.*blanco|leucocito|fagocit", ["Leucocito", "Fagocitosis"]),
    (r"d[eé]j[aà]\s*vu", ["Déjà vu"]),
    (r"estornud.*sol|reflejo f[oó]tico", ["Reflejo de estornudo por luz brillante"]),
    (r"cerebro.*dolor|nociceptor", ["Cerebro humano", "Nociceptor"]),
    (r"piel de gallina|piloerecci", ["Piloerección"]),
    (r"ajolote|xochimilco.*regener", ["Ambystoma mexicanum"]),
    (r"barranca.*cobre|urique|tarahumara", ["Barrancas del Cobre"]),
    (r"cuatro\s*ci[eé]negas|estromatolito", ["Cuatro Ciénegas", "Estromatolito"]),
    (r"cenote|r[ií]o.*subterr[aá]neo.*yucat[aá]n|sac actun", ["Cenote", "Sistema Sac Actun"]),
    (r"las coloradas|salina.*rosa|hipersalin", ["Las Coloradas (Yucatán)", "Dunaliella salina"]),
    (r"s[oó]tano.*golondrina", ["Sótano de las Golondrinas"]),
    (r"pinacate", ["Reserva de la biosfera El Pinacate y Gran Desierto de Altar"]),
    (r"prisma.*bas[aá]ltico|huasca", ["Prismas basálticos de Santa María Regla"]),
    (r"marietas|playa del amor", ["Islas Marietas"]),
    (r"manialtepec|bioluminiscen", ["Laguna de Manialtepec", "Bioluminiscencia"]),
    (r"[aá]rbol del tule|ahuehuete", ["Árbol del Tule"]),
    (r"cuexcomate", ["Cuexcomate (Puebla)"]),
    (r"mariposa monarca", ["Danaus plexippus", "Reserva de la biosfera de la Mariposa Monarca"]),
    (r"naica|selenita", ["Cueva de los Cristales"]),
    (r"painani|pescado.*moctezuma", ["Painani"]),
    (r"albarrad[oó]n|nezahualc[oó]yotl.*agua", ["Albarradón de Nezahualcóyotl", "Lago de Texcoco"]),
    (r"monolito.*tl[aá]loc|coatlinchan", ["Monolito de Tláloc"]),
    (r"chinampa", ["Chinampa"]),
    (r"isla bermeja", ["Isla Bermeja"]),
    (r"grana cochinilla|rojo carm[ií]n", ["Dactylopius coccus"]),
    (r"valeriana.*campeche|lidar.*campeche", ["Valeriana (sitio arqueológico)"]),
    (r"mercurio.*teotihuac[aá]n", ["Pirámide de la Serpiente Emplumada"]),
    (r"petricor|tierra mojada|geosmina", ["Petricor", "Geosmina"]),
    (r"tard[ií]grado|oso de agua", ["Tardigrada"]),
    (r"ortodr[oó]mica|aviones.*curva|l[ií]nea recta", ["Ortodrómica"]),
    (r"miel.*3,?000|miel.*pudre|miel.*egip", ["Miel"]),
    (r"medusa inmortal|turritopsis", ["Turritopsis dohrnii"]),
]


def _extract_search_keywords(query: str) -> list[str]:
    """Convierte una pregunta o idea conversacional en términos limpios de búsqueda enciclopédica."""
    raw = (query or "").strip()
    if not raw:
        return []

    search_queries: list[str] = []

    # 1. Revisar pistas directas hacia artículos científicos/históricos exactos
    for pattern, wiki_titles in _TOPIC_WIKI_HINTS:
        if re.search(pattern, raw, flags=re.IGNORECASE):
            search_queries.extend(wiki_titles)

    # 2. Si el título tiene dos puntos ("El Pinacate en Sonora: Los cráteres..."), la primera parte suele ser la entidad exacta
    head = re.split(r"[:(—–]", raw)[0].strip()
    if 4 <= len(head) <= 65 and not head.lower().startswith(("por qué", "cómo", "qué ", "cuánt")):
        search_queries.append(head)

    # 3. Extraer sustantivos/palabras de contenido descartando palabras conversacionales vacías
    tokens = re.findall(r"\b[a-záéíóúüñ0-9]+\b", raw.lower())
    content_tokens = [t for t in tokens if t not in _CONVERSATIONAL_STOPWORDS and len(t) > 2 and not t.isdigit()]

    if content_tokens:
        # Top 4 palabras más específicas
        kw_4 = " ".join(content_tokens[:4])
        if kw_4 not in search_queries:
            search_queries.append(kw_4)
        if len(content_tokens) >= 2:
            kw_2 = " ".join(content_tokens[:2])
            if kw_2 not in search_queries:
                search_queries.append(kw_2)

    if raw not in search_queries:
        search_queries.append(raw)

    return search_queries[:5]


def _fetch_wikipedia_articles(query: str, lang: str = "es", max_articles: int = 3) -> list[dict[str, str]]:
    """Consulta Wikipedia (ES o EN) usando extracción inteligente de conceptos clave."""
    api_url = f"https://{lang}.wikipedia.org/w/api.php"
    candidates = _extract_search_keywords(query) if lang == "es" else [re.split(r"[:(—–]", query)[0].strip(), query]
    collected_ids: list[str] = []

    for cand_q in candidates:
        if not cand_q:
            continue
        try:
            r_search = requests.get(
                api_url,
                params={
                    "action": "query",
                    "list": "search",
                    "srsearch": cand_q,
                    "srlimit": 4,
                    "format": "json",
                },
                headers={"User-Agent": USER_AGENT},
                timeout=6,
            )
            if r_search.status_code != 200:
                continue
            hits = (r_search.json().get("query") or {}).get("search") or []
            for h in hits:
                pid = str(h.get("pageid") or "")
                title_h = str(h.get("title") or "").lower()
                if not pid or "desambiguación" in title_h or "disambiguation" in title_h:
                    continue
                if pid not in collected_ids:
                    collected_ids.append(pid)
                if len(collected_ids) >= max_articles:
                    break
            if len(collected_ids) >= 2:
                break
        except Exception:
            continue

    if not collected_ids:
        return []

    articles: list[dict[str, str]] = []
    try:
        r_detail = requests.get(
            api_url,
            params={
                "action": "query",
                "pageids": "|".join(collected_ids[:max_articles]),
                "prop": "extracts|info",
                "exintro": False,
                "explaintext": True,
                "exchars": 5500,
                "inprop": "url",
                "format": "json",
            },
            headers={"User-Agent": USER_AGENT},
            timeout=7,
        )
        if r_detail.status_code != 200:
            return []
        pages = (r_detail.json().get("query") or {}).get("pages") or {}
        for pid in collected_ids[:max_articles]:
            p = pages.get(pid) or {}
            title = (p.get("title") or "").strip()
            extract = (p.get("extract") or "").strip()
            url = (p.get("fullurl") or f"https://{lang}.wikipedia.org/?curid={pid}").strip()
            if title and len(extract) > 160:
                clean_ext = re.sub(r"==+[^=]+==+", "\n", extract)
                clean_ext = re.sub(r"\n{3,}", "\n\n", clean_ext).strip()
                label_title = title if lang == "es" else f"{title} (EN)"
                articles.append({"title": label_title, "url": url, "extract": clean_ext[:4800]})
    except Exception:
        pass

    return articles


def _extract_factual_sentences(text: str) -> list[str]:
    """Extrae oraciones informativas limpias tanto de historia/geografía como de anatomía, biología y ciencia."""
    cleaned = re.sub(r"\([^)]{1,110}\)", "", text or "")
    cleaned = re.sub(r"\[[^\]]{1,40}\]", "", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    raw_sents = re.split(r"(?<=[.!?])\s+", cleaned)
    out: list[str] = []

    forbidden = (
        "véase también", "referencias", "bibliografía", "enlaces externos", "isbn",
        "wikimedia", "categoría:", "etimología",
    )
    science_or_fact_markers = re.compile(
        r"\b(\d+|metros|kil[oó]metros|años|siglo|c[eé]lulas|sangre|cerebro|cuerpo|[oó]rgano|agua|"
        r"temperatura|grados|por ciento|millones|especie|m[eé]xico|ox[ií]geno|energ[ií]a|presi[oó]n|"
        r"roca|r[ií]o|lago|volc[aá]n|sistema|tejido|prote[ií]na|mineral|bacterias)\b",
        flags=re.IGNORECASE,
    )

    for s in raw_sents:
        s = s.strip()
        if len(s) < 42 or len(s) > 290:
            continue
        s_low = s.lower()
        if any(bad in s_low for bad in forbidden):
            continue
        if science_or_fact_markers.search(s) or re.search(r"\b[A-ZÁÉÍÓÚ][a-záéíóú]{3,}\b", s[2:]):
            out.append(s)
    return out


# ==============================================================================
# 3. REDACCIÓN CON EL ESTILO EXACTO DEL CANAL (IA TRIPLE + RESPALDO VERIFICADO)
# ==============================================================================

def _clean_script_text(script_text: str) -> str:
    """Limpia etiquetas de guion, markdown, muletillas dubitativas y referencias a otros canales."""
    txt = re.sub(r"\*\*+", "", script_text or "")
    txt = re.sub(r"^#+\s+.*$", "", txt, flags=re.MULTILINE)
    paras = [p.strip() for p in re.split(r"\n\s*\n", txt) if p.strip()]
    cleaned_paras: list[str] = []

    replacements = [
        (r"^(narrador|locutor|voz|gancho|hook|inicio|introducci[oó]n|desarrollo|giro|cierre|escena\s*\d+)\s*[:\-–]\s*", ""),
        (r"\balgo\s+as[ií]\s+como\b\s*", ""),
        (r"\bpor\s+as[ií]\s+decirlo\b,?\s*", ""),
        (r"\bm[aá]s\s+o\s+menos\s+(?=unos?\b|unas?\b|\d)", "aproximadamente "),
        (r"suscr[ií]bete\s+a\s+historiando[^.!?]*[.!?]?", ""),
    ]

    for p in paras:
        p_c = p.strip().strip('"')
        for rgx, rep in replacements:
            p_c = re.sub(rgx, rep, p_c, flags=re.IGNORECASE)
        p_c = re.sub(r"\s{2,}", " ", p_c).strip()
        if len(p_c) >= 12:
            cleaned_paras.append(p_c)

    return "\n\n".join(cleaned_paras)


def _build_canal_system_prompt(loop_instruction: str, json_mode: bool = True) -> str:
    json_rule = "\nResponde SIEMPRE en JSON válido." if json_mode else "\nResponde ÚNICAMENTE con el texto narrado listo para locutar (sin JSON, sin títulos, ni encabezados)."
    return (
        "Eres un guionista experto en videos educativos virales en español (estilo divulgación visual ágil con personajes Stickman 2D, "
        "especializado en Datos de México, Cuerpo Humano, Historia de México y Curiosidades Científicas).\n\n"
        "ESTILO Y TONO OBLIGATORIO DEL CANAL (MUY IMPORTANTE):\n"
        "1. APERTURA DE CONTRASTE INMEDIATO (PRIMEROS 4 SEGUNDOS): Empieza directo al grano contrastando lo que parece normal con la realidad sorprendente. "
        "Ejemplos reales del estilo exacto que debes imitar:\n"
        "   - 'Tus huesos parecen estructuras rígidas y secas como la piedra… pero en realidad están vivos y se destruyen y reconstruyen por completo cada diez años.'\n"
        "   - 'En el norte de México existe un lago donde el agua no solo es salada… sino tan densa y rica en minerales que te mantiene flotando sin esfuerzo.'\n"
        "   - 'En lo profundo de las montañas de Chihuahua existe un sistema de cañones tan colosal… que una sola de sus gargantas es más profunda que el Gran Cañón de Arizona.'\n"
        "2. CERO RELLENO ENCICLOPÉDICO O FRASES ACARTONADAS: Prohibido escribir frases vacías como 'En los anales de la historia', 'Las crónicas conservan registros', 'Los especialistas continúan investigando', ni mencionar nombres de otros canales.\n"
        "3. EXPLICACIÓN SÚPER VISUAL PASO A PASO: Explica el 'cómo' y el 'por qué' usando imágenes concretas y analogías cotidianas fáciles de dibujar en caricatura 2D (por ejemplo: células que trabajan como un equipo de demolición y arquitectos, ríos invisibles bajo la roca caliza, escudos protectores, relevos a toda velocidad).\n"
        "4. DATOS 100% REALES Y PRECISOS: Usa medidas, estados de México, órganos, nombres reales y cifras verificadas de las fuentes proporcionadas. No inventes datos falsos ni uses dudas ('algo así como', 'más o menos').\n"
        "5. RITMO DE ORACIONES ÁGILES: Oraciones claras y naturales de 14 a 24 palabras para que cada frase tenga su propia escena ilustrada.\n"
        f"{loop_instruction}"
        f"{json_rule}"
    )


def _parse_json_dict(raw_resp: Optional[str]) -> Optional[dict[str, Any]]:
    if not raw_resp:
        return None
    cleaned_json = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_resp.strip(), flags=re.DOTALL).strip()
    try:
        parsed = json.loads(cleaned_json)
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        m_obj = re.search(r"\{[\s\S]*\}", cleaned_json)
        if m_obj:
            try:
                parsed = json.loads(m_obj.group(0))
                return parsed if isinstance(parsed, dict) else None
            except Exception:
                return None
    return None


def _expand_script_if_short(
    script_text: str,
    query_topic: str,
    category_meta: dict[str, Any],
    target_min_words: int,
    wiki_context: str,
) -> str:
    """Expande automáticamente un guion que quedó corto añadiendo párrafos profundos sin repetir lo anterior."""
    curr_wc = len(script_text.split())
    missing = max(120, target_min_words - curr_wc + 70)
    tail = "\n\n".join(script_text.split("\n\n")[-2:])
    sys_p = _build_canal_system_prompt(
        "- CIERRE MEMORABLE: Termina con una reflexión sorprendente sobre lo descubierto y una pregunta breve y natural para comentarios.",
        json_mode=False,
    )
    user_p = (
        f"Categoría: {category_meta['name']}\n"
        f"Guía de enfoque: {category_meta['focus_guide']}\n"
        f"Tema: {query_topic}\n\n"
        f"INFORMACIÓN VERIFICADA:\n{wiki_context[:2800]}\n\n"
        f"ÚLTIMOS PÁRRAFOS YA REDACTADOS:\n{tail}\n\n"
        f"INSTRUCCIÓN: Continúa directamente este guion añadiendo entre {missing} y {missing + 150} palabras NUEVAS "
        "(entre 3 y 6 párrafos separados por doble salto de línea \\n\\n) con datos concretos, comparaciones de escala, "
        "analogías visuales paso a paso y un cierre memorable. NO repitas datos ni saludos ya dichos, NO pongas títulos ni asteriscos."
    )
    extra_raw = video_pipeline.generate_free_llm_text(
        user_prompt=user_p,
        system_prompt=sys_p,
        json_mode=False,
        temperature=0.52,
        timeout_sec=45,
        max_output_tokens=3000,
    )
    if not extra_raw:
        return script_text
    extra_clean = _clean_script_text(extra_raw)
    if len(extra_clean.split()) < 45:
        return script_text
    return f"{script_text}\n\n{extra_clean}".strip()


def _default_longform_chapters(query_topic: str, duration_mode: str) -> list[dict[str, Any]]:
    if duration_mode == "youtube_8_10m":
        return [
            {"title": "Gancho de contraste inicial", "goal": f"Romper una creencia común sobre {query_topic} y plantear la gran pregunta.", "target_words": 165},
            {"title": "Origen y contexto real", "goal": "Dónde, cuándo y cómo se origina el fenómeno o hecho con datos geográficos o históricos reales.", "target_words": 195},
            {"title": "El mecanismo por dentro", "goal": "Explicar paso a paso cómo funciona con analogías visuales fáciles de ilustrar.", "target_words": 210},
            {"title": "Cifras reales y comparaciones", "goal": "Dimensiones exactas, marcas históricas o casos documentados sorprendentes.", "target_words": 210},
            {"title": "Mitos frente a realidad", "goal": "Desmentir suposiciones comunes con evidencia física o histórica comprobada.", "target_words": 200},
            {"title": "Consecuencias y efecto oculto", "goal": "Por qué importa hoy y cómo impacta el entorno, México o el cuerpo humano.", "target_words": 190},
            {"title": "Conclusión y cierre", "goal": "Atar todas las piezas con una reflexión impactante y pregunta para comentarios.", "target_words": 160},
        ]
    return [
        {"title": "Gancho de contraste", "goal": f"Abrir directo al grano contrastando lo aparente con la realidad sobre {query_topic}.", "target_words": 145},
        {"title": "Contexto y ubicación real", "goal": "Presentar los datos reales de origen, ubicación o anatomía.", "target_words": 165},
        {"title": "Mecanismo paso a paso", "goal": "Explicar el proceso interno usando analogías visuales concretas.", "target_words": 180},
        {"title": "Comparaciones y mitos", "goal": "Cifras exactas, escalas comparativas y un dato inesperado.", "target_words": 160},
        {"title": "Cierre memorable", "goal": "Conclusión sorprendente y pregunta natural para comentarios.", "target_words": 140},
    ]


def _generate_longform_script_package_with_ai(
    query_topic: str,
    category_meta: dict[str, Any],
    duration_mode: str,
    wiki_articles: list[dict[str, str]],
    editorial_angle_hint: str = "",
) -> Optional[dict[str, Any]]:
    """Genera guiones largos reales (4-6 min o 8-10 min) en dos etapas: escaleta + redacción por bloques."""
    wiki_context = "\n\n".join(
        f"FUENTE ({art['title']}):\n{art['extract'][:2000]}"
        for art in wiki_articles[:3]
    ) or "Usa únicamente hechos científicos, geográficos o históricos 100% comprobados sobre el tema."

    if duration_mode == "youtube_8_10m":
        num_chapters = 7
        target_words = 1320
        min_words = 980
        block_slices = [(0, 2), (2, 5), (5, 7)]
        fmt_desc = "DOCUMENTAL LARGO DE YOUTUBE DE 8 A 10 MINUTOS (1,200 a 1,450 palabras totales en 7 capítulos)"
    else:
        num_chapters = 5
        target_words = 780
        min_words = 560
        block_slices = [(0, 3), (3, 5)]
        fmt_desc = "DOCUMENTAL DE YOUTUBE DE 4 A 6 MINUTOS (680 a 860 palabras totales en 5 capítulos)"

    # Etapa 1: Escaleta de capítulos + Títulos + Ganchos
    outline_sys = _build_canal_system_prompt(
        "- CIERRE MEMORABLE: Diseña una progresión narrativa que culmine en una reflexión impactante.",
        json_mode=True,
    )
    angle_block = f"\n{editorial_angle_hint}\n" if (editorial_angle_hint or "").strip() else ""
    outline_user = (
        f"Categoría: {category_meta['name']}\n"
        f"Guía de enfoque: {category_meta['focus_guide']}\n"
        f"Tema solicitado: {query_topic}\n"
        f"Formato: {fmt_desc}{angle_block}\n\n"
        f"INFORMACIÓN VERIFICADA:\n{wiki_context[:4200]}\n\n"
        "Devuelve ÚNICAMENTE un objeto JSON válido con metadatos y escaleta de exactamente "
        f"{num_chapters} capítulos (en español natural):\n"
        "{\n"
        '  "best_title": "Título viral curioso y natural (máx 68 caracteres)",\n'
        '  "alternative_titles": ["Opción 2", "Opción 3", "Opción 4"],\n'
        '  "thumbnail_hook": "TEXTO CORTO 2-4 PALABRAS",\n'
        '  "pinned_comment": "Pregunta interesante sobre este dato para fijar en comentarios 👇",\n'
        '  "hooks": [\n'
        '    {"id": "contrast", "type_name": "🔥 Contraste Sorprendente", "text": "Primera oración alternativa de contraste..."},\n'
        '    {"id": "question", "type_name": "❓ Pregunta Directa", "text": "Primera oración alternativa en pregunta..."},\n'
        '    {"id": "scale", "type_name": "📊 Dato Impactante", "text": "Primera oración arrancando con cifra extrema..."}\n'
        "  ],\n"
        f'  "chapters": [{{"title": "Nombre capítulo", "goal": "Qué hechos y analogías visuales cubre", "target_words": {target_words // num_chapters}}}]\n'
        "}"
    )

    raw_outline = video_pipeline.generate_free_llm_text(
        user_prompt=outline_user,
        system_prompt=outline_sys,
        json_mode=True,
        temperature=0.45,
        timeout_sec=36,
        max_output_tokens=2200,
    )
    outline_data = _parse_json_dict(raw_outline) or {}
    fallback_meta = _build_clean_fallback_titles(query_topic, category_meta["id"], duration_mode)

    chapters = outline_data.get("chapters")
    if not isinstance(chapters, list) or len(chapters) < num_chapters - 1:
        chapters = _default_longform_chapters(query_topic, duration_mode)

    # Etapa 2: Redacción profunda por bloques en texto plano (sin límites de JSON gigante)
    block_scripts: list[str] = []
    for blk_idx, (c_start, c_end) in enumerate(block_slices):
        blk_chapters = chapters[c_start:c_end]
        if not blk_chapters:
            continue
        is_first = blk_idx == 0
        is_last = blk_idx == len(block_slices) - 1
        blk_words = sum(
            max(130, min(260, int(c.get("target_words") or (target_words // len(chapters)))))
            for c in blk_chapters
        )
        blk_words = max(260, min(650, blk_words))

        chapters_brief = "\n".join(
            f"- Parte {c_start + i + 1}: {c.get('title', '')} -> {c.get('goal', '')}"
            for i, c in enumerate(blk_chapters)
        )
        prev_tail = ""
        if block_scripts:
            prev_paras = [p.strip() for p in "\n\n".join(block_scripts).split("\n\n") if p.strip()]
            prev_tail = "\n\n".join(prev_paras[-2:])

        if is_first:
            stage_rule = (
                "INICIO DEL VIDEO: Empieza con la apertura de contraste inmediato en los primeros 4 segundos "
                "y desarrolla con profundidad esta primera parte. Al final deja un puente abierto hacia lo que viene, SIN cerrar el video."
            )
            closing_rule = "- TRANSICIÓN ABIERTA: Termina con una frase puente que invite a seguir escuchando."
        elif is_last:
            stage_rule = (
                f"PARTE FINAL DEL VIDEO (continúa directamente desde lo anterior SIN saludar ni repetir datos):\n"
                f"ÚLTIMOS PÁRRAFOS ANTERIORES:\n{prev_tail}\n\n"
                "Desarrolla los capítulos finales con ritmo intenso y cierra el video de forma inolvidable."
            )
            closing_rule = "- CIERRE MEMORABLE: Termina con una reflexión sorprendente sobre lo descubierto y una pregunta breve para comentarios."
        else:
            stage_rule = (
                f"PARTE CENTRAL DEL VIDEO (continúa directamente desde lo anterior SIN reiniciar el saludo ni repetir hechos ya contados):\n"
                f"ÚLTIMOS PÁRRAFOS ANTERIORES:\n{prev_tail}\n\n"
                "Profundiza con ejemplos concretos, escalas físicas y analogías visuales; termina con una transición natural hacia el cierre."
            )
            closing_rule = "- TRANSICIÓN ABIERTA: Cierra este bloque con un puente narrativo natural."

        blk_sys = _build_canal_system_prompt(closing_rule, json_mode=False)
        blk_user = (
            f"Categoría: {category_meta['name']}\n"
            f"Guía de enfoque: {category_meta['focus_guide']}\n"
            f"Tema: {query_topic}{angle_block}\n\n"
            f"CAPÍTULOS A REDACTAR EN ESTE BLOQUE:\n{chapters_brief}\n\n"
            f"EXTENSIÓN OBLIGATORIA DE ESTE BLOQUE: ENTRE {blk_words} Y {blk_words + 110} PALABRAS "
            "(en 4 a 7 párrafos ágiles separados por \\n\\n, sin encabezados ni títulos de capítulo).\n\n"
            f"INFORMACIÓN VERIFICADA:\n{wiki_context}\n\n"
            f"{stage_rule}"
        )

        raw_blk = video_pipeline.generate_free_llm_text(
            user_prompt=blk_user,
            system_prompt=blk_sys,
            json_mode=False,
            temperature=0.52,
            timeout_sec=50,
            max_output_tokens=3200,
        )
        clean_blk = _clean_script_text(raw_blk or "")
        if len(clean_blk.split()) >= 80:
            block_scripts.append(clean_blk)

    full_script = "\n\n".join(block_scripts).strip()
    wc = len(full_script.split())
    if wc == 0:
        return None

    # Etapa 3: Auto-expansión si quedó corto respecto a la duración solicitada
    if 180 <= wc < min_words:
        full_script = _expand_script_if_short(full_script, query_topic, category_meta, min_words, wiki_context)
        wc = len(full_script.split())

    if wc < 220:
        return None

    return {
        "best_title": str(outline_data.get("best_title") or fallback_meta["best_title"]).strip(),
        "alternative_titles": outline_data.get("alternative_titles") or fallback_meta["alternative_titles"],
        "thumbnail_hook": str(outline_data.get("thumbnail_hook") or fallback_meta["thumbnail_hook"]).strip(),
        "pinned_comment": str(outline_data.get("pinned_comment") or "").strip(),
        "hooks": outline_data.get("hooks") if isinstance(outline_data.get("hooks"), list) and outline_data.get("hooks") else fallback_meta["hooks"],
        "chapters": chapters,
        "script": full_script,
    }


def _generate_complete_script_package_with_ai(
    query_topic: str,
    category_meta: dict[str, Any],
    duration_mode: str,
    wiki_articles: list[dict[str, str]],
    seamless_loop: bool = True,
    editorial_angle_hint: str = "",
) -> Optional[dict[str, Any]]:
    """Genera el guion + mejor título + alternativas + ganchos usando el estilo real del canal del usuario."""
    wiki_context = "\n\n".join(
        f"FUENTE ({art['title']}):\n{art['extract'][:1200]}"
        for art in wiki_articles[:2]
    ) or "Usa únicamente hechos científicos, geográficos o históricos 100% comprobados sobre el tema."

    if duration_mode == "shorts":
        dur_spec = (
            "FORMATO SHORTS / REELS (60 a 78 segundos de voz -> ENTRE 155 Y 205 PALABRAS en total, "
            "distribuidas en 6 a 8 párrafos cortos y dinámicos de 1 a 2 oraciones cada uno)."
        )
        min_words, max_words = 125, 255
    elif duration_mode == "youtube_2_3m":
        dur_spec = (
            "FORMATO VIDEO CORTO DE YOUTUBE DE 2 A 3 MINUTOS (16:9 -> ENTRE 340 Y 450 PALABRAS en total, "
            "distribuidas en 9 a 12 párrafos fluidos y muy visuales)."
        )
        min_words, max_words = 280, 540
    elif duration_mode == "youtube_8_10m":
        dur_spec = (
            "FORMATO DOCUMENTAL LARGO DE YOUTUBE DE 8 A 10 MINUTOS (16:9 -> ENTRE 1200 Y 1480 PALABRAS en total, "
            "distribuidas en 18 a 24 párrafos ágiles con capítulos narrativos y ejemplos)."
        )
        min_words, max_words = 980, 1780
    else:
        dur_spec = (
            "FORMATO DOCUMENTAL DE YOUTUBE DE 4 A 6 MINUTOS (16:9 -> ENTRE 680 Y 880 PALABRAS en total, "
            "distribuidas en 13 a 16 párrafos ágiles con ejemplos y progresión narrativa)."
        )
        min_words, max_words = 560, 1080

    loop_instruction = (
        "- CIERRE CON FLUIDEZ / BUCLE SUAVE: Termina con una conclusión sorprendente y memorable que conecte de forma natural con la idea inicial (sin despedidas largas ni 'hola amigos')."
        if (duration_mode == "shorts" and seamless_loop)
        else "- CIERRE MEMORABLE: Termina con una reflexión sorprendente sobre lo que acabamos de descubrir y una pregunta breve y natural para comentarios."
    )

    system_prompt = _build_canal_system_prompt(loop_instruction, json_mode=True)

    angle_block = f"\n{editorial_angle_hint}" if (editorial_angle_hint or "").strip() else ""
    user_prompt = (
        f"Categoría: {category_meta['name']}\n"
        f"Guía de enfoque: {category_meta['focus_guide']}\n"
        f"Tema solicitado por el creador: {query_topic}\n"
        f"Extensión obligatoria: {dur_spec}{angle_block}\n\n"
        f"INFORMACIÓN DE RESPALDO:\n{wiki_context}\n\n"
        "Devuelve ÚNICAMENTE un objeto JSON válido con esta estructura exacta (todo en español natural y atractivo):\n"
        "{\n"
        '  "best_title": "Título viral corto, curioso y natural (máx 68 caracteres, sin puntos finales)",\n'
        '  "alternative_titles": ["Opción de título 2", "Opción de título 3", "Opción de título 4"],\n'
        '  "thumbnail_hook": "TEXTO CORTO 2-4 PALABRAS",\n'
        '  "pinned_comment": "Pregunta específica e interesante sobre este dato para fijar en comentarios 👇",\n'
        '  "hooks": [\n'
        '    {"id": "contrast", "type_name": "🔥 Contraste Sorprendente", "text": "Primera oración alternativa de contraste..."},\n'
        '    {"id": "question", "type_name": "❓ Pregunta Directa", "text": "Primera oración alternativa en forma de pregunta intrigante..."},\n'
        '    {"id": "scale", "type_name": "📊 Dato Impactante", "text": "Primera oración alternativa arrancando con la cifra o fenómeno más extremo..."}\n'
        "  ],\n"
        '  "script": "Texto completo del guion listo para locutar, sin encabezados ni asteriscos, separando cada párrafo con \\n\\n"\n'
        "}"
    )

    raw_resp = video_pipeline.generate_free_llm_text(
        user_prompt=user_prompt,
        system_prompt=system_prompt,
        json_mode=True,
        temperature=0.52,
        timeout_sec=40 if duration_mode != "shorts" else 32,
        max_output_tokens=4096,
    )
    parsed = _parse_json_dict(raw_resp)
    if not parsed:
        return None

    script_clean = _clean_script_text(str(parsed.get("script") or ""))
    wc = len(script_clean.split())
    if duration_mode != "shorts" and 150 <= wc < min_words:
        script_clean = _expand_script_if_short(script_clean, query_topic, category_meta, min_words, wiki_context)
        wc = len(script_clean.split())

    if wc < min_words and (duration_mode == "shorts" or wc < 220):
        return None

    # Si en modo Shorts se pasó ligeramente de palabras, recortar con elegancia por párrafos completos
    if duration_mode == "shorts" and wc > max_words:
        paras = [p.strip() for p in script_clean.split("\n\n") if p.strip()]
        kept: list[str] = []
        running = 0
        for p in paras:
            pw = len(p.split())
            if running + pw <= 225 or len(kept) < 5:
                kept.append(p)
                running += pw
            else:
                break
        if len(kept) >= 5:
            script_clean = "\n\n".join(kept)

    parsed["script"] = script_clean
    return parsed


def _build_verified_fallback_script(
    topic_title: str,
    category_key: str,
    duration_mode: str,
    wiki_articles: list[dict[str, str]],
) -> str:
    """Respaldo local basado en hechos reales extraídos de Wikipedia si todos los motores IA sin internet fallaran."""
    facts: list[str] = []
    for art in wiki_articles:
        for s in _extract_factual_sentences(art.get("extract", "")):
            if not any(s[:28].lower() in prev.lower() for prev in facts):
                facts.append(s)
            if len(facts) >= 12:
                break

    clean_subject = re.split(r"[:(—–]", topic_title)[0].strip()
    if not facts:
        return (
            f"A simple vista, {clean_subject} podría parecer un tema cotidiano, pero esconde mecanismos reales sorprendentes.\n\n"
            f"Cuando observamos de cerca cómo funciona {topic_title}, descubrimos detalles físicos y biológicos que pasan desapercibidos todos los días.\n\n"
            f"¿Ya conocías este dato o qué otro tema de México, historia o del cuerpo humano te gustaría ver ilustrado? Déjalo en los comentarios."
        )

    limit = (
        6 if duration_mode == "shorts"
        else (9 if duration_mode == "youtube_2_3m" else (16 if duration_mode == "youtube_8_10m" else 12))
    )
    chosen = facts[:limit]
    chosen.append("¿Ya conocías este dato real o qué otro tema te gustaría que expliquemos en el próximo video?")
    return _clean_script_text("\n\n".join(chosen))


def _build_clean_fallback_titles(topic_title: str, category_key: str, duration_mode: str) -> dict[str, Any]:
    """Construye títulos naturales y limpios cuando no vinieron en el JSON del LLM."""
    short_subj = re.split(r"[:(—–]", topic_title)[0].strip().rstrip(".")
    if len(short_subj) > 64:
        short_subj = short_subj[:61].rsplit(" ", 1)[0] + "…"

    if category_key == "cuerpo_humano":
        best = short_subj if short_subj.lower().startswith(("por qué", "cómo", "tu ")) else f"Lo que ocurre dentro de tu cuerpo: {short_subj}"
        thumb = "¡TU CUERPO VIVO! 🧬"
    elif category_key == "datos_mexico":
        best = short_subj if "méxico" in short_subj.lower() else f"{short_subj}: El rincón más sorprendente de México 🇲🇽"
        thumb = "SOLO EN MÉXICO 🇲🇽"
    elif category_key == "historia_mexico":
        best = f"{short_subj}: La historia real que pocos conocen en México"
        thumb = "HISTORIA REAL 🇲🇽"
    else:
        best = short_subj
        thumb = "¿LO SABÍAS? 🧠"

    alts = [
        f"¿Sabías esto? {short_subj}",
        f"La verdadera explicación detrás de {short_subj}",
        f"El dato real que casi nadie nota: {short_subj}",
    ]
    hooks = [
        {
            "id": "contrast",
            "type_name": "🔥 Contraste Directo",
            "text": f"A simple vista parece algo completamente normal… pero detrás de {short_subj} ocurre un fenómeno extraordinario.",
        },
        {
            "id": "question",
            "type_name": "❓ Pregunta Curiosa",
            "text": f"¿Alguna vez te has preguntado qué pasa realmente con {short_subj}?",
        },
    ]
    return {
        "best_title": best[:85],
        "alternative_titles": alts,
        "thumbnail_hook": thumb,
        "hooks": hooks,
    }


# ==============================================================================
# 4. FUNCIÓN PÚBLICA PRINCIPAL
# ==============================================================================

def search_and_generate_youtube_script(
    category: str = "datos_mexico",
    query: str = "",
    duration_mode: str = "shorts",
    seamless_loop: bool = True,
) -> dict[str, Any]:
    """Investiga en tiempo real el tema elegido y genera un guion ágil, verificado y listo para ilustrar."""
    resolved_cat = _LEGACY_CATEGORY_ALIASES.get(category, category)
    cat_key = resolved_cat if resolved_cat in YOUTUBE_SEARCH_CATEGORIES else "datos_mexico"
    cat_meta = YOUTUBE_SEARCH_CATEGORIES[cat_key]

    if duration_mode in ("shorts", "youtube_2_3m", "youtube_4_6m", "youtube_8_10m"):
        dur_mode = duration_mode
    else:
        dur_mode = "shorts"

    clean_query = (query or "").strip()
    if not clean_query:
        pool_cat = DEEP_TOPICS_POOL.get(cat_key, {})
        if dur_mode == "shorts":
            mode_pool = pool_cat.get("short_topics") or cat_meta["suggested_topics"]
        else:
            mode_pool = pool_cat.get("long_topics") or cat_meta["suggested_topics"]
        clean_query = random.choice(mode_pool)

    topic_fit = classify_topic_format_fit(clean_query, cat_key)
    depth_fit_note = ""
    editorial_angle_hint = ""
    if dur_mode == "shorts" and topic_fit == "long":
        depth_fit_note = (
            "💡 Este tema tiene mucho trasfondo (ideal para Video Largo). "
            "Para que brille en Short, el guion se enfocó en su ángulo más impactante."
        )
        editorial_angle_hint = (
            "ENFOQUE SHORT PARA TEMA PROFUNDO: NO intentes resumir siglos de historia en 60 segundos; "
            "elige UN solo dato o momento asombroso del tema y cuéntalo con máximo impacto."
        )
    elif dur_mode in ("youtube_4_6m", "youtube_8_10m") and topic_fit == "shorts":
        depth_fit_note = (
            "💡 Este tema suele ser puntual (ideal para Short). "
            "El guion se expandió automáticamente con ciencia, historia comparada y fenómenos relacionados para evitar relleno."
        )
        editorial_angle_hint = (
            "ENFOQUE LARGO PARA TEMA PUNTUAL: Para sostener un video largo sin relleno, conecta este fenómeno "
            "con su historia científica, casos extremos comparables y mecanismos hermanos relacionados."
        )

    is_longform = dur_mode in ("youtube_4_6m", "youtube_8_10m")

    # 1. Investigación real en Wikipedia ES + suplemento en Wikipedia EN si hace falta más detalle
    wiki_articles = _fetch_wikipedia_articles(clean_query, lang="es", max_articles=4 if is_longform else 3)
    total_es_chars = sum(len(a.get("extract", "")) for a in wiki_articles)
    min_wiki_chars = 2400 if is_longform else 900
    if total_es_chars < min_wiki_chars:
        en_articles = _fetch_wikipedia_articles(clean_query, lang="en", max_articles=2)
        wiki_articles.extend(en_articles)

    # 2. Generar guion + títulos + ganchos con la cadena triple de IA (2 etapas para videos largos)
    if is_longform:
        ai_pkg = _generate_longform_script_package_with_ai(
            query_topic=clean_query,
            category_meta=cat_meta,
            duration_mode=dur_mode,
            wiki_articles=wiki_articles,
            editorial_angle_hint=editorial_angle_hint,
        )
        if not ai_pkg:
            ai_pkg = _generate_complete_script_package_with_ai(
                query_topic=clean_query,
                category_meta=cat_meta,
                duration_mode=dur_mode,
                wiki_articles=wiki_articles,
                seamless_loop=seamless_loop,
                editorial_angle_hint=editorial_angle_hint,
            )
    else:
        ai_pkg = _generate_complete_script_package_with_ai(
            query_topic=clean_query,
            category_meta=cat_meta,
            duration_mode=dur_mode,
            wiki_articles=wiki_articles,
            seamless_loop=seamless_loop,
            editorial_angle_hint=editorial_angle_hint,
        )

    fallback_titles = _build_clean_fallback_titles(clean_query, cat_key, dur_mode)
    if ai_pkg and ai_pkg.get("script"):
        script_text = ai_pkg["script"]
        best_title = str(ai_pkg.get("best_title") or fallback_titles["best_title"]).strip()
        alt_titles = [str(t).strip() for t in (ai_pkg.get("alternative_titles") or []) if str(t).strip()] or fallback_titles["alternative_titles"]
        thumb_hook = str(ai_pkg.get("thumbnail_hook") or fallback_titles["thumbnail_hook"]).strip()
        hooks_list = ai_pkg.get("hooks") if isinstance(ai_pkg.get("hooks"), list) and ai_pkg.get("hooks") else fallback_titles["hooks"]
        pinned_comment = str(ai_pkg.get("pinned_comment") or "").strip()
    else:
        script_text = _build_verified_fallback_script(clean_query, cat_key, dur_mode, wiki_articles)
        best_title = fallback_titles["best_title"]
        alt_titles = fallback_titles["alternative_titles"]
        thumb_hook = fallback_titles["thumbnail_hook"]
        hooks_list = fallback_titles["hooks"]
        pinned_comment = ""

    # 3. Normalización tipográfica suave (sin alterar tildes verbales/sustantivos que el LLM ya escribió correctamente)
    script_text = re.sub(r"[ \t]+", " ", script_text).strip()

    # 4. Métricas reales de duración (~145 palabras por minuto con cadencia ágil)
    words = script_text.split()
    word_count = len(words)
    est_seconds = max(15, int(round((word_count / 145.0) * 60.0)))
    mins = est_seconds // 60
    secs = est_seconds % 60
    duration_label = (
        f"{est_seconds} seg aprox. ({word_count} palabras)"
        if dur_mode == "shorts"
        else f"{mins}:{secs:02d} min aprox. ({word_count} palabras)"
    )

    hashtags = list(cat_meta.get("default_hashtags", ["#Curiosidades", "#SabiasQue"]))
    if dur_mode == "shorts" and "#Shorts" not in hashtags:
        hashtags.append("#Shorts")

    if not pinned_comment:
        short_name = re.split(r"[:(—–]", clean_query)[0].strip()
        pinned_comment = f"📌 ¿Ya conocías este dato sobre {short_name} o qué otro tema de México o del cuerpo humano quieres que ilustremos en el siguiente video? Los leo 👇"

    seo_description = (
        f"{best_title}\n\n"
        f"{script_text.splitlines()[0] if script_text else clean_query}\n\n"
        f"{' '.join(hashtags)}"
    )

    sources = [{"title": f"{a['title']} (Wikipedia)", "url": a["url"]} for a in wiki_articles]

    is_short = dur_mode == "shorts"
    return {
        "category": cat_key,
        "category_name": cat_meta["name"],
        "query_used": clean_query,
        "topic_title": best_title,
        "duration_mode": dur_mode,
        "seamless_loop": bool(seamless_loop and is_short),
        "aspect_ratio": "9:16" if is_short else "16:9",
        "best_title": best_title,
        "alternative_titles": alt_titles[:4],
        "thumbnail_hook": thumb_hook,
        "hashtags": hashtags,
        "pinned_comment": pinned_comment,
        "seo_description": seo_description,
        "hooks": hooks_list,
        "chapters": (ai_pkg.get("chapters") or []) if ai_pkg else [],
        "topic_format_fit": topic_fit,
        "depth_fit_note": depth_fit_note,
        "script": script_text,
        "word_count": word_count,
        "estimated_duration_sec": est_seconds,
        "estimated_duration_label": duration_label,
        "sources": sources,
        "recommended_settings": {
            "aspect_ratio": "9:16" if is_short else "16:9",
            "scene_mode": "paragraph" if dur_mode in ("youtube_4_6m", "youtube_8_10m") else "sentence",
            "visual_style": cat_meta["recommended_visual_style"],
            "bg_music": cat_meta["recommended_bg_music"],
            "style_prompt": cat_meta["recommended_style_prompt"],
        },
    }
