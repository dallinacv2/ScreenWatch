"""Núcleo de ScreenWatch.

Contiene:
  * OCR con Tesseract (texto general y pistas de color).
  * Detección de texto rojo grande (la "pista" que aparece en pantalla).
  * Seguimiento de palabras para no repetir avisos.
  * Anotación de fotogramas y utilidades de guardado.

El módulo no depende de Tkinter: se puede usar desde la app de escritorio,
desde el procesador de vídeo o desde un script.
"""

from __future__ import annotations

import csv
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import unicodedata
from dataclasses import dataclass, replace
from typing import Iterable, Optional, Sequence

import cv2
import numpy as np

# Cuando la app va empaquetada con PyInstaller, los archivos del programa
# viven en una carpeta temporal (_MEIPASS) y el ejecutable en otra. Guardamos
# los resultados junto al .exe y buscamos los recursos en ambos sitios.
FROZEN = bool(getattr(sys, "frozen", False))
if FROZEN:
    APP_DIR = os.path.dirname(os.path.abspath(sys.executable))
else:
    APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RESOURCE_DIR = getattr(sys, "_MEIPASS", APP_DIR)


def _resource_path(name: str) -> str:
    """Devuelve la primera ruta existente para un recurso (junto al .exe o empaquetado)."""
    for base in (APP_DIR, RESOURCE_DIR):
        candidate = os.path.join(base, name)
        if os.path.exists(candidate):
            return candidate
    return os.path.join(APP_DIR, name)


DEFAULT_TESSDATA = _resource_path("tessdata")
DATA_DIR = _resource_path("data")
WORDLIST_PATH = os.path.join(DATA_DIR, "es_common.txt")

# En Windows evitamos que se abra una consola cada vez que se llama a tesseract.
_CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


# ---------------------------------------------------------------------------
# Modelos de datos
# ---------------------------------------------------------------------------


@dataclass
class Word:
    """Una palabra detectada en un fotograma."""

    text: str
    conf: float = 0.0
    x: int = 0
    y: int = 0
    w: int = 0
    h: int = 0
    source: str = "ocr"  # "ocr" = texto general, "clue" = pista de color
    color: str = ""
    timestamp: float = 0.0
    # Parecido de la forma con la tipografía (0-1). Solo lo rellenan las
    # lecturas hechas por el clasificador de siluetas, no por Tesseract.
    score: float = 0.0
    # Fracción de la mancha que no estaba en el fotograma anterior (0-1).
    # Una pista que aparece de golpe es nueva; un logo fijo no.
    novel: float = 0.0

    @property
    def box(self) -> tuple[int, int, int, int]:
        return (self.x, self.y, self.w, self.h)

    def copy(self) -> "Word":
        return replace(self)


@dataclass
class Track:
    """Estado acumulado de una palabra a lo largo del tiempo."""

    key: tuple[str, str]
    text: str
    norm: str
    source: str
    color: str
    conf: float
    box: tuple[int, int, int, int]
    first_t: float
    last_t: float
    count: int = 1
    logged_t: float = -1e9
    events: int = 0


# ---------------------------------------------------------------------------
# Utilidades de texto
# ---------------------------------------------------------------------------


def strip_accents(text: str) -> str:
    text = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in text if not unicodedata.combining(ch))


def normalize(text: str) -> str:
    """Normaliza para comparar: mayúsculas, sin acentos ni signos raros."""
    text = strip_accents(text).upper()
    text = re.sub(r"[^A-Z0-9Ñ ]+", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


# Parejas que el clasificador confunde a menudo en tipografías gruesas: la
# misma pista se lee "LI" y luego "LJ", o "ME" y "HE". Solo se usan durante
# unos segundos para no confundir pistas distintas que se parezcan.
_CONFUSABLE_PAIRS = frozenset(
    {
        ("I", "J"),
        ("I", "L"),
        ("I", "1"),
        ("L", "1"),
        ("O", "Q"),
        ("O", "D"),
        ("Q", "D"),
        ("B", "8"),
        ("G", "6"),
        ("S", "5"),
        ("Z", "2"),
        ("U", "V"),
        ("T", "7"),
        ("A", "4"),
    }
)


def _is_confusable(a: str, b: str) -> bool:
    """¿Dos textos son la misma pista con una sola letra mal leída?"""
    if len(a) != len(b) or len(a) < 2:
        return False
    diffs = [(x, y) for x, y in zip(a, b) if x != y]
    if len(diffs) != 1:
        return False
    x, y = diffs[0]
    return (x, y) in _CONFUSABLE_PAIRS or (y, x) in _CONFUSABLE_PAIRS


def clean_ocr_text(text: str) -> str:
    """Limpia el texto que devuelve Tesseract para mostrarlo."""
    text = text.replace("|", "I").replace("¦", "I")
    text = re.sub(r"[^0-9A-Za-zÁÉÍÓÚÜÑáéíóúüñ .,:;%$#@()/+-]+", "", text)
    text = re.sub(r"\s+", " ", text).strip(" .,:;")
    return text


def fmt_time(seconds: float) -> str:
    seconds = max(0.0, float(seconds))
    m, s = divmod(seconds, 60)
    return f"{int(m):02d}:{s:04.1f}"


# ---------------------------------------------------------------------------
# OCR
# ---------------------------------------------------------------------------


def find_tesseract() -> str:
    """Localiza tesseract.exe sin obligar a configurar el PATH."""
    env = os.environ.get("TESSERACT_EXE", "")
    candidates = [
        env,
        # Copia incluida dentro del paquete autónomo.
        os.path.join(APP_DIR, "tesseract", "tesseract.exe"),
        os.path.join(RESOURCE_DIR, "tesseract", "tesseract.exe"),
        # Instalación normal en Windows.
        r"C:\Program Files\Tesseract-OCR\tesseract.exe",
        r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
        shutil.which("tesseract") or "",
    ]
    for path in candidates:
        if path and os.path.isfile(path):
            return path
    raise FileNotFoundError(
        "No se encontró tesseract.exe. Instálalo con:\n"
        "  winget install --id UB-Mannheim.TesseractOCR -e --source winget\n"
        "o define la variable TESSERACT_EXE con la ruta al ejecutable."
    )


class OcrEngine:
    """Envoltorio sencillo sobre la CLI de Tesseract."""

    def __init__(
        self,
        lang: str = "eng",
        tessdata: Optional[str] = None,
        min_conf: float = 60.0,
        exe: Optional[str] = None,
    ) -> None:
        self.exe = exe or find_tesseract()
        self.lang = lang
        self.tessdata = tessdata or (DEFAULT_TESSDATA if os.path.isdir(DEFAULT_TESSDATA) else None)
        self.min_conf = float(min_conf)

    # -- ejecución ---------------------------------------------------------
    def _run_tesseract(
        self,
        image: np.ndarray,
        psm: int = 11,
        lang: Optional[str] = None,
        min_conf: float = 0.0,
    ) -> list[Word]:
        if image.ndim == 3:
            gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        else:
            gray = image
        if gray.dtype != np.uint8:
            gray = np.clip(gray, 0, 255).astype(np.uint8)

        ok, buf = cv2.imencode(".png", gray)
        if not ok:
            return []

        cmd = [
            self.exe,
            "stdin",
            "stdout",
            "--psm",
            str(int(psm)),
            "-l",
            lang or self.lang,
            "-c",
            "tessedit_create_tsv=1",
            "-c",
            "preserve_interword_spaces=1",
        ]
        if self.tessdata and os.path.isdir(self.tessdata):
            cmd[1:1] = ["--tessdata-dir", self.tessdata]

        try:
            proc = subprocess.run(
                cmd,
                input=buf.tobytes(),
                capture_output=True,
                timeout=25,
                creationflags=_CREATE_NO_WINDOW,
            )
        except (OSError, subprocess.TimeoutExpired):
            return []

        out = proc.stdout.decode("utf-8", errors="replace")
        words: list[Word] = []
        for line in out.splitlines()[1:]:
            cols = line.split("\t")
            if len(cols) < 12 or cols[0] != "5":
                continue
            text = clean_ocr_text(cols[11])
            if not text:
                continue
            try:
                conf = float(cols[10])
            except ValueError:
                continue
            if conf < min_conf:
                continue
            try:
                x, y, w, h = (int(cols[i]) for i in (6, 7, 8, 9))
            except ValueError:
                continue
            words.append(Word(text=text, conf=conf, x=x, y=y, w=max(1, w), h=max(1, h)))
        return words

    # -- texto general -----------------------------------------------------
    def ocr_frame(
        self,
        frame: np.ndarray,
        psm: int = 11,
        min_conf: Optional[float] = None,
        scale: Optional[float] = None,
        min_len: int = 3,
    ) -> list[Word]:
        """OCR de un fotograma completo o de una región.

        Para pantallas grandes se baja la escala; para regiones pequeñas se
        amplía, que es donde Tesseract gana más precisión.
        """
        h, w = frame.shape[:2]
        if scale is None:
            if w >= 1100:
                scale = 1.0
            elif w >= 700:
                scale = 1.5
            elif w >= 420:
                scale = 2.0
            else:
                scale = 2.8

        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY) if frame.ndim == 3 else frame
        if abs(scale - 1.0) > 0.01:
            gray = cv2.resize(
                gray,
                None,
                fx=scale,
                fy=scale,
                interpolation=cv2.INTER_CUBIC if scale > 1 else cv2.INTER_AREA,
            )

        conf = self.min_conf if min_conf is None else float(min_conf)
        words = self._run_tesseract(gray, psm=psm, min_conf=conf)

        result: list[Word] = []
        for word in words:
            text = word.text.strip()
            if len(text) < min_len:
                continue
            if not re.search(r"[0-9A-Za-zÁÉÍÓÚÜÑáéíóúüñ]", text):
                continue
            word.x = int(round(word.x / scale))
            word.y = int(round(word.y / scale))
            word.w = max(1, int(round(word.w / scale)))
            word.h = max(1, int(round(word.h / scale)))
            result.append(word)
        return result

    # -- pistas de color ---------------------------------------------------
    def ocr_binary_text(self, mask: np.ndarray, allow_fallback: bool = True) -> tuple[str, float]:
        """OCR de una máscara binaria (texto blanco sobre negro).

        Devuelve (texto, confianza). Prueba varias configuraciones porque las
        letras grandes y gruesas a veces se leen mejor como palabra suelta.
        ``allow_fallback=False`` se queda con la primera pasada: en segundo
        plano interesa la velocidad y una lectura mala no compensa esperar.
        """
        if mask.size == 0:
            return "", 0.0
        # Tesseract prefiere texto negro sobre fondo blanco.
        inv = cv2.bitwise_not(mask)
        inv = cv2.resize(inv, None, fx=4, fy=4, interpolation=cv2.INTER_NEAREST)
        inv = cv2.copyMakeBorder(inv, 30, 30, 30, 30, cv2.BORDER_CONSTANT, value=255)

        best_text = ""
        best_conf = -1.0
        # PSM 8 (palabra suelta) acierta más con letras grandes y gruesas y
        # suele bastar con una sola pasada; PSM 7 queda como respaldo.
        for psm in (8, 7) if allow_fallback else (8,):
            words = self._run_tesseract(inv, psm=psm, min_conf=0.0)
            if not words:
                continue
            text = " ".join(w.text for w in words).strip()
            if not text:
                continue
            conf = sum(w.conf for w in words) / len(words)
            if conf > best_conf + 4 or (abs(conf - best_conf) <= 4 and len(text) > len(best_text)):
                best_text, best_conf = text, conf
            # Si la primera pasada ya leyó una palabra con buena confianza,
            # no hace falta probar la segunda (ahorra ~0,3 s por grupo).
            if len(text) >= 2 and conf >= 70.0:
                break
        return best_text, best_conf


