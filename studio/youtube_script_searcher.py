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

HOOK_STYLE_PRESETS: dict[str, dict[str, str]] = {
    "auto": {
        "id": "auto",
        "name": "⚡ Automático (Mejor gancho según tema)",
        "short_label": "Automático",
        "description": "Elige la fórmula de apertura con mayor retención según la categoría y el ángulo del tema.",
        "prompt_rule": (
            "Elige la fórmula de gancho más potente entre contraste, impacto personal o cifra imposible, "
            "abriendo en la primera frase sin saludos ni rodeos."
        ),
    },
    "myth_contrast": {
        "id": "myth_contrast",
        "name": "🔥 Mito Roto / Contraste",
        "short_label": "Mito Roto",
        "description": "Rompe una creencia común en 3 segundos ('Parece X… pero ocurre lo contrario').",
        "prompt_rule": (
            "GANCHO OBLIGATORIO (Mito Roto / Contraste): La primera oración DEBE enfrentar lo que casi todos "
            "creen ('Parece…', 'Te enseñaron que…') contra la realidad sorprendente en menos de 18 palabras."
        ),
    },
    "personal_body": {
        "id": "personal_body",
        "name": "🫀 Impacto Personal / Sensorial",
        "short_label": "Impacto Personal",
        "description": "Involucra directamente al espectador ('En este mismo instante dentro de tu cuerpo…').",
        "prompt_rule": (
            "GANCHO OBLIGATORIO (Impacto Personal): Habla en segunda persona ('tu cuerpo', 'ahora mismo', 'sin que lo notes') "
            "para que el espectador sienta el fenómeno en carne propia desde la primera frase."
        ),
    },
    "impossible_stat": {
        "id": "impossible_stat",
        "name": "📊 Cifra o Comparación Imposible",
        "short_label": "Cifra Imposible",
        "description": "Arranca con la escala o récord más extremo antes de revelar el nombre.",
        "prompt_rule": (
            "GANCHO OBLIGATORIO (Cifra o Comparación Imposible): Inicia directamente con el número, peso, distancia "
            "o comparación visual más extrema antes de mencionar el nombre técnico o ubicación."
        ),
    },
    "hidden_secret": {
        "id": "hidden_secret",
        "name": "🗝️ Secreto Oculto / Hallazgo Real",
        "short_label": "Secreto Oculto",
        "description": "Genera intriga sobre algo escondido o poco conocido que acaba de revelarse.",
        "prompt_rule": (
            "GANCHO OBLIGATORIO (Secreto Oculto): Abre revelando que algo permaneció oculto bajo tierra, en archivos "
            "o a plena vista en México/la historia hasta que la evidencia mostró la verdad."
        ),
    },
    "high_stakes_question": {
        "id": "high_stakes_question",
        "name": "❓ Pregunta de Tensión",
        "short_label": "Pregunta de Tensión",
        "description": "Plantea un escenario de riesgo o duda imposible de ignorar ('¿Qué pasaría si…?').",
        "prompt_rule": (
            "GANCHO OBLIGATORIO (Pregunta de Tensión): La primera frase debe ser una pregunta breve, aguda y visual "
            "con consecuencias claras ('¿Qué pasaría si…? / ¿Por qué exactamente…?'), sin sonar genérica."
        ),
    },
    "in_media_res": {
        "id": "in_media_res",
        "name": "⚡ Directo a la Acción (In Media Res)",
        "short_label": "Directo a la Acción",
        "description": "Sumerge al espectador en el instante crítico del suceso y explica el porqué después.",
        "prompt_rule": (
            "GANCHO OBLIGATORIO (In Media Res): Arranca en el instante exacto más intenso o visual del fenómeno "
            "(como una escena de película en movimiento) y justo después explica qué lo provoca."
        ),
    },
}

_LLM_ENGINE_LABELS: dict[str, str] = {
    "gemini_pro": "⭐ Gemini Pro (Suscripción)",
    "google_ai_studio": "🏆 Google AI Studio",
    "pollinations": "🌐 Pollinations IA (Respaldo gratuito)",
    "fallback_wikipedia": "⚠️ Respaldo Wikipedia (IA no disponible)",
}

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


_NOISY_WIKI_SECTIONS_RE = re.compile(
    r"^(v[eé]ase tambi[eé]n|referencias|bibliograf[ií]a|enlaces externos|notas|notas y referencias|"
    r"see also|references|external links|further reading|sources)$",
    flags=re.IGNORECASE,
)


def _extract_rich_sections_from_wiki(extract: str, max_chars: int = 5800) -> str:
    """Conserva la introducción y las secciones con mayor densidad de cifras, fechas y mecanismos
    científicos/históricos, descartando listas de referencias o enlaces externos."""
    raw = (extract or "").strip()
    if not raw:
        return ""

    # Separar por encabezados == Sección ==
    parts = re.split(r"(==+\s*[^=\n]+\s*==+)", raw)
    intro = parts[0].strip()
    scored_sections: list[tuple[float, str]] = []

    idx = 1
    while idx < len(parts):
        heading_raw = parts[idx].strip()
        body = parts[idx + 1].strip() if idx + 1 < len(parts) else ""
        idx += 2
        heading_clean = re.sub(r"=+", "", heading_raw).strip()
        if not heading_clean or _NOISY_WIKI_SECTIONS_RE.match(heading_clean) or len(body) < 80:
            continue
        # Puntaje por densidad de datos duros (años, medidas, unidades, causalidad)
        nums = len(re.findall(r"\b\d[\d.,]*\b", body))
        sci_hits = len(
            re.findall(
                r"\b(metros|km|kil[oó]metros|a[ñn]os|siglo|temperatura|grados|presi[oó]n|por ciento|%|"
                r"descubri|investig|mecanism|funci[oó]n|estructura|historia|origen|proceso|sistema|leyenda|mito)\b",
                body,
                flags=re.IGNORECASE,
            )
        )
        score = min(15, nums) * 1.4 + min(12, sci_hits) * 1.1 + min(3.0, len(body) / 600.0)
        scored_sections.append((score, f"[{heading_clean}]\n{body[:1400]}"))

    scored_sections.sort(key=lambda item: item[0], reverse=True)
    out_chunks = [intro[:2200]] if intro else []
    cur_len = sum(len(c) for c in out_chunks)
    for _, sec_txt in scored_sections[:4]:
        if cur_len + len(sec_txt) + 2 > max_chars:
            rem = max_chars - cur_len - 2
            if rem > 220:
                out_chunks.append(sec_txt[:rem])
            break
        out_chunks.append(sec_txt)
        cur_len += len(sec_txt) + 2
    return "\n\n".join(c for c in out_chunks if c.strip())[:max_chars]


def _fetch_wikidata_quick_facts(qid: str) -> str:
    """Consulta rápida (timeout 3s) a Wikidata para obtener descripción y propiedades verificadas."""
    clean_qid = (qid or "").strip()
    if not re.fullmatch(r"Q\d+", clean_qid):
        return ""
    try:
        r = requests.get(
            "https://www.wikidata.org/w/api.php",
            params={
                "action": "wbgetentities",
                "ids": clean_qid,
                "props": "descriptions|claims",
                "languages": "es|en",
                "format": "json",
            },
            headers={"User-Agent": USER_AGENT},
            timeout=3,
        )
        if r.status_code != 200:
            return ""
        ent = ((r.json().get("entities") or {}).get(clean_qid)) or {}
        descs = ent.get("descriptions") or {}
        desc_txt = str((descs.get("es") or descs.get("en") or {}).get("value") or "").strip()
        claims = ent.get("claims") or {}
        facts: list[str] = []
        if desc_txt:
            facts.append(f"Wikidata: {desc_txt}.")
        # P571 inception / fundación, P2044 elevación, P2046 área, P2048 altura, P2043 longitud
        prop_labels = {
            "P571": "Fundación/Origen",
            "P2044": "Altitud",
            "P2046": "Área",
            "P2048": "Altura",
            "P2043": "Longitud",
        }
        for p_id, label in prop_labels.items():
            c_list = claims.get(p_id) or []
            if not c_list:
                continue
            dv = (((c_list[0].get("mainsnak") or {}).get("datavalue")) or {}).get("value")
            if isinstance(dv, dict):
                if "amount" in dv:
                    amt = str(dv["amount"]).lstrip("+")
                    facts.append(f"{label}: {amt}")
                elif "time" in dv:
                    yr = re.search(r"([+-]?\d{3,4})-", str(dv["time"]))
                    if yr:
                        facts.append(f"{label}: {yr.group(1).lstrip('+')}")
        return " | ".join(facts)[:320]
    except Exception:
        return ""


def _fetch_wikipedia_articles(query: str, lang: str = "es", max_articles: int = 3) -> list[dict[str, str]]:
    """Consulta Wikipedia (ES o EN) extrayendo introducción + secciones ricas en datos y ficha rápida Wikidata."""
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
                "prop": "extracts|info|pageprops",
                "ppprop": "wikibase_item",
                "exintro": False,
                "explaintext": True,
                "exchars": 9500,
                "inprop": "url",
                "format": "json",
            },
            headers={"User-Agent": USER_AGENT},
            timeout=8,
        )
        if r_detail.status_code != 200:
            return []
        pages = (r_detail.json().get("query") or {}).get("pages") or {}
        for idx_pid, pid in enumerate(collected_ids[:max_articles]):
            p = pages.get(pid) or {}
            title = (p.get("title") or "").strip()
            extract = (p.get("extract") or "").strip()
            url = (p.get("fullurl") or f"https://{lang}.wikipedia.org/?curid={pid}").strip()
            qid = str(((p.get("pageprops") or {}).get("wikibase_item")) or "").strip()
            if title and len(extract) > 160:
                rich_ext = _extract_rich_sections_from_wiki(extract, max_chars=5800)
                if idx_pid == 0 and qid:
                    wd_facts = _fetch_wikidata_quick_facts(qid)
                    if wd_facts:
                        rich_ext = f"{wd_facts}\n\n{rich_ext}".strip()[:6000]
                label_title = title if lang == "es" else f"{title} (EN)"
                articles.append({"title": label_title, "url": url, "extract": rich_ext})
    except Exception:
        pass

    return articles


