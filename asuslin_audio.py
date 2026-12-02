# SPDX-License-Identifier: MIT
"""Motor de sonido espacial de Asuslin.

No usa EasyEffects ni plugins externos: arma una cadena de filtros con los
bloques que ya trae PipeWire (biquads, mezcladores y retardos) y la corre en
su propio proceso `pipewire -c …` como servicio de usuario de systemd
(asuslin-sound.service).

La cadena se registra en WirePlumber como «filtro inteligente» (filter.smart)
pegado a las bocinas internas: el sonido que va a las bocinas pasa por él y el
de audífonos, Bluetooth o HDMI no se toca.

Cadena por canal (estéreo):

  entrada ─► Medio/Lado ─┬─ Medio ─► claridad de voz ─────┐
                         └─ Lado ──► ensanchar + ambiente ──┤
                                                            ▼
           salida ◄─ ganancia ◄─ ecualizador 10 bandas ◄─ graves ◄─ protección ◄─ L/R

Todos los valores se pueden cambiar en vivo (pw-cli set-param) sin cortar el audio.
"""

import glob
import json
import math
import os
import re
import shutil
import subprocess

CONFIG_DIR = os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"), "asuslin")
SETTINGS_FILE = os.path.join(CONFIG_DIR, "sound.json")
PW_CONF = os.path.join(CONFIG_DIR, "sound-pipewire.conf")
UNIT_NAME = "asuslin-sound.service"
UNIT_FILE = os.path.join(os.path.dirname(CONFIG_DIR), "systemd", "user", UNIT_NAME)
NODE_NAME = "asuslin_sound"
HP_NODE_NAME = "asuslin_sound_hp"   # cadena para audífonos (jack, USB o Bluetooth)
HP_NODE_DESC = "Asuslin · Sonido espacial (audífonos)"
STATUS_FILE = os.path.join(os.environ.get("XDG_RUNTIME_DIR") or CONFIG_DIR, "asuslin-sound.json")
AUTO_UNIT = "asuslin-sound-auto.service"
AUTO_UNIT_FILE = os.path.join(os.path.dirname(UNIT_FILE), AUTO_UNIT)
HERE = os.path.dirname(os.path.realpath(__file__))
# Plugin propio (asuslin_dsp.c) con nivelador, virtualizador, graves virtuales y limitador.
# Si no está compilado, la cadena funciona igual con solo los bloques de PipeWire.
DSP_SO = os.path.join(HERE, "asuslin_dsp.so")
NODE_DESC = "Asuslin · Sonido espacial"

EQ_FREQS = (31, 62, 125, 250, 500, 1000, 2000, 4000, 8000, 16000)
EQ_Q = 1.41
BASS_FREQ = 150.0
VOICE_FREQ, VOICE_Q = 2800.0, 0.9
SIDE_HP = 200.0          # el lado (S) solo se ensancha arriba de esto: los graves quedan al centro
AMB_DELAYS = (0.011, 0.017)  # retardos distintos L/R: el ambiente se siente alrededor y no como eco

# ───────────────────────── detección de bocinas ─────────────────────────


def _rd(path, default=""):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return default


# Amplificadores inteligentes (uno por bocina) que expone el kernel
AMPS = (
    ("cs35l41", "Cirrus Logic CS35L41"),
    ("cs35l56", "Cirrus Logic CS35L56"),
    ("tas2781", "Texas Instruments TAS2781"),
    ("tas2563", "Texas Instruments TAS2563"),
)

# Certificación de audio que ASUS anuncia por línea de producto. El hardware no
# reporta la marca, así que se deduce del modelo (DMI).
BRANDS = (
    (r"zenbook|proart|zenbook duo|expertbook b9", "Harman Kardon", "harman-kardon"),
    (r"vivobook (pro|s)\b|vivobook s\d|vivobook pro", "Harman Kardon", "harman-kardon"),
    (r"rog|tuf|strix|zephyrus|flow", "ROG (Dolby Atmos en Windows)", "gaming"),
    (r"vivobook|expertbook|asus laptop", "ASUS SonicMaster", "generic"),
)

# Curvas de corrección por tipo de bocina (dB por banda de EQ_FREQS) y filtro de
# protección. No es la afinación de fábrica (esa vive en el driver de Windows):
# compensa lo típico de cada tipo de bocina de laptop.
SPEAKER_PROFILES = {
    "harman-kardon": {
        "name": "Harman Kardon",
        "hp": 110.0,
        "eq": [0, 0, 1.5, 2.0, 0.5, -0.5, -1.5, -0.5, 1.5, 2.0],
        "about": "Bocinas pequeñas afinadas por Harman Kardon: se refuerza el cuerpo (125–250 Hz) "
                 "y el brillo, y se suaviza la zona 2 kHz que en bocinas de laptop suena «a lata».",
    },
    "gaming": {
        "name": "Laptop gamer",
        "hp": 100.0,
        "eq": [0, 0, 1.0, 1.0, 0, 0, -1.0, 0.5, 1.0, 1.0],
        "about": "Bocinas más grandes: corrección ligera.",
    },
    "generic": {
        "name": "Bocinas de laptop",
        "hp": 130.0,
        "eq": [0, 0, 1.0, 2.0, 0.5, -0.5, -1.5, 0, 1.0, 1.5],
        "about": "Corrección general para bocinas pequeñas de laptop.",
    },
}


def _speaker_sink():
    """Nombre del sink de las bocinas internas en PipeWire, o None."""
    try:
        out = subprocess.run(["pactl", "--format=json", "list", "sinks"], capture_output=True,
                             text=True, timeout=3).stdout
        sinks = json.loads(out or "[]")
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None
    best = None
    for s in sinks:
        p = s.get("properties", {})
        if p.get("device.api") != "alsa" or p.get("node.name") == NODE_NAME:
            continue
        text = " ".join([s.get("name", ""), s.get("active_port") or "", p.get("device.profile.name", ""),
                         " ".join(x.get("name", "") for x in s.get("ports", []))]).lower()
        if "hdmi" in text or "displayport" in text:
            continue
        if "speaker" in text:
            return s["name"]
        best = best or s["name"]
    return best


