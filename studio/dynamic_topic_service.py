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
        "short_topics": [
            "Por qué el ajolote mexicano de Xochimilco puede regenerar extremidades, corazón y partes de su cerebro sin cicatrices",
            "Las Coloradas y las salinas hipersalinas de México donde el agua se tiñe de rosa intenso y flotas sin esfuerzo",
            "El Sótano de las Golondrinas en San Luis Potosí: Un abismo vertical de 512 metros donde cabría la Torre Eiffel entera",
            "Los Prismas Basálticos de Huasca en Hidalgo: Cómo lava volcánica se enfrió formando columnas geométricas hexagonales perfectas",
            "La Playa del Amor en las Islas Marietas de Nayarit: Una playa secreta escondida dentro del techo colapsado de una isla",
            "La laguna de Manialtepec en Oaxaca: Por qué millones de microorganismos hacen que el agua brille con luz azul en la oscuridad",
            "El Árbol del Tule en Oaxaca: El ahuehuete milenario con el tronco más grueso del planeta que sigue vivo tras 2,000 años",
            "El Cuexcomate en Puebla: La curiosa formación de 13 metros conocida como el volcán inactivo más pequeño del mundo",
            "El templo sumergido de Jalapa del Marqués en Oaxaca que emerge intacto del fondo de la presa cuando baja el nivel del agua",
            "El cenote Zacatón en Tamaulipas: La fosa termal inundada de más de 330 metros de profundidad donde la NASA probó robots autónomos",
            "El Pico de Orizaba (Citlaltépetl): El único glaciar sobreviviente a más de 5,600 metros de altitud en territorio mexicano",
            "El Pinacate en Sonora: Los cráteres volcánicos mexicanos tan parecidos a la Luna donde entrenaron los astronautas del Apolo",
            "El veneno del alacrán y la fauna única del desierto mexicano que hoy se investiga para desarrollar medicamentos contra tumores",
            "Por qué el pez cavernícola ciego de San Luis Potosí perdió los ojos para ahorrar energía en cuevas sin luz",
        ],
        "long_topics": [
            "La historia completa de Cuatro Ciénegas en Coahuila: El oasis jurásico con estromatolitos vivos que explica el oxígeno en la Tierra",
            "Cómo se formaron los ríos subterráneos y cenotes de Yucatán: El meteorito Chicxulub, la roca caliza y el sistema Sac Actun",
            "El viaje épico de la Mariposa Monarca de Canadá a Michoacán: Su brújula solar, generaciones de relevo y bosques de oyamel",
            "La Cueva de los Cristales Gigantes de Naica en Chihuahua: Cómo agua termal y magma formaron selenitas de 11 metros en medio millón de años",
            "Cómo México domesticó el cacao, la vainilla, el maíz y el aguacate y transformó para siempre la alimentación mundial",
            "Las Barrancas del Cobre en Chihuahua: Geología colosal 4 veces más extensa que el Gran Cañón, el Chepe y la cultura rarámuri",
            "Por qué la Ciudad de México se hunde cada año: La ingeniería sobre el antiguo lago de Texcoco y el reto hídrico moderno",
            "El Arrecife Mesoamericano frente a Quintana Roo: Cómo funciona la segunda barrera de coral más grande de la Tierra",
            "El Eje Neovolcánico Transversal de México: Por qué concentra volcanes tan distintos como el Popocatépetl y el joven Paricutín",
            "La Reserva El Cielo en Tamaulipas y la Selva Lacandona: Por qué México reúne cuatro ecosistemas en pocos kilómetros",
        ],
    },
    "cuerpo_humano": {
        "name": "🧬 Datos Increíbles del Cuerpo Humano",
        "icon": "🧬",
        "badge": "Cuerpo Humano ★",
        "short_topics": [
            "La verdadera razón por la que se arrugan tus dedos en el agua: No es porque absorban líquido, sino un reflejo nervioso para mejorar tu agarre",
            "Por qué es físicamente imposible hacerte cosquillas a ti mismo: Cómo tu cerebelo predice tus propios movimientos y cancela la señal",
            "Tu córnea es la única parte viva de tu cuerpo que no recibe sangre: Respira oxígeno directamente del aire que te rodea",
            "Por qué sientes de golpe que te caes al vacío justo cuando te estás quedando dormido (el misterio del espasmo mioclónico hipnagógico)",
            "Qué ocurre realmente en tu cerebro durante un déjà vu: Un desfase de milisegundos entre la memoria a corto y largo plazo",
            "Por qué algunas personas estornudan involuntariamente al salir al sol brillante (el curioso reflejo fótico heredado)",
            "Tu cerebro no tiene receptores de dolor: Por qué puede sentir todo tu cuerpo pero los neurocirujanos pueden operarlo con el paciente despierto",
            "Qué pasa dentro de tu piel cuando se te pone la 'piel de gallina': Un antiguo reflejo evolutivo heredado para parecer más grande o retener calor",
            "Por qué despertamos unos centímetros más altos por la mañana de lo que medimos por la noche (la descompresión de tus discos vertebrales)",
            "El punto ciego invisible que todos tenemos en cada ojo y cómo tu cerebro inventa la imagen que falta sin que te des cuenta",
            "Por qué bostezar es tan contagioso incluso con solo leer la palabra y cómo ayuda a regular la temperatura y alerta de tu cerebro",
            "Por qué nos ruborizamos cuando sentimos vergüenza: La descarga de adrenalina que dilata las venas del rostro y ningún otro mamífero tiene",
            "Los diminutos cristales de carbonato de calcio dentro de tu oído interno (otolitos) que le indican a tu cerebro dónde está arriba y abajo",
            "Cómo tus papilas gustativas se reemplazan por completo cada dos semanas y cómo el 80% de lo que llamas sabor proviene de tu olfato",
        ],
        "long_topics": [
            "La guerra oculta de tu sistema inmunológico: Cómo tus glóbulos blancos persiguen bacterias, coordinan ataques y crean memoria de por vida",
            "Cómo tus huesos se destruyen y reconstruyen por completo cada diez años: El equilibrio entre osteoclastos, osteoblastos y gravedad",
            "La química extrema de tu estómago: Cómo el ácido clorhídrico disolvería metal pero un escudo mucoso vivo lo contiene cada día",
            "El lavado nocturno de tu cerebro (sistema glinfático): Qué ocurre en cada fase del sueño para limpiar toxinas y consolidar recuerdos",
            "La ingeniería de tu corazón y tus 100,000 km de vasos sanguíneos: El marcapasos propio que late incluso desconectado del cerebro",
            "El poder de regeneración del hígado humano: Cómo logra reconstruirse desde una tercera parte mientras ejecuta más de 500 funciones",
            "La arquitectura eléctrica de 86 mil millones de neuronas: Cómo impulsos a más de 300 km/h producen memoria, lenguaje y decisiones",
            "Tu segundo cerebro en el intestino: Cómo millones de bacterias dialogan con el nervio vago e influyen en tu salud y ánimo",
            "Del fotón invertido en la retina al mundo en 3D: El viaje completo de la visión humana a través de la corteza cerebral",
            "Los límites extremos del cuerpo humano: Qué ocurre por dentro ante el frío extremo, la altitud, el calor y la falta de oxígeno",
        ],
    },
    "historia_mexico": {
        "name": "📜 Historia & Secretos Reales de México",
        "icon": "📜",
        "badge": "Historia México ★",
        "short_topics": [
            "Los corredores painani de Moctezuma: El sistema de relevos mexica que llevaba pescado fresco desde Veracruz hasta Tenochtitlán en menos de 24 horas",
            "El día de 1964 en que trasladaron el monolito de Tláloc de 167 toneladas a la CDMX y cayó un aguacero histórico en plena temporada seca",
            "La misteriosa Isla Bermeja de México: Apareció en mapas oficiales del Golfo durante cuatro siglos pero cuando fueron a buscarla había desaparecido",
            "La pirámide circular de Ehécatl descubierta por sorpresa al excavar la estación Pino Suárez del Metro de la CDMX",
            "El descubrimiento accidental del monolito de Coyolxauhqui por electricistas en 1978 que reveló el Templo Mayor bajo el centro de la CDMX",
            "El Castillo de Chapultepec: Por qué México tiene el único castillo monárquico real construido y habitado en todo el continente americano",
            "El río de mercurio líquido descubierto bajo el Templo de Quetzalcóatl en Teotihuacán y su significado del inframundo",
            "Cómo el color rojo carmín más codiciado por reyes y pintores europeos salía de un diminuto insecto mexicano: la grana cochinilla de Oaxaca",
            "Las trampas artificiales para cazar mamuts de hace 15,000 años descubiertas en Tultepec, Estado de México",
            "La Gran Pirámide de Cholula en Puebla: El monumento piramidal con mayor volumen jamás construido en el mundo oculto bajo un cerro",
            "La historia real de la Piedra del Sol: Por qué pesaba 24 toneladas y cómo sobrevivió enterrada siglos bajo el Zócalo",
            "El Escuadrón 201 en 1945: El episodio real en que pilotos mexicanos de las Águilas Aztecas volaron misiones en el Pacífico",
        ],
        "long_topics": [
            "La ingeniería hidráulica imposible de Tenochtitlán: Chinampas de siete cosechas al año, acueductos y el Albarradón de Nezahualcóyotl de 16 km",
            "La Nao de China (Galeón de Manila): La ruta comercial mexicana que conectó Acapulco, Asia y Europa durante 250 años con plata novohispana",
            "La ciudad maya de Valeriana en Campeche y cómo el láser LiDAR está revelando civilizaciones ocultas bajo la selva mexicana",
            "El Batallón de San Patricio: La historia completa de los soldados irlandeses que cambiaron de bando para defender a México en 1847",
            "Vida cotidiana, mercados de Tlatelolco, escuelas Calmécac y leyes reales dentro del imperio mexica antes de 1519",
            "La verdadera historia de Teotihuacán: Su ascenso como metrópoli de 100,000 habitantes, sus túneles secretos y el misterio de su caída",
            "Todo lo que se oculta bajo el suelo de la CDMX: De restos de mamut en el Metro hasta palacios y templos enterrados",
            "El comercio imposible de Mesoamérica: Cómo viajaban el cacao, jade, turquesa y obsidiana miles de kilómetros sin bestias de carga",
            "Del paraíso de cinco lagos al valle seco: La historia completa de cómo se transformó la cuenca de México durante cinco siglos",
            "Astronomía y matemáticas mayas: Cómo predijeron eclipses, ciclos de Venus y construyeron observatorios con precisión milimétrica",
        ],
    },
    "curiosidades": {
        "name": "🧠 Curiosidades Asombrosas & Ciencia Cotidiana",
        "icon": "🧠",
        "badge": "Curiosidades ★",
        "short_topics": [
            "Por qué la miel encontrada en vasijas egipcias de hace 3,000 años nunca se pudre y sigue siendo químicamente comestible",
            "Por qué los aviones comerciales vuelan formando curvas hacia el norte en el mapa en lugar de ir en línea recta (rutas ortodrómicas)",
            "Qué produce exactamente el olor a tierra mojada (petricor) y por qué la nariz humana puede detectar la geosmina mejor que un tiburón la sangre",
            "Por qué una hormiga puede caer desde la azotea de un rascacielos y salir caminando ilesa gracias a su velocidad terminal",
            "Por qué en la Tierra los atardeceres son rojizos pero en el planeta Marte las puestas de sol se ven de color azul brillante",
            "La medusa inmortal (Turritopsis dohrnii): El único animal conocido capaz de revertir su envejecimiento y volver a su etapa juvenil",
            "Por qué el vidrio de tus ventanas es transparente a la luz visible pero bloquea gran parte de los rayos ultravioleta que queman tu piel",
            "Por qué el sonido viaja más de cuatro veces más rápido bajo el agua que en el aire y permite a las ballenas comunicarse a cientos de kilómetros",
            "Por qué las cebras tienen rayas blancas y negras: No es camuflaje para leones, sino un escudo óptico que desorienta a los tábanos",
            "El lugar más silencioso de la Tierra (cámara anecoica de -20 decibelios) donde puedes escuchar latir tus propios oídos y fluir tu sangre",
            "Por qué el oro que llevas en un anillo no se formó en la Tierra sino en la colisión violenta de estrellas de neutrones en el espacio",
            "Por qué los pulpos tienen tres corazones, sangre azul basada en cobre y dos tercios de sus neuronas distribuidas en sus brazos",
        ],
        "long_topics": [
            "Los tardígrados y los extremófilos: Cómo organismos casi indestructibles apagan su metabolismo para sobrevivir al espacio y radiación extrema",
            "Qué ocurriría realmente con los océanos y el clima de la Tierra si el hielo se hundiera en el agua: La anomalía física que sostiene la vida",
            "El internet secreto de los bosques: Cómo los árboles y las redes subterráneas de hongos micorrícicos se alertan y comparten nutrientes",
            "Cómo funciona una jaula de Faraday y la física real de los rayos: De los experimentos de 1836 a la protección de aviones y autos modernos",
            "La mente alienígena de los cefalópodos: Anatomía de tres corazones, camuflaje instantáneo e inteligencia evolutiva única en pulpos y calamares",
            "Cómo medimos el tiempo con precisión atómica: De los relojes de sol a la física relativista sin la cual el GPS fallaría cada día",
            "Materiales que desafían la intuición: Grafeno de un átomo, aerogel casi ingrávido y Vantablack que absorbe el 99.96% de la luz",
            "Animales que vencen el envejecimiento: De la medusa inmortal Turritopsis al tiburón de Groenlandia de más de 400 años",
            "La física oculta en tu cocina: Por qué la miel es eterna, por qué estalla el maíz y la química detrás del sabor caramelizado",
            "La ilusión física de la luz y el color: Por qué el cielo es azul, por qué existen colores que no están en el arcoíris y cómo los interpreta tu ojo",
        ],
    },
    "arqueologia_enigma": {
        "name": "🏛️ Arqueología & Civilizaciones Antiguas",
        "icon": "🏛️",
        "badge": "Arqueología ★",
        "short_topics": [
            "El Mecanismo de Anticitera: La computadora analógica de engranajes creada hace más de 2,000 años en Grecia",
            "El túnel de Eupalino en Samos: El acueducto excavado a ciegas desde dos extremos que se encontró en el centro",
            "Las esferas de piedra del Diquís en Costa Rica: Perfección geométrica prehispánica tallada sin herramientas de metal",
            "La Cripta Sellada de Pakal en Palenque: El sarcófago monumental hallado tras despejar una escalera oculta",
            "Las cuevas de Longyou en China: 24 cavernas gigantes talladas a mano hace 2,000 años que no aparecen en crónicas",
            "Nan Madol en Micronesia: La ciudad construida sobre arrecifes con vigas gigantes de basalto",
        ],
        "long_topics": [
            "Göbekli Tepe: El templo megalítico de 11,500 años en Turquía que obligó a reescribir el origen de la civilización",
            "Derinkuyu en Capadocia: La ciudad subterránea de 18 pisos capaz de albergar 20,000 personas bajo tierra",
            "El ejército de terracota de Xi'an y la tumba sellada de Qin Shi Huang: Ingeniería, pigmentos y ríos de mercurio",
            "Las Líneas de Nazca y Palpa: Cómo y por qué trazaron figuras colosales visibles solo desde las alturas",
            "Puma Punku y Tiahuanaco: Bloques andinos de encaje milimétrico, canales hidráulicos y misterio constructivo",
            "Caral-Supe en Perú: La civilización más antigua de América con 5,000 años y su economía sin guerras",
        ],
    },
    "anomalias_tierra": {
        "name": "🌋 Anomalías Geológicas & Abismos",
        "icon": "🌋",
        "badge": "Geología Extrema 🌍",
        "short_topics": [
            "La Puerta al Infierno de Darvaza: El cráter de gas en Turkmenistán que lleva ardiendo sin parar más de 50 años",
            "Las Cataratas de Sangre en la Antártida: Por qué brota agua roja como sangre desde el interior del glaciar Taylor",
            "La Cueva de Movile en Rumania: Un ecosistema subterráneo sellado sin luz solar durante 5 millones de años",
            "El Gran Agujero Azul de Belice: La dolina submarina circular perfecta de 300 metros de ancho",
        ],
        "long_topics": [
            "El Pozo Superprofundo de Kola: La carrera por perforar 12,262 metros hacia las entrañas de la Tierra y lo que hallaron abajo",
            "La Fosa de las Marianas y el Abismo Challenger: Cómo sobreviven criaturas bajo 1,100 atmósferas de presión en oscuridad total",
            "El Salar de Uyuni en Bolivia: De antiguo mar prehistórico al espejo natural más grande del mundo y sus reservas de litio",
            "El Ojo del Sahara (Estructura de Richat): Los anillos concéntricos visibles desde órbita y su verdadera historia geológica",
        ],
    },
    "ingenieria_extrema": {
        "name": "⚙️ Ingeniería Extrema & Megaestructuras",
        "icon": "⚙️",
        "badge": "Ingeniería 3D ★",
        "short_topics": [
            "Cómo la Presa de las Tres Gargantas logró frenar ligeramente la rotación de la Tierra por su masa de agua",
            "Por qué el rascacielos Burj Khalifa de 828 metros se tuerce en espiral para vencer vientos huracanados",
            "Las esclusas gigantes del Canal de Panamá Ampliado que ahorran millones de litros de agua en cada cruce",
        ],
        "long_topics": [
            "El Eurotúnel submarino paso a paso: Cómo dos tuneladoras gigantes excavaron y se encontraron bajo el Canal de la Mancha",
            "El Reactor ITER de Fusión Nuclear: La ingeniería magnética y criogénica para encerrar un sol artificial en la Tierra",
            "El Gran Colisionador de Hadrones (LHC): El anillo superconductor de 27 kilómetros bajo Suiza y Francia",
        ],
    },
    "espacio_profundo": {
        "name": "🪐 Espacio Profundo & Señales Cósmicas",
        "icon": "🪐",
        "badge": "Astrofísica ★",
        "short_topics": [
            "La Señal Wow!: Los 72 segundos de transmisión de radio detectados en 1977 que aún intrigan a los astrónomos",
            "Oumuamua: El extraño visitante interestelar alargado que aceleró al alejarse del Sol",
            "El océano líquido oculto bajo el hielo de Europa: Por qué la NASA apunta ahí para buscar vida",
        ],
        "long_topics": [
            "Sagitario A* y los agujeros negros supermasivos: Cómo deforman el tiempo, la luz y sostienen galaxias enteras",
            "El Telescopio Espacial James Webb: Su espejo de oro, su órbita a 1.5 millones de km y las primeras galaxias tras el Big Bang",
            "La odisea de las sondas Voyager 1 y 2: De la alineación planetaria única de 1977 al espacio interestelar con el Disco de Oro",
        ],
    },
    "misterios_maritimos": {
        "name": "🚢 Naufragios & Misterios del Mar",
        "icon": "🚢",
        "badge": "Océano & Navíos ⚓",
        "short_topics": [
            "El Punto Nemo: El rincón oceánico tan remoto que los humanos más cercanos están en la Estación Espacial",
            "Las olas monstruo 'Rogue Waves': Muros de agua solitarios de 30 metros que la ciencia creía mito hasta 1995",
            "El bergantín Mary Celeste: El barco encontrado navegando intacto con comida servida y sin rastro de su tripulación",
        ],
        "long_topics": [
            "La expedición imposible del Endurance de Ernest Shackleton: Atrapados en el hielo antártico y el hallazgo a 3,000 metros un siglo después",
            "El misterio documentado de las Islas Flannan en 1900: La desaparición total de los tres fareros y las hipótesis reales",
            "Cómo funcionan las corrientes profundas y las fosas oceánicas que regulan todo el clima del planeta",
        ],
    },
    "ciencia_tecnologia": {
        "name": "🔬 Fronteras Científicas & Física Disruptiva",
        "icon": "🔬",
        "badge": "Ciencia Disruptiva ⚡",
        "short_topics": [
            "Vantablack y los materiales ultra-negros que absorben el 99.96% de la luz haciendo invisible el volumen",
            "El condensado de Bose-Einstein: El quinto estado de la materia donde miles de átomos actúan como uno solo",
        ],
        "long_topics": [
            "El experimento de la doble rendija explicado fácil: Por qué el universo cuántico cambia cuando decides medirlo",
            "El grafeno y los metamateriales del futuro: Un solo átomo de carbono 200 veces más resistente que el acero",
        ],
    },
    "expedientes_secretos": {
        "name": "🕵️ Expedientes Clasificados & Enigmas",
        "icon": "🕵️",
        "badge": "Expedientes 📁",
        "short_topics": [
            "El Manuscrito Voynich: El libro ilustrado medieval de plantas desconocidas que ningún lingüista ni IA ha descifrado",
            "El único secuestro aéreo sin resolver de EE.UU.: La historia de D.B. Cooper tras saltar en paracaídas",
        ],
        "long_topics": [
            "La Operación Mincemeat: El ingenioso engaño de inteligencia militar con un cadáver falso que cambió el curso de 1943",
            "El incidente del Paso Dyatlov en 1959: Lo que dicen las autopsias, los diarios y las simulaciones físicas modernas",
        ],
    },
}

