"""Servicio de Descubrimiento de Temas Dinámicos y Variados para el Canal.

100% Gratuito (sin API keys de pago):
1. Prioriza las 4 categorías principales del canal:
   - datos_mexico: Maravillas naturales, geografía extrema, biodiversidad, ciencia y récords únicos de México
   - cuerpo_humano: Fisiología sorprendente, órganos, cerebro y procesos invisibles de tu cuerpo
   - historia_mexico: Ingeniería prehispánica, episodios poco conocidos, hallazgos y crónicas reales de México
   - curiosidades: Ciencia cotidiana, animales extremos, fenómenos naturales y preguntas fascinantes
2. Mantiene todas las categorías documentales complementarias (arqueología, anomalías, ingeniería, espacio, etc.).
3. Consulta Wikipedia REST API en español con términos específicos de cada categoría al pulsar Refrescar.
"""

from __future__ import annotations

import json
import logging
import random
import re
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional

logger = logging.getLogger("studio.dynamic_topics")

USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) StudioDocumentaryEngine/4.0"

CATEGORY_LIVE_WIKI_SEEDS: Dict[str, List[str]] = {
    "datos_mexico": [
        "geografía de México", "áreas naturales protegidas de México", "fauna endémica de México",
        "cenotes de Yucatán", "volcanes de México", "reservas de la biosfera de México", "lagos de México",
    ],
    "cuerpo_humano": [
        "fisiología humana", "sistema nervioso humano", "sistema inmunitario", "anatomía del ojo humano",
        "remodelación ósea", "órganos del cuerpo humano", "neurociencia del sueño",
    ],
    "historia_mexico": [
        "México prehispánico", "ingeniería mexica", "historia de Tenochtitlan", "virreinato de Nueva España",
        "hallazgos arqueológicos en México", "historia de la Ciudad de México",
    ],
    "curiosidades": [
        "extremófilos", "fenómenos ópticos atmosféricos", "física cotidiana", "adaptaciones biológicas",
        "química de los alimentos", "récords de la naturaleza",
    ],
}