def detect_speakers():
    dmi = "/sys/class/dmi/id"
    vendor = _rd(f"{dmi}/sys_vendor")
    product = _rd(f"{dmi}/product_name")
    family = _rd(f"{dmi}/product_family")

    codec = None
    for f in sorted(glob.glob("/proc/asound/card*/codec#*")):
        m = re.search(r"^Codec: (.+)$", _rd(f), re.M)
        if m and "HDMI" not in m.group(1):
            codec = m.group(1)
            break

    amps = []
    seen = set()
    for key, name in AMPS:
        devs = {os.path.basename(d) for d in glob.glob(f"/sys/bus/i2c/devices/*{key}*")
                + glob.glob(f"/sys/bus/spi/devices/*{key}*")}
        devs = {d for d in devs if d not in seen}
        seen |= devs
        # Algunas variantes exponen el mismo chip como «-hda.0», «-hda.1»… uno por bocina.
        n = len([d for d in devs if re.search(r"\.\d+$", d)]) or len(devs)
        if n:
            amps.append((name, n))
    n_amp = sum(n for _, n in amps)

    brand, profile = None, "generic"
    if "ASUS" in vendor.upper():
        text = f"{family} {product}".lower()
        for pattern, b, prof in BRANDS:
            if re.search(pattern, text):
                brand, profile = b, prof
                break

    return {
        "model": product.replace("_", " / ") or "Desconocido",
        "family": family,
        "codec": codec,
        "amps": amps,
        "speakers": n_amp if n_amp >= 2 else 2,
        "speakers_exact": n_amp >= 2,
        "brand": brand,
        "profile": profile,
        "sink": _speaker_sink(),
    }


# ───────────────────────── modos y ajustes ─────────────────────────

TONES = {
    "balanced": ("Equilibrado", [0] * 10),
    "warm": ("Cálido", [0, 0, 1.5, 1.5, 0.5, 0, -0.5, -1.0, -1.0, -1.5]),
    "detailed": ("Detallado", [0, 0, -0.5, -0.5, 0, 0, 0.5, 1.5, 2.0, 2.0]),
    "custom": ("Personalizado", None),
}

# spatial / bass / voice van de 0 a 100
MODES = {
    "music": {"name": "Música", "icon": "audio-x-generic-symbolic",
              "sub": "Escenario amplio y graves con cuerpo",
              "spatial": 45, "bass": 55, "voice": 10, "leveler": False, "tone": "balanced"},
    "movies": {"name": "Películas", "icon": "video-x-generic-symbolic",
               "sub": "Sonido envolvente, diálogos claros y volumen parejo",
               "spatial": 75, "bass": 60, "voice": 45, "leveler": True, "tone": "balanced"},
    "games": {"name": "Juegos", "icon": "input-gaming-symbolic",
              "sub": "Ubicación precisa: pasos y detalles más notorios",
              "spatial": 80, "bass": 45, "voice": 20, "leveler": False, "tone": "detailed"},
    "voice": {"name": "Voz", "icon": "user-available-symbolic",
              "sub": "Llamadas, clases y pódcast",
              "spatial": 0, "bass": 15, "voice": 70, "leveler": True, "tone": "balanced"},
}
MODE_KEYS = ("spatial", "bass", "voice", "leveler", "tone", "eq")

# Estilos: «spatial» es la cadena propia de Asuslin (con modos y ajustes); «zenbook» recrea el
# preset «Zenbook» de EasyEffects con los mismos valores (bass_enhancer → compressor →
# stereo_tools → limiter). Los modos y ajustes no aplican en «zenbook»: suena siempre igual.
STYLES = {
    "spatial": ("Espacial de Asuslin", "Modos automáticos, ecualizador y sonido envolvente"),
    "zenbook": ("Preset Zenbook (como EasyEffects)",
                "Graves realzados, compresor, estéreo más abierto y limitador: igual que tu preset de EasyEffects"),
}
ZENBOOK = {
    # bass_enhancer#0 (Calf): amount en dB, harmonics, blend, scope en Hz
    "bass": {"Amount": 4.0, "Drive": 8.5, "Blend": 0.0, "Scope": 120.0},
    # compressor#0 (LSP, Downward): detector RMS del centro
    "comp": {"Threshold": -24.0, "Ratio": 3.0, "Knee": -6.0, "Attack": 15.0, "Release": 150.0, "Makeup": 6.0},
    # stereo_tools#0 (Calf): stereo-base 0.3 → L' = (1+b)·L − b·R
    "stereo_base": 0.3,
    # limiter#0 (LSP): entrada +7 dB, umbral −1 dB y «gain boost» (+1 dB a la salida) es lo
    # mismo que +8 dB limitando a 0 dBFS. Release corto como el «Herm Thin» de 50 ms.
    "lim": {"Gain": 8.0, "Ceiling": 0.0, "Release": 0.015, "Bass limit": 0.0},
}


def default_mode(key):
    m = {k: MODES[key][k] for k in ("spatial", "bass", "voice", "leveler", "tone")}
    m["eq"] = [0.0] * 10
    return m


def load_settings():
    # auto: elige el modo según lo que suena · boost: volumen extra (0–100) con el limitador
    # headphones: aplicar también en audífonos (con su propia cadena binaural)
    s = {"enabled": False, "mode": "music", "auto": True, "headphones": True, "boost": 50, "correction": True,
         "style": "spatial", "modes": {}}
    try:
        with open(SETTINGS_FILE) as f:
            s.update(json.load(f))
    except (OSError, ValueError):
        pass
    for k in MODES:
        m = default_mode(k)
        m.update({x: v for x, v in s["modes"].get(k, {}).items() if x in MODE_KEYS})
        s["modes"][k] = m
    if s["mode"] not in MODES:
        s["mode"] = "music"
    if s["style"] not in STYLES:
        s["style"] = "spatial"
    return s


