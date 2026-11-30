# SPDX-License-Identifier: MIT
"""Motor de color de Asuslin.

Lee los colores primarios reales del panel desde su EDID (para saber qué gamas
cubre) y genera perfiles ICC con una curva de calibración (VCGT) a la medida.

Cómo aplica GNOME (mutter 51) el color, comprobado en su código fuente:
  * La gama de color la decide el «modo de color» del monitor (DisplayConfig):
      - default    → la imagen usa toda la gama del panel (colores intensos)
      - sdr-native → mutter convierte sRGB a los primarios del panel (colores exactos)
  * Del perfil ICC asignado en colord solo se usa la curva VCGT, que se carga en
    la tabla GAMMA_LUT del hardware. La matriz de colores del perfil se ignora.

Por eso la temperatura, el R/G/B y el contraste se hacen con la VCGT, y la gama
con el modo de color del monitor.
"""

import ctypes
import glob
import hashlib
import math
import os

# ───────────────────────── álgebra 3×3 ─────────────────────────


def mat_mul(a, b):
    return [[sum(a[i][k] * b[k][j] for k in range(3)) for j in range(3)] for i in range(3)]


def mat_vec(a, v):
    return [sum(a[i][k] * v[k] for k in range(3)) for i in range(3)]


def mat_inv(m):
    a, b, c = m[0]
    d, e, f = m[1]
    g, h, i = m[2]
    det = a * (e * i - f * h) - b * (d * i - f * g) + c * (d * h - e * g)
    return [[(e * i - f * h) / det, (c * h - b * i) / det, (b * f - c * e) / det],
            [(f * g - d * i) / det, (a * i - c * g) / det, (c * d - a * f) / det],
            [(d * h - e * g) / det, (b * g - a * h) / det, (a * e - b * d) / det]]


def xy_to_XYZ(x, y, Y=1.0):
    return [x / y * Y, Y, (1 - x - y) / y * Y]


def rgb_to_xyz_matrix(prim, white):
    """Matriz RGB lineal → XYZ para primarios [(x,y)×3] y blanco (x,y), con Y_blanco = 1."""
    cols = [xy_to_XYZ(*p) for p in prim]
    m = [[cols[j][i] for j in range(3)] for i in range(3)]
    s = mat_vec(mat_inv(m), xy_to_XYZ(*white))
    return [[m[i][j] * s[j] for j in range(3)] for i in range(3)]


# ───────────────────────── gamas conocidas ─────────────────────────

D65 = (0.3127, 0.3290)
GAMUTS = {
    "srgb": ("sRGB", [(0.640, 0.330), (0.300, 0.600), (0.150, 0.060)]),
    "p3": ("DCI-P3", [(0.680, 0.320), (0.265, 0.690), (0.150, 0.060)]),
    "adobe": ("Adobe RGB", [(0.640, 0.330), (0.210, 0.710), (0.150, 0.060)]),
}


def _uv(x, y):
    d = -2 * x + 12 * y + 3
    return (4 * x / d, 9 * y / d)


def _area(poly):
    return abs(sum(poly[i][0] * poly[i - 1][1] - poly[i - 1][0] * poly[i][1] for i in range(len(poly)))) / 2


def _clip(subject, clipper):
    """Sutherland–Hodgman: intersección de dos polígonos convexos (antihorario)."""
    def inside(p, a, b):
        return (b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0]) >= 0

    def cross(p1, p2, a, b):
        x1, y1, x2, y2, x3, y3, x4, y4 = *p1, *p2, *a, *b
        den = (x1 - x2) * (y3 - y4) - (y1 - y2) * (x3 - x4)
        t = ((x1 - x3) * (y3 - y4) - (y1 - y3) * (x3 - x4)) / den
        return (x1 + t * (x2 - x1), y1 + t * (y2 - y1))

    out = subject
    for i in range(len(clipper)):
        a, b = clipper[i - 1], clipper[i]
        inp, out = out, []
        for j in range(len(inp)):
            cur, prev = inp[j], inp[j - 1]
            if inside(cur, a, b):
                if not inside(prev, a, b):
                    out.append(cross(prev, cur, a, b))
                out.append(cur)
            elif inside(prev, a, b):
                out.append(cross(prev, cur, a, b))
        if not out:
            return []
    return out


def _ccw(poly):
    s = sum((poly[i][0] - poly[i - 1][0]) * (poly[i][1] + poly[i - 1][1]) for i in range(len(poly)))
    return poly if s < 0 else poly[::-1]


def coverage(panel_prim, target_prim):
    """Porcentaje de la gama objetivo que cubre el panel (en CIE 1976 u'v')."""
    p = _ccw([_uv(*c) for c in panel_prim])
    t = _ccw([_uv(*c) for c in target_prim])
    inter = _clip(t, p)
    return 100 * _area(inter) / _area(t) if len(inter) >= 3 else 0.0


# ───────────────────────── panel (EDID) ─────────────────────────