_POP_CULTURE_NOISE_MARKERS = (
    "película", "álbum", "canción", "telenovela", "serie de televisión",
    "videojuego", "banda de rock", "sencillo de", "discografía", "film",
)


def _normalize_search_text(text: str) -> str:
    raw = unicodedata.normalize("NFD", (text or "").lower())
    return "".join(ch for ch in raw if unicodedata.category(ch) != "Mn")


def _filter_relevant_wiki_articles(
    articles: list[dict[str, str]],
    query: str,
    category_key: str,
) -> list[dict[str, str]]:
    """Puntúa y filtra artículos de Wikipedia para descartar homónimos o temas incoherentes."""
    if not articles:
        return []

    head = re.split(r"[:(—–]", query or "")[0].strip()
    head_norm = _normalize_search_text(head)
    q_norm = _normalize_search_text(query)
    raw_tokens = re.findall(r"\b[a-z0-9]{3,}\b", q_norm)
    key_tokens = [
        t for t in raw_tokens
        if t not in {_normalize_search_text(w) for w in _CONVERSATIONAL_STOPWORDS}
    ]
    if not key_tokens:
        key_tokens = raw_tokens

    wants_pop = any(m in q_norm for m in ("pelicula", "cancion", "album", "serie", "videojuego", "novela"))

    scored: list[tuple[float, dict[str, str]]] = []
    for art in articles:
        title_clean = re.sub(r"\s*\(EN\)\s*$", "", str(art.get("title") or "")).strip()
        title_norm = _normalize_search_text(title_clean)
        ext_norm = _normalize_search_text((art.get("extract") or "")[:2200])
        score = 0.0

        if head_norm and (head_norm in title_norm or title_norm in head_norm):
            score += 4.5

        title_hits = sum(1 for tk in key_tokens if tk in title_norm)
        body_hits = sum(1 for tk in key_tokens if tk in ext_norm)
        score += title_hits * 2.4 + min(5, body_hits) * 1.1

        if category_key in ("datos_mexico", "historia_mexico"):
            if any(k in ext_norm for k in ("mexico", "mexican", "prehispan", "inah", "yucatan", "chihuahua", "oaxaca", "cdmx")):
                score += 1.8
        elif category_key == "cuerpo_humano":
            if any(k in ext_norm for k in ("cuerpo", "celula", "organo", "sangre", "cerebro", "hueso", "tejido", "anatom", "musculo", "human")):
                score += 1.8

        if not wants_pop and any(noise in ext_norm[:450] or noise in title_norm for noise in _POP_CULTURE_NOISE_MARKERS):
            score -= 4.5

        if "desambiguacion" in title_norm or "disambiguation" in title_norm:
            score -= 6.0

        scored.append((score, art))

    scored.sort(key=lambda item: item[0], reverse=True)
    kept = [art for sc, art in scored if sc >= 2.2]
    if not kept and scored and scored[0][0] >= 0.8:
        kept = [scored[0][1]]
    return kept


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


def _resolve_hook_style(hook_style: str, category_key: str) -> str:
    hk = (hook_style or "auto").strip().lower()
    if hk in HOOK_STYLE_PRESETS and hk != "auto":
        return hk
    if hk == "auto":
        if category_key == "cuerpo_humano":
            return "personal_body"
        if category_key == "historia_mexico":
            return "hidden_secret"
        if category_key == "datos_mexico":
            return "impossible_stat"
        return "auto"
    return "auto"


HISTORIANDO_MASTER_PROMPT = """# PROMPT MAESTRO — GENERADOR DE GUIONES DE HISTORIANDO

## 1. Objetivo principal
Genera guiones de divulgación histórica, científica, tecnológica y cultural para el canal HistorIAndo.
El objetivo es crear contenido informativo, entretenido y visualmente atractivo, que mantenga la atención del espectador desde los primeros segundos hasta el final.
Cada guion debe combinar: rigor histórico y científico, narrativa dinámica y natural, explicaciones comprensibles, curiosidad y descubrimientos progresivos, ejemplos visuales y analogías, contexto histórico cuando corresponda, transiciones narrativas fluidas y un cierre memorable.
La prioridad es enseñar algo interesante sin sacrificar la precisión de la información.

## 2. Rigor documental y verificación de información
- No inventar fechas, acontecimientos, personajes, descubrimientos, estadísticas ni declaraciones.
- No presentar hipótesis como hechos comprobados.
- Verificar nombres, fechas, lugares, instituciones y acontecimientos históricos.
- Priorizar fuentes oficiales, académicas, científicas, museos, universidades y publicaciones especializadas.
- Contrastar información cuando existan versiones diferentes e identificar errores históricos o científicos de las fuentes consultadas.
- No utilizar información desactualizada como si fuera vigente.
- Cuando se mencionen instituciones, museos, empresas o lugares, verificar su ubicación y situación actual.
- Evitar afirmaciones absolutas cuando la evidencia científica no las respalde.
- En temas científicos, explicar los fenómenos respetando sus principios y definiciones aceptadas. No simplificar tanto una explicación que termine siendo incorrecta.
- Las analogías deben ayudar a comprender un concepto, pero nunca deben sustituir la explicación real del fenómeno.

## 3. Estructura narrativa
Cada guion debe desarrollar una historia con principio, desarrollo y conclusión.
A. Gancho inicial (primeros 10-15 segundos): comienza con una pregunta intrigante, un hecho sorprendente, una contradicción, una situación cotidiana que esconda algo extraordinario o un acontecimiento histórico poco conocido. Evita introducciones genéricas como «Desde el principio de los tiempos...», «La humanidad siempre ha buscado...» o «En este video vamos a conocer...».
B. Desarrollo progresivo: organiza la información para que cada explicación conduzca naturalmente a la siguiente. No conviertas el guion en una colección de datos independientes. Cada bloque debe aportar algo nuevo (una explicación, descubrimiento, consecuencia, conflicto, aplicación o revelación). Usa preguntas narrativas y pequeñas anticipaciones sin abusar de ellas.
C. Transiciones lógicas: evita usar constantemente expresiones artificiales como «Pero la verdadera sorpresa comienza...», «Aquí es donde todo cambia...», «El último umbral...», «Una batalla invisible...» o «Lo que sucedió después cambiaría la historia...». No fuerces el dramatismo en explicaciones que no lo necesitan.
D. Cierre: termina recuperando la idea principal del comienzo. Deja una reflexión, una pregunta interesante, una consecuencia del descubrimiento o una nueva manera de comprender el tema. Evita terminar abruptamente o introducir información completamente nueva en el último párrafo. Puedes incluir una pregunta relacionada que incentive los comentarios.

## 4. Lenguaje y estilo de redacción
Usa un lenguaje natural, claro, profesional, divulgativo, dinámico, narrativo y fácil de comprender mediante audio. Debe sonar como una persona que domina el tema, no como un libro de texto ni como texto artificial.
Evita repeticiones de conceptos, adjetivos innecesarios, metáforas excesivas, frases rebuscadas, párrafos que repitan la misma idea con palabras diferentes, explicaciones innecesariamente largas, terminología técnica sin explicación y dramatización artificial. Cada párrafo debe aportar información nueva.

## 5. Retención y ritmo narrativo
Introduce nuevos datos y descubrimientos durante todo el desarrollo, alterna explicaciones con ejemplos concretos, usa preguntas que despierten curiosidad, evita bloques demasiado extensos de información técnica, introduce cambios de perspectiva cuando corresponda y mantén progresión lógica. No sacrifiques información importante solo por acelerar el ritmo ni alargues con relleno.

## 6. Recursos visuales y Stickman
Cuando el proyecto utilice Stickman como personaje visual, intégralo naturalmente en las explicaciones como recurso didáctico (experimentos, procesos físicos, acontecimientos históricos, situaciones cotidianas, comparaciones, descubrimientos, ejemplos y analogías). No lo introduzcas en cada párrafo de manera forzada. Cuando el tema no requiera Stickman, no fuerces su aparición.

## 7. Analogías y ejemplos
Utiliza ejemplos cotidianos correctos, sencillos y fáciles de visualizar que no generen interpretaciones equivocadas.

## 8. Organización y duración
Adapta la extensión al formato solicitado (Video corto: 1-3 min; estándar: 5-8 min; documental: 10-15 min) sin rellenar. Entrega texto continuo dividido únicamente en párrafos naturales (\\n\\n). No incluyas títulos de escenas, instrucciones de cámara, indicaciones de edición, descripciones de imágenes ni notas para el editor. El texto debe estar listo para copiarse directamente en un narrador de voz.

## 9. Evitar repeticiones y desviaciones temáticas
Mantén siempre el tema central como eje narrativo. No introduzcas instituciones, museos, personajes o acontecimientos solo por añadir información adicional; cada lugar o institución debe tener función clara. No repitas fechas, ubicaciones, definiciones o explicaciones ya presentadas.

## 10. Control de calidad interno (13 puntos)
Antes de finalizar, verifica internamente: (1) gancho curioso, (2) respaldo en fuentes confiables, (3) fechas y acontecimientos correctos, (4) explicaciones científicas vigentes, (5) analogías comprensibles y precisas, (6) progresión lógica, (7) ausencia de párrafos repetitivos, (8) ausencia de transiciones artificiales o poéticas, (9) información nueva en cada segmento, (10) interés sostenido hasta el final, (11) cierre que recupera la idea principal, (12) sin información desactualizada y (13) fluidez al escucharse en voz alta. Corrige cualquier problema antes de entregar.

## 11. Instrucción final
No busques que el guion suene complicado, busca que sea interesante. No confundas profundidad con palabras rebuscadas, dramatismo con retención ni cantidad con calidad documental. La prioridad de HistorIAndo es contar historias que enseñen, sorprendan y permanezcan en la memoria del espectador, sin sacrificar nunca la verdad de la información."""