def save_settings(s):
    os.makedirs(CONFIG_DIR, exist_ok=True)
    tmp = SETTINGS_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(s, f, indent=1)
    os.replace(tmp, SETTINGS_FILE)


# ───────────────────────── cálculo de parámetros ─────────────────────────

def _biquad(kind, f0, q, gain_db, fs=48000.0):
    """Coeficientes RBJ normalizados (b0,b1,b2,a1,a2)."""
    a = 10 ** (gain_db / 40)
    w = 2 * math.pi * f0 / fs
    cw, sw = math.cos(w), math.sin(w)
    alpha = sw / (2 * q)
    if kind == "peaking":
        b = (1 + alpha * a, -2 * cw, 1 - alpha * a)
        den = (1 + alpha / a, -2 * cw, 1 - alpha / a)
    elif kind == "lowshelf":
        s = 2 * math.sqrt(a) * alpha
        b = (a * ((a + 1) - (a - 1) * cw + s), 2 * a * ((a - 1) - (a + 1) * cw), a * ((a + 1) - (a - 1) * cw - s))
        den = ((a + 1) + (a - 1) * cw + s, -2 * ((a - 1) + (a + 1) * cw), (a + 1) + (a - 1) * cw - s)
    else:  # highpass
        b = ((1 + cw) / 2, -(1 + cw), (1 + cw) / 2)
        den = (1 + alpha, -2 * cw, 1 - alpha)
    return [x / den[0] for x in b] + [den[1] / den[0], den[2] / den[0]]


def _mag_db(coefs, f, fs=48000.0):
    w = 2 * math.pi * f / fs
    z1 = complex(math.cos(-w), math.sin(-w))
    z2 = z1 * z1
    b0, b1, b2, a1, a2 = coefs
    return 20 * math.log10(abs((b0 + b1 * z1 + b2 * z2) / (1 + a1 * z1 + a2 * z2)) + 1e-12)


def has_dsp():
    return os.path.exists(DSP_SO)


def has_zenbook():
    """El estilo Zenbook necesita la versión del plugin con realce de graves y compresor."""
    try:
        with open(DSP_SO, "rb") as f:
            return b"asuslin_comp" in f.read()
    except OSError:
        return False


def style(settings):
    st = settings.get("style", "spatial")
    return "zenbook" if st == "zenbook" and has_zenbook() else "spatial"


LOUD_FROM, LOUD_TO = 0.55, 0.95   # volumen de las bocinas donde empieza / termina la protección


def speaker_loudness(sink=None):
    """Qué tan cerca del tope está el volumen de las bocinas: 0 hasta el 55 %, 1 desde el 95 %.
    El volumen se aplica DESPUÉS de la cadena, así que la cadena no lo ve por sí sola: sin esto,
    al tope los graves y el refuerzo llegan completos y las bocinas suenan «roncas»."""
    sink = sink or _speaker_sink()
    if not sink:
        return 0.0
    try:
        out = subprocess.run(["pactl", "get-sink-volume", sink], capture_output=True, text=True, timeout=2).stdout
    except (OSError, subprocess.TimeoutExpired):
        return 0.0
    vols = [int(x) / 100 for x in re.findall(r"(\d+)%", out)]
    if not vols:
        return 0.0
    k = (max(vols) - LOUD_FROM) / (LOUD_TO - LOUD_FROM)
    return round(min(1.0, max(0.0, k)), 1)   # en pasos de 0.1: no se reajusta con cada tecla