DEEP_TOPICS_POOL: Dict[str, Dict[str, Any]] = {
    "datos_mexico": {
        "name": "🇲🇽 Datos Asombrosos & Maravillas de México",
        "icon": "🇲🇽",
        "badge": "Datos de México ★",
        "topics": [
            "Por qué el ajolote mexicano de Xochimilco puede regenerar extremidades, corazón y partes de su cerebro sin cicatrices",
            "Las Barrancas del Cobre en Chihuahua: El entramado de cañones cuatro veces más extenso y más profundo que el Gran Cañón",
            "El desierto blanco de yeso de Cuatro Ciénegas en Coahuila y sus pozas azules con bacterias vivas de hace millones de años",
            "Los ríos subterráneos y cenotes de Yucatán que corren bajo la selva y cambian el color del mar Caribe",
            "Las Coloradas y las salinas hipersalinas de México donde el agua se tiñe de rosa intenso y flotas sin esfuerzo",
            "El Sótano de las Golondrinas en San Luis Potosí: Un abismo vertical de 512 metros donde cabría la Torre Eiffel entera",
            "El Pinacate en Sonora: Los cráteres volcánicos mexicanos tan parecidos a la Luna donde entrenaron los astronautas del Apolo",
            "Los Prismas Basálticos de Huasca en Hidalgo: Cómo lava volcánica se enfrió formando columnas geométricas hexagonales perfectas",
            "La Playa del Amor en las Islas Marietas de Nayarit: Una playa secreta escondida dentro del techo colapsado de una isla",
            "La laguna de Manialtepec en Oaxaca: Por qué millones de microorganismos hacen que el agua brille con luz azul en la oscuridad",
            "El Árbol del Tule en Oaxaca: El ahuehuete milenario con el tronco más grueso del planeta que sigue vivo tras 2,000 años",
            "El Cuexcomate en Puebla: La curiosa formación de 13 metros conocida como el géiser o volcán inactivo más pequeño del mundo",
            "Cómo millones de mariposas Monarca viajan más de 4,000 kilómetros desde Canadá usando una brújula solar hasta los bosques de Michoacán",
            "La Cueva de los Cristales Gigantes de Naica en Chihuahua: Vigas de selenita de 11 metros a 50 grados y 99% de humedad",
            "Por qué México es la cuna biológica del cacao, la vainilla, el maíz domesticado y el aguacate que transformaron la comida mundial",
            "El Pico de Orizaba (Citlaltépetl): El único glaciar sobreviviente a más de 5,600 metros de altitud en territorio mexicano",
            "El Arrecife Mesoamericano frente a Quintana Roo: La segunda barrera de coral más grande de toda la Tierra",
            "El templo sumergido de Jalapa del Marqués en Oaxaca que emerge intacto del fondo de la presa cuando baja el nivel del agua",
            "La Reserva del Cielo en Tamaulipas: El lugar de México donde chocan el trópico y el norte creando cuatro ecosistemas en pocos kilómetros",
            "El cenote Zacatón en Tamaulipas: La fosa termal inundada de más de 330 metros de profundidad donde la NASA probó robots autónomos",
            "Por qué la Ciudad de México se hunde varios centímetros cada año sobre el antiguo lecho arcilloso del lago de Texcoco",
            "El veneno del alacrán y la fauna única del desierto mexicano que hoy se investiga para desarrollar medicamentos contra tumores",
        ],
    },
    "cuerpo_humano": {
        "name": "🧬 Datos Increíbles del Cuerpo Humano",
        "icon": "🧬",
        "badge": "Cuerpo Humano ★",
        "topics": [
            "Por qué tus huesos no son piedra seca sino tejido vivo que se destruye y reconstruye por completo cada diez años",
            "Cómo el ácido clorhídrico de tu estómago es capaz de corroer metales pero no te digiere por dentro gracias a un escudo de moco que se renueva cada pocos días",
            "La verdadera razón por la que se arrugan tus dedos en el agua: No es porque absorban líquido, sino un reflejo nervioso para mejorar tu agarre",
            "Por qué es físicamente imposible hacerte cosquillas a ti mismo: Cómo tu cerebelo predice tus propios movimientos y cancela la señal",
            "Tu córnea es la única parte viva de tu cuerpo que no recibe sangre: Respira oxígeno directamente del aire que te rodea",
            "Cómo el hígado humano es el único órgano interno capaz de regenerar su tamaño original a partir de apenas una tercera parte",
            "Por qué sientes de golpe que te caes al vacío justo cuando te estás quedando dormido (el misterio del espasmo mioclónico hipnagógico)",
            "Los diminutos cristales de carbonato de calcio dentro de tu oído interno (otolitos) que le indican a tu cerebro dónde está arriba y abajo",
            "Cómo tus glóbulos blancos persiguen y engullen bacterias invasoras siguiendo rastros químicos microscópicos por tu sangre",
            "Qué ocurre realmente en tu cerebro durante un déjà vu: Un desfase de milisegundos entre la memoria a corto y largo plazo",
            "Por qué algunas personas estornudan involuntariamente al salir al sol brillante (el curioso reflejo fótico heredado)",
            "Tu cerebro no tiene receptores de dolor: Por qué puede sentir todo tu cuerpo pero los neurocirujanos pueden operarlo con el paciente despierto",
            "Cuánta energía eléctrica genera tu cerebro despierto y cómo 86 mil millones de neuronas se comunican a más de 300 km/h",
            "Por qué tu corazón puede seguir latiendo por sí solo incluso separado del cerebro gracias a su propio marcapasos eléctrico interno",
            "Qué pasa dentro de tu piel cuando se te pone la 'piel de gallina': Un antiguo reflejo evolutivo heredado para parecer más grande o retener calor",
            "Cómo tus papilas gustativas se reemplazan por completo cada dos semanas y cómo el 80% de lo que llamas sabor en realidad proviene de tu olfato",
            "Por qué despertamos unos centímetros más altos por la mañana de lo que medimos por la noche (la descompresión de tus discos vertebrales)",
            "El punto ciego invisible que todos tenemos en cada ojo y cómo tu cerebro inventa la imagen que falta sin que te des cuenta",
            "Cuántos litros de sangre bombea tu corazón en un solo día y los casi 100,000 kilómetros de vasos sanguíneos de tu cuerpo",
            "Por qué bostezar es tan contagioso incluso con solo leer la palabra y cómo ayuda a regular la temperatura y alerta de tu cerebro",
            "Cómo funciona el sistema linfático y glinfático que 'lava' las toxinas acumuladas en tu cerebro cada noche mientras duermes profundo",
            "Por qué nos ruborizamos cuando sentimos vergüenza: La descarga de adrenalina que dilata las venas del rostro y ningún otro mamífero tiene",
        ],
    },
    "historia_mexico": {
        "name": "📜 Historia & Secretos Reales de México",
        "icon": "📜",
        "badge": "Historia México ★",
        "topics": [
            "Los corredores painani de Moctezuma: El sistema de relevos mexica que llevaba pescado fresco desde Veracruz hasta Tenochtitlán en menos de 24 horas",
            "El Albarradón de Nezahualcóyotl: La genial obra de ingeniería hidráulica de 16 kilómetros que separaba el agua salada de la dulce en Tenochtitlán",
            "El día de 1964 en que trasladaron el monolito de Tláloc de 167 toneladas a la CDMX y cayó un aguacero histórico en plena temporada seca",
            "Cómo funcionaban las chinampas mexicas: Las islas agrícolas artificiales capaces de producir hasta siete cosechas al año sobre el agua",
            "La misteriosa Isla Bermeja de México: Apareció en mapas oficiales del Golfo durante cuatro siglos pero cuando fueron a buscarla había desaparecido",
            "Los hallazgos arqueológicos ocultos que aparecieron al excavar el Metro de la CDMX (la pirámide circular de Ehécatl y restos de mamut)",
            "El Castillo de Chapultepec: Por qué México tiene el único castillo monárquico real construido y habitado en todo el continente americano",
            "El río de mercurio líquido descubierto bajo el Templo de Quetzalcóatl en Teotihuacán y su significado del inframundo",
            "La Nao de China (Galeón de Manila): La ruta comercial mexicana que conectó Acapulco con Asia durante 250 años usando monedas de plata novohispana",
            "La ciudad maya de Valeriana descubierta por accidente con láser LiDAR bajo la selva de Campeche con más de 6,600 estructuras",
            "El Batallón de San Patricio: La historia real de los soldados irlandeses que desertaron para defender a México en 1847",
            "El Escuadrón 201: Cómo los pilotos mexicanos de las Águilas Aztecas combatieron en Filipinas durante la Segunda Guerra Mundial",
            "La Gran Pirámide de Cholula en Puebla: El monumento piramidal con mayor volumen jamás construido en el mundo oculto bajo un cerro",
            "Las trampas artificiales para cazar mamuts de hace 15,000 años descubiertas en Tultepec, Estado de México",
            "El descubrimiento accidental del monolito de Coyolxauhqui por electricistas en 1978 que reveló el Templo Mayor bajo el centro de la CDMX",
            "Cómo el color rojo carmín más codiciado por reyes y pintores europeos salía de un diminuto insecto mexicano: la grana cochinilla de Oaxaca",
        ],
    },
    "curiosidades": {
        "name": "🧠 Curiosidades Asombrosas & Ciencia Cotidiana",
        "icon": "🧠",
        "badge": "Curiosidades ★",
        "topics": [
            "Por qué la miel encontrada en vasijas egipcias de hace 3,000 años nunca se pudre y sigue siendo químicamente comestible",
            "Por qué los aviones comerciales vuelan formando curvas hacia el norte en el mapa en lugar de ir en línea recta (rutas ortodrómicas)",
            "Qué produce exactamente el olor a tierra mojada (petricor) y por qué la nariz humana puede detectar la geosmina mejor que un tiburón la sangre",
            "Por qué una hormiga puede caer desde la azotea de un rascacielos y salir caminando ilesa gracias a su velocidad terminal",
            "Los tardígrados (osos de agua): Las criaturas microscópicas capaces de apagarse por décadas y sobrevivir al vacío del espacio",
            "Por qué los pulpos tienen tres corazones, sangre azul basada en cobre y dos tercios de sus neuronas distribuidas en sus brazos",
            "Qué ocurriría con los océanos y el clima de la Tierra si el hielo fuera más denso que el agua líquida y se hundiera al congelarse",
            "Por qué en la Tierra los atardeceres son rojizos pero en el planeta Marte las puestas de sol se ven de color azul brillante",
            "La medusa inmortal (Turritopsis dohrnii): El único animal conocido capaz de revertir su envejecimiento y volver a su etapa juvenil",
            "Por qué el vidrio de tus ventanas es transparente a la luz visible pero bloquea gran parte de los rayos ultravioleta que queman tu piel",
            "Cómo las plantas de una selva se advierten del ataque de insectos enviando señales químicas por el aire y redes de hongos subterráneos",
            "Por qué el sonido viaja más de cuatro veces más rápido bajo el agua que en el aire y permite a las ballenas comunicarse a cientos de kilómetros",
            "Cómo funciona una jaula de Faraday y por qué un avión o un automóvil de metal protege a sus pasajeros si le cae un rayo directo",
            "Por qué las cebras tienen rayas blancas y negras: No es camuflaje para leones, sino un escudo óptico que desorienta a los tábanos",
            "El lugar más silencioso de la Tierra (cámara anecoica de -20 decibelios) donde puedes escuchar latir tus propios oídos y fluir tu sangre",
            "Por qué el oro que llevas en un anillo no se formó en la Tierra sino en la colisión violenta de estrellas de neutrones en el espacio",
        ],
    },
    "arqueologia_enigma": {
        "name": "🏛️ Arqueología & Civilizaciones Antiguas",
        "icon": "🏛️",
        "badge": "Arqueología ★",
        "topics": [
            "La Cripta Sellada de Pakal: El Misterio del Templo de las Inscripciones en Palenque",
            "Göbekli Tepe: El templo megalítico de 11,500 años que desafió la historia",
            "Derinkuyu: La gigantesca ciudad subterránea de 18 pisos en Capadocia",
            "El Mecanismo de Anticitera: La primera computadora analógica del mundo griego",
            "Las Líneas de Nazca y los geoglifos gigantescos del desierto de Palpa",
            "El ejército de terracota de Xi'an y la tumba inviolada del emperador Qin Shi Huang",
            "Nan Madol: La misteriosa ciudad de canales y columnas de basalto en Micronesia",
            "Puma Punku y Tiahuanaco: Las piedras andinas de encaje milimétrico sin argamasa",
            "Las cuevas de Longyou en China: 24 cavernas artificiales talladas a mano hace 2,000 años",
            "Las esferas de piedra del Diquís en Costa Rica: Perfección geométrica prehispánica",
            "El túnel de Eupalino en Samos: Acueducto excavado desde dos extremos simultáneos",
            "Caral-Supe en Perú: La civilización más antigua de América con 5,000 años",
        ],
    },
    "anomalias_tierra": {
        "name": "🌋 Anomalías Geológicas & Abismos",
        "icon": "🌋",
        "badge": "Geología Extrema 🌍",
        "topics": [
            "El Pozo Superprofundo de Kola: 12,262 metros perforados hacia el manto terrestre",
            "La Puerta al Infierno de Darvaza: El cráter de gas que lleva ardiendo más de 50 años",
            "La Fosa de las Marianas: El Abismo Challenger y las 1,100 atmósferas de presión",
            "El Salar de Uyuni en Bolivia: El espejo natural de sal de 10,000 kilómetros cuadrados",
            "La Cueva de Movile en Rumania: Un ecosistema subterráneo aislado durante 5 millones de años",
            "El Ojo del Sahara (Estructura de Richat): Los anillos concéntricos visibles desde la órbita",
            "Las Cataratas de Sangre en la Antártida: Óxido de hierro salino brotando del glaciar Taylor",
            "El Gran Agujero Azul de Belice: La dolina submarina circular explorada por Jacques Cousteau",
        ],
    },
    "ingenieria_extrema": {
        "name": "⚙️ Ingeniería Extrema & Megaestructuras",
        "icon": "⚙️",
        "badge": "Ingeniería 3D ★",
        "topics": [
            "La Presa de las Tres Gargantas: La megaestructura que desaceleró la rotación de la Tierra",
            "El Eurotúnel submarino: Cómo dos tuneladoras se encontraron a ciegas bajo el Canal de la Mancha",
            "El Reactor ITER de Fusión Nuclear: Recreando la energía del Sol en la Tierra",
            "Burj Khalifa: Cómo soporta vientos huracanados a 828 metros de altura",
            "El Gran Colisionador de Hadrones (LHC): El anillo criogénico subterráneo de 27 kilómetros",
            "El Canal de Panamá Ampliado: Las esclusas gigantescas que mueven buques Post-Panamax",
        ],
    },
    "espacio_profundo": {
        "name": "🪐 Espacio Profundo & Señales Cósmicas",
        "icon": "🪐",
        "badge": "Astrofísica ★",
        "topics": [
            "La Señal Wow!: Los 72 segundos de radio interestelar detectados por el radiotelescopio Big Ear",
            "Sagitario A*: El agujero negro supermasivo en el centro de nuestra galaxia",
            "El Telescopio Espacial James Webb y las primeras galaxias formadas tras el Big Bang",
            "Oumuamua: El primer objeto interestelar hiperbólico que atravesó el sistema solar",
            "La luna Europa de Júpiter: El océano líquido oculto bajo una coraza de hielo",
            "Las sondas Voyager 1 y 2: Los artefactos humanos que ya navegan el medio interestelar",
        ],
    },
    "misterios_maritimos": {
        "name": "🚢 Naufragios & Misterios del Mar",
        "icon": "🚢",
        "badge": "Océano & Navíos ⚓",
        "topics": [
            "El Punto Nemo: El polo oceánico de inaccesibilidad más solitario del planeta",
            "El misterio de los fareros de las Islas Flannan: Desaparición total sin rastro en 1900",
            "El bergantín Mary Celeste: Encontrado navegando intacto a toda vela sin tripulación",
            "El Endurance de Ernest Shackleton: Hallado intacto a 3,000 metros bajo el mar de Weddell",
            "Las olas gigantes 'Rogue Waves': Olas monstruo solitarias de 30 metros de altura",
        ],
    },
    "ciencia_tecnologia": {
        "name": "🔬 Fronteras Científicas & Física Disruptiva",
        "icon": "🔬",
        "badge": "Ciencia Disruptiva ⚡",
        "topics": [
            "El experimento de la doble rendija: Por qué las partículas se comportan como ondas al observarlas",
            "El Vantablack y los materiales ultra-oscuros que absorben el 99.96% de la luz visible",
            "El grafeno y los metamateriales: Resistencia 200 veces superior al acero con un solo átomo de espesor",
            "El condensado de Bose-Einstein: El quinto estado de la materia al borde del cero absoluto",
        ],
    },
    "expedientes_secretos": {
        "name": "🕵️ Expedientes Clasificados & Enigmas",
        "icon": "🕵️",
        "badge": "Expedientes 📁",
        "topics": [
            "El incidente del Paso Dyatlov: La noche fatídica en los Montes Urales en 1959",
            "El Manuscrito Voynich: El códice ilustrado medieval que ningún criptógrafo ha descifrado",
            "La Operación Mincemeat: El engaño de inteligencia que cambió la Segunda Guerra Mundial",
            "El caso de D.B. Cooper: El único secuestro aéreo sin resolver en la aviación comercial",
        ],
    },
}