class Panel:
    def __init__(self, edid_path, edid):
        self.path = edid_path
        lo1, lo2, hi = edid[25], edid[26], edid[27:35]

        def c(h, lo):
            return ((h << 2) | lo) / 1024
        self.primaries = [(c(hi[0], lo1 >> 6 & 3), c(hi[1], lo1 >> 4 & 3)),
                          (c(hi[2], lo1 >> 2 & 3), c(hi[3], lo1 & 3)),
                          (c(hi[4], lo2 >> 6 & 3), c(hi[5], lo2 >> 4 & 3))]
        self.white = (c(hi[6], lo2 >> 2 & 3), c(hi[7], lo2 & 3))
        self.gamma = (edid[23] + 100) / 100 if edid[23] != 0xFF else 2.2
        m = edid[8] << 8 | edid[9]
        self.vendor_code = "".join(chr(((m >> s) & 0x1F) + 64) for s in (10, 5, 0))
        self.name = ""
        for i in range(54, 126, 18):
            blk = edid[i:i + 18]
            if blk[:3] == b"\0\0\0" and blk[3] in (0xFC, 0xFE) and not self.name:
                self.name = blk[5:].split(b"\n")[0].decode("latin-1").strip()
        self.connector = os.path.basename(os.path.dirname(edid_path)).split("-", 1)[-1]
        self.coverage = {k: coverage(self.primaries, prim) for k, (_, prim) in GAMUTS.items()}

    @property
    def vendor(self):
        return {"SDC": "Samsung", "BOE": "BOE", "AUO": "AU Optronics", "CMN": "Innolux",
                "LGD": "LG Display", "SHP": "Sharp", "CSO": "CSOT", "TMA": "Tianma",
                "NCP": "Nanchang"}.get(self.vendor_code, self.vendor_code)

    @property
    def is_oled(self):
        n = self.name.upper()
        # Samsung nombra sus OLED para laptop «ATNA…»; otros suelen decir OLED
        return n.startswith("ATNA") or "OLED" in n or (self.vendor_code == "SDC" and n.startswith("ATN"))

    @property
    def wide_gamut(self):
        return self.coverage["p3"] >= 90

    def supported_gamuts(self, threshold=95):
        """Gamas que el panel puede mostrar casi completas."""
        return [k for k in GAMUTS if self.coverage[k] >= threshold]

    def matrix(self):
        return rgb_to_xyz_matrix(self.primaries, self.white)


def internal_panel():
    for p in sorted(glob.glob("/sys/class/drm/card*-eDP-*/edid")) + sorted(glob.glob("/sys/class/drm/card*-LVDS-*/edid")):
        try:
            with open(p, "rb") as f:
                edid = f.read()
        except OSError:
            continue
        if len(edid) >= 128 and edid[:8] == b"\x00\xff\xff\xff\xff\xff\xff\x00":
            return Panel(p, edid)
    return None


# ───────────────────────── temperatura de color ─────────────────────────

def planck_xy(k):
    """Locus planckiano (Kim et al. 2002), válido de 1667 K a 25000 K."""
    k = min(max(k, 1667), 25000)
    if k <= 4000:
        x = -0.2661239e9 / k**3 - 0.2343589e6 / k**2 + 0.8776956e3 / k + 0.179910
    else:
        x = -3.0258469e9 / k**3 + 2.1070379e6 / k**2 + 0.2226347e3 / k + 0.240390
    if k <= 2222:
        y = -1.1063814 * x**3 - 1.34811020 * x**2 + 2.18555832 * x - 0.20219683
    elif k <= 4000:
        y = -0.9549476 * x**3 - 1.37418593 * x**2 + 2.09137015 * x - 0.16748867
    else:
        y = 3.0817580 * x**3 - 5.87338670 * x**2 + 3.75112997 * x - 0.37001483
    return x, y


def temperature_gains(panel_matrix, kelvin):
    """Ganancias R,G,B (lineales, máx. 1) para que el blanco se vea a `kelvin` en vez de 6500 K."""
    inv = mat_inv(panel_matrix)
    ref = mat_vec(inv, xy_to_XYZ(*planck_xy(6500)))
    tgt = mat_vec(inv, xy_to_XYZ(*planck_xy(kelvin)))
    g = [t / r for t, r in zip(tgt, ref)]
    mx = max(g)
    return [max(v / mx, 0.05) for v in g]


# ───────────────────────── LittleCMS ─────────────────────────

class _xyY(ctypes.Structure):
    _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double), ("Y", ctypes.c_double)]


class _xyYTriple(ctypes.Structure):
    _fields_ = [("Red", _xyY), ("Green", _xyY), ("Blue", _xyY)]


class _XYZ(ctypes.Structure):
    _fields_ = [("X", ctypes.c_double), ("Y", ctypes.c_double), ("Z", ctypes.c_double)]


SIG = {k: int.from_bytes(k.encode(), "big") for k in ("rXYZ", "gXYZ", "bXYZ", "desc", "cprt", "meta", "vcgt")}