def compute(settings, speaker_profile="generic", mode=None, device="speakers", loud=None):
    """Traduce los ajustes del usuario a valores de los nodos de la cadena.
    device: «speakers» (bocinas internas) o «headphones» (audífonos).
    loud: 0–1, qué tan alto está el volumen de las bocinas (None = leerlo ahora)."""
    if style(settings) == "zenbook":
        return {"style": "zenbook", "device": device, "dsp": True}
    m = settings["modes"][mode or settings["mode"]]
    hp_dev = device == "headphones"
    prof = SPEAKER_PROFILES.get(speaker_profile, SPEAKER_PROFILES["generic"])
    corr = prof["eq"] if settings.get("correction", True) and not hp_dev else [0] * 10
    tone = TONES.get(m["tone"], TONES["balanced"])[1] or m["eq"]
    eq = [round(c + t, 2) for c, t in zip(corr, tone)]
    dsp = has_dsp()

    s = m["spatial"] / 100
    b = m["bass"] / 100
    # Con el virtualizador (xtc) el ensanche M/S se modera: los dos juntos sonarían exagerados.
    width = 1.0 + (0.4 if dsp else 1.1) * s
    amb = 0.22 * s
    xtc = 0.5 * s
    bass = (5.0 if dsp else 8.0) * b   # dB de realce real; el resto lo ponen los graves virtuales
    voice = 7.0 * m["voice"] / 100
    hp = prof["hp"] if settings.get("correction", True) else 60.0
    if hp_dev:
        # Los audífonos sí reproducen los graves: sin corte, sin graves virtuales y sin
        # cancelación de cruce (cada oído ya oye un solo canal). La espacialidad la da
        # el efecto binaural, y no se sube el volumen para cuidar los oídos.
        hp, width, amb, xtc, bass = 20.0, 1.0 + 0.3 * s, 0.10 * s, 0.0, 6.0 * b
        loud = 0.0
    elif loud is None:
        loud = speaker_loudness()
    vb_amount = b
    if loud:
        # Protección por volumen (como hacen los sistemas de sonido de fábrica): al subir hacia
        # el tope se quitan los graves que la bocina ya no puede mover sin distorsionar.
        bass *= 1 - 0.7 * loud
        vb_amount *= 1 - 0.4 * loud
        hp += 50.0 * loud
        eq = [round(g * (1 - 0.75 * loud), 2) if i < 4 and g > 0 else g for i, g in enumerate(eq)]

    if dsp:
        # El limitador evita la saturación, así que no hace falta bajar la ganancia antes.
        pre = 0.0
    else:
        filters = [_biquad("lowshelf", BASS_FREQ, 0.707, bass), _biquad("highpass", hp, 0.707, 0)]
        filters += [_biquad("peaking", f, EQ_Q, g) for f, g in zip(EQ_FREQS, eq) if g]
        peak = 0.0
        for i in range(121):
            f = 20 * 1000 ** (i / 120)
            resp = sum(_mag_db(c, f) for c in filters)
            if 1500 < f < 5000:
                resp += voice * 0.5  # la voz solo actúa sobre el centro
            peak = max(peak, resp)
        # Contenido muy abierto (todo en un canal) crece (1 + w)/2 al ensancharlo. Es raro,
        # así que solo se reserva la mitad de ese margen.
        peak += 0.5 * 20 * math.log10((1 + width + amb) / 2)
        pre = -min(6.0, max(0.0, peak))

    return {
        "width": width - 1.0, "amb": amb, "bass": bass, "voice": voice, "hp": hp, "eq": eq,
        "pre_db": pre, "pre": 10 ** (pre / 20), "dsp": dsp,
        "xtc": xtc, "vbass": vb_amount, "vbass_freq": max(80.0, hp * 1.25),
        "leveler": 1.0 if m.get("leveler") else 0.0,
        # El refuerzo de volumen se retira al acercarse al tope: ahí ya no hace falta y satura.
        "boost": 0.0 if hp_dev else 8.0 * settings.get("boost", 50) / 100 * (1 - loud),
        "ceiling": -1.0 - 1.0 * loud, "bass_limit": -12.0 * loud, "loud": loud,
        "device": device, "binaural": 0.35 + 0.65 * s if hp_dev else 0.0, "room": 0.9 * s if hp_dev else 0.0,
    }


def control_params(p):
    """Lista nombre/valor para pw-cli set-param (y para el estado inicial de la cadena)."""
    if p.get("style") == "zenbook":
        return []   # valores fijos: van en la configuración de la cadena
    out = [("mix_l:Gain 3", p["width"]), ("mix_r:Gain 3", -p["width"]),
           ("mix_l:Gain 4", p["amb"]), ("mix_r:Gain 4", -p["amb"]),
           ("voice:Gain", p["voice"])]
    for ch in "lr":
        out += [(f"hp_{ch}:Freq", p["hp"]), (f"bass_{ch}:Gain", p["bass"]), (f"out_{ch}:Gain 1", p["pre"])]
        out += [(f"eq{i}_{ch}:Gain", g) for i, g in enumerate(p["eq"])]
    if p["dsp"]:
        out += [("lev:Amount", p["leveler"]), ("lim:Gain", p["boost"]),
                ("lim:Ceiling", p["ceiling"]), ("lim:Bass limit", p["bass_limit"])]
        if p["device"] == "headphones":
            out += [("bin:Amount", p["binaural"]), ("bin:Room", p["room"])]
        else:
            out += [("xtc:Amount", p["xtc"]), ("vb:Amount", p["vbass"]), ("vb:Freq", p["vbass_freq"])]
    return out


# ───────────────────────── configuración de PipeWire ─────────────────────────

def _node(kind, name, label, control=None, config=None, plugin=None):
    s = f'{{ type = {kind} name = {name} label = {label}'
    if plugin:
        s += f' plugin = "{plugin}"'
    if config:
        s += " config = { " + " ".join(f'"{k}" = {v}' for k, v in config.items()) + " }"
    if control:
        s += " control = { " + " ".join(f'"{k}" = {v:.4f}' for k, v in control.items()) + " }"
    return s + " }"


def _zenbook_graph():
    """Nodos, enlaces, entradas y salidas del preset Zenbook de EasyEffects."""
    z = ZENBOOK
    b = z["stereo_base"]
    nodes = [
        _node("ladspa", "be", "asuslin_bassenh", z["bass"], plugin=DSP_SO),
        _node("ladspa", "comp", "asuslin_comp", z["comp"], plugin=DSP_SO),
        _node("builtin", "st_l", "mixer", {"Gain 1": 1.0 + b, "Gain 2": -b}),
        _node("builtin", "st_r", "mixer", {"Gain 1": 1.0 + b, "Gain 2": -b}),
        _node("ladspa", "lim", "asuslin_limiter5", z["lim"], plugin=DSP_SO),
    ]
    links = [("be:Out L", "comp:In L"), ("be:Out R", "comp:In R"),
             ("comp:Out L", "st_l:In 1"), ("comp:Out R", "st_l:In 2"),
             ("comp:Out R", "st_r:In 1"), ("comp:Out L", "st_r:In 2"),
             ("st_l:Out", "lim:In L"), ("st_r:Out", "lim:In R")]
    return nodes, links, ["be:In L", "be:In R"], ["lim:Out L", "lim:Out R"]