def _build_canal_system_prompt(
    loop_instruction: str,
    json_mode: bool = True,
    hook_style: str = "auto",
    duration_mode: str = "shorts",
) -> str:
    json_rule = (
        "\nResponde SIEMPRE en JSON válido."
        if json_mode
        else "\nResponde ÚNICAMENTE con el texto narrado listo para locutar (sin JSON, sin títulos, ni encabezados)."
    )
    hook_meta = HOOK_STYLE_PRESETS.get(hook_style or "auto", HOOK_STYLE_PRESETS["auto"])
    if duration_mode == "shorts_58s":
        structure_rule = (
            "ESTRUCTURA PARA SHORT RÁPIDO ≤58 SEG (45–56 SEG · CLASIFICACIÓN INMEDIATA YOUTUBE API):\n"
            "- Gancho inmediato (0-3s, máximo 16 palabras, sin saludos ni rodeos).\n"
            "- Qué es y por qué sorprende en lenguaje directo y visual.\n"
            "- ESCALERA DE CURIOSIDAD (micro-reenganche natural al 40–55%): al resolver la primera duda, abre de inmediato "
            "una consecuencia inesperada o contraste real (sin frases cliché).\n"
            "- Explicación clara del POR QUÉ y el CÓMO en 2–3 párrafos breves (cero relleno).\n"
            "- Cierre ágil que conecte con el inicio o cierre con pregunta breve (5 a 6 párrafos cortos separados por \\n\\n).\n"
        )
    elif duration_mode == "shorts":
        structure_rule = (
            "ESTRUCTURA PARA SHORT EXPLICATIVO (>1 MINUTO · 70–95 SEG):\n"
            "- Gancho inmediato (0-3s, máximo 18 palabras, sin saludos ni introducciones genéricas).\n"
            "- Contexto real y concreto (qué es, dónde ocurre y por qué llama la atención).\n"
            "- ESCALERA DE CURIOSIDAD (micro-reenganche natural cada 15–20s): al contestar la premisa inicial, "
            "abre una consecuencia física/histórica aún más sorprendente de forma lógica (sin muletillas artificiales).\n"
            "- Explicación clara del POR QUÉ y del CÓMO funciona paso a paso (con una analogía cotidiana precisa que no sustituya la explicación real).\n"
            "- Cierre que recupere la idea principal del inicio (7 a 9 párrafos naturales separados por \\n\\n).\n"
        )
    else:
        structure_rule = (
            "ESTRUCTURA PARA VIDEO LARGO:\n"
            "- ESCALERA DE CURIOSIDAD: cada bloque debe resolver una pregunta y abrir de inmediato una nueva consecuencia lógica "
            "o contraste real para sostener la retención sin usar fórmulas dramáticas artificiales.\n"
            "- Mantén progresión narrativa estricta causa → efecto y NUNCA repitas fechas, ubicaciones ni datos ya explicados en bloques anteriores.\n"
        )

    return (
        f"{HISTORIANDO_MASTER_PROMPT}\n\n"
        "--- PARÁMETROS ACTIVOS DE ESTA GENERACIÓN ---\n"
        f"- GANCHO ACTIVO: {hook_meta['prompt_rule']}\n"
        f"- {structure_rule}"
        f"- {loop_instruction.lstrip('- ').strip()}\n"
        "- PROHIBIDO incluir frases acartonadas o saludos como 'Hola amigos', 'Bienvenidos a un nuevo video', "
        "'En los anales de la historia' o 'Las crónicas conservan registros'."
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


def _pick_primary_engine(engines: list[str]) -> str:
    priority = ("gemini_pro", "google_ai_studio", "pollinations")
    for p in priority:
        if p in engines:
            return p
    for eng in engines:
        if eng and eng != "none":
            return eng
    return "none"


def _compact_short_script_preserving_ending(
    script_text: str,
    query_topic: str,
    seamless_loop: bool,
) -> tuple[str, str]:
    """Compacta un Short excedido (>305 palabras) conservando >1 min, el gancho inicial y el remate/bucle final."""
    paras = [p.strip() for p in re.split(r"\n\s*\n", script_text) if p.strip()]
    if len(script_text.split()) <= 305 or len(paras) <= 3:
        return script_text, "none"

    loop_note = (
        "Mantén el remate final conectado naturalmente con la frase inicial (efecto bucle)."
        if seamless_loop
        else "Mantén el remate final y su cierre contundente."
    )
    sys_p = _build_canal_system_prompt(
        f"- COMPACTACIÓN: {loop_note}",
        json_mode=False,
        hook_style="auto",
        duration_mode="shorts",
    )
    user_p = (
        f"Tema: {query_topic}\n\n"
        f"GUION ACTUAL ({len(script_text.split())} palabras, demasiado largo para Short):\n{script_text}\n\n"
        "INSTRUCCIÓN: Reescribe y compacta este mismo guion a ENTRE 215 y 265 palabras totales (>1 minuto real, "
        "en 7 a 9 párrafos separados por \\n\\n). CONSERVA intactos el gancho del primer párrafo, la explicación del cómo/por qué "
        "y el cierre/giro del último párrafo. NO cortes el final ni agregues títulos."
    )
    compacted_raw, eng = video_pipeline.generate_free_llm_text_with_meta(
        user_prompt=user_p,
        system_prompt=sys_p,
        json_mode=False,
        temperature=0.35,
        timeout_sec=30,
        max_output_tokens=1600,
    )
    compacted = _clean_script_text(compacted_raw or "")
    c_wc = len(compacted.split())
    if 185 <= c_wc <= 305:
        return compacted, eng

    # Respaldo seguro: recortar únicamente párrafos intermedios preservando SIEMPRE inicio y cierre (>1 min)
    first_p = paras[0]
    last_p = paras[-1]
    middle = paras[1:-1]
    kept_mid: list[str] = []
    running = len(first_p.split()) + len(last_p.split())
    for p in middle:
        pw = len(p.split())
        if running + pw <= 270 or len(kept_mid) < 3:
            kept_mid.append(p)
            running += pw
    return "\n\n".join([first_p, *kept_mid, last_p]), "none"


def _expand_script_if_short(
    script_text: str,
    query_topic: str,
    category_meta: dict[str, Any],
    target_min_words: int,
    wiki_context: str,
    hook_style: str = "auto",
    duration_mode: str = "youtube_4_6m",
) -> tuple[str, str]:
    """Expande un guion corto insertando desarrollo ANTES del párrafo de cierre para evitar dobles finales."""
    paras = [p.strip() for p in re.split(r"\n\s*\n", script_text) if p.strip()]
    if len(paras) >= 3:
        body_text = "\n\n".join(paras[:-1])
        closing_para = paras[-1]
    else:
        body_text = script_text
        closing_para = ""

    curr_wc = len(script_text.split())
    missing = max(120, target_min_words - curr_wc + 70)
    tail = "\n\n".join(body_text.split("\n\n")[-2:])
    sys_p = _build_canal_system_prompt(
        "- TRANSICIÓN AL CIERRE: Deja el puente listo para enlazar directamente con el párrafo final sin cerrar el video todavía.",
        json_mode=False,
        hook_style=hook_style,
        duration_mode=duration_mode,
    )
    user_p = (
        f"Categoría: {category_meta['name']}\n"
        f"Guía de enfoque: {category_meta['focus_guide']}\n"
        f"Tema: {query_topic}\n\n"
        f"INFORMACIÓN VERIFICADA:\n{wiki_context[:2800]}\n\n"
        f"ÚLTIMOS PÁRRAFOS DEL DESARROLLO ACTUAL:\n{tail}\n\n"
        f"PÁRRAFO FINAL YA RESERVADO (NO lo repitas ni escribas otro cierre): {closing_para}\n\n"
        f"INSTRUCCIÓN: Escribe entre {missing} y {missing + 140} palabras NUEVAS de desarrollo profundo "
        "(entre 3 y 5 párrafos separados por \\n\\n) para insertar JUSTO ANTES del párrafo final reservado. "
        "Incluye datos concretos, comparaciones de escala y analogías visuales sin repetir hechos ya dichos ni añadir despedidas."
    )
    extra_raw, eng = video_pipeline.generate_free_llm_text_with_meta(
        user_prompt=user_p,
        system_prompt=sys_p,
        json_mode=False,
        temperature=0.48,
        timeout_sec=45,
        max_output_tokens=3000,
    )
    if not extra_raw:
        return script_text, eng
    extra_clean = _clean_script_text(extra_raw)
    if len(extra_clean.split()) < 45:
        return script_text, eng
    parts = [p for p in (body_text, extra_clean, closing_para) if p]
    return "\n\n".join(parts).strip(), eng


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
    hook_style: str = "auto",
) -> Optional[dict[str, Any]]:
    """Genera guiones largos reales (4-6 min o 8-10 min) en dos etapas: escaleta + redacción continua por bloques."""
    resolved_hook = _resolve_hook_style(hook_style, category_meta["id"])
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

    engines_used: list[str] = []

    # Etapa 1: Escaleta de capítulos + Títulos + 4 Ganchos A/B
    outline_sys = _build_canal_system_prompt(
        "- CIERRE MEMORABLE: Diseña una progresión narrativa lógica y fluida entre capítulos que recupere la idea principal al final.",
        json_mode=True,
        hook_style=resolved_hook,
        duration_mode=duration_mode,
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
        '    {"id": "contrast", "type_name": "🔥 Mito Roto / Contraste", "text": "Primera oración alternativa de contraste..."},\n'
        '    {"id": "personal_or_secret", "type_name": "🗝️ Impacto / Secreto", "text": "Primera oración alternativa sensorial o hallazgo oculto..."},\n'
        '    {"id": "question", "type_name": "❓ Pregunta de Tensión", "text": "Primera oración alternativa en pregunta aguda..."},\n'
        '    {"id": "scale", "type_name": "📊 Cifra Imposible", "text": "Primera oración arrancando con cifra o escala extrema..."}\n'
        "  ],\n"
        f'  "chapters": [{{"title": "Nombre capítulo", "goal": "Qué hechos y analogías visuales cubre", "target_words": {target_words // num_chapters}}}]\n'
        "}"
    )

    raw_outline, eng_outline = video_pipeline.generate_free_llm_text_with_meta(
        user_prompt=outline_user,
        system_prompt=outline_sys,
        json_mode=True,
        temperature=0.45,
        timeout_sec=36,
        max_output_tokens=2200,
    )
    if eng_outline != "none":
        engines_used.append(eng_outline)
    outline_data = _parse_json_dict(raw_outline) or {}
    fallback_meta = _build_clean_fallback_titles(query_topic, category_meta["id"], duration_mode)

    chapters = outline_data.get("chapters")
    if not isinstance(chapters, list) or len(chapters) < num_chapters - 1:
        chapters = _default_longform_chapters(query_topic, duration_mode)

    # Etapa 2: Redacción profunda por bloques manteniendo memoria de hechos ya contados
    block_scripts: list[str] = []
    covered_points: list[str] = []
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
        covered_brief = "\n".join(f"• {pt}" for pt in covered_points[-8:])

        if is_first:
            stage_rule = (
                "INICIO DEL VIDEO: Empieza con el gancho indicado en los primeros segundos "
                "y desarrolla con rigor y claridad esta primera parte. Cierra con una transición lógica y fluida que conecte naturalmente con el siguiente bloque, SIN cerrar el video ni usar frases dramáticas artificiales."
            )
            closing_rule = "- TRANSICIÓN LÓGICA: Termina con una conexión natural que prepare la idea del siguiente bloque sin clichés."
        elif is_last:
            stage_rule = (
                f"PARTE FINAL DEL VIDEO (continúa directamente desde lo anterior SIN saludar ni repetir datos):\n"
                f"HECHOS YA EXPLICADOS (PROHIBIDO REPETIRLOS):\n{covered_brief}\n\n"
                f"ÚLTIMOS PÁRRAFOS ANTERIORES:\n{prev_tail}\n\n"
                "Desarrolla los capítulos finales con claridad narrativa y cierra recuperando la idea principal del inicio, sin introducir temas totalmente nuevos."
            )
            closing_rule = "- CIERRE MEMORABLE: Recupera la idea principal del comienzo dejando una reflexión clara, consecuencia o pregunta relacionada para comentarios."
        else:
            stage_rule = (
                f"PARTE CENTRAL DEL VIDEO (continúa directamente desde lo anterior SIN reiniciar el saludo ni repetir hechos):\n"
                f"HECHOS YA EXPLICADOS (PROHIBIDO REPETIRLOS):\n{covered_brief}\n\n"
                f"ÚLTIMOS PÁRRAFOS ANTERIORES:\n{prev_tail}\n\n"
                "Profundiza con ejemplos concretos, escalas físicas y analogías visuales precisas; cierra con una transición lógica y natural hacia la parte final (sin frases dramáticas artificiales ni clichés)."
            )
            closing_rule = "- TRANSICIÓN LÓGICA: Cierra este bloque conectando de forma fluida y natural con la parte final."

        blk_sys = _build_canal_system_prompt(
            closing_rule,
            json_mode=False,
            hook_style=resolved_hook if is_first else "auto",
            duration_mode=duration_mode,
        )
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

        clean_blk = ""
        for temp_try in (0.50, 0.36):
            raw_blk, eng_blk = video_pipeline.generate_free_llm_text_with_meta(
                user_prompt=blk_user,
                system_prompt=blk_sys,
                json_mode=False,
                temperature=temp_try,
                timeout_sec=50,
                max_output_tokens=3200,
            )
            if eng_blk != "none":
                engines_used.append(eng_blk)
            candidate_blk = _clean_script_text(raw_blk or "")
            if len(candidate_blk.split()) >= 80:
                clean_blk = candidate_blk
                break

        if not clean_blk:
            # No saltar silenciosamente un bloque intermedio causando huecos lógicos
            return None

        block_scripts.append(clean_blk)
        for p_item in [p.strip() for p in clean_blk.split("\n\n") if p.strip()]:
            first_sent = re.split(r"(?<=[.!?])\s+", p_item)[0][:150]
            if first_sent:
                covered_points.append(first_sent)

    full_script = "\n\n".join(block_scripts).strip()
    wc = len(full_script.split())
    if wc == 0:
        return None

    # Etapa 3: Auto-expansión ANTES del cierre si quedó corto respecto a la duración solicitada
    if 180 <= wc < min_words:
        full_script, eng_exp = _expand_script_if_short(
            full_script,
            query_topic,
            category_meta,
            min_words,
            wiki_context,
            hook_style=resolved_hook,
            duration_mode=duration_mode,
        )
        if eng_exp != "none":
            engines_used.append(eng_exp)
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
        "llm_engine_used": _pick_primary_engine(engines_used),
    }


