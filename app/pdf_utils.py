"""Shared PDF geometry, color, font, and safe content-stream helpers."""

from __future__ import annotations

import math
import os
from typing import Iterable, Sequence

# Mapping common PDF / UI font names to Base14 PDF font codes and Windows TTF fallbacks.
BASE14_FONT_MAP: dict[str, str] = {
    "helvetica": "helv",
    "helv": "helv",
    "arial": "helv",
    "sans-serif": "helv",
    "sans": "helv",
    "helvetica-bold": "hebo",
    "hebo": "hebo",
    "arial-bold": "hebo",
    "helvetica-oblique": "heit",
    "heit": "heit",
    "arial-italic": "heit",
    "helvetica-boldoblique": "hebi",
    "hebi": "hebi",
    "times": "tiro",
    "times-roman": "tiro",
    "times new roman": "tiro",
    "tiro": "tiro",
    "serif": "tiro",
    "times-bold": "tibo",
    "tibo": "tibo",
    "times-italic": "tiit",
    "tiit": "tiit",
    "times-bolditalic": "tibi",
    "tibi": "tibi",
    "courier": "cour",
    "courier new": "cour",
    "cour": "cour",
    "monospace": "cour",
    "courier-bold": "cobo",
    "cobo": "cobo",
    "courier-oblique": "coit",
    "coit": "coit",
    "courier-boldoblique": "cobi",
    "cobi": "cobi",
    "symbol": "symb",
    "zapfdingbats": "zadb",
}

WINDOWS_FONT_CANDIDATES: dict[str, list[str]] = {
    "helv": ["arial.ttf", "calibri.ttf", "segoeui.ttf"],
    "hebo": ["arialbd.ttf", "calibrib.ttf", "segoeuib.ttf"],
    "heit": ["ariali.ttf", "calibrii.ttf", "segoeuii.ttf"],
    "hebi": ["arialbi.ttf", "calibriz.ttf", "segoeuiz.ttf"],
    "tiro": ["times.ttf", "georgia.ttf"],
    "tibo": ["timesbd.ttf", "georgiab.ttf"],
    "tiit": ["timesi.ttf", "georgiai.ttf"],
    "tibi": ["timesbi.ttf", "georgiaz.ttf"],
    "cour": ["cour.ttf", "consola.ttf"],
    "cobo": ["courbd.ttf", "consolab.ttf"],
    "coit": ["couri.ttf", "consolai.ttf"],
    "cobi": ["courbi.ttf", "consolaz.ttf"],
}

UNIX_FONT_CANDIDATES: dict[str, list[str]] = {
    "helv": ["DejaVuSans.ttf", "LiberationSans-Regular.ttf", "FreeSans.ttf", "Helvetica.ttc"],
    "hebo": ["DejaVuSans-Bold.ttf", "LiberationSans-Bold.ttf", "FreeSansBold.ttf"],
    "heit": ["DejaVuSans-Oblique.ttf", "LiberationSans-Italic.ttf", "FreeSansOblique.ttf"],
    "hebi": ["DejaVuSans-BoldOblique.ttf", "LiberationSans-BoldItalic.ttf", "FreeSansBoldOblique.ttf"],
    "tiro": ["DejaVuSerif.ttf", "LiberationSerif-Regular.ttf", "FreeSerif.ttf", "Times.ttc"],
    "tibo": ["DejaVuSerif-Bold.ttf", "LiberationSerif-Bold.ttf", "FreeSerifBold.ttf"],
    "tiit": ["DejaVuSerif-Italic.ttf", "LiberationSerif-Italic.ttf", "FreeSerifItalic.ttf"],
    "tibi": ["DejaVuSerif-BoldItalic.ttf", "LiberationSerif-BoldItalic.ttf", "FreeSerifBoldItalic.ttf"],
    "cour": ["DejaVuSansMono.ttf", "LiberationMono-Regular.ttf", "FreeMono.ttf"],
    "cobo": ["DejaVuSansMono-Bold.ttf", "LiberationMono-Bold.ttf", "FreeMonoBold.ttf"],
    "coit": ["DejaVuSansMono-Oblique.ttf", "LiberationMono-Italic.ttf", "FreeMonoOblique.ttf"],
    "cobi": ["DejaVuSansMono-BoldOblique.ttf", "LiberationMono-BoldItalic.ttf", "FreeMonoBoldOblique.ttf"],
}

_LINUX_FONT_DIRS = (
    "/usr/share/fonts/truetype/dejavu",
    "/usr/share/fonts/truetype/liberation",
    "/usr/share/fonts/truetype/freefont",
    "/usr/share/fonts/truetype",
    "/usr/share/fonts",
    "/System/Library/Fonts",
    "/Library/Fonts",
)


def int_color_to_hex(color_int: int | None) -> str:
    """Convert PyMuPDF integer RGB color to #RRGGBB hex string."""
    if color_int is None:
        return "#000000"
    r = (color_int >> 16) & 0xFF
    g = (color_int >> 8) & 0xFF
    b = color_int & 0xFF
    return f"#{r:02x}{g:02x}{b:02x}"


def rgb_tuple_to_hex(rgb: Sequence[float] | None, default: str = "#000000") -> str:
    """Convert normalized (0..1) RGB/gray tuple to #RRGGBB hex string."""
    if not rgb:
        return default
    if len(rgb) == 1:
        c = max(0, min(255, int(round(rgb[0] * 255))))
        return f"#{c:02x}{c:02x}{c:02x}"
    if len(rgb) >= 3:
        r = max(0, min(255, int(round(rgb[0] * 255))))
        g = max(0, min(255, int(round(rgb[1] * 255))))
        b = max(0, min(255, int(round(rgb[2] * 255))))
        return f"#{r:02x}{g:02x}{b:02x}"
    return default