def _module(p, node_name, desc, smart):
    """Un módulo filter-chain con la cadena completa para p["device"]."""
    if p.get("style") == "zenbook":
        nodes, links, inputs, outputs = _zenbook_graph()
        return _module_text(nodes, links, inputs, outputs, node_name, desc, smart)
    ctl = {}
    for k, v in control_params(p):
        node, port = k.split(":", 1)
        ctl.setdefault(node, {})[port] = v

    nodes, links = [], []
    L = links.append

    nodes += [
        _node("builtin", "in_l", "copy"), _node("builtin", "in_r", "copy"),
        # Medio y lado
        _node("builtin", "mid", "mixer", {"Gain 1": 0.5, "Gain 2": 0.5}),
        _node("builtin", "side", "mixer", {"Gain 1": 0.5, "Gain 2": -0.5}),
        _node("builtin", "voice", "bq_peaking", {"Freq": VOICE_FREQ, "Q": VOICE_Q, **ctl["voice"]}),
        _node("builtin", "side_hp", "bq_highpass", {"Freq": SIDE_HP, "Q": 0.707}),
        _node("builtin", "amb_d_l", "delay", {"Delay (s)": AMB_DELAYS[0]}, {"max-delay": 0.05}),
        _node("builtin", "amb_d_r", "delay", {"Delay (s)": AMB_DELAYS[1]}, {"max-delay": 0.05}),
        _node("builtin", "amb_lp_l", "bq_lowpass", {"Freq": 6000.0, "Q": 0.707}),
        _node("builtin", "amb_lp_r", "bq_lowpass", {"Freq": 6000.0, "Q": 0.707}),
        _node("builtin", "mix_l", "mixer", {"Gain 1": 1.0, "Gain 2": 1.0, **ctl["mix_l"]}),
        _node("builtin", "mix_r", "mixer", {"Gain 1": 1.0, "Gain 2": -1.0, **ctl["mix_r"]}),
    ]
    for ch in "lr":
        L((f"in_{ch}:Out", f"mid:In {1 if ch == 'l' else 2}"))
        L((f"in_{ch}:Out", f"side:In {1 if ch == 'l' else 2}"))
    L(("mid:Out", "voice:In"))
    L(("side:Out", "side_hp:In"))
    for ch in "lr":
        L(("voice:Out", f"mix_{ch}:In 1"))
        L(("side:Out", f"mix_{ch}:In 2"))
        L(("side_hp:Out", f"mix_{ch}:In 3"))
        L(("side_hp:Out", f"amb_d_{ch}:In"))
        L((f"amb_d_{ch}:Out", f"amb_lp_{ch}:In"))
        L((f"amb_lp_{ch}:Out", f"mix_{ch}:In 4"))

        chain = [_node("builtin", f"hp_{ch}", "bq_highpass", {"Q": 0.707, **ctl[f"hp_{ch}"]}),
                 _node("builtin", f"bass_{ch}", "bq_lowshelf", {"Freq": BASS_FREQ, "Q": 0.707, **ctl[f"bass_{ch}"]})]
        names = [f"hp_{ch}", f"bass_{ch}"]
        for i, f in enumerate(EQ_FREQS):
            chain.append(_node("builtin", f"eq{i}_{ch}", "bq_peaking",
                               {"Freq": float(f), "Q": EQ_Q, **ctl[f"eq{i}_{ch}"]}))
            names.append(f"eq{i}_{ch}")
        chain.append(_node("builtin", f"out_{ch}", "mixer", ctl[f"out_{ch}"]))
        names.append(f"out_{ch}")
        nodes += chain
        L((f"mix_{ch}:Out", f"{names[0]}:In"))
        for a, b in zip(names, names[1:]):
            L((f"{a}:Out", f"{b}:In" if not b.startswith("out_") else f"{b}:In 1"))

    inputs, outputs = ["in_l:In", "in_r:In"], ["out_l:Out", "out_r:Out"]
    if p["dsp"]:
        # bocinas:    nivelador → (cadena) → virtualizador → graves virtuales → limitador
        # audífonos:  nivelador → (cadena) → binaural → limitador
        nodes += [
            _node("ladspa", "lev", "asuslin_leveler",
                  {"Target": -20.0, "Max gain": 6.0 if p["device"] == "headphones" else 9.0, **ctl["lev"]},
                  plugin=DSP_SO),
            _node("ladspa", "lim", "asuslin_limiter", {"Release": 0.08, **ctl["lim"]},
                  plugin=DSP_SO),
        ]
        if p["device"] == "headphones":
            nodes.append(_node("ladspa", "bin", "asuslin_binaural", ctl["bin"], plugin=DSP_SO))
            post = ["bin"]
        else:
            nodes += [_node("ladspa", "xtc", "asuslin_xtc", {"Delay": 0.15, **ctl["xtc"]}, plugin=DSP_SO),
                      _node("ladspa", "vb", "asuslin_vbass", ctl["vb"], plugin=DSP_SO)]
            post = ["xtc", "vb"]
        L(("lev:Out L", "in_l:In"))
        L(("lev:Out R", "in_r:In"))
        L(("out_l:Out", f"{post[0]}:In L"))
        L(("out_r:Out", f"{post[0]}:In R"))
        for a, b in zip(post, post[1:] + ["lim"]):
            for ch in "LR":
                L((f"{a}:Out {ch}", f"{b}:In {ch}"))
        inputs, outputs = ["lev:In L", "lev:In R"], ["lim:Out L", "lim:Out R"]
    return _module_text(nodes, links, inputs, outputs, node_name, desc, smart)


def _module_text(nodes, links, inputs, outputs, node_name, desc, smart):
    nodes_s = "\n                    ".join(nodes)
    links_s = "\n                    ".join(f'{{ output = "{o}" input = "{i}" }}' for o, i in links)
    smart_s = "\n                ".join(smart)
    return f"""    {{ name = libpipewire-module-filter-chain
        args = {{
            node.description = "{desc}"
            media.name       = "{desc}"
            filter.graph = {{
                nodes = [
                    {nodes_s}
                ]
                links = [
                    {links_s}
                ]
                inputs  = [ {" ".join(f'"{x}"' for x in inputs)} ]
                outputs = [ {" ".join(f'"{x}"' for x in outputs)} ]
            }}
            audio.channels = 2
            audio.position = [ FL FR ]
            capture.props = {{
                node.name   = "{node_name}"
                media.class = Audio/Sink
                filter.smart = true
                {smart_s}
            }}
            playback.props = {{
                node.name    = "{node_name}.output"
                node.passive = true
            }}
        }}
    }}"""