# Mantener compatibilidad hacia atrás con la clave `topics` = short_topics + long_topics
for _cat_data in DEEP_TOPICS_POOL.values():
    _shorts = list(_cat_data.get("short_topics") or [])
    _longs = list(_cat_data.get("long_topics") or [])
    if not _cat_data.get("topics"):
        _cat_data["topics"] = _shorts + _longs


_LONG_TOPIC_HINT_RE = re.compile(
    r"\b(historia\s+completa|evoluci[oó]n|imperio|guerra|ingenier[ií]a|sistema\s+\w+|"
    r"c[oó]mo\s+funciona\s+realmente|los\s+\d+\s+|secretos?\s+de|gu[ií]a|cronolog[ií]a|"
    r"misterios?\s+sin\s+resolver|vida\s+cotidiana|auge\s+y\s+ca[ií]da|expedici[oó]n|"
    r"paso\s+a\s+paso|transformaci[oó]n|arquitectura|odisea|cap[ií]tulos?)\b",
    flags=re.IGNORECASE,
)
_SHORT_TOPIC_HINT_RE = re.compile(
    r"\b(por\s+qu[eé]\s+(?:nos|se|el|la|tu|tus|las|los)|cu[aá]nto|el\s+[uú]nico|"
    r"el\s+m[aá]s\s+peque[ñn]o|el\s+m[aá]s\s+grande|dato\s+curioso|cosquillas|"
    r"bostezar|estornud|dedos\s+en\s+el\s+agua|d[eé]j[aà]\s*vu|punto\s+ciego|"
    r"piel\s+de\s+gallina|ruboriz|hormiga|miel\s+.*3,?000|petricor)\b",
    flags=re.IGNORECASE,
)