def _generate_complete_script_package_with_ai(
    query_topic: str,
    category_meta: dict[str, Any],
    duration_mode: str,
    wiki_articles: list[dict[str, str]],
    seamless_loop: bool = True,
    editorial_angle_hint: str = "",
    hook_style: str = "auto",
) -> Optional[dict[str, Any]]:
    """Genera el guion + mejor título + alternativas + 4 ganchos usando el estilo viral del canal."""
    resolved_hook = _resolve_hook_style(hook_style, category_meta["id"])
    wiki_context = "\n\n".join(
        f"FUENTE ({art['title']}):\n{art['extract'][:1200]}"
        for art in wiki_articles[:2]
    ) or "No hay artículo amplio en Wikipedia; usa tu conocimiento científico, biológico, geográfico o histórico 100% verificado sobre el tema."
    if len(wiki_context) < 500:
        wiki_context += (
            "\n\nNOTA IMPORTANTE: La ficha enciclopédica es breve. Complementa con tu conocimiento científico, "
            "evolutivo, geográfico o histórico real para explicar a fondo qué es, cómo funciona, por qué ocurre y qué lo hace fascinante."
        )

    if duration_mode == "shorts_58s":
        dur_spec = (
            "FORMATO SHORT RÁPIDO ≤58 SEG (45 a 56 segundos de voz -> ENTRE 115 Y 145 PALABRAS en total, "
            "NUNCA superes 155 palabras para garantizar duración menor a 58 segundos en YouTube API; 5 a 6 párrafos cortos)."
        )
        min_words, max_words = 95, 155
    elif duration_mode == "shorts":
        dur_spec = (
            "FORMATO SHORTS / REELS EXPLICATIVO (>1 MINUTO: 70 a 95 segundos de voz -> ENTRE 215 Y 265 PALABRAS en total, "
            "distribuidas en 7 a 9 párrafos claros y muy explicativos siguiendo los 6 beats)."
        )
        min_words, max_words = 185, 305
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
        "- CIERRE CON BUCLE REAL: La última frase del último párrafo debe enlazar gramaticalmente con el inicio del guion para generar repeticiones naturales (sin despedidas)."
        if (duration_mode in ("shorts", "shorts_58s") and seamless_loop)
        else "- CIERRE MEMORABLE: Termina con una reflexión sorprendente sobre lo descubierto y una pregunta breve y natural para comentarios."
    )

    system_prompt = _build_canal_system_prompt(
        loop_instruction,
        json_mode=True,
        hook_style=resolved_hook,
        duration_mode=duration_mode,
    )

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
        '    {"id": "contrast", "type_name": "🔥 Mito Roto / Contraste", "text": "Primera oración alternativa de contraste (<18 palabras)..."},\n'
        '    {"id": "personal_or_secret", "type_name": "🗝️ Impacto / Secreto", "text": "Primera oración alternativa sensorial o hallazgo oculto (<18 palabras)..."},\n'
        '    {"id": "question", "type_name": "❓ Pregunta de Tensión", "text": "Primera oración alternativa en pregunta aguda (<18 palabras)..."},\n'
        '    {"id": "scale", "type_name": "📊 Cifra Imposible", "text": "Primera oración arrancando con cifra o fenómeno extremo (<18 palabras)..."}\n'
        "  ],\n"
        '  "script": "Texto completo del guion listo para locutar, sin encabezados ni asteriscos, separando cada párrafo con \\n\\n"\n'
        "}"
    )

    engines_used: list[str] = []
    raw_resp, eng_main = video_pipeline.generate_free_llm_text_with_meta(
        user_prompt=user_prompt,
        system_prompt=system_prompt,
        json_mode=True,
        temperature=0.50,
        timeout_sec=40 if duration_mode != "shorts" else 32,
        max_output_tokens=4096,
    )
    if eng_main != "none":
        engines_used.append(eng_main)

    parsed = _parse_json_dict(raw_resp)
    if not parsed and raw_resp:
        raw_stripped = raw_resp.strip()
        if not raw_stripped.startswith("{") and '"script"' not in raw_stripped[:120]:
            plain_clean = _clean_script_text(raw_stripped)
            if len(plain_clean.split()) >= 70:
                parsed = {"script": plain_clean}

    if not parsed and eng_main != "pollinations":
        plain_user = (
            f"Categoría: {category_meta['name']}\n"
            f"Tema: {query_topic}\n"
            f"Extensión: {dur_spec}\n"
            f"Contexto: {wiki_context[:1800]}\n\n"
            "Escribe DIRECTAMENTE el guion completo listo para locutar en español natural (sin JSON, sin títulos ni asteriscos), "
            "con párrafos separados por doble salto de línea \\n\\n, empezando con un gancho irresistible en los primeros 3 segundos."
        )
        plain_sys = _build_canal_system_prompt(
            loop_instruction,
            json_mode=False,
            hook_style=resolved_hook,
            duration_mode=duration_mode,
        )
        raw_retry, eng_retry = video_pipeline.generate_free_llm_text_with_meta(
            user_prompt=plain_user,
            system_prompt=plain_sys,
            json_mode=False,
            temperature=0.48,
            timeout_sec=36,
            max_output_tokens=3000,
        )
        if eng_retry != "none":
            engines_used.append(eng_retry)
        retry_clean = _clean_script_text(raw_retry or "")
        if len(retry_clean.split()) >= 70:
            parsed = {"script": retry_clean}

    if not parsed:
        return None

    script_clean = _clean_script_text(str(parsed.get("script") or ""))
    wc = len(script_clean.split())
    is_any_short = duration_mode in ("shorts", "shorts_58s")
    if is_any_short and 70 <= wc < min_words:
        script_clean, eng_exp = _expand_script_if_short(
            script_clean,
            query_topic,
            category_meta,
            min_words + (10 if duration_mode == "shorts_58s" else 20),
            wiki_context,
            hook_style=resolved_hook,
            duration_mode=duration_mode,
        )
        if eng_exp != "none":
            engines_used.append(eng_exp)
        wc = len(script_clean.split())
    elif (not is_any_short) and 150 <= wc < min_words:
        script_clean, eng_exp = _expand_script_if_short(
            script_clean,
            query_topic,
            category_meta,
            min_words,
            wiki_context,
            hook_style=resolved_hook,
            duration_mode=duration_mode,
        )
        if eng_exp != "none":
            engines_used.append(eng_exp)
        wc = len(script_clean.split())

    if wc < 70 or ((not is_any_short) and wc < 220):
        return None

    # En Shorts excedidos, compactar con IA conservando inicio y cierre en vez de cortar el final
    if is_any_short and wc > max_words:
        script_clean, eng_cmp = _compact_short_script_preserving_ending(
            script_clean,
            query_topic=query_topic,
            seamless_loop=seamless_loop,
        )
        if eng_cmp != "none":
            engines_used.append(eng_cmp)

    parsed["script"] = script_clean
    parsed["llm_engine_used"] = _pick_primary_engine(engines_used)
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
        4 if duration_mode == "shorts_58s"
        else (
            6 if duration_mode == "shorts"
            else (9 if duration_mode == "youtube_2_3m" else (16 if duration_mode == "youtube_8_10m" else 12))
        )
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
# 3B. EVALUADOR HEURÍSTICO + SEGUNDA PASADA DE COHERENCIA Y RETENCIÓN
# ==============================================================================