def build_conf(settings, speaker_profile, target_sink, mode=None, node_name=NODE_NAME, hp_node_name=HP_NODE_NAME):
    """Configuración de PipeWire: cadena de bocinas y, con el plugin, la de audífonos.
    La de audífonos empieza desactivada; el servicio automático la conecta a los audífonos
    que estén sonando (por los metadatos «filters» de WirePlumber)."""
    mods = [_module(compute(settings, speaker_profile, mode), node_name, NODE_DESC,
                    ['filter.smart.name = "asuslin-sound"']
                    + ([f'filter.smart.target = {{ node.name = "{target_sink}" }}'] if target_sink else []))]
    if has_dsp():
        mods.append(_module(compute(settings, speaker_profile, mode, "headphones"), hp_node_name, HP_NODE_DESC,
                            ['filter.smart.name = "asuslin-sound-hp"', "filter.smart.disabled = true",
                             'filter.smart.target = { node.name = "asuslin-sin-audifonos" }']))
    mods_s = "\n".join(mods)
    return f"""# Generado por Asuslin: no lo edites a mano, se reescribe desde la app.
context.properties = {{
    log.level = 0
}}
context.spa-libs = {{
    audio.convert.* = audioconvert/libspa-audioconvert
    support.*       = support/libspa-support
}}
context.modules = [
    {{ name = libpipewire-module-rt flags = [ ifexists nofail ] }}
    {{ name = libpipewire-module-protocol-native }}
    {{ name = libpipewire-module-client-node }}
    {{ name = libpipewire-module-adapter }}
{mods_s}
]
"""


UNIT = f"""[Unit]
Description=Asuslin: sonido espacial para las bocinas
After=pipewire.service wireplumber.service
BindsTo=pipewire.service

[Service]
Type=simple
ExecStart=/usr/bin/pipewire -c {PW_CONF}
Restart=on-failure
Slice=session.slice

[Install]
WantedBy=pipewire.service
"""


# ───────────────────────── detección del contenido ─────────────────────────
# Como el modo «dinámico» de otros sistemas de sonido: mira qué programa suena (y el
# título de la pestaña en navegadores) y elige el modo. Las reglas van de lo más
# específico a lo más general; gana la primera que coincide.

CONTENT_RULES = (
    # (modo, programas, palabras en el título)
    ("voice", ("discord", "zoom", "teams", "skype", "slack", "telegram", "signal", "whatsapp", "webex",
               "element", "mumble", "teamspeak", "jitsi", "vesktop", "webcord"),
     ("meet", "meet.google", "google meet", "zoom", "microsoft teams", "discord", "whatsapp", "jitsi", "webex",
      "llamada", "videollamada", "podcast", "pódcast", "audiolibro", "audiobook", "spotify – podcast")),
    ("games", ("steam", "wine", "wine64", "wine-preloader", "proton", "gamescope", "lutris", "heroic",
               "retroarch", "minecraft", "dolphin-emu", "pcsx2", "rpcs3", "yuzu", "ryujinx", "cemu",
               "ppsspp", "duckstation", "itch", "bottles"),
     ("steam", "itch.io", "now.gg", "poki", "geforce now", "xbox cloud", "crazygames")),
    ("music", ("spotify", "rhythmbox", "lollypop", "amberol", "elisa", "clementine", "strawberry",
               "audacious", "cmus", "tidal-hifi", "deezer", "g4music", "gapless", "tauon", "cider",
               "quodlibet", "deadbeef", "mpd", "ncspot", "shortwave", "sublime-music", "feishin"),
     ("youtube music", "spotify", "soundcloud", "deezer", "tidal", "apple music", "bandcamp",
      "music video", "official video", "video oficial", "videoclip", "official audio", "audio oficial",
      "lyric", "letra", "(audio)", "[audio]", "ft.", "feat.", "remix", "playlist", "album", "álbum",
      " live at ", "en vivo", "radio")),
    ("movies", ("mpv", "vlc", "totem", "celluloid", "clapper", "showtime", "kodi", "stremio", "haruna",
                "smplayer", "mplayer", "dragon", "jellyfin", "plex", "parole", "io.github.celluloid"),
     ("netflix", "crunchyroll", "prime video", "disney+", "disney plus", "hbo", "max", "star+",
      "paramount", "apple tv", "vix", "pluto", "twitch", "youtube", "episode", "episodio", "season",
      "temporada", "capítulo", "capitulo", "trailer", "tráiler", "película", "pelicula", "anime",
      "jellyfin", "plex", "kick")),
)
ROLE_MODES = {"music": "music", "movie": "movies", "video": "movies", "game": "games",
              "phone": "voice", "communication": "voice"}
PRIORITY = ("voice", "games", "movies", "music")


def _word_in(word, text):
    # palabras cortas («max», «hbo») completas; frases y nombres largos por subcadena
    if len(word) <= 4 and word.isalnum():
        return re.search(rf"\b{re.escape(word)}\b", text) is not None
    return word in text


def classify_stream(props):
    """Devuelve (modo, motivo) para un stream de reproducción, o (None, None)."""
    role = (props.get("media.role") or "").lower()
    if role in ROLE_MODES:
        return ROLE_MODES[role], f"rol «{role}»"
    binary = (props.get("application.process.binary") or "").lower()
    app = (props.get("application.name") or "").lower()
    app_id = (props.get("pipewire.access.portal.app_id") or props.get("application.id") or "").lower()
    title = (props.get("media.name") or "").lower()
    names = f"{binary} {app} {app_id}"
    shown = props.get("application.name") or props.get("application.process.binary") or "audio"
    browser = any(b in names for b in ("firefox", "chrom", "brave", "vivaldi", "opera", "edge", "epiphany",
                                       "librewolf", "zen", "floorp", "webkit"))
    if browser and title not in ("", "(null)", "audiostream", "playback", "audio"):
        for mode, _apps, words in CONTENT_RULES:
            for w in words:
                if _word_in(w, title):
                    return mode, f"{shown}: «{props.get('media.name')}»"
        return "movies", f"{shown}: video en el navegador"
    for mode, apps, _words in CONTENT_RULES:
        for a in apps:
            if a in names.split() or binary == a or app == a or a in app_id.split("."):
                return mode, shown
    if binary.endswith(".exe") or "wine" in names:
        return "games", shown
    return None, None