def classify_topic_format_fit(topic_text: str, category: Optional[str] = None) -> str:
    """Clasifica si un tema encaja mejor en 'shorts', 'long' o 'both'."""
    norm = re.sub(r"\s+", " ", (topic_text or "").strip().lower())
    if not norm:
        return "both"

    alias_map = {
        "misterio": "expedientes_secretos",
        "terror": "expedientes_secretos",
        "lugares_mundo": "datos_mexico",
    }
    resolved_cat = alias_map.get(category or "", category or "")
    cats_to_check = (
        [DEEP_TOPICS_POOL[resolved_cat]]
        if resolved_cat in DEEP_TOPICS_POOL
        else list(DEEP_TOPICS_POOL.values())
    )
    for cdata in cats_to_check:
        if any(t.strip().lower() == norm for t in (cdata.get("short_topics") or [])):
            return "shorts"
        if any(t.strip().lower() == norm for t in (cdata.get("long_topics") or [])):
            return "long"

    if _LONG_TOPIC_HINT_RE.search(norm):
        return "long"
    if _SHORT_TOPIC_HINT_RE.search(norm):
        return "shorts"
    return "both"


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


def get_diverse_topics(
    category: Optional[str] = None,
    count: int = 8,
    refresh: bool = False,
    duration_mode: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Devuelve una selección variada de temas diferenciando entre formato Short y Video Largo."""
    results: List[Dict[str, Any]] = []

    alias_map = {
        "misterio": "expedientes_secretos",
        "terror": "expedientes_secretos",
        "lugares_mundo": "datos_mexico",
    }
    resolved_cat = alias_map.get(category or "", category or "")

    dur_norm = (duration_mode or "").strip().lower()
    if dur_norm == "shorts":
        target_fmt = "shorts"
    elif dur_norm in ("youtube_2_3m", "youtube_4_6m", "youtube_8_10m", "long"):
        target_fmt = "long"
    else:
        target_fmt = "all"

    def _pick_pool_items(cat_id: str, cdata: Dict[str, Any], limit: int) -> List[Dict[str, Any]]:
        s_list = [(t, "shorts") for t in (cdata.get("short_topics") or [])]
        l_list = [(t, "long") for t in (cdata.get("long_topics") or [])]
        if target_fmt == "shorts":
            chosen = s_list or l_list
        elif target_fmt == "long":
            chosen = l_list or s_list
        else:
            chosen = s_list + l_list

        random.shuffle(chosen)
        out_items: List[Dict[str, Any]] = []
        for title, fmt in chosen[:limit]:
            out_items.append({
                "title": title,
                "category_id": cat_id,
                "category_name": cdata["name"],
                "icon": cdata["icon"],
                "badge": cdata["badge"],
                "recommended_format": fmt,
                "format_badge": "📱 Short" if fmt == "shorts" else "🎬 Video Largo",
                "depth_reason": "1 dato directo de alto impacto" if fmt == "shorts" else "Alto trasfondo · ideal para capítulos",
            })
        return out_items

    if resolved_cat and resolved_cat in DEEP_TOPICS_POOL:
        results.extend(_pick_pool_items(resolved_cat, DEEP_TOPICS_POOL[resolved_cat], count))
    else:
        priority_cats = ["datos_mexico", "cuerpo_humano", "historia_mexico", "curiosidades"]
        random.shuffle(priority_cats)
        per_cat = max(1, count // len(priority_cats))
        for cat_id in priority_cats:
            results.extend(_pick_pool_items(cat_id, DEEP_TOPICS_POOL[cat_id], per_cat))

    if refresh:
        try:
            live = fetch_live_wikipedia_topics(category=resolved_cat, count=2)
            live_fmt = "long" if target_fmt == "long" else "shorts"
            for l_topic in live:
                if not any(r["title"].lower() == l_topic.lower() for r in results):
                    results.insert(0, {
                        "title": l_topic,
                        "category_id": resolved_cat or "datos_mexico",
                        "category_name": "🌐 Descubrimiento en Vivo (Wikipedia)",
                        "icon": "🌐",
                        "badge": "Wikipedia en Vivo ★",
                        "recommended_format": live_fmt,
                        "format_badge": "📱 Short" if live_fmt == "shorts" else "🎬 Video Largo",
                        "depth_reason": "Descubierto en vivo · adaptable al formato",
                    })
                    if len(results) > count:
                        results.pop()
        except Exception:
            pass

    return results[:count]