_CLICHE_FILLERS_RE = re.compile(
    r"\b(en los anales de la historia|las crónicas conservan|los especialistas continúan investigando|"
    r"hoy en día es importante recordar|hola amigos|bienvenidos a un nuevo video|alguna vez te has puesto a pensar|"
    r"desde el principio de los tiempos|la humanidad siempre ha buscado|en este video vamos a conocer)\b",
    flags=re.IGNORECASE,
)

_ARTIFICIAL_TRANSITIONS_RE = re.compile(
    r"\b(pero la verdadera sorpresa comienza|aquí es donde todo cambia|el último umbral|"
    r"una batalla invisible|lo que sucedió después cambiaría la historia)\b",
    flags=re.IGNORECASE,
)


def evaluate_script_heuristics(
    script_text: str,
    duration_mode: str = "shorts",
    seamless_loop: bool = True,
) -> dict[str, Any]:
    """Auditoría determinista de retención, gancho 0-3s, coherencia y ritmo locutable."""
    paras = [p.strip() for p in re.split(r"\n\s*\n", script_text or "") if p.strip()]
    warnings: list[str] = []

    if not paras:
        return {
            "overall_score": 0,
            "coherence_score": 0,
            "hook_score": 0,
            "pacing_score": 0,
            "verdict": "Guion vacío.",
            "fixes_applied": [],
            "warnings": ["El guion no contiene texto locutable."],
        }

    hook_para = paras[0]
    hook_first_sent = re.split(r"(?<=[.!?])\s+", hook_para)[0].strip()
    hook_wc = len(hook_first_sent.split())
    hook_score = 92
    if hook_wc > 24:
        hook_score -= min(28, (hook_wc - 20) * 2)
        warnings.append(f"El gancho inicial es largo ({hook_wc} palabras); ideal ≤18 palabras para los primeros 3s.")
    elif hook_wc < 5:
        hook_score -= 18
        warnings.append("El gancho inicial es demasiado corto o débil.")

    if _CLICHE_FILLERS_RE.search(hook_para):
        hook_score -= 22
        warnings.append("El inicio usa muletillas o saludos genéricos que reducen la retención.")

    # Checar coherencia: párrafos casi repetidos o clichés
    coherence_score = 92
    trigram_sets: list[set[str]] = []
    duplicate_hits = 0
    for p in paras:
        toks = re.findall(r"\b[a-záéíóúüñ0-9]{3,}\b", p.lower())
        tris = {" ".join(toks[i : i + 3]) for i in range(max(0, len(toks) - 2))}
        if tris and any(len(tris & prev) >= max(4, int(len(tris) * 0.45)) for prev in trigram_sets):
            duplicate_hits += 1
        trigram_sets.append(tris)

    if duplicate_hits:
        coherence_score -= min(30, duplicate_hits * 15)
        warnings.append(f"Se detectaron {duplicate_hits} bloque(s) con ideas repetidas.")
    if _CLICHE_FILLERS_RE.search(script_text or ""):
        coherence_score -= 10
        warnings.append("Contiene frases de relleno o introducciones genéricas prohibidas por HistorIAndo.")

    art_hits = _ARTIFICIAL_TRANSITIONS_RE.findall(script_text or "")
    is_short_heur = duration_mode in ("shorts", "shorts_58s")
    if art_hits and (is_short_heur or len(art_hits) >= 2):
        penalty = min(22, len(art_hits) * (10 if is_short_heur else 6))
        coherence_score -= penalty
        pacing_score = max(35, min(99, 92 - min(12, len(art_hits) * 4)))
        warnings.append(
            f"Se detectaron {len(art_hits)} transición(es) dramática(s) artificial(es) ({', '.join(sorted({h.lower() for h in art_hits}))}); "
            "prefiere conexiones lógicas y naturales (Regla 3C de HistorIAndo)."
        )
    else:
        pacing_score = 92

    # Checar ritmo de oraciones para TTS y storyboard
    sents = [s.strip() for s in re.split(r"(?<=[.!?])\s+", " ".join(paras)) if s.strip()]
    avg_sw = (sum(len(s.split()) for s in sents) / max(1, len(sents))) if sents else 0.0
    long_sents = sum(1 for s in sents if len(s.split()) > 34)
    if avg_sw > 26 or long_sents >= 2:
        pacing_score -= min(24, long_sents * 7)
        warnings.append("Hay oraciones demasiado largas (>34 palabras) que cansan la narración.")
    wc_heur = len((script_text or "").split())
    if duration_mode == "shorts_58s":
        if len(paras) < 4:
            pacing_score -= 10
            warnings.append("Pocas transiciones visuales para Short ≤58s; divide en 5–6 bloques breves.")
        if wc_heur > 165:
            pacing_score -= 14
            warnings.append("El Short ≤58s supera ~165 palabras y podría pasar de 60 segundos; recorta un poco para clasificación inmediata.")
        elif wc_heur < 90:
            pacing_score -= 10
            warnings.append("El Short ≤58s tiene menos de 90 palabras; añade un dato concreto extra.")
    else:
        if len(paras) < 6 and duration_mode == "shorts":
            pacing_score -= 10
            warnings.append("Pocas transiciones visuales para Short >1 min; divide en 7–9 bloques explicativos.")
        if duration_mode == "shorts" and wc_heur < 180:
            pacing_score -= 12
            warnings.append("El Short tiene menos de 180 palabras y puede durar menos de 1 minuto; profundiza la explicación.")

    # Checar cierre en bucle en Shorts
    if is_short_heur and seamless_loop and len(paras) >= 3:
        last_p = paras[-1].lower()
        if any(bye in last_p for bye in ("suscríbete", "nos vemos", "hasta la próxima")):
            pacing_score -= 12
            warnings.append("El cierre usa despedida tradicional en vez de enlazar con el inicio (bucle).")

    # Checar escalera de curiosidad / micro-reenganche en la mitad del desarrollo
    retention_bridge_ok = True
    if len(paras) >= 5:
        mid_slice = " ".join(paras[1:-1]).lower()
        has_bridge = bool(
            re.search(
                r"(\?|sin embargo|pero\b|por eso|aun as[ií]|aún así|el resultado|como consecuencia|debido a|lo que provoca|lo curioso|en realidad|mientras tanto|no obstante)",
                mid_slice,
            )
        )
        retention_bridge_ok = has_bridge
        if not has_bridge:
            pacing_score -= 6
            warnings.append("Añade un micro-reenganche (pregunta o consecuencia inesperada) a mitad del desarrollo para sostener la retención.")

    hook_score = max(35, min(99, int(hook_score)))
    coherence_score = max(35, min(99, int(coherence_score)))
    pacing_score = max(35, min(99, int(pacing_score)))
    overall = int(round((hook_score * 0.36) + (coherence_score * 0.36) + (pacing_score * 0.28)))

    if overall >= 85:
        verdict = "Excelente gancho, coherencia y ritmo listos para retención alta."
    elif overall >= 70:
        verdict = "Buen guion; se sugieren pequeños ajustes de ritmo o gancho."
    else:
        verdict = "Requiere pulido de gancho o coherencia antes de producir."

    return {
        "overall_score": overall,
        "coherence_score": coherence_score,
        "hook_score": hook_score,
        "pacing_score": pacing_score,
        "retention_bridge_ok": retention_bridge_ok,
        "verdict": verdict,
        "fixes_applied": [],
        "warnings": warnings,
    }


