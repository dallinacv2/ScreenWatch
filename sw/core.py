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
import re
import shutil
import subprocess
import sys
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
    def ocr_binary_text(self, mask: np.ndarray) -> tuple[str, float]:
        """OCR de una máscara binaria (texto blanco sobre negro).

        Devuelve (texto, confianza). Prueba varias configuraciones porque las
        letras grandes y gruesas a veces se leen mejor como palabra suelta.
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
        for psm in (8, 7):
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
        b, g, r = cv2.split(frame.astype(np.int16))
        pure = ((r > 135) & ((r - g) > 70) & ((r - b) > 70)).astype(np.uint8) * 255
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
        min_conf: float = 82.0,
        red_purity_min: float = 0.55,
        max_solidity: float = 0.75,
        max_aspect: float = 6.0,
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
        # Caché de OCR: si en el mismo sitio sigue habiendo exactamente la
        # misma forma (un logo fijo), reutilizamos la lectura en vez de
        # gastar 1-2 s por fotograma. Si la forma cambia (otra pista en el
        # mismo hueco), la firma no coincide y se vuelve a leer.
        self._cache: dict[tuple, tuple] = {}
        self._cache_ttl = 300.0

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
                gap = 0.9 * max(gh, h)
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
            if w < 30 or h < 28 or w * h < self.min_group_area:
                continue
            if len(items) == 1 and (h < 40 or w < 10):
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
            # no es texto: las letras tienen huecos y bordes.
            if solidity > self.max_solidity:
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
    def detect(self, frame: np.ndarray) -> list[Word]:
        # Reunimos los grupos prometedores de todos los colores activos.
        pool: list[dict] = []
        hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
        for color in self.colors:
            mask = color_mask(frame, color, hsv=hsv)
            if not np.any(mask):
                continue
            comps, labels = self._components(mask)
            if not comps:
                continue
            for cand in self._candidates(self._groups(comps)):
                cand["color"] = color
                cand["labels"] = labels
                cx, cy, cw, ch = cand["bbox"]
                # Una palabra cortada por el borde se lee mal ("ME" -> "VME").
                # Esperamos a que entre entera en cuadro.
                if cx <= 1 or (cx + cw) >= frame.shape[1] - 1:
                    continue
                if color == "rojo" and self._red_purity(frame, cand, labels) < self.red_purity_min:
                    continue
                pool.append(cand)
        if not pool:
            return []

        # Solo hacemos OCR de los grupos con mejor pinta (coste controlado).
        pool.sort(key=lambda c: c["score"], reverse=True)
        now = time.monotonic()
        started = now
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
            sub = np.isin(labels, ids).astype(np.uint8) * 255
            sub = sub[y : y + h, x : x + w]
            sig = self._signature(sub)
            key = (group["color"], x // 8, y // 8, w // 8, h // 8)
            hit = self._cache.get(key)
            is_fresh = False
            if hit and (now - hit[3]) < self._cache_ttl and self._same_shape(sig, hit[0]):
                text, conf = hit[1], hit[2]
                self._cache[key] = (hit[0], text, conf, now)
            else:
                attempts += 1
                text, conf = self.ocr.ocr_binary_text(sub)
                text = re.sub(r"[^0-9A-Za-zÁÉÍÓÚÜÑáéíóúüñ]", "", text).strip()
                self._cache[key] = (sig, text, conf, now)
                is_fresh = True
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
            # Una letra suelta exige más confianza que una palabra.
            needed = max(self.min_conf, 88.0) if len(text) == 1 else self.min_conf
            if conf < needed:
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
            self._cache = {
                k: v for k, v in self._cache.items() if (now - v[3]) < self._cache_ttl
            }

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
        clue_instant_conf: float = 92.0,
        clue_max_age: float = 15.0,
        clue_repeat_cooldown: float = 90.0,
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

    def _update_clue(self, word: Word, norm: str, t: float) -> Optional[Word]:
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
                "color": word.color,
                "first_t": t,
                "last_t": t,
                "count": 1,
                "logged_t": -1e9,
            }
            self._clue_pending[norm] = pending
        else:
            pending = self._clue_pending[match_key]
            pending["last_t"] = t
            pending["count"] += 1
            pending["conf"].append(word.conf)
            # La caja se refresca con el avistamiento actual: la palabra puede
            # haberse movido y el recorte debe mostrar dónde está ahora.
            pending["box"] = word.box
            pending["color"] = word.color or pending["color"]
            # Si aparece una versión más larga (p. ej. "TE" -> "ETE"), nos
            # quedamos con la más informativa.
            if len(norm) > len(pending["norm"]):
                del self._clue_pending[match_key]
                pending["text"] = word.text
                pending["norm"] = norm
                self._clue_pending[norm] = pending

        avg_conf = sum(pending["conf"]) / len(pending["conf"])
        needed = self.clue_single_min_conf if len(pending["norm"]) == 1 else self.clue_min_conf
        # Un avistamiento único basta si la lectura es de altísima confianza.
        needed_count = self.clue_stable
        if len(norm) >= 2 and word.conf >= self.clue_instant_conf:
            needed_count = 1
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