class GlyphClassifier:
    """Reconoce letras sueltas comparando su silueta con tipografías gruesas.

    Tesseract acierta con palabras completas, pero con una letra aislada da
    confianzas bajas (una "L" al 69 %, una "I" al 73 %) y el detector antiguo
    las descartaba. Este clasificador compara la forma con letras dibujadas
    en varias tipografías y, además, aprende la tipografía real del juego a
    partir de las lecturas buenas de Tesseract.

    Es muy rápido (milisegundos), así que permite analizar muchos más
    fotogramas por segundo que el OCR.
    """

    CHARS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
    FONTS = (
        "ariblk.ttf",
        "seguibl.ttf",
        "tahomabd.ttf",
        "impact.ttf",
        "arialbd.ttf",
        "verdanab.ttf",
        "ARLRDBD.TTF",
        "ERASBD.TTF",
        "GOTHICB.TTF",
        "calibrib.ttf",
    )

    def __init__(self, size: int = 64, max_per_char: int = 16) -> None:
        self.size = int(size)
        self.max_per_char = int(max_per_char)
        self.templates: dict[str, list[np.ndarray]] = {}
        self._loaded = False
        self._matrix: Optional[np.ndarray] = None
        self._matrix_sq: Optional[np.ndarray] = None
        self._matrix_f32: Optional[np.ndarray] = None
        self._matrix_sq_f32: Optional[np.ndarray] = None
        self._ink_f32: Optional[np.ndarray] = None
        self._ink_sq_f32: Optional[np.ndarray] = None
        self._chars: list[str] = []
        self._char_order: list[str] = []
        self._char_starts: Optional[np.ndarray] = None
        self._by_char: dict[str, np.ndarray] = {}
        self._class_cache: dict[bytes, tuple[str, float, float]] = {}
        self._dirty = True

    def _ensure_loaded(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        try:
            from PIL import Image, ImageDraw, ImageFont
        except Exception:
            return
        fonts_dir = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")
        for name in self.FONTS:
            path = os.path.join(fonts_dir, name)
            if not os.path.isfile(path):
                continue
            try:
                font = ImageFont.truetype(path, 96)
            except Exception:
                continue
            for ch in self.CHARS:
                try:
                    img = Image.new("L", (200, 200), 0)
                    ImageDraw.Draw(img).text((20, 20), ch, fill=255, font=font)
                except Exception:
                    continue
                mask = (np.asarray(img) > 96).astype(np.uint8) * 255
                norm = self._normalize(mask)
                if norm is not None:
                    self.templates.setdefault(ch, []).append(norm)

    def _normalize(self, glyph: np.ndarray, square: bool = False) -> Optional[np.ndarray]:
        """Recorta la letra y la lleva a la rejilla interna del clasificador.

        Con ``square=False`` conserva la proporción (una "I" queda fina y una
        "O" redonda). Con ``square=True`` estira la letra a un cuadrado, que
        reconoce mejor las tipografías muy anchas de algunas pistas.
        """
        ys, xs = np.where(glyph > 0)
        if len(ys) == 0:
            return None
        crop = glyph[ys.min() : ys.max() + 1, xs.min() : xs.max() + 1]
        h, w = crop.shape
        if h < 4 or w < 2:
            return None
        inner = self.size - 4
        if square:
            nw = nh = inner
        else:
            scale = inner / float(h)
            nw = max(1, min(self.size - 2, int(round(w * scale))))
            nh = max(1, min(inner, int(round(h * scale))))
        small = cv2.resize(crop, (nw, nh), interpolation=cv2.INTER_AREA)
        out = np.zeros((self.size, self.size), np.uint8)
        y0 = (self.size - nh) // 2
        x0 = (self.size - nw) // 2
        out[y0 : y0 + nh, x0 : x0 + nw] = small
        return (out > 96).astype(np.uint8)

    def _build_matrix(self) -> None:
        """Aplana las plantillas en dos matrices para comparar todas de golpe."""
        rows: list[np.ndarray] = []
        rows_sq: list[np.ndarray] = []
        chars: list[str] = []
        for ch, tpls in self.templates.items():
            for tpl in tpls:
                rows.append(tpl.reshape(-1))
                # La plantilla guardada conserva la proporción: recortamos su
                # tinta y la estiramos para obtener la versión cuadrada.
                ys, xs = np.where(tpl > 0)
                if len(ys) == 0:
                    sq = tpl
                else:
                    inner = self.size - 4
                    piece = tpl[ys.min() : ys.max() + 1, xs.min() : xs.max() + 1]
                    piece = cv2.resize(
                        piece, (inner, inner), interpolation=cv2.INTER_NEAREST
                    )
                    canvas = np.zeros((self.size, self.size), np.uint8)
                    canvas[2 : 2 + inner, 2 : 2 + inner] = piece
                    sq = canvas
                rows_sq.append(sq.reshape(-1))
                chars.append(ch)
        if not rows:
            self._matrix = None
            self._matrix_sq = None
            self._matrix_f32 = None
            self._matrix_sq_f32 = None
            self._chars = []
            self._char_order = []
            self._char_starts = None
            return
        self._matrix = np.asarray(rows, dtype=np.uint8)
        self._matrix_sq = np.asarray(rows_sq, dtype=np.uint8)
        # float32 para que numpy use BLAS: con int32 la comparación era mucho
        # más lenta y bajaba el ritmo del modo en vivo.
        self._matrix_f32 = self._matrix.astype(np.float32)
        self._matrix_sq_f32 = self._matrix_sq.astype(np.float32)
        self._ink_f32 = self._matrix_f32.sum(axis=1, dtype=np.float32)
        self._ink_sq_f32 = self._matrix_sq_f32.sum(axis=1, dtype=np.float32)
        self._chars = chars
        self._by_char = {}
        self._char_order = []
        self._char_starts = []
        for ch in self.templates:
            idxs = [i for i, c in enumerate(chars) if c == ch]
            if not idxs:
                continue
            self._by_char[ch] = np.asarray(idxs, dtype=np.int32)
            self._char_order.append(ch)
            self._char_starts.append(idxs[0])
        self._char_starts = np.asarray(self._char_starts, dtype=np.int32)
        self._dirty = False

    def classify(self, glyph: np.ndarray) -> tuple[str, float, float]:
        """Devuelve (letra, parecido 0-1, ventaja sobre la segunda opción)."""
        self._ensure_loaded()
        norm = self._normalize(glyph)
        if norm is None or not self.templates:
            return "", 0.0, 0.0
        # Las pistas se repiten muchísimo (la misma letra, fotograma tras
        # fotograma): la misma silueta da siempre el mismo resultado.
        key = norm.tobytes()
        cached = self._class_cache.get(key)
        if cached is not None:
            return cached
        if self._dirty or self._matrix is None:
            self._build_matrix()
        if self._matrix is None:
            return "", 0.0, 0.0
        # Se prueba la letra tal cual (proporción real) y estirada a cuadrado:
        # así una tipografía ancha no compite en desventaja con las estrechas.
        # Además se prueba con el trazo adelgazado (erosión), porque las
        # pistas del programa son mucho más gruesas que las tipografías y, sin
        # esto, una "S" casi maciza se parecía a una "B" o a un "9".
        best_per_char = np.full(len(self._char_order), -1.0, dtype=np.float32)
        seen_queries: set[bytes] = set()
        variants: list[np.ndarray] = [glyph]
        current = glyph
        kernel = np.ones((3, 3), np.uint8)
        for _ in range(2):
            if not np.any(current):
                break
            current = cv2.erode(current, kernel)
            if not np.any(current):
                break
            variants.append(current)
        for mask in variants:
            for square in (False, True):
                query_norm = self._normalize(mask, square=square)
                if query_norm is None:
                    continue
                query = query_norm.reshape(-1).astype(np.float32)
                token = query.tobytes()
                if token in seen_queries:
                    continue
                seen_queries.add(token)
                matrix = self._matrix_sq_f32 if square else self._matrix_f32
                ink = self._ink_sq_f32 if square else self._ink_f32
                if matrix is None or ink is None or self._char_starts is None:
                    continue
                inter = matrix @ query
                union = np.maximum(ink + float(query.sum()) - inter, 1.0)
                scores = inter / union
                # Cada carácter ocupa filas contiguas: el máximo por letra se
                # saca de una sola pasada, sin recorrer 36 grupos en Python.
                per_char = np.maximum.reduceat(scores, self._char_starts)
                np.maximum(best_per_char, per_char, out=best_per_char)
        scored: list[tuple[float, str]] = sorted(
            (
                (float(best_per_char[i]), ch)
                for i, ch in enumerate(self._char_order)
                if best_per_char[i] >= 0.0
            ),
            reverse=True,
        )
        if not scored:
            return "", 0.0, 0.0
        # Las pistas son letras. Si la mejor lectura es un dígito, pero una
        # letra se le parece casi igual (5→S, 8→B, 0→O...), vale la letra:
        # una "S" muy ancha y gruesa se parece a una "B" y a un "9" a la vez.
        letters = [item for item in scored if item[1].isalpha()]
        if scored[0][1].isdigit() and letters and letters[0][0] >= scored[0][0] - 0.06:
            digit = scored[0]
            scored[0] = letters[0]
            scored.remove(letters[0])
            scored.insert(1, digit)
        # La ventaja se mide contra la mejor alternativa que también sea letra
        # (si la mejor opción es una letra): los dígitos no deben hacer que se
        # rechace una pista perfectamente válida.
        if scored[0][1].isalpha():
            rival = next((s for s, ch in scored[1:] if ch.isalpha()), 0.0)
            margin = scored[0][0] - rival
        else:
            margin = scored[0][0] - (scored[1][0] if len(scored) > 1 else 0.0)
        # "I" y "1" (o "O" y "0") son casi idénticas en tipografías gruesas.
        # Las pistas son letras: en un empate técnico nos quedamos con la letra.
        if len(scored) > 1 and margin < 0.06:
            prefer_letter = {
                "1": "I",
                "0": "O",
                "9": "G",
                "5": "S",
                "8": "B",
                "2": "Z",
                "6": "G",
            }
            winner = scored[0][1]
            if winner in prefer_letter and prefer_letter[winner] == scored[1][1]:
                scored[0], scored[1] = scored[1], scored[0]
        result = (scored[0][1], float(scored[0][0]), float(margin))
        if len(self._class_cache) > 4096:
            self._class_cache.clear()
        self._class_cache[key] = result
        return result

    def learn(self, glyph: np.ndarray, char: str) -> None:
        """Guarda la forma real de una letra leída con confianza por el OCR."""
        char = char.upper()
        if char not in self.CHARS:
            return
        self._ensure_loaded()
        norm = self._normalize(glyph)
        if norm is None:
            return
        tpls = self.templates.setdefault(char, [])
        for tpl in tpls:
            if int(np.count_nonzero(norm != tpl)) <= 12:
                return
        if len(tpls) >= self.max_per_char:
            tpls.pop(0)
        tpls.append(norm)
        # Plantillas nuevas: hay que rehacer la matriz y olvidar resultados.
        self._dirty = True
        self._class_cache.clear()



# ---------------------------------------------------------------------------
# Pistas de color (texto grande de cualquier color)
# ---------------------------------------------------------------------------


# Bandas HSV por color: (h_min, s_min, v_min) -> (h_max, 255, 255).
# Cada color tiene su propia banda de tono, de modo que un rótulo verde no se
# mezcla con la decoración roja. El rojo ocupa los dos extremos del círculo.
COLOR_BANDS: dict[str, list[tuple[tuple[int, int, int], tuple[int, int, int]]]] = {
    "rojo": [((0, 115, 95), (12, 255, 255)), ((168, 115, 95), (180, 255, 255))],
    "naranja": [((12, 120, 110), (24, 255, 255))],
    "amarillo": [((25, 120, 130), (35, 255, 255))],
    "verde": [((36, 110, 90), (85, 255, 255))],
    "cian": [((86, 110, 110), (100, 255, 255))],
    "azul": [((101, 110, 90), (130, 255, 255))],
    "morado": [((131, 100, 90), (160, 255, 255))],
    "magenta": [((161, 110, 90), (167, 255, 255))],
}

COLOR_NAMES = list(COLOR_BANDS)


def color_mask(frame: np.ndarray, color: str = "rojo", hsv: Optional[np.ndarray] = None) -> np.ndarray:
    """Máscara de un color "de gráfico": saturado y brillante.

    Usa la banda HSV del color pedido. Para el rojo se añade además una
    comprobación en BGR que descarta maderas, tapicerías y adornos rojos
    apagados (que no son texto de rótulo).
    """
    ranges = COLOR_BANDS.get(color) or COLOR_BANDS["rojo"]
    if hsv is None:
        hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    mask = np.zeros(hsv.shape[:2], np.uint8)
    for lo, hi in ranges:
        mask = cv2.bitwise_or(mask, cv2.inRange(hsv, lo, hi))

    if color == "rojo":
        # Comprobación en BGR sin conversiones caras: cv2.subtract satura a 0,
        # así que "r-g > 70" equivale a exigir que la resta pase de 70.
        b, g, r = cv2.split(frame)
        pure = cv2.inRange(r, 136, 255)
        pure = cv2.bitwise_and(pure, cv2.inRange(cv2.subtract(r, g), 71, 255))
        pure = cv2.bitwise_and(pure, cv2.inRange(cv2.subtract(r, b), 71, 255))
        mask = cv2.bitwise_and(mask, pure)

    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    return mask


def red_mask(frame: np.ndarray) -> np.ndarray:
    """Compatibilidad: máscara de rojo."""
    return color_mask(frame, "rojo")


def parse_colors(colors: Optional[str]) -> list[str]:
    """Convierte 'auto', 'rojo,verde' o None en una lista de colores válidos."""
    if not colors:
        return list(COLOR_NAMES)
    value = colors.strip().lower()
    if value in ("auto", "cualquiera", "any", "todos"):
        return list(COLOR_NAMES)
    parts = [p.strip() for p in re.split(r"[,\s;]+", value) if p.strip()]
    selected = [p for p in parts if p in COLOR_BANDS]
    return selected or list(COLOR_NAMES)


class ColorClueDetector:
    """Busca texto grande de color y lo lee con OCR.

    Admite un color concreto (``colors="rojo"``) o ``"auto"`` para probar
    todas las bandas (rojo, verde, azul, amarillo...). Para cada color aísla
    la máscara, agrupa las manchas que parecen letras de la misma palabra y
    hace OCR solo de los grupos más prometedores.

    Los filtros geométricos (altura parecida, alineación, relleno) evitan que
    la tapicería o los adornos se confundan con letras.
    """

    def __init__(
        self,
        ocr: OcrEngine,
        colors: Optional[str] = "auto",
        min_area: int = 120,
        min_group_area: int = 1500,
        max_groups: int = 2,
        max_ocr: int = 3,
        min_conf: float = 70.0,
        red_purity_min: float = 0.55,
        max_solidity: float = 0.75,
        max_aspect: float = 6.0,
        glyphs: Optional[GlyphClassifier] = None,
        glyph_min_score: float = 0.64,
        glyph_min_margin: float = 0.02,
        glyph_bar_min_score: float = 0.86,
        ocr_min_interval: float = 0.7,
        async_ocr: bool = False,
    ) -> None:
        self.ocr = ocr
        self.colors = parse_colors(colors)
        self.min_area = min_area
        self.min_group_area = min_group_area
        self.max_groups = max_groups
        self.max_ocr = max_ocr
        self.min_conf = min_conf
        self.red_purity_min = red_purity_min
        self.max_solidity = max_solidity
        self.max_aspect = max_aspect
        # Reconocimiento de letras sueltas por silueta (sin Tesseract).
        self.glyphs = glyphs if glyphs is not None else GlyphClassifier()
        self.glyph_min_score = float(glyph_min_score)
        self.glyph_min_margin = float(glyph_min_margin)
        self.glyph_bar_min_score = float(glyph_bar_min_score)
        # Tesseract tarda ~0,6 s por lectura. Para que el bucle no se
        # atasque, como mucho se lanza una lectura nueva cada cierto tiempo;
        # mientras tanto se sigue analizando por siluetas.
        self.ocr_min_interval = float(ocr_min_interval)
        self._last_ocr_t = -1e9
        # OCR en segundo plano: Tesseract tarda ~0,6 s y bloquea el bucle. Con
        # esto, el detector pide la lectura y sigue analizando fotogramas por
        # silueta; cuando el resultado llega, se guarda en la caché de formas.
        self.async_ocr = bool(async_ocr)
        self._ocr_queue: Optional[queue.Queue] = None
        self._ocr_thread: Optional[threading.Thread] = None
        self._ocr_done: dict[bytes, dict] = {}
        self._ocr_pending: set[bytes] = set()
        self._ocr_lock = threading.Lock()
        # Formas ya probadas: cada silueta se manda al OCR una sola vez.
        # Sin esto, un adorno que el OCR no sabe leer se reintentaba en cada
        # fotograma y dejaba sin turno a la pista de verdad.
        self._ocr_tried: dict[tuple, float] = {}
        # Caché de lecturas por FORMA, no por posición: las pistas se mueven
        # por la pantalla y la firma de la palabra no cambia. Así el OCR se
        # hace una vez por pista y los fotogramas siguientes son instantáneos.
        self._cache: list[dict] = []
        self._cache_ttl = 300.0
        # Máscara del fotograma anterior por color: sirve para saber si una
        # mancha acaba de aparecer (pista) o ya estaba (logo fijo).
        self._prev_masks: dict[str, np.ndarray] = {}

    def _cache_lookup(
        self, color: str, w: int, h: int, sig: np.ndarray, now: float
    ) -> Optional[dict]:
        for entry in self._cache:
            if entry["color"] != color:
                continue
            if (now - entry["ts"]) > entry.get("ttl", self._cache_ttl):
                continue
            if abs(entry["w"] - w) > max(6, 0.30 * w):
                continue
            if abs(entry["h"] - h) > max(6, 0.30 * h):
                continue
            if self._same_shape(sig, entry["sig"]):
                # Las lecturas negativas no se renuevan: así se reintentan
                # pasado su tiempo por si el OCR tuvo un mal fotograma.
                if entry.get("text"):
                    entry["ts"] = now
                return entry
        return None

    def _cache_store(
        self,
        color: str,
        w: int,
        h: int,
        sig: np.ndarray,
        text: str,
        conf: float,
        score: float,
        now: float,
        ttl: Optional[float] = None,
    ) -> None:
        self._cache.append(
            {
                "color": color,
                "w": w,
                "h": h,
                "sig": sig,
                "text": text,
                "conf": conf,
                "score": score,
                "ts": now,
                "ttl": self._cache_ttl if ttl is None else float(ttl),
            }
        )

    # -- OCR en segundo plano ---------------------------------------------
    def _ocr_start(self) -> None:
        if self._ocr_thread is not None:
            return
        self._ocr_queue = queue.Queue(maxsize=1)
        self._ocr_thread = threading.Thread(
            target=self._ocr_worker, name="screenwatch-ocr", daemon=True
        )
        self._ocr_thread.start()

    def _ocr_worker(self) -> None:
        assert self._ocr_queue is not None
        while True:
            job = self._ocr_queue.get()
            if job is None:
                return
            try:
                text, conf = self.ocr.ocr_binary_text(job["sub"], allow_fallback=False)
                text = re.sub(r"[^0-9A-Za-zÁÉÍÓÚÜÑáéíóúüñ]", "", text).strip()
            except Exception:
                text, conf = "", 0.0
            job["text"] = text
            job["conf"] = float(conf)
            job.pop("sub", None)
            with self._ocr_lock:
                self._ocr_done[job["key"]] = job

    def _ocr_submit(self, group: dict, sub: np.ndarray, w: int, h: int, sig: np.ndarray, now: float) -> None:
        if len(self._ocr_pending) >= 1:
            return
        key = (group["color"], int(w), int(h), sig.tobytes())
        if key in self._ocr_pending:
            return
        tried = self._ocr_tried.get(key)
        if tried is not None and (now - tried) < 60.0:
            return
        self._ocr_start()
        assert self._ocr_queue is not None
        if len(self._ocr_tried) > 512:
            self._ocr_tried = {
                k: v for k, v in self._ocr_tried.items() if (now - v) < 60.0
            }
        self._ocr_tried[key] = now
        labels = group["labels"]
        glyphs: list[np.ndarray] = []
        for comp in group["items"]:
            crop = labels[
                comp["y"] : comp["y"] + comp["h"], comp["x"] : comp["x"] + comp["w"]
            ]
            glyphs.append((crop == comp["id"]).astype(np.uint8) * 255)
        job = {
            "key": key,
            "sub": sub.copy(),
            "color": group["color"],
            "w": int(w),
            "h": int(h),
            "sig": sig.copy(),
            "glyphs": glyphs,
            "ts": now,
        }
        try:
            self._ocr_queue.put_nowait(job)
        except queue.Full:
            return
        self._ocr_pending.add(key)

    def _ocr_collect(self) -> None:
        """Recoge las lecturas que ha terminado el OCR en segundo plano."""
        if not self._ocr_done:
            return
        with self._ocr_lock:
            done = self._ocr_done
            self._ocr_done = {}
        for key, job in done.items():
            self._ocr_pending.discard(key)
            text = job.get("text", "")
            conf = job.get("conf", 0.0)
            self._cache_store(
                job["color"],
                job["w"],
                job["h"],
                job["sig"],
                text,
                conf,
                0.0,
                job["ts"],
                ttl=None if text else 45.0,
            )
            glyphs = job.get("glyphs") or []
            # Igual que en el camino síncrono: una letra suelta solo se
            # aprende si el OCR está seguro, para no contaminar las plantillas
            # con formas del decorado.
            min_learn_conf = 95.0 if len(text) == 1 else 70.0
            if (
                text
                and self.glyphs is not None
                and len(text) == len(glyphs)
                and conf >= min_learn_conf
            ):
                for glyph, char in zip(glyphs, text.upper()):
                    self.glyphs.learn(glyph, char)


    # -- detección de grupos ----------------------------------------------
    def _components(self, mask: np.ndarray) -> tuple[list[dict], np.ndarray]:
        num, labels, stats, _ = cv2.connectedComponentsWithStats(mask, 8)
        comps: list[dict] = []
        for idx in range(1, num):
            x, y, w, h, area = (int(v) for v in stats[idx])
            if area < self.min_area:
                continue
            if not (4 <= w <= 340 and 10 <= h <= 260):
                continue
            aspect = w / max(1, h)
            if aspect > 10 or aspect < 0.06:
                continue
            # Una letra es una mancha relativamente rellena; un borde o una
            # franja de tela no lo es.
            if area / max(1, w * h) < 0.22:
                continue
            comps.append({"id": idx, "x": x, "y": y, "w": w, "h": h, "area": area})
        return comps, labels

    def _groups(self, comps: list[dict]) -> list[dict]:
        comps.sort(key=lambda c: c["x"])
        groups: list[dict] = []
        for comp in comps:
            x, y, w, h = comp["x"], comp["y"], comp["w"], comp["h"]
            placed = False
            for group in groups:
                gx, gy, gw, gh = group["bbox"]
                overlap = max(0, min(gy + gh, y + h) - max(gy, y))
                if overlap < 0.50 * min(gh, h):
                    continue
                # No mezclar letras con manchas de otro tamaño: una mota
                # roja pequeña al lado de la pista hacía que se descartara
                # el grupo entero por "alturas diferentes".
                if max(gh, h) > 2.4 * max(1, min(gh, h)):
                    continue
                # La separación entre letras de una misma palabra es pequeña.
                # Con un hueco demasiado grande se pegaban a la pista adornos
                # rojos del decorado y salían textos inventados ("JS").
                gap = 0.6 * max(gh, h)
                if x <= gx + gw + gap and x + w >= gx - gap:
                    group["items"].append(comp)
                    nx = min(gx, x)
                    ny = min(gy, y)
                    group["bbox"] = (
                        nx,
                        ny,
                        max(gx + gw, x + w) - nx,
                        max(gy + gh, y + h) - ny,
                    )
                    placed = True
                    break
            if not placed:
                groups.append({"items": [comp], "bbox": (x, y, w, h)})
        return groups

    def _candidates(self, groups: list[dict]) -> list[dict]:
        candidates: list[dict] = []
        for group in groups:
            items = group["items"]
            x, y, w, h = group["bbox"]
            single = len(items) == 1
            # Una letra suelta puede ser estrecha ("I", "L"), así que para un
            # único trozo aceptamos grupos más pequeños que para una palabra.
            min_w = 8 if single else 30
            min_area = 700 if single else self.min_group_area
            if w < min_w or h < 28 or w * h < min_area:
                continue
            if single and (h < 40 or w < 6):
                continue

            heights = [c["h"] for c in items]
            if max(heights) > 2.4 * max(1, min(heights)):
                continue
            bottoms = [c["y"] + c["h"] for c in items]
            if max(bottoms) - min(bottoms) > 0.40 * max(heights):
                continue
            total_area = sum(c["area"] for c in items)
            solidity = total_area / max(1, w * h)
            if solidity < 0.16:
                continue
            # Un bloque de color macizo (barra de progreso, cartel, prenda)
            # no es texto: las letras tienen huecos y bordes. La excepción
            # son las letras que SON una barra ("I", "1"): estrechas y
            # altas. Esas pasan al clasificador de siluetas, que exige un
            # parecido muy alto y que la pista se mueva.
            narrow_bar = single and (w / max(1, h)) < 0.55
            if solidity > (1.0 if narrow_bar else self.max_solidity):
                continue
            # Una franja muy ancha y baja es una barra, no una palabra.
            if (w / max(1, h)) > self.max_aspect:
                continue
            candidates.append(
                {"items": items, "bbox": (x, y, w, h), "score": total_area * solidity}
            )
        return candidates

    @staticmethod
    def _red_purity(frame: np.ndarray, cand: dict, labels: np.ndarray) -> float:
        """Fracción de píxeles del grupo que son rojo puro de rótulo.

        Las letras de las pistas son rojo plano y brillante (r alto, g y b
        casi nulos). Una caja de regalo, una casa decorativa o la piel
        también salen rojizas, pero con sombras y matices: su proporción de
        rojo puro es casi cero. Así se descartan antes de gastar OCR.
        """
        x, y, w, h = cand["bbox"]
        ids = [c["id"] for c in cand["items"]]
        sub = np.isin(labels[y : y + h, x : x + w], ids)
        n = int(sub.sum())
        if n == 0:
            return 0.0
        crop = frame[y : y + h, x : x + w]
        b = crop[:, :, 0].astype(np.int16)
        g = crop[:, :, 1].astype(np.int16)
        r = crop[:, :, 2].astype(np.int16)
        pure = (r > 190) & ((r - g) > 110) & ((r - b) > 110)
        return float(np.count_nonzero(pure & sub)) / n

    @staticmethod
    def _vivid(hsv: np.ndarray, cand: dict, labels: np.ndarray) -> bool:
        """¿El grupo es de un color vivo y plano (no piel, madera o sombra)?

        En naranja y amarillo la piel y los tonos madera caen dentro de la
        banda de color, pero son más apagados: su saturación mediana ronda
        190 y su brillo es bajo. Un rótulo de verdad es casi puro (S≈255).
        Se mira la mediana para no depender de unos pocos píxeles del borde.
        """
        x, y, w, h = cand["bbox"]
        ids = [c["id"] for c in cand["items"]]
        sub = np.isin(labels[y : y + h, x : x + w], ids)
        if not np.any(sub):
            return False
        crop = hsv[y : y + h, x : x + w]
        s = crop[:, :, 1][sub]
        v = crop[:, :, 2][sub]
        return float(np.median(s)) >= 200.0 and float(np.median(v)) >= 140.0

    @staticmethod
    def _signature(sub: np.ndarray) -> np.ndarray:
        """Huella barata de la forma del texto (16x8 binario)."""
        small = cv2.resize(sub, (16, 8), interpolation=cv2.INTER_AREA)
        return (small > 64).astype(np.uint8)

    @staticmethod
    def _same_shape(a: np.ndarray, b: np.ndarray) -> bool:
        if a.shape != b.shape:
            return False
        diff = int(np.count_nonzero(a != b))
        return diff <= max(6, int(0.10 * a.size))

    # -- API ---------------------------------------------------------------
    def _read_shape(self, group: dict, sub: np.ndarray) -> tuple[str, float, float, bool]:
        """Lee el grupo comparando cada letra con las tipografías conocidas.

        Devuelve (texto, confianza, parecido, leido_por_silueta). Es rápido y
        determinista, así que siempre se intenta antes que la caché y el OCR.
        """
        items = group["items"]
        h, w = sub.shape[:2]
        aspect = w / max(1, h)
        if self.glyphs is None:
            return "", 0.0, 0.0, False
        # Letras separadas (una o varias): se reconocen por su silueta.
        # Las letras unidas en un solo trozo necesitan el OCR.
        if len(items) < 2 and aspect > 1.35:
            return "", 0.0, 0.0, False
        labels = group["labels"]
        chars: list[str] = []
        scores: list[float] = []
        margins: list[float] = []
        for comp in items:
            crop = labels[
                comp["y"] : comp["y"] + comp["h"], comp["x"] : comp["x"] + comp["w"]
            ]
            char, score, margin = self.glyphs.classify(
                (crop == comp["id"]).astype(np.uint8) * 255
            )
            chars.append(char)
            scores.append(float(score))
            margins.append(float(margin))
        if not all(chars) or min(scores) <= 0.0:
            return "", 0.0, 0.0, False
        for char, score, margin in zip(chars, scores, margins):
            # "I" y "1" son una barra: se les exige más parecido porque
            # cualquier barra roja se les parece. El resto de letras basta
            # con que encajen bien.
            limit = self.glyph_bar_min_score if char in ("I", "1") else self.glyph_min_score
            if score < limit or margin < self.glyph_min_margin:
                return "", 0.0, 0.0, False
        conf = min(99.0, 62.0 + 40.0 * min(scores))
        return "".join(chars), conf, float(min(scores)), True

    def _read_ocr(self, sub: np.ndarray, now: float) -> tuple[str, float, bool]:
        """Tesseract sobre el grupo (caro). Devuelve (texto, confianza, llamado)."""
        if self.async_ocr:
            return "", 0.0, False
        if (now - self._last_ocr_t) < self.ocr_min_interval:
            return "", 0.0, False
        self._last_ocr_t = now
        text, conf = self.ocr.ocr_binary_text(sub)
        text = re.sub(r"[^0-9A-Za-zÁÉÍÓÚÜÑáéíóúüñ]", "", text).strip()
        return text, float(conf), True



    def detect(self, frame: np.ndarray, now: Optional[float] = None) -> list[Word]:
        # Reunimos los grupos prometedores de todos los colores activos.
        self._ocr_collect()
        pool: list[dict] = []
        hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
        frame_w = frame.shape[1]
        for color in self.colors:
            mask = color_mask(frame, color, hsv=hsv)
            if not np.any(mask):
                self._prev_masks[color] = mask
                continue
            prev = self._prev_masks.get(color)
            if prev is not None and prev.shape == mask.shape:
                grown = cv2.dilate(prev, np.ones((7, 7), np.uint8))
                new_pixels = cv2.bitwise_and(mask, cv2.bitwise_not(grown))
            else:
                new_pixels = None
            self._prev_masks[color] = mask
            comps, labels = self._components(mask)
            if not comps:
                continue
            for cand in self._candidates(self._groups(comps)):
                cand["color"] = color
                cand["labels"] = labels
                cx, cy, cw, ch = cand["bbox"]
                # Una pista cortada por el borde no se descarta: se marca
                # como parcial y se le exige más confianza al leerla. Así no
                # se pierden las letras que entran o salen de cuadro.
                cand["partial"] = cx <= 1 or (cx + cw) >= frame_w - 1
                cand["novel"] = 0.0
                if new_pixels is not None:
                    ids = [c["id"] for c in cand["items"]]
                    sub_new = new_pixels[cy : cy + ch, cx : cx + cw]
                    sub_old = mask[cy : cy + ch, cx : cx + cw]
                    total = int(np.count_nonzero(sub_old))
                    if total:
                        cand["novel"] = float(np.count_nonzero(sub_new)) / total
                if color == "rojo" and self._red_purity(frame, cand, labels) < self.red_purity_min:
                    continue
                # La piel y la madera también caen en naranja/amarillo: si el
                # color no es vivo y plano, no es un rótulo.
                if color in ("naranja", "amarillo") and not self._vivid(
                    hsv, cand, labels
                ):
                    continue
                pool.append(cand)
        if not pool:
            return []

        # Solo hacemos OCR de los grupos con mejor pinta (coste controlado).
        pool.sort(key=lambda c: c["score"], reverse=True)
        now = time.monotonic() if now is None else float(now)
        started = time.monotonic()
        fresh_found: list[Word] = []
        cached_found: list[Word] = []
        attempts = 0
        for group in pool:
            # Las lecturas nuevas mandan: si dos logos fijos ya están en
            # caché, no deben impedir que se lea una pista que acaba de salir.
            if attempts >= self.max_ocr or len(fresh_found) >= self.max_groups:
                break
            # Con una pista ya leída con buena confianza no merece la pena
            # seguir gastando segundos en logos del plató.
            if fresh_found and (time.monotonic() - started) > 1.5:
                break
            items = group["items"]
            x, y, w, h = group["bbox"]
            labels = group["labels"]
            ids = [c["id"] for c in items]
            # Recortar ANTES de comparar: np.isin sobre el fotograma completo
            # (2 millones de píxeles) costaba decenas de milisegundos por
            # candidato y era el verdadero cuello de botella del bucle.
            sub_labels = labels[y : y + h, x : x + w]
            sub = np.isin(sub_labels, ids).astype(np.uint8) * 255
            sig = self._signature(sub)

            # 1) Silueta: rápida y determinista. Si las letras se reconocen,
            #    esta lectura manda (aunque el OCR dijera otra cosa antes).
            is_fresh = False
            text, conf, shape_score, by_shape = self._read_shape(group, sub)
            used_ocr = False
            if not text:
                # 2) ¿Misma forma que una lectura anterior de Tesseract? Da
                #    igual que se haya movido: la firma no cambia.
                hit = self._cache_lookup(group["color"], w, h, sig, now)
                if hit is not None:
                    text = hit["text"]
                    conf = hit["conf"]
                    shape_score = hit["score"]
            if not text:
                # 3) Tesseract. En modo en segundo plano solo se encarga el
                #    trabajo; el resultado llegará a la caché en otro fotograma.
                text, conf, called = self._read_ocr(sub, now)
                if called:
                    attempts += 1
                if text:
                    self._cache_store(
                        group["color"], w, h, sig, text, conf, shape_score, now
                    )
                elif self.async_ocr:
                    self._ocr_submit(group, sub, w, h, sig, now)
                is_fresh = True
                # La tipografía real del juego se aprende de las lecturas
                # buenas del OCR: la próxima vez se reconoce al instante.
                # Con una sola letra hay que ser muy exigente: Tesseract lee
                # adornos como "g" al 76 % y, si se aprende esa forma, el
                # clasificador empieza a ver "G" por todas partes.
                min_learn_conf = 95.0 if len(text) == 1 else 70.0
                if (
                    text
                    and self.glyphs is not None
                    and len(text) == len(items)
                    and conf >= min_learn_conf
                ):
                    for comp, char in zip(items, text.upper()):
                        crop = labels[
                            comp["y"] : comp["y"] + comp["h"],
                            comp["x"] : comp["x"] + comp["w"],
                        ]
                        self.glyphs.learn(
                            (crop == comp["id"]).astype(np.uint8) * 255, char
                        )

            if not text or len(text) > 12:
                continue
            if not re.search(r"[A-Za-zÁÉÍÓÚÜÑáéíóúüñ]", text):
                continue
            # Una palabra de verdad son varias letras separadas. Un cartel,
            # una barra o una prenda de ropa suele ser una sola mancha maciza
            # que el OCR "lee" como dos letras por casualidad. Si las letras
            # aparecen unidas (p. ej. por el brillo), solo lo aceptamos con
            # confianza muy alta y una forma claramente alargada de texto.
            if len(text) >= 2 and len(items) < 2:
                solidity = sum(i["area"] for i in items) / max(1, w * h)
                aspect = w / max(1, h)
                if conf < 90.0 or solidity > 0.70 or not (0.6 <= aspect <= 3.2):
                    continue
            # Una letra suelta leída por OCR exige más confianza que una
            # palabra. Las que lee el clasificador de siluetas ya vienen
            # filtradas por parecido y no necesitan este umbral.
            if shape_score <= 0.0:
                needed = max(self.min_conf, 88.0) if len(text) == 1 else self.min_conf
                if conf < needed:
                    continue
            # Cortada por el borde: solo la aceptamos si es muy clara.
            if group["partial"]:
                if shape_score > 0.0:
                    # Las letras cortadas por el borde entran a medias: si el
                    # trozo visible no encaja con claridad, se descarta antes
                    # que inventar una letra (una "G" cortada se leía "I").
                    if shape_score < max(self.glyph_min_score, 0.85):
                        continue
                elif conf < max(self.min_conf, 90.0) or len(text) < 2:
                    continue
            word = Word(
                text=text.upper(),
                conf=float(conf),
                x=x,
                y=y,
                w=w,
                h=h,
                source="clue",
                color=group["color"],
                score=float(shape_score),
                novel=float(group.get("novel", 0.0)),
            )
            if is_fresh:
                fresh_found.append(word)
            elif len(cached_found) < self.max_groups:
                cached_found.append(word)
            # Lectura nueva y clara: es muy probable que sea la pista del
            # momento; no hace falta seguir probando candidatos.
            if is_fresh and len(text) >= 2 and conf >= 85:
                break

        if len(self._cache) > 256:
            self._cache = [e for e in self._cache if (now - e["ts"]) < self._cache_ttl]

        found = fresh_found + cached_found
        found.sort(key=lambda word: (word.conf, word.w * word.h), reverse=True)
        return found[: self.max_groups + 2]



# ---------------------------------------------------------------------------
# Seguimiento de palabras
# ---------------------------------------------------------------------------


class WordTracker:
    """Convierte detecciones por fotograma en eventos "nueva palabra".

    Las palabras generales deben verse dos veces para considerarse estables.
    Las pistas de color pasan por una confirmación más estricta: se exige
    verlas al menos dos veces en una ventana corta y con buena confianza.
    Así se evita que un adorno rojo se anuncie como pista.
    """

    def __init__(
        self,
        stable: int = 2,
        clue_stable: int = 2,
        clue_window: float = 6.0,
        clue_cooldown: float = 8.0,
        clue_min_conf: float = 85.0,
        clue_single_min_conf: float = 90.0,
        clue_instant_conf: float = 90.0,
        clue_max_age: float = 15.0,
        clue_repeat_cooldown: float = 90.0,
        clue_variant_window: float = 10.0,
        clue_static_after: float = 30.0,
        clue_static_gap: float = 20.0,
        generic_cooldown: float = 1e9,
    ) -> None:
        self.stable = int(stable)
        self.clue_stable = int(clue_stable)
        self.clue_window = float(clue_window)
        self.clue_cooldown = float(clue_cooldown)
        self.clue_min_conf = float(clue_min_conf)
        self.clue_single_min_conf = float(clue_single_min_conf)
        # Una lectura muy clara se anuncia al primer avistamiento: hay pistas
        # que solo están en pantalla un segundo y no llegan a verse dos veces.
        self.clue_instant_conf = float(clue_instant_conf)
        # Una pista de verdad aparece de golpe y dura unos segundos. Los
        # logos y carteles del plató están ahí todo el rato: si un texto
        # lleva mucho tiempo seguido, se ignora.
        self.clue_max_age = float(clue_max_age)
        self.clue_repeat_cooldown = float(clue_repeat_cooldown)
        self.clue_variant_window = float(clue_variant_window)
        self.clue_static_after = float(clue_static_after)
        self.clue_static_gap = float(clue_static_gap)
        self.generic_cooldown = float(generic_cooldown)
        self.tracks: dict[tuple[str, str], Track] = {}
        self._clue_pending: dict[str, dict] = {}
        self._clue_seen: dict[str, dict] = {}

    def reset(self) -> None:
        self.tracks.clear()
        self._clue_pending.clear()
        self._clue_seen.clear()

    def update(self, words: Sequence[Word], t: float) -> list[Word]:
        events: list[Word] = []
        for word in words:
            norm = normalize(word.text)
            if not norm:
                continue
            if word.source == "clue":
                clue_event = self._update_clue(word, norm, t)
                if clue_event is not None:
                    events.append(clue_event)
                continue

            key = (norm, word.source)
            track = self.tracks.get(key)
            if track is None:
                track = Track(
                    key=key,
                    text=word.text,
                    norm=norm,
                    source=word.source,
                    color=word.color,
                    conf=word.conf,
                    box=word.box,
                    first_t=t,
                    last_t=t,
                )
                self.tracks[key] = track
            else:
                track.count += 1
                track.last_t = t
                track.conf = max(track.conf, word.conf)
                track.box = word.box
                track.text = word.text
                track.color = word.color or track.color

            if track.count >= self.stable and (t - track.logged_t) >= self.generic_cooldown:
                track.logged_t = t
                track.events += 1
                events.append(replace(word, timestamp=t))
        return events

    def _recent_variant(self, norm: str, t: float) -> bool:
        """¿Ya se anunció hace poco una lectura casi idéntica de esta pista?"""
        for other, info in self._clue_seen.items():
            if other == norm:
                continue
            if (t - info.get("logged_t", -1e9)) >= self.clue_variant_window:
                continue
            if _is_confusable(norm, other):
                return True
        return False

    def _update_clue(self, word: Word, norm: str, t: float) -> Optional[Word]:
        # El clasificador a veces duda entre letras casi iguales: la misma
        # pista puede leerse "LI" y luego "LJ". Si una variante casi idéntica
        # se anunció hace muy poco, es la misma pista: no se repite.
        if self._recent_variant(norm, t):
            return None
        # Historial por texto: distingue una pista que acaba de aparecer de
        # un logo/cartel que lleva toda la sesión en pantalla.
        seen = self._clue_seen.get(norm)
        if seen is None:
            seen = {"first_t": t, "last_t": t, "count": 0, "logged_t": -1e9}
            self._clue_seen[norm] = seen
        elif t - seen["last_t"] > self.clue_static_gap:
            # Ha desaparecido y vuelto: cuenta como aparición nueva.
            seen["first_t"] = t
            seen["count"] = 0
        seen["last_t"] = t
        seen["count"] += 1

        # Texto fijo del plató (logo, cartel, marcador): lleva demasiado
        # tiempo seguido en pantalla. Se marca para no volver a anunciarlo
        # en toda la sesión.
        if seen.get("static"):
            return None
        if seen["count"] >= 4 and (t - seen["first_t"]) >= self.clue_static_after:
            seen["static"] = True
            return None
        # Solo anunciamos textos que acaban de aparecer.
        if (t - seen["first_t"]) > self.clue_max_age:
            return None
        # Y no repetimos el mismo texto en un buen rato.
        if (t - seen["logged_t"]) < self.clue_repeat_cooldown:
            return None

        # Limpiamos pistas pendientes que ya son demasiado viejas.
        for key in list(self._clue_pending):
            if t - self._clue_pending[key]["last_t"] > self.clue_window:
                del self._clue_pending[key]

        match_key: Optional[str] = None
        for key in self._clue_pending:
            if norm == key:
                match_key = key
                break
            # Las letras sueltas son demasiado ambiguas: solo se emparejan
            # consigo mismas. Para textos de 2+ letras sí aceptamos que uno
            # sea sufijo del otro ("TE" -> "ETE").
            if (
                len(norm) >= 2
                and len(key) >= 2
                and (norm.endswith(key) or key.endswith(norm))
            ):
                match_key = key
                break

        if match_key is None:
            pending = {
                "text": word.text,
                "norm": norm,
                "conf": [word.conf],
                "box": word.box,
                "first_box": word.box,
                "last_box": word.box,
                "color": word.color,
                "novel": word.novel,
                "first_t": t,
                "last_t": t,
                "count": 1,
                "logged_t": -1e9,
            }
            self._clue_pending[norm] = pending
        else:
            pending = self._clue_pending[match_key]
            # Si este texto ya se contó en este mismo fotograma en otro sitio,
            # son dos objetos distintos (el marcador fijo y una letra suelta):
            # no se suman como avistamientos de la misma pista.
            if abs(pending["last_t"] - t) < 1e-6:
                return None
            # Dos manchas distintas con el mismo texto (el marcador fijo y una
            # letra que se lee igual en otro sitio) no son la misma pista. Si
            # el salto es grande y no acaba de aparecer, es otro objeto: se
            # empieza de cero en vez de acumular avistamientos y anunciar una
            # pista que en realidad no se movió.
            lx, ly = pending["last_box"][0], pending["last_box"][1]
            bx, by = word.box[0], word.box[1]
            jump = abs(bx - lx) + abs(by - ly)
            size = max(pending["box"][2], pending["box"][3], 1)
            if jump > 2.5 * size and word.novel < 0.3:
                del self._clue_pending[match_key]
                pending = {
                    "text": word.text,
                    "norm": norm,
                    "conf": [word.conf],
                    "box": word.box,
                    "first_box": word.box,
                    "last_box": word.box,
                    "color": word.color,
                    "novel": word.novel,
                    "first_t": t,
                    "last_t": t,
                    "count": 1,
                    "logged_t": -1e9,
                }
                self._clue_pending[norm] = pending
            else:
                pending["last_t"] = t
                pending["count"] += 1
                pending["conf"].append(word.conf)
                # La caja se refresca con el avistamiento actual: la palabra puede
                # haberse movido y el recorte debe mostrar dónde está ahora.
                pending["last_box"] = pending["box"]
                pending["box"] = word.box
                pending["color"] = word.color or pending["color"]
                pending["novel"] = max(pending.get("novel", 0.0), word.novel)
                # Si aparece una versión más larga (p. ej. "TE" -> "ETE"), nos
                # quedamos con la más informativa.
                if len(norm) > len(pending["norm"]):
                    del self._clue_pending[match_key]
                    pending["text"] = word.text
                    pending["norm"] = norm
                    self._clue_pending[norm] = pending

        avg_conf = sum(pending["conf"]) / len(pending["conf"])
        needed = self.clue_single_min_conf if len(pending["norm"]) == 1 else self.clue_min_conf
        # Un avistamiento único basta si la lectura es de altísima confianza,
        # pero solo para palabras de dos o más letras: una letra suelta es
        # mucho más fácil de confundir con un adorno del decorado.
        needed_count = self.clue_stable
        if len(norm) >= 2 and word.conf >= self.clue_instant_conf:
            needed_count = 1
        if len(norm) == 1:
            needed_count = max(needed_count, 2)
            # "I" y "1" son una barra: cualquier barra del decorado se les
            # parece. Se piden aún más avistamientos antes de anunciarlas.
            if norm in ("I", "1"):
                needed_count = 3
        # Una pista de verdad se mueve por la pantalla o acaba de aparecer;
        # un logo, un cartel o un marcador fijo no. Este filtro vale para
        # cualquier texto, no solo para las letras sueltas.
        fx, fy = pending["first_box"][0], pending["first_box"][1]
        bx, by = pending["box"][0], pending["box"][1]
        moved = abs(bx - fx) + abs(by - fy) >= 8
        if not moved and pending.get("novel", 0.0) < 0.35:
            return None
        if (
            pending["count"] >= needed_count
            and avg_conf >= needed
            and (t - pending["logged_t"]) >= self.clue_cooldown
        ):
            pending["logged_t"] = t
            seen["logged_t"] = t
            return Word(
                text=pending["text"],
                conf=avg_conf,
                x=pending["box"][0],
                y=pending["box"][1],
                w=pending["box"][2],
                h=pending["box"][3],
                source="clue",
                color=pending["color"],
                timestamp=t,
                score=float(word.score),
            )
        return None

    def snapshot(self) -> list[Track]:
        return sorted(self.tracks.values(), key=lambda tr: tr.last_t, reverse=True)


def merge_clue_events(events: Sequence[Word], window: float = 3.0) -> list[Word]:
    """Une pistas cortadas por el borde de la pantalla.

    Ejemplo: en el primer fotograma se lee "TE" porque la primera E está
    fuera de cuadro; un segundo después se lee "ETE". Nos quedamos con la
    versión más larga.
    """
    out: list[Word] = []
    for event in events:
        if event.source != "clue":
            out.append(event)
            continue
        merged = False
        for idx in range(len(out) - 1, -1, -1):
            prev = out[idx]
            if prev.source != "clue":
                continue
            if event.timestamp - prev.timestamp > window:
                break
            a, b = normalize(prev.text), normalize(event.text)
            if not a or not b:
                continue
            if b.endswith(a) or a.endswith(b):
                if len(b) > len(a):
                    out[idx] = event
                merged = True
                break
        if not merged:
            out.append(event)
    return out


# ---------------------------------------------------------------------------
# Sugerencias para completar la frase
# ---------------------------------------------------------------------------

_WORDLIST_CACHE: Optional[list[str]] = None

_PRIORITY = {
    "ETE": [
        "juguete",
        "paquete",
        "billete",
        "cohete",
        "siete",
        "machete",
        "bufete",
        "cadete",
        "jinete",
        "filete",
        "banquete",
        "gabinete",
        "brazalete",
        "retrete",
        "intérprete",
    ],
}


def _load_wordlist() -> list[str]:
    global _WORDLIST_CACHE
    if _WORDLIST_CACHE is not None:
        return _WORDLIST_CACHE
    words: list[str] = []
    if os.path.isfile(WORDLIST_PATH):
        try:
            with open(WORDLIST_PATH, "r", encoding="utf-8", errors="ignore") as fh:
                for line in fh:
                    word = line.strip().lower()
                    if word and word.isalpha():
                        words.append(word)
        except OSError:
            words = []
    _WORDLIST_CACHE = words
    return words


def suggest_completions(ending: str, limit: int = 15) -> list[str]:
    """Devuelve palabras que terminan con la pista detectada.

    La lista de 10.000 palabras más frecuentes del español se usa como
    diccionario. Las palabras típicas de la pista se colocan primero.
    """
    ending = strip_accents(ending).lower().strip()
    if not ending:
        return []

    words = _load_wordlist()
    matches: list[str] = []
    seen: set[str] = set()

    for word in _PRIORITY.get(ending.upper(), []):
        norm = strip_accents(word).lower()
        if norm.endswith(ending) and norm not in seen:
            matches.append(word)
            seen.add(norm)

    for word in words:
        norm = strip_accents(word).lower()
        if norm.endswith(ending) and norm not in seen:
            matches.append(word)
            seen.add(norm)
            if len(matches) >= limit:
                break

    return [w.upper() for w in matches[:limit]]


# ---------------------------------------------------------------------------
# Anotación y guardado
# ---------------------------------------------------------------------------


def _draw_label(
    frame: np.ndarray,
    text: str,
    x: int,
    y: int,
    color: tuple[int, int, int],
    scale: float = 0.5,
    thickness: int = 1,
) -> None:
    font = cv2.FONT_HERSHEY_SIMPLEX
    (tw, th), base = cv2.getTextSize(text, font, scale, thickness)
    y0 = max(0, y - th - base - 4)
    x0 = max(0, min(x, frame.shape[1] - tw - 6))
    cv2.rectangle(frame, (x0, y0), (x0 + tw + 6, y0 + th + base + 4), (0, 0, 0), -1)
    cv2.putText(
        frame,
        text,
        (x0 + 3, y0 + th + 2),
        font,
        scale,
        color,
        thickness,
        cv2.LINE_AA,
    )


def annotate_frame(
    frame: np.ndarray,
    words: Sequence[Word],
    t: float = 0.0,
    highlight: Optional[Sequence[Word]] = None,
    show_generic: bool = True,
) -> np.ndarray:
    """Dibuja cajas y etiquetas sobre una copia del fotograma."""
    out = frame.copy()

    for word in words:
        x, y, w, h = word.box
        if word.source == "clue":
            color = (0, 0, 255)
            thickness = 3
            pad = 4
            cv2.rectangle(out, (x - pad, y - pad), (x + w + pad, y + h + pad), color, thickness)
            _draw_label(out, f"PISTA: {word.text}", x - pad, y - pad, color, 0.62, 2)
        elif show_generic:
            color = (80, 220, 80)
            cv2.rectangle(out, (x, y), (x + w, y + h), color, 1)
            _draw_label(out, f"{word.text} {word.conf:.0f}%", x, y, color, 0.42, 1)

    if highlight:
        for word in highlight:
            x, y, w, h = word.box
            cv2.rectangle(out, (x - 6, y - 6), (x + w + 6, y + h + 6), (0, 255, 255), 2)

    # Barra de estado superior.
    clues = sum(1 for w in words if w.source == "clue")
    status = f"t={fmt_time(t)}  palabras={len(words)}  pistas={clues}"
    cv2.rectangle(out, (0, 0), (min(out.shape[1], 520), 34), (0, 0, 0), -1)
    cv2.putText(out, status, (8, 23), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 1, cv2.LINE_AA)
    return out


def save_events_csv(events: Iterable[Word], path: str) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.writer(fh, delimiter=";")
        writer.writerow(["tiempo", "texto", "confianza", "x", "y", "ancho", "alto", "fuente", "color"])
        for event in events:
            writer.writerow(
                [
                    f"{event.timestamp:.2f}",
                    event.text,
                    f"{event.conf:.1f}",
                    event.x,
                    event.y,
                    event.w,
                    event.h,
                    event.source,
                    event.color,
                ]
            )


def save_summary(
    events: Sequence[Word],
    path: str,
    title: str = "ScreenWatch",
    duration: Optional[float] = None,
) -> str:
    """Genera un resumen legible y lo guarda en disco."""
    clues = merge_clue_events([e for e in events if e.source == "clue"])
    generic = [e for e in events if e.source != "clue"]

    lines: list[str] = []
    lines.append(f"=== {title} ===")
    if duration is not None:
        lines.append(f"Duración analizada: {fmt_time(duration)}")
    lines.append(f"Palabras generales detectadas: {len(generic)}")
    lines.append(f"Pistas de color detectadas: {len(clues)}")
    lines.append("")

    lines.append("-- PISTAS DE COLOR --")
    if clues:
        for clue in clues:
            lines.append(
                f"[{fmt_time(clue.timestamp)}] {clue.text}  "
                f"(conf {clue.conf:.0f}%, {clue.color}) en x={clue.x}, y={clue.y}"
            )
    else:
        lines.append("(ninguna)")
    lines.append("")

    lines.append("-- PALABRAS (orden de aparición) --")
    seen: set[str] = set()
    for word in sorted(generic, key=lambda w: w.timestamp):
        key = normalize(word.text)
        if key in seen:
            continue
        seen.add(key)
        lines.append(f"[{fmt_time(word.timestamp)}] {word.text}  (conf {word.conf:.0f}%)")
    if not generic:
        lines.append("(ninguna)")
    lines.append("")

    if clues:
        ending = normalize(clues[-1].text)
        suggestions = suggest_completions(ending)
        if suggestions:
            lines.append(f"-- POSIBLES COMPLETACIONES PARA «{clues[-1].text}» --")
            lines.append(", ".join(suggestions))
            lines.append("")

    text = "\n".join(lines)
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text + "\n")
    return text