def _lcms():
    try:
        lib = ctypes.CDLL("liblcms2.so.2")
    except OSError:
        return None
    vp = ctypes.c_void_p
    lib.cmsBuildGamma.restype = vp
    lib.cmsBuildGamma.argtypes = [vp, ctypes.c_double]
    lib.cmsCreateRGBProfile.restype = vp
    lib.cmsCreateRGBProfile.argtypes = [ctypes.POINTER(_xyY), ctypes.POINTER(_xyYTriple), vp * 3]
    lib.cmsReadTag.restype = vp
    lib.cmsReadTag.argtypes = [vp, ctypes.c_uint32]
    lib.cmsWriteTag.restype = ctypes.c_int
    lib.cmsWriteTag.argtypes = [vp, ctypes.c_uint32, vp]
    lib.cmsMLUalloc.restype = vp
    lib.cmsMLUalloc.argtypes = [vp, ctypes.c_uint32]
    lib.cmsMLUsetASCII.argtypes = [vp, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p]
    lib.cmsMLUfree.argtypes = [vp]
    lib.cmsSaveProfileToFile.argtypes = [vp, ctypes.c_char_p]
    lib.cmsCloseProfile.argtypes = [vp]
    lib.cmsFreeToneCurve.argtypes = [vp]
    lib.cmsBuildTabulatedToneCurve16.restype = vp
    lib.cmsBuildTabulatedToneCurve16.argtypes = [vp, ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint16)]
    lib.cmsMD5computeID.argtypes = [vp]
    return lib


LCMS = _lcms()


def _profile(prim, white, gamma):
    curve = LCMS.cmsBuildGamma(None, gamma)
    curves = (ctypes.c_void_p * 3)(curve, curve, curve)
    wp = _xyY(white[0], white[1], 1.0)
    tri = _xyYTriple(*(_xyY(x, y, 1.0) for x, y in prim))
    h = LCMS.cmsCreateRGBProfile(ctypes.byref(wp), ctypes.byref(tri), curves)
    LCMS.cmsFreeToneCurve(curve)
    return h


def _vcgt_curve(gain, contrast, n=1024):
    """Curva VCGT de un canal: ganancia en luz lineal y curva S de contraste."""
    k = max(gain, 0.05) ** (1 / 2.2)  # la VCGT trabaja sobre valores ya codificados (gamma 2.2)
    vals = (ctypes.c_uint16 * n)()
    for i in range(n):
        x = i / (n - 1)
        if contrast:
            x = x - contrast / (2 * math.pi) * math.sin(2 * math.pi * x)
        vals[i] = int(round(min(max(x * k, 0.0), 1.0) * 65535))
    return LCMS.cmsBuildTabulatedToneCurve16(None, n, vals)


def needs_profile(gains=(1.0, 1.0, 1.0), contrast=0.0):
    return contrast > 0 or any(abs(g - 1) > 1e-4 for g in gains)


def build_profile(panel, gains=(1.0, 1.0, 1.0), contrast=0.0, title="Asuslin", out_dir=None):
    """Genera un ICC del panel con VCGT (ganancias R,G,B lineales y contraste 0–0.5). Devuelve su ruta."""
    if LCMS is None:
        raise RuntimeError("No se encontró LittleCMS (liblcms2)")
    out_dir = out_dir or os.path.join(os.path.expanduser("~"), ".local/share/icc")
    os.makedirs(out_dir, exist_ok=True)

    h = _profile(panel.primaries, panel.white, panel.gamma)
    curves = [_vcgt_curve(g, contrast) for g in gains]
    arr = (ctypes.c_void_p * 3)(*curves)
    LCMS.cmsWriteTag(h, SIG["vcgt"], arr)
    for c in curves:
        LCMS.cmsFreeToneCurve(c)

    mlu = LCMS.cmsMLUalloc(None, 1)
    LCMS.cmsMLUsetASCII(mlu, b"en", b"US", title.encode("ascii", "replace"))
    LCMS.cmsWriteTag(h, SIG["desc"], mlu)
    LCMS.cmsMLUfree(mlu)
    mlu = LCMS.cmsMLUalloc(None, 1)
    LCMS.cmsMLUsetASCII(mlu, b"en", b"US", b"Generated by Asuslin. No copyright, use freely.")
    LCMS.cmsWriteTag(h, SIG["cprt"], mlu)
    LCMS.cmsMLUfree(mlu)
    LCMS.cmsMD5computeID(h)

    key = f"{panel.name}|{gains[0]:.4f},{gains[1]:.4f},{gains[2]:.4f}|{contrast:.3f}"
    path = os.path.join(out_dir, f"asuslin-{hashlib.sha1(key.encode()).hexdigest()[:12]}.icc")
    LCMS.cmsSaveProfileToFile(h, path.encode())
    LCMS.cmsCloseProfile(h)
    return path