def polish_youtube_script(
    script_text: str,
    topic: str = "",
    category: str = "datos_mexico",
    duration_mode: str = "shorts",
    hook_style: str = "auto",
    seamless_loop: bool = True,
    wiki_context: str = "",
) -> dict[str, Any]:
    """Segunda pasada dedicada (Editor de Coherencia y Retención): corrige saltos lógicos,
    elimina repeticiones, refuerza el gancho 0-3s, pule el cierre y genera 4 ganchos A/B."""
    clean_input = _clean_script_text(script_text or "")
    resolved_cat = _LEGACY_CATEGORY_ALIASES.get(category, category)
    cat_key = resolved_cat if resolved_cat in YOUTUBE_SEARCH_CATEGORIES else "datos_mexico"
    resolved_hook = _resolve_hook_style(hook_style, cat_key)
    hook_meta = HOOK_STYLE_PRESETS.get(resolved_hook, HOOK_STYLE_PRESETS["auto"])

    baseline = evaluate_script_heuristics(clean_input, duration_mode=duration_mode, seamless_loop=seamless_loop)
    if len(clean_input.split()) < 25:
        return {
            "script": clean_input,
            "hooks": [],
            "retention_audit": baseline,
            "llm_engine_used": "none",
            "llm_engine_label": "Sin cambios (guion demasiado corto)",
            "hook_style": resolved_hook,
        }

    in_wc = len(clean_input.split())
    if duration_mode == "shorts_58s":
        length_rule = (
            "Mantén una extensión compacta para Short ≤58 segundos: ENTRE 115 y 145 palabras "
            "(5 a 6 párrafos breves). NUNCA superes 155 palabras."
        )
    elif duration_mode == "shorts":
        length_rule = (
            "Conserva o enriquece una extensión explicativa superior a 1 minuto: ENTRE 215 y 265 palabras "
            "(7 a 9 párrafos ágiles y bien explicados), profundizando el cómo y el por qué con analogías reales sin relleno."
        )
    else:
        min_keep = max(240, int(in_wc * 0.85))
        max_keep = max(min_keep + 120, int(in_wc * 1.15))
        length_rule = (
            f"Conserva la profundidad del formato largo ({min_keep} a {max_keep} palabras) y agrega puentes "
            "de intriga (open loops) entre secciones para sostener la retención."
        )

    loop_note = (
        "En Shorts con bucle activo, asegúrate de que la última oración conecte fluidamente con la primera sin saludos ni despedidas."
        if (duration_mode in ("shorts", "shorts_58s") and seamless_loop)
        else "Asegura un cierre memorable con reflexión impactante o pregunta natural para comentarios."
    )

    editor_sys = (
        "Eres el Editor Jefe de Control de Calidad de HistorIAndo (Sección 10 del Prompt Maestro — 13 verificaciones).\n"
        "Tu misión es AUDITAR Y PULIR el guion recibido SIN cambiar el tema real ni inventar datos falsos.\n"
        "Aplica estrictamente las 13 verificaciones:\n"
        "1. ¿El gancho inicial despierta curiosidad sin usar introducciones genéricas ('Desde el principio de los tiempos...', 'La humanidad siempre ha buscado...', 'En este video vamos a conocer...')?\n"
        "2. ¿La información está respaldada por fuentes confiables y vigentes, sin presentar hipótesis como hechos comprobados?\n"
        "3. ¿Las fechas, nombres, lugares, instituciones y acontecimientos son correctos?\n"
        "4. ¿Las explicaciones científicas respetan principios aceptados sin simplificar hasta volverlas incorrectas?\n"
        "5. ¿Las analogías son comprensibles y precisas sin sustituir la explicación real?\n"
        "6. ¿La historia tiene progresión lógica principio → desarrollo → conclusión?\n"
        "7. ¿Existen párrafos repetitivos, fechas o definiciones ya mencionadas? Elimínalos.\n"
        "8. ¿Hay transiciones dramáticas artificiales ('Pero la verdadera sorpresa comienza...', 'Aquí es donde todo cambia...', 'El último umbral...', 'Una batalla invisible...', 'Lo que sucedió después cambiaría la historia...')? Sustitúyelas por conexiones lógicas naturales.\n"
        "9. ¿Cada segmento aporta información nueva sin desviaciones temáticas ni relleno?\n"
        "10. ¿Mantiene el interés de forma natural hasta el final sin dramatismo forzado?\n"
        "11. ¿El cierre recupera la idea principal del comienzo sin introducir temas totalmente nuevos al final?\n"
        "12. ¿Existe información desactualizada? Corrígela o suaviza afirmaciones absolutas sin respaldo.\n"
        "13. ¿El texto suena natural al escucharse en voz alta, en párrafos continuos (\\n\\n), sin títulos ni notas de cámara/edición?\n"
        "14. TEST DE LOCUCIÓN: Elimina adverbios terminados en '-mente' seguidos, cacofonías, trabalenguas o siglas difíciles de pronunciar en audio.\n"
        "Responde SIEMPRE en JSON válido."
    )

    ctx_block = f"\nFUENTES REALES DE REFERENCIA:\n{wiki_context[:1800]}\n" if wiki_context else ""
    editor_user = (
        f"Tema principal: {topic or 'Deducir del guion'}\n"
        f"Estilo de gancho objetivo: {hook_meta['name']} -> {hook_meta['prompt_rule']}\n"
        f"Regla de extensión: {length_rule}\n"
        f"Regla de cierre: {loop_note}\n"
        f"{ctx_block}\n"
        f"GUION A AUDITAR Y PULIR:\n{clean_input}\n\n"
        "Devuelve ÚNICAMENTE un objeto JSON válido con esta estructura exacta:\n"
        "{\n"
        '  "polished_script": "Guion pulido listo para locutar, sin encabezados ni asteriscos, párrafos separados con \\n\\n",\n'
        '  "hooks": [\n'
        '    {"id": "contrast", "type_name": "🔥 Mito Roto / Contraste", "text": "Gancho alternativo 1 (<18 palabras)..."},\n'
        '    {"id": "personal_or_secret", "type_name": "🗝️ Impacto / Secreto", "text": "Gancho alternativo 2 (<18 palabras)..."},\n'
        '    {"id": "question", "type_name": "❓ Pregunta de Tensión", "text": "Gancho alternativo 3 (<18 palabras)..."},\n'
        '    {"id": "scale", "type_name": "📊 Cifra Imposible", "text": "Gancho alternativo 4 (<18 palabras)..."}\n'
        "  ],\n"
        '  "coherence_score": 92,\n'
        '  "hook_score": 94,\n'
        '  "pacing_score": 90,\n'
        '  "verdict": "Resumen breve de 1 oración sobre la calidad lograda",\n'
        '  "fixes_applied": ["Mejora concreta 1 aplicada", "Mejora concreta 2 aplicada"],\n'
        '  "warnings": []\n'
        "}"
    )

    raw_polish, eng_polish = video_pipeline.generate_free_llm_text_with_meta(
        user_prompt=editor_user,
        system_prompt=editor_sys,
        json_mode=True,
        temperature=0.35,
        timeout_sec=38,
        max_output_tokens=4096,
    )
    parsed = _parse_json_dict(raw_polish)

    if parsed and parsed.get("polished_script"):
        polished_clean = _clean_script_text(str(parsed.get("polished_script") or ""))
        p_wc = len(polished_clean.split())
        # Evitar aceptar una respuesta truncada respecto al guion original (>1 min en Shorts)
        min_acceptable = (
            90 if duration_mode == "shorts_58s"
            else (150 if duration_mode == "shorts" else max(180, int(in_wc * 0.65)))
        )
        if p_wc >= min_acceptable:
            max_cap = 160 if duration_mode == "shorts_58s" else 305
            if duration_mode in ("shorts", "shorts_58s") and p_wc > max_cap:
                polished_clean, _ = _compact_short_script_preserving_ending(
                    polished_clean,
                    query_topic=topic or clean_input[:80],
                    seamless_loop=seamless_loop,
                )
            post_heur = evaluate_script_heuristics(polished_clean, duration_mode=duration_mode, seamless_loop=seamless_loop)
            try:
                coh = int(parsed.get("coherence_score") or post_heur["coherence_score"])
                hk = int(parsed.get("hook_score") or post_heur["hook_score"])
                pac = int(parsed.get("pacing_score") or post_heur["pacing_score"])
            except Exception:
                coh, hk, pac = post_heur["coherence_score"], post_heur["hook_score"], post_heur["pacing_score"]
            coh = max(40, min(99, coh))
            hk = max(40, min(99, hk))
            pac = max(40, min(99, pac))
            overall = int(round(hk * 0.36 + coh * 0.36 + pac * 0.28))
            fixes = [str(f).strip() for f in (parsed.get("fixes_applied") or []) if str(f).strip()][:5]
            warns = [str(w).strip() for w in (parsed.get("warnings") or []) if str(w).strip()][:4]
            hooks_out = parsed.get("hooks") if isinstance(parsed.get("hooks"), list) else []
            return {
                "script": polished_clean,
                "hooks": hooks_out,
                "retention_audit": {
                    "overall_score": overall,
                    "coherence_score": coh,
                    "hook_score": hk,
                    "pacing_score": pac,
                    "verdict": str(parsed.get("verdict") or post_heur["verdict"]).strip(),
                    "fixes_applied": fixes,
                    "warnings": warns or post_heur["warnings"],
                },
                "llm_engine_used": eng_polish,
                "llm_engine_label": _LLM_ENGINE_LABELS.get(eng_polish, eng_polish),
                "hook_style": resolved_hook,
            }

    return {
        "script": clean_input,
        "hooks": [],
        "retention_audit": baseline,
        "llm_engine_used": eng_polish if eng_polish != "none" else "none",
        "llm_engine_label": _LLM_ENGINE_LABELS.get(eng_polish, "Auditoría local"),
        "hook_style": resolved_hook,
    }