def playing_streams(sink_names=(NODE_NAME, HP_NODE_NAME)):
    """Streams que están sonando (no en pausa) hacia el sonido espacial."""
    try:
        out = subprocess.run(["pactl", "--format=json", "list", "sink-inputs"], capture_output=True,
                             timeout=3).stdout.decode("utf-8", "replace")
        sinks = subprocess.run(["pactl", "--format=json", "list", "sinks", "short"], capture_output=True,
                               timeout=3).stdout.decode("utf-8", "replace")
        targets = {x["index"] for x in json.loads(sinks or "[]") if x.get("name") in sink_names}
        items = json.loads(out or "[]")
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return []
    return [i["properties"] for i in items
            if i.get("sink") in targets and not i.get("corked")
            and not str(i["properties"].get("node.name", "")).startswith(NODE_NAME)]


# ───────────────────────── audífonos ─────────────────────────

HP_WORDS = ("headphone", "headset", "auricular", "audífono", "audifono", "earbud", "hands-free", "handsfree")
# tipos (device.form_factor) que no son audífonos
NOT_HP_FORMS = ("speaker", "portable", "car", "hifi", "tv", "monitor", "computer", "internal")


def current_output():
    """(nombre, descripción, tipo) de la salida activa. tipo: speakers | headphones | other."""
    try:
        default = subprocess.run(["pactl", "get-default-sink"], capture_output=True, text=True,
                                 timeout=3).stdout.strip()
        out = subprocess.run(["pactl", "--format=json", "list", "sinks"], capture_output=True,
                             timeout=3).stdout.decode("utf-8", "replace")
        sinks = json.loads(out or "[]")
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None, None, "other"
    for sk in sinks:
        if sk.get("name") != default:
            continue
        p = sk.get("properties", {})
        desc = sk.get("description") or default
        port = sk.get("active_port") or ""
        port_desc = next((x.get("description", "") for x in sk.get("ports", []) if x.get("name") == port), "")
        form = (p.get("device.form_factor") or "").lower()
        icon_ = (p.get("device.icon_name") or "").lower()
        text = f"{default} {port} {port_desc} {form} {icon_}".lower()
        bt = p.get("device.bus") == "bluetooth" or default.startswith("bluez_output")
        if form in ("headphone", "headset", "hands-free", "earbuds") or any(w in text for w in HP_WORDS):
            return default, desc, "headphones"
        not_hp = form in NOT_HP_FORMS or "speaker" in icon_
        if bt and not not_hp:
            return default, desc, "headphones"  # casi todo lo Bluetooth sin tipo son audífonos
        # Adaptadores USB-C a jack, DACs y diademas USB casi nunca dicen que son audífonos:
        # una salida USB cuenta como audífonos salvo que diga ser bocina o monitor.
        if p.get("device.bus") == "usb" and "hdmi" not in text and \
                not not_hp and \
                not any(w in desc.lower() for w in ("speaker", "bocina", "monitor", " tv")):
            return default, desc, "headphones"
        if "speaker" in text and p.get("device.api") == "alsa":
            return default, desc, "speakers"
        return default, desc, "other"
    return default or None, default, "other"


def route_headphones(target):
    """Conecta la cadena de audífonos a `target` (nombre del sink) o la desactiva con None.
    Usa los metadatos «filters» de WirePlumber, que reacomoda los enlaces al momento."""
    nid = node_id(HP_NODE_NAME)
    if not nid:
        return False
    cmds = [["pw-metadata", "-n", "filters", nid, "filter.smart.disabled", "false" if target else "true",
             "Spa:String:JSON"]]
    if target:
        cmds.insert(0, ["pw-metadata", "-n", "filters", nid, "filter.smart.target",
                        json.dumps({"node.name": target}), "Spa:String:JSON"])
    ok = True
    for c in cmds:
        try:
            ok &= subprocess.run(c, capture_output=True, timeout=3).returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            ok = False
    return ok


def detect_content(streams):
    """Elige un modo para lo que suena. Si hay varias cosas, gana la más importante
    (una llamada le gana a la música de fondo)."""
    found = {}
    for props in streams:
        mode, why = classify_stream(props)
        if mode and mode not in found:
            found[mode] = why
    for mode in PRIORITY:
        if mode in found:
            return mode, found[mode]
    if streams:
        p = streams[0]
        return "music", (p.get("application.name") or p.get("application.process.binary") or "audio")
    return None, None


def read_status():
    try:
        with open(STATUS_FILE) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _write_status(**st):
    tmp = STATUS_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(st, f)
    os.replace(tmp, STATUS_FILE)