def fetch_live_wikipedia_topics(query_keyword: str = "", category: Optional[str] = None, count: int = 6) -> List[str]:
    """Consulta la API pública y gratuita de Wikipedia usando semillas acordes a la categoría elegida."""
    topics: List[str] = []
    try:
        cat_seeds = CATEGORY_LIVE_WIKI_SEEDS.get(category or "", [
            "geografía de México", "fisiología humana", "México prehispánico", "curiosidades científicas"
        ])
        search_term = query_keyword or random.choice(cat_seeds)
        encoded = urllib.parse.quote(search_term)
        url = f"https://es.wikipedia.org/w/api.php?action=opensearch&search={encoded}&limit={count * 2}&namespace=0&format=json"

        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            if len(data) >= 2 and isinstance(data[1], list):
                for title in data[1]:
                    if not title or ":" in title or "desambiguación" in title.lower() or re.match(r"^\d+$", title):
                        continue
                    clean_t = title.strip()
                    if len(clean_t) > 6 and clean_t not in topics:
                        topics.append(clean_t)
                    if len(topics) >= count:
                        break
    except Exception as e:
        logger.warning(f"No se pudo consultar Wikipedia en vivo ({e}), usando catálogo curado.")

    return topics


def get_diverse_topics(category: Optional[str] = None, count: int = 8, refresh: bool = False) -> List[Dict[str, Any]]:
    """Devuelve una selección variada, equilibrada y dinámica de temas para la categoría seleccionada."""
    results: List[Dict[str, Any]] = []

    alias_map = {
        "misterio": "expedientes_secretos",
        "terror": "expedientes_secretos",
        "lugares_mundo": "datos_mexico",
    }
    resolved_cat = alias_map.get(category or "", category or "")

    if resolved_cat and resolved_cat in DEEP_TOPICS_POOL:
        cat_data = DEEP_TOPICS_POOL[resolved_cat]
        pool = list(cat_data["topics"])
        random.shuffle(pool)
        for t in pool[:count]:
            results.append({
                "title": t,
                "category_id": resolved_cat,
                "category_name": cat_data["name"],
                "icon": cat_data["icon"],
                "badge": cat_data["badge"],
            })
    else:
        priority_cats = ["datos_mexico", "cuerpo_humano", "historia_mexico", "curiosidades"]
        random.shuffle(priority_cats)
        per_cat = max(1, count // len(priority_cats))
        for cat_id in priority_cats:
            cat_data = DEEP_TOPICS_POOL[cat_id]
            pool = list(cat_data["topics"])
            random.shuffle(pool)
            for t in pool[:per_cat]:
                results.append({
                    "title": t,
                    "category_id": cat_id,
                    "category_name": cat_data["name"],
                    "icon": cat_data["icon"],
                    "badge": cat_data["badge"],
                })

    if refresh:
        try:
            live = fetch_live_wikipedia_topics(category=resolved_cat, count=2)
            for l_topic in live:
                if not any(r["title"].lower() == l_topic.lower() for r in results):
                    results.insert(0, {
                        "title": l_topic,
                        "category_id": resolved_cat or "datos_mexico",
                        "category_name": "🌐 Descubrimiento en Vivo (Wikipedia)",
                        "icon": "🌐",
                        "badge": "Wikipedia en Vivo ★",
                    })
                    if len(results) > count:
                        results.pop()
        except Exception:
            pass

    return results[:count]