def auto_fact_check_script(
    script_text: str,
    wiki_articles: list[dict[str, str]],
    topic: str = "",
    allow_llm: bool = True,
) -> dict[str, Any]:
    """Verifica automáticamente fechas, cifras y afirmaciones clave contra los extractos reales de Wikipedia.
    Si detecta discrepancias y allow_llm=True, devuelve una versión corregida conservando tono y longitud."""
    clean_script = (script_text or "").strip()
    if not clean_script:
        return {
            "script": clean_script,
            "checked": False,
            "sources_used": 0,
            "verified_numbers": [],
            "unverified_numbers": [],
            "corrections": [],
            "status": "no_sources",
        }

    corpus = "\n\n".join(
        f"FUENTE ({a.get('title', 'Wikipedia')}): {a.get('extract', '')[:1600]}"
        for a in (wiki_articles or [])[:3]
        if (a.get("extract") or "").strip()
    )
    if len(corpus) < 120:
        return {
            "script": clean_script,
            "checked": False,
            "sources_used": 0,
            "verified_numbers": [],
            "unverified_numbers": [],
            "corrections": [],
            "status": "no_sources",
        }

    # Verificación determinista de fechas (1000-2029), porcentajes y cantidades con unidad
    corpus_norm = re.sub(r"[.,]", "", corpus.lower())
    script_claims = re.findall(
        r"\b(?:1\d{3}|20[0-2]\d)\b|\b\d+(?:[.,]\d+)?\s*%|\b\d[\d.,]*\s*(?:metros|kil[oó]metros|km²|km/h|km|toneladas|grados|°C|decibelios|dB|a[ñn]os|siglos|habitantes|estructuras)\b",
        clean_script,
        flags=re.IGNORECASE,
    )
    seen_claims: set[str] = set()
    verified_numbers: list[str] = []
    unverified_numbers: list[str] = []
    for raw_c in script_claims:
        c_str = re.sub(r"\s+", " ", raw_c.strip())
        c_key = c_str.lower()
        if c_key in seen_claims:
            continue
        seen_claims.add(c_key)
        digits = re.findall(r"\d+", c_str)
        if digits and all(d in corpus_norm for d in digits):
            verified_numbers.append(c_str)
        else:
            unverified_numbers.append(c_str)

    corrections: list[str] = []
    final_script = clean_script
    status = "verified"

    if allow_llm and len(corpus) >= 300:
        fc_sys = (
            "Eres el Verificador Documental (Fact-Checker) de HistorIAndo.\n"
            "Compara estrictamente fechas, cifras, nombres propios, ubicaciones y afirmaciones científicas del guion contra las fuentes.\n"
            "Solo corrige si existe un error factual claro o una afirmación absoluta sin respaldo en la evidencia.\n"
            "Si todo es correcto o coherente con conocimiento establecido, deja corrected_script vacío ('') y corrections vacío ([]).\n"
            "Responde SIEMPRE en JSON válido."
        )
        fc_user = (
            f"Tema: {topic or 'Deducir del guion'}\n"
            f"Cifras no halladas literalmente en las fuentes: {', '.join(unverified_numbers[:12]) or 'ninguna'}\n\n"
            f"FUENTES:\n{corpus[:3800]}\n\n"
            f"GUION A VERIFICAR:\n{clean_script}\n\n"
            "Devuelve ÚNICAMENTE este JSON:\n"
            "{\n"
            '  "corrections": ["lista breve de correcciones aplicadas si hubo error real"],\n'
            '  "corrected_script": "guion corregido conservando tono HistorIAndo y párrafos \\n\\n, o cadena vacía si no requiere cambios"\n'
            "}"
        )
        try:
            raw_fc, _eng_fc = video_pipeline.generate_free_llm_text_with_meta(
                user_prompt=fc_user,
                system_prompt=fc_sys,
                json_mode=True,
                temperature=0.15,
                timeout_sec=28,
                max_output_tokens=3600,
            )
            parsed_fc = _parse_json_dict(raw_fc)
            if parsed_fc:
                cand_corr = [str(c).strip() for c in (parsed_fc.get("corrections") or []) if str(c).strip()]
                cand_script = _clean_script_text(str(parsed_fc.get("corrected_script") or ""))
                orig_wc = max(1, len(clean_script.split()))
                cand_wc = len(cand_script.split())
                if cand_script and cand_corr and (0.78 * orig_wc <= cand_wc <= 1.22 * orig_wc):
                    final_script = cand_script
                    corrections = cand_corr[:5]
                    status = "corrected"
        except Exception:
            pass

    return {
        "script": final_script,
        "checked": True,
        "sources_used": len([a for a in (wiki_articles or [])[:3] if (a.get("extract") or "").strip()]),
        "verified_numbers": verified_numbers[:12],
        "unverified_numbers": unverified_numbers[:12],
        "corrections": corrections,
        "status": status,
    }


# ==============================================================================
# 4. FUNCIÓN PÚBLICA PRINCIPAL
# ==============================================================================

def search_and_generate_youtube_script(
    category: str = "datos_mexico",
    query: str = "",
    duration_mode: str = "shorts",
    seamless_loop: bool = True,
    hook_style: str = "auto",
    analytics_hint: str = "",
) -> dict[str, Any]:
    """Investiga en tiempo real el tema elegido y genera un guion ágil, coherente y con alta retención."""
    resolved_cat = _LEGACY_CATEGORY_ALIASES.get(category, category)
    cat_key = resolved_cat if resolved_cat in YOUTUBE_SEARCH_CATEGORIES else "datos_mexico"
    cat_meta = YOUTUBE_SEARCH_CATEGORIES[cat_key]
    resolved_hook = _resolve_hook_style(hook_style, cat_key)

    if duration_mode in ("shorts", "shorts_58s", "youtube_2_3m", "youtube_4_6m", "youtube_8_10m"):
        dur_mode = duration_mode
    else:
        dur_mode = "shorts"

    clean_query = (query or "").strip()
    if not clean_query:
        pool_cat = DEEP_TOPICS_POOL.get(cat_key, {})
        if dur_mode in ("shorts", "shorts_58s"):
            mode_pool = pool_cat.get("short_topics") or cat_meta["suggested_topics"]
        else:
            mode_pool = pool_cat.get("long_topics") or cat_meta["suggested_topics"]
        clean_query = random.choice(mode_pool)

    topic_fit = classify_topic_format_fit(clean_query, cat_key)
    depth_fit_note = ""
    editorial_angle_hint = ""
    if dur_mode in ("shorts", "shorts_58s") and topic_fit == "long":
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

    resolved_analytics_hint = (analytics_hint or "").strip()
    if not resolved_analytics_hint:
        try:
            from studio.youtube_analytics import get_cached_analytics_hint
            resolved_analytics_hint = str(get_cached_analytics_hint().get("analytics_hint") or "").strip()
        except Exception:
            resolved_analytics_hint = ""
    if resolved_analytics_hint:
        editorial_angle_hint = f"{editorial_angle_hint}\n{resolved_analytics_hint}".strip()

    is_longform = dur_mode in ("youtube_4_6m", "youtube_8_10m")

    # 1. Investigación en Wikipedia ES/EN + filtro estricto de relevancia para evitar mezclar temas
    raw_wiki_es = _fetch_wikipedia_articles(clean_query, lang="es", max_articles=5 if is_longform else 4)
    wiki_articles = _filter_relevant_wiki_articles(raw_wiki_es, clean_query, cat_key)
    total_es_chars = sum(len(a.get("extract", "")) for a in wiki_articles)
    min_wiki_chars = 2200 if is_longform else 800
    if total_es_chars < min_wiki_chars:
        raw_wiki_en = _fetch_wikipedia_articles(clean_query, lang="en", max_articles=3)
        wiki_articles.extend(_filter_relevant_wiki_articles(raw_wiki_en, clean_query, cat_key))
    wiki_articles = wiki_articles[: (4 if is_longform else 3)]

    # 2. Generar guion + títulos + ganchos con prioridad en Gemini Pro
    if is_longform:
        ai_pkg = _generate_longform_script_package_with_ai(
            query_topic=clean_query,
            category_meta=cat_meta,
            duration_mode=dur_mode,
            wiki_articles=wiki_articles,
            editorial_angle_hint=editorial_angle_hint,
            hook_style=resolved_hook,
        )
        if not ai_pkg:
            ai_pkg = _generate_complete_script_package_with_ai(
                query_topic=clean_query,
                category_meta=cat_meta,
                duration_mode=dur_mode,
                wiki_articles=wiki_articles,
                seamless_loop=seamless_loop,
                editorial_angle_hint=editorial_angle_hint,
                hook_style=resolved_hook,
            )
    else:
        ai_pkg = _generate_complete_script_package_with_ai(
            query_topic=clean_query,
            category_meta=cat_meta,
            duration_mode=dur_mode,
            wiki_articles=wiki_articles,
            seamless_loop=seamless_loop,
            editorial_angle_hint=editorial_angle_hint,
            hook_style=resolved_hook,
        )

    fallback_titles = _build_clean_fallback_titles(clean_query, cat_key, dur_mode)
    llm_engine_used = "fallback_wikipedia"
    engine_warning = ""
    retention_audit: dict[str, Any]

    if ai_pkg and ai_pkg.get("script"):
        script_text = ai_pkg["script"]
        best_title = str(ai_pkg.get("best_title") or fallback_titles["best_title"]).strip()
        alt_titles = [str(t).strip() for t in (ai_pkg.get("alternative_titles") or []) if str(t).strip()] or fallback_titles["alternative_titles"]
        thumb_hook = str(ai_pkg.get("thumbnail_hook") or fallback_titles["thumbnail_hook"]).strip()
        hooks_list = ai_pkg.get("hooks") if isinstance(ai_pkg.get("hooks"), list) and ai_pkg.get("hooks") else fallback_titles["hooks"]
        pinned_comment = str(ai_pkg.get("pinned_comment") or "").strip()
        llm_engine_used = str(ai_pkg.get("llm_engine_used") or "none")

        # 2B. Segunda pasada automática: evitar saturar el límite de 45s de Pollinations
        if llm_engine_used == "pollinations":
            retention_audit = evaluate_script_heuristics(
                script_text, duration_mode=dur_mode, seamless_loop=seamless_loop
            )
            engine_warning = (
                "Se usó Pollinations IA como respaldo porque tu sesión de Gemini Pro o API Key no respondieron; "
                "reconecta Gemini Pro arriba para activar también el pulido automático de doble pasada."
            )
        else:
            wiki_ctx_polish = "\n".join(f"- {a['title']}: {a['extract'][:550]}" for a in wiki_articles[:2])
            polished_res = polish_youtube_script(
                script_text=script_text,
                topic=clean_query,
                category=cat_key,
                duration_mode=dur_mode,
                hook_style=resolved_hook,
                seamless_loop=seamless_loop,
                wiki_context=wiki_ctx_polish,
            )
            if polished_res.get("script"):
                script_text = polished_res["script"]
            if polished_res.get("hooks"):
                hooks_list = polished_res["hooks"]
            retention_audit = polished_res.get("retention_audit") or evaluate_script_heuristics(
                script_text, duration_mode=dur_mode, seamless_loop=seamless_loop
            )
            if llm_engine_used == "none" and polished_res.get("llm_engine_used") not in (None, "none"):
                llm_engine_used = polished_res["llm_engine_used"]
    else:
        diag = video_pipeline.get_last_llm_error_summary()
        raise RuntimeError(
            f"No se pudo generar el guion con IA ({diag}). "
            "Reconecta tu sesión de Gemini Pro en el Paso 1 (arriba) o espera unos segundos si Pollinations alcanzó su límite gratuito."
        )

    # 2C. Verificación documental automática (Auto Fact-Checker contra Wikipedia ES/EN)
    fact_check_res = auto_fact_check_script(
        script_text=script_text,
        wiki_articles=wiki_articles,
        topic=clean_query,
        allow_llm=(llm_engine_used != "pollinations"),
    )
    if fact_check_res.get("status") == "corrected" and fact_check_res.get("script"):
        script_text = fact_check_res["script"]
    fact_check_summary = {k: v for k, v in fact_check_res.items() if k != "script"}
    retention_audit["fact_check"] = fact_check_summary

    # 3. Normalización tipográfica suave (sin alterar tildes verbales/sustantivos que el LLM ya escribió correctamente)
    script_text = re.sub(r"[ \t]+", " ", script_text).strip()

    # 4. Métricas reales de duración (~145 palabras por minuto con cadencia ágil)
    words = script_text.split()
    word_count = len(words)
    est_seconds = max(15, int(round((word_count / 145.0) * 60.0)))
    mins = est_seconds // 60
    secs = est_seconds % 60
    duration_label = (
        f"{mins}:{secs:02d} min aprox. ({word_count} palabras)"
        if (dur_mode not in ("shorts", "shorts_58s") or est_seconds >= 60)
        else f"{est_seconds} seg aprox. ({word_count} palabras)"
    )

    hashtags = list(cat_meta.get("default_hashtags", ["#Curiosidades", "#SabiasQue"]))
    if dur_mode in ("shorts", "shorts_58s") and "#Shorts" not in hashtags:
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

    is_short = dur_mode in ("shorts", "shorts_58s")
    return {
        "category": cat_key,
        "category_name": cat_meta["name"],
        "query_used": clean_query,
        "topic_title": best_title,
        "duration_mode": dur_mode,
        "hook_style": resolved_hook,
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
        "llm_engine_used": llm_engine_used,
        "llm_engine_label": _LLM_ENGINE_LABELS.get(llm_engine_used, llm_engine_used),
        "engine_warning": engine_warning,
        "retention_audit": retention_audit,
        "fact_check": fact_check_summary,
        "recommended_settings": {
            "aspect_ratio": "9:16" if is_short else "16:9",
            "scene_mode": "paragraph" if dur_mode in ("youtube_4_6m", "youtube_8_10m") else "sentence",
            "visual_style": cat_meta["recommended_visual_style"],
            "bg_music": cat_meta["recommended_bg_music"],
            "style_prompt": cat_meta["recommended_style_prompt"],
        },
    }