def auto_daemon():
    """Servicio asuslin-sound-auto. Escucha a PipeWire y:
    - conecta la cadena de audífonos cuando la salida activa son audífonos;
    - en modo automático, elige el modo según lo que suena."""
    import select
    import time
    spk = detect_speakers()
    spk_profile, spk_sink = spk["profile"], spk["sink"]
    current, applied_key, routed = None, None, ("?", None)
    proc, last_check, cfg_mtime = None, 0.0, 0.0
    while True:
        if proc is None:
            proc = subprocess.Popen(["pactl", "subscribe"], stdout=subprocess.PIPE, text=True)
        ready, _, _ = select.select([proc.stdout], [], [], 4.0)
        event = False
        if ready:
            line = proc.stdout.readline()
            if not line:  # pactl terminó (p. ej. se reinició PipeWire)
                proc = None
                routed = ("?", None)
                time.sleep(1)
                continue
            # sink-input: algo empezó/dejó de sonar · sink/server: se conectaron audífonos, cambió la
            # salida o cambió el volumen
            event = any(w in line for w in ("sink-input", "'change' on sink", "'new' on sink", "'remove' on sink",
                                            "on server"))
        try:
            mtime = os.path.getmtime(SETTINGS_FILE)
        except OSError:
            mtime = 0.0
        now = time.monotonic()
        if not (event or now - last_check > 4 or mtime != cfg_mtime):
            continue
        time.sleep(0.3)  # deja que lleguen las propiedades nuevas
        while select.select([proc.stdout], [], [], 0)[0]:  # descarta los eventos acumulados
            if not proc.stdout.readline():
                break
        last_check, cfg_mtime = now, mtime
        cfg = load_settings()

        # 1) audífonos
        out_name, out_desc, out_kind = current_output()
        want = out_name if (out_kind == "headphones" and cfg.get("headphones", True) and has_dsp()) else None
        hp_nid = node_id(HP_NODE_NAME)
        if (hp_nid, want) != routed and route_headphones(want):
            routed = (hp_nid, want)

        # 2) modo
        why = None
        if cfg.get("auto"):
            mode, why = detect_content(playing_streams())
            if mode:
                current = mode
            mode = current or cfg["mode"]
        else:
            current = None
            mode = cfg["mode"]
        # 3) volumen: al acercarse al tope se suavizan graves y refuerzo
        loud = speaker_loudness(spk_sink)
        key = (mode, mtime, hp_nid, loud)
        if key != applied_key and set_live(cfg, spk_profile, mode=mode):
            applied_key = key
        _write_status(auto=bool(cfg.get("auto")), mode=mode, why=why or "", playing=bool(why),
                      output=out_kind, output_name=out_desc or "", headphones_active=bool(want))


AUTO_UNIT_TEXT = f"""[Unit]
Description=Asuslin: elige el modo de sonido según lo que se reproduce
After={UNIT_NAME}
BindsTo={UNIT_NAME}

[Service]
Type=simple
ExecStart=/usr/bin/python3 {os.path.join(HERE, "asuslin_audio.py")} --auto
Restart=on-failure
RestartSec=3
Slice=session.slice

[Install]
WantedBy={UNIT_NAME}
"""

# ───────────────────────── servicio ─────────────────────────

def _systemctl(*args):
    return subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True, timeout=10)


def available():
    """(ok, motivo) — si este equipo puede correr el motor."""
    if not shutil.which("pipewire") or not shutil.which("pw-cli"):
        return False, "Se necesita PipeWire"
    if not glob.glob("/usr/lib*/spa-0.2/filter-graph/*builtin*") and \
            not glob.glob("/usr/lib/*/spa-0.2/filter-graph/*builtin*"):
        return False, "Tu PipeWire es muy antiguo (se necesita 1.2 o más nuevo)"
    if not shutil.which("systemctl"):
        return False, "Se necesita systemd"
    return True, ""


def write_files(settings, speaker_profile, sink):
    os.makedirs(CONFIG_DIR, exist_ok=True)
    with open(PW_CONF, "w") as f:
        f.write(build_conf(settings, speaker_profile, sink))
    os.makedirs(os.path.dirname(UNIT_FILE), exist_ok=True)
    with open(UNIT_FILE, "w") as f:
        f.write(UNIT)
    with open(AUTO_UNIT_FILE, "w") as f:
        f.write(AUTO_UNIT_TEXT)


def start(settings, speaker_profile, sink):
    write_files(settings, speaker_profile, sink)
    _systemctl("daemon-reload")
    _systemctl("enable", UNIT_NAME, AUTO_UNIT)
    r = _systemctl("restart", UNIT_NAME)
    _systemctl("restart", AUTO_UNIT)
    return r.returncode == 0, r.stderr.strip()


def stop():
    _systemctl("disable", "--now", AUTO_UNIT, UNIT_NAME)


def is_running():
    return _systemctl("is-active", UNIT_NAME).stdout.strip() == "active"


def node_id(name=NODE_NAME):
    try:
        out = subprocess.run(["pw-cli", "ls", "Node"], capture_output=True, text=True, timeout=3).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    for block in re.split(r"\n(?=\s*id \d+,)", out):
        if re.search(rf'node\.name = "{name}"', block):
            m = re.search(r"id (\d+),", block)
            return m and m.group(1)
    return None


def set_live(settings, speaker_profile, nid=None, mode=None):
    """Aplica los ajustes a las dos cadenas sin reiniciar el audio.
    Devuelve False si la cadena de bocinas no existe."""
    ok = False
    for name, device in ((NODE_NAME, "speakers"), (HP_NODE_NAME, "headphones")):
        n = (nid if name == NODE_NAME else None) or node_id(name)
        if not n:
            continue
        params = " ".join(f'"{k}" {v:.5f}'
                          for k, v in control_params(compute(settings, speaker_profile, mode, device)))
        r = subprocess.run(["pw-cli", "set-param", n, "Props", f"{{ params = [ {params} ] }}"],
                           capture_output=True, text=True, timeout=3)
        if name == NODE_NAME:
            ok = r.returncode == 0
    return ok


def easyeffects_running():
    try:
        out = subprocess.run(["pgrep", "-af", "easyeffects"], capture_output=True, text=True, timeout=2).stdout
    except (OSError, subprocess.TimeoutExpired):
        return False
    return any("easyeffects" in line and "pgrep" not in line for line in out.splitlines())


if __name__ == "__main__":
    import sys
    if "--auto" in sys.argv:
        auto_daemon()
    else:
        print(json.dumps(detect_content(playing_streams()), ensure_ascii=False))