def hex_to_rgb01(hex_color: str | None, default: tuple[float, float, float] = (0.0, 0.0, 0.0)) -> tuple[float, float, float]:
    """Convert #RRGGBB or #RGB hex string into normalized (r, g, b) floats in [0, 1]."""
    if not hex_color:
        return default
    s = hex_color.strip().lstrip("#")
    if len(s) == 3:
        s = "".join(ch * 2 for ch in s)
    if len(s) != 6:
        return default
    try:
        r = int(s[0:2], 16) / 255.0
        g = int(s[2:4], 16) / 255.0
        b = int(s[4:6], 16) / 255.0
        return (r, g, b)
    except ValueError:
        return default


def resolve_font_spec(font_family: str | None, bold: bool = False, italic: bool = False) -> tuple[str, str | None]:
    """Return (base14_code, optional_ttf_path) matching the requested style."""
    raw = (font_family or "helv").strip().lower()
    # Strip subset prefix like ABCDEE+Arial
    if "+" in raw:
        raw = raw.split("+", 1)[1]

    family_group = "helv"
    if any(k in raw for k in ("times", "serif", "georgia", "garamond", "cambria", "tiro", "tibo", "tiit", "tibi")):
        family_group = "times"
    elif any(k in raw for k in ("cour", "mono", "consolas", "menlo", "cobo", "coit", "cobi")):
        family_group = "cour"
    elif raw in BASE14_FONT_MAP:
        mapped = BASE14_FONT_MAP[raw]
        if mapped.startswith("ti"):
            family_group = "times"
        elif mapped.startswith("co"):
            family_group = "cour"

    if family_group == "times":
        code = "tibi" if (bold and italic) else "tibo" if bold else "tiit" if italic else "tiro"
    elif family_group == "cour":
        code = "cobi" if (bold and italic) else "cobo" if bold else "coit" if italic else "cour"
    else:
        code = "hebi" if (bold and italic) else "hebo" if bold else "heit" if italic else "helv"

    # Look up a matching OS TTF font when available for broader Unicode glyph support.
    ttf_path = None
    win_fonts_dir = os.path.join(os.environ.get("WINDIR", "C:\\Windows"), "Fonts")
    if os.path.isdir(win_fonts_dir):
        for candidate in WINDOWS_FONT_CANDIDATES.get(code, []):
            path = os.path.join(win_fonts_dir, candidate)
            if os.path.isfile(path):
                ttf_path = path
                break
    if ttf_path is None:
        for fdir in _LINUX_FONT_DIRS:
            if not os.path.isdir(fdir):
                continue
            for candidate in UNIX_FONT_CANDIDATES.get(code, []):
                path = os.path.join(fdir, candidate)
                if os.path.isfile(path):
                    ttf_path = path
                    break
            if ttf_path is not None:
                break
    return code, ttf_path


def matrix_angle_deg(a: float, b: float) -> float:
    """Compute rotation angle in degrees from a 2D affine matrix's first basis vector (a, b)."""
    if abs(a) < 1e-9 and abs(b) < 1e-9:
        return 0.0
    deg = math.degrees(math.atan2(b, a))
    # Normalize to (-180, 180]
    while deg <= -180.0:
        deg += 360.0
    while deg > 180.0:
        deg -= 360.0
    return round(deg, 2)


def mat_mul(m1: Sequence[float], m2: Sequence[float]) -> tuple[float, float, float, float, float, float]:
    """Multiply two 2D PDF affine matrices [a, b, c, d, e, f].

    PDF transforms row vectors [x y 1] * M:
      | a b 0 |
      | c d 0 |
      | e f 1 |
    In PDF `cm` operator, new CTM = M_new * CTM_old.
    """
    a1, b1, c1, d1, e1, f1 = m1
    a2, b2, c2, d2, e2, f2 = m2
    return (
        a1 * a2 + b1 * c2,
        a1 * b2 + b1 * d2,
        c1 * a2 + d1 * c2,
        c1 * b2 + d1 * d2,
        e1 * a2 + f1 * c2 + e2,
        e1 * b2 + f1 * d2 + f2,
    )


def apply_matrix(m: Sequence[float], x: float, y: float) -> tuple[float, float]:
    """Transform point (x, y) by PDF matrix [a, b, c, d, e, f]."""
    a, b, c, d, e, f = m
    return (a * x + c * y + e, b * x + d * y + f)


def bbox_iou(b1: Iterable[float], b2: Iterable[float]) -> float:
    """Compute Intersection over Union of two [x0, y0, x1, y1] bounding boxes."""
    x0_1, y0_1, x1_1, y1_1 = b1
    x0_2, y0_2, x1_2, y1_2 = b2
    ix0 = max(x0_1, x0_2)
    iy0 = max(y0_1, y0_2)
    ix1 = min(x1_1, x1_2)
    iy1 = min(y1_1, y1_2)
    if ix1 <= ix0 or iy1 <= iy0:
        return 0.0
    inter = (ix1 - ix0) * (iy1 - iy0)
    area1 = max(0.0, (x1_1 - x0_1) * (y1_1 - y0_1))
    area2 = max(0.0, (x1_2 - x0_2) * (y1_2 - y0_2))
    denom = area1 + area2 - inter
    return inter / denom if denom > 0 else 0.0


def is_light_or_faint_hex(hex_color: str, min_luminance: float = 0.62) -> bool:
    """Return True when a color is light gray or pale pastel (typical of watermarks)."""
    r, g, b = hex_to_rgb01(hex_color)
    lum = 0.2126 * r + 0.7152 * g + 0.0722 * b
    return lum >= min_luminance