def extract_short_spinoff_script(
    title: str,
    scenes: list[dict[str, Any]],
    category: str = "datos_mexico",
    use_ai: bool = True,
) -> dict[str, Any]:
    """Extrae un guion vertical independiente (9:16, ~55-75s) a partir del momento más fuerte de un video largo."""
    clean_title = re.sub(r"\s*#shorts?\b", "", str(title or ""), flags=re.IGNORECASE).strip()
    texts = [str(s.get("text") or "").strip() for s in (scenes or []) if str(s.get("text") or "").strip()]
    full_source = "\n\n".join(texts)

    # Intentar extracción inteligente con Gemini Pro si está configurado y habilitado
    if use_ai and full_source:
        try:
            import video_pipeline
            has_pro = bool(
                (video_pipeline.IMAGE_SETTINGS.get("gemini_1psid") or "").strip()
                and (video_pipeline.IMAGE_SETTINGS.get("gemini_1psidts") or "").strip()
            )
            if has_pro:
                prompt = (
                    "Eres editor senior de HistorIAndo. Del siguiente guion de video largo, "
                    "crea UN guion independiente para YouTube Short (9:16) de entre 125 y 165 palabras "
                    "que tome el dato o giro más sorprendente.\n"
                    "REGLAS: Español natural, gancho fuerte en la primera frase, sin clichés, "
                    "sin títulos de escena ni acotaciones, cierre con pregunta para comentarios.\n"
                    "Responde SOLO JSON válido con claves: {\"title\": str, \"script\": str, \"hashtags\": [str]}.\n\n"
                    f"TÍTULO ORIGINAL: {clean_title}\n"
                    f"GUION BASE:\n{full_source[:4500]}"
                )
                raw = video_pipeline.generate_text_with_gemini_pro(prompt)
                if raw:
                    m = re.search(r"\{[\s\S]*\}", raw)
                    if m:
                        parsed = json.loads(m.group(0))
                        sc_txt = str(parsed.get("script") or "").strip()
                        if len(sc_txt.split()) >= 50:
                            stitle = str(parsed.get("title") or f"{clean_title[:75]} #Shorts").strip()
                            if "#short" not in stitle.lower() and len(stitle) + 8 <= 100:
                                stitle = f"{stitle} #Shorts"
                            tags = [str(t).strip().lstrip("#") for t in (parsed.get("hashtags") or []) if str(t).strip()]
                            if "Shorts" not in tags:
                                tags.append("Shorts")
                            return {
                                "title": stitle[:100],
                                "script": sc_txt,
                                "hashtags": tags[:8],
                                "word_count": len(sc_txt.split()),
                                "source_mode": "gemini_pro",
                            }
        except Exception as exc:
            logger.debug(f"Fallback determinista en extract_short_spinoff_script: {exc}")

    # Fallback determinista de alta calidad (sin red): gancho + escenas de mayor densidad factual + cierre
    if not texts:
        fallback_script = (
            f"¿Sabías qué esconde {clean_title or 'este caso real'}? "
            "En pocos segundos te cuento el dato que casi nadie conoce.\n\n"
            "¿Ya habías escuchado esta historia o qué otro tema te gustaría ver en HistorIAndo?"
        )
    else:
        def _impact_score(idx_and_txt: tuple[int, str]) -> float:
            idx, txt = idx_and_txt
            score = 0.0
            if idx == 0:
                score += 6.0  # Priorizar gancho inicial
            if re.search(r"\b\d{1,4}\b", txt):
                score += 3.0  # Cifras o años concretos
            if "?" in txt or "¿" in txt:
                score += 1.5
            if any(w in txt.lower() for w in ("descubr", "secreto", "realidad", "único", "récord", "embargo", "sorprend")):
                score += 2.0
            # Penalizar párrafos demasiado largos
            wc = len(txt.split())
            if 15 <= wc <= 48:
                score += 1.5
            return score

        ranked = sorted(enumerate(texts), key=_impact_score, reverse=True)
        chosen_indices: list[int] = [0]
        words_acc = len(texts[0].split())
        for idx, txt in ranked:
            if idx in chosen_indices:
                continue
            wc = len(txt.split())
            if words_acc + wc > 175 and words_acc >= 85:
                continue
            chosen_indices.append(idx)
            words_acc += wc
            if words_acc >= 145:
                break
        chosen_indices.sort()
        selected_paras = [texts[i] for i in chosen_indices]
        last_para = selected_paras[-1] if selected_paras else ""
        if "?" not in last_para and "¿" not in last_para:
            selected_paras.append("¿Ya conocías este dato real? Cuéntame en los comentarios qué te pareció.")
        fallback_script = "\n\n".join(selected_paras)

    short_title = f"{clean_title[:78]} #Shorts" if clean_title else "Dato sorprendente #Shorts"
    if len(short_title) > 100:
        short_title = short_title[:92].rstrip() + " #Shorts"
    cat_tags = {
        "datos_mexico": ["DatosDeMexico", "Mexico", "Curiosidades", "HistorIAndo", "Shorts"],
        "historia_mexico": ["HistoriaDeMexico", "Mexico", "Historia", "HistorIAndo", "Shorts"],
        "cuerpo_humano": ["CuerpoHumano", "Ciencia", "Curiosidades", "HistorIAndo", "Shorts"],
        "curiosidades": ["Curiosidades", "Ciencia", "DatosReales", "HistorIAndo", "Shorts"],
    }.get(category, ["Curiosidades", "HistorIAndo", "Shorts"])

    return {
        "title": short_title,
        "script": fallback_script,
        "hashtags": cat_tags,
        "word_count": len(fallback_script.split()),
        "source_mode": "extractive",
    }
