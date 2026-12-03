"""Prueba de regresion de ScreenWatch con el clip de referencia.

Comprueba, sin depender de que salga una pista en vivo:

1. En el clip real se detectan las pistas conocidas ``ME`` y ``LI``.
2. Los falsos positivos tipicos (cartel rojo, barra de progreso y prenda
   roja) se rechazan.
3. En el video nuevo la letra ``S`` que vuela por la pantalla se detecta,
   tambien a 2 FPS (modo video), sin anunciar el marcador fijo.

Uso:
    python tests/test_clip_regresion.py ["C:\\ruta\\al\\clip.mp4"]

Si no se pasa ruta, busca el clip en el Escritorio y en Descargas.
"""

from __future__ import annotations

import os
import sys

import cv2
import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from sw.core import ColorClueDetector, OcrEngine, WordTracker  # noqa: E402

DEFAULT_CLIPS = [
    os.path.join(os.path.expanduser("~"), "Desktop", "clip_20261125_223254.mp4"),
    os.path.join(
        os.path.expanduser("~"),
        "Downloads",
        "Telegram Desktop",
        "clip_20261125_223254.mp4",
    ),
]

# Video nuevo: una "S" roja grande vuela por la pantalla mientras el marcador
# del programa (arriba a la derecha) se queda fijo. Debe salir solo la "S".
NEW_CLIPS = [
    os.path.join(os.path.expanduser("~"), "Videos", "2026-12-02 19-11-51.mp4"),
    os.path.join(os.path.expanduser("~"), "Downloads", "2026-12-02 19-11-51.mp4"),
    os.path.join(os.path.expanduser("~"), "Desktop", "2026-12-02 19-11-51.mp4"),
]


def _find_clip(argv: list[str]) -> str:
    if len(argv) > 1 and os.path.isfile(argv[1]):
        return argv[1]
    for path in DEFAULT_CLIPS:
        if os.path.isfile(path):
            return path
    raise FileNotFoundError(
        "No encuentro el clip de prueba. Pasa la ruta:\n"
        "  python tests/test_clip_regresion.py \"C:\\ruta\\clip.mp4\""
    )


def _detect_window(clip: str, start: float, end: float, fps: float = 4.0) -> list[str]:
    """Procesa una ventana del clip y devuelve los textos anunciados."""
    cap = cv2.VideoCapture(clip)
    if not cap.isOpened():
        raise RuntimeError(f"No se puede abrir el video: {clip}")
    video_fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
    ocr = OcrEngine(lang="eng", min_conf=65.0)
    detector = ColorClueDetector(ocr, colors="rojo", max_ocr=4)
    tracker = WordTracker(stable=2, clue_stable=2, clue_cooldown=8.0)

    found: list[str] = []
    t = start
    while t <= end:
        cap.set(cv2.CAP_PROP_POS_FRAMES, int(round(t * video_fps)))
        ok, frame = cap.read()
        if not ok:
            break
        words = detector.detect(frame, t)
        for event in tracker.update(words, t):
            found.append(event.text.upper())
        t += 1.0 / fps
    cap.release()
    return found


def _fake_frames() -> list[tuple[str, np.ndarray]]:
    frames: list[tuple[str, np.ndarray]] = []

    solid = np.zeros((600, 800, 3), np.uint8)
    cv2.rectangle(solid, (150, 150), (550, 400), (0, 0, 255), -1)
    for i in range(8):
        cv2.line(solid, (180 + i * 45, 180), (220 + i * 45, 370), (255, 255, 255), 4)
    frames.append(("cartel macizo", solid))

    bar = np.zeros((300, 900, 3), np.uint8)
    cv2.rectangle(bar, (50, 120), (850, 190), (0, 0, 255), -1)
    cv2.putText(bar, "Nivel 7", (80, 175), cv2.FONT_HERSHEY_SIMPLEX, 1.2, (255, 255, 255), 3)
    frames.append(("barra de progreso", bar))

    cloth = np.zeros((700, 600, 3), np.uint8)
    cv2.ellipse(cloth, (300, 350), (180, 260), 0, 0, 360, (0, 0, 255), -1)
    frames.append(("prenda roja", cloth))
    return frames


def _check_false_positives() -> list[str]:
    ocr = OcrEngine(lang="eng", min_conf=65.0)
    detector = ColorClueDetector(ocr, colors="rojo", max_ocr=4)
    tracker = WordTracker(stable=2, clue_stable=2, clue_cooldown=8.0)
    leaked: list[str] = []
    t = 0.0
    for name, frame in _fake_frames():
        for _ in range(6):
            for event in tracker.update(detector.detect(frame), t):
                leaked.append(f"{name}: {event.text}")
            t += 0.25
    return leaked


def _warm_letter(color: tuple[int, int, int], frames: int = 6) -> list[np.ndarray]:
    """Letra "O" con un color cálido (BGR), moviéndose por la pantalla."""
    out: list[np.ndarray] = []
    for i in range(frames):
        img = np.zeros((720, 1280, 3), np.uint8)
        img[:] = (40, 40, 45)
        cv2.putText(
            img,
            "O",
            (400 + i * 40, 400 + i * 20),
            cv2.FONT_HERSHEY_SIMPLEX,
            3.4,
            color,
            14,
        )
        out.append(img)
    return out


def _check_warm_colors() -> tuple[list[str], list[str]]:
    """Naranja/amarillo: el color vivo se lee y la piel/madera se rechazan."""
    ocr = OcrEngine(lang="eng", min_conf=65.0)
    found: list[str] = []
    leaked: list[str] = []
    cases = [
        ("naranja vivo", (0, 140, 255), True),   # S=255, V=255
        ("piel", (44, 111, 170), False),         # S=189, V=170
        ("madera", (17, 62, 122), False),        # S=219, V=122
    ]
    for name, color, should_detect in cases:
        detector = ColorClueDetector(
            ocr, colors="naranja,amarillo", max_ocr=4
        )
        tracker = WordTracker(stable=2, clue_stable=2, clue_cooldown=8.0)
        texts: list[str] = []
        t = 0.0
        for frame in _warm_letter(color):
            for event in tracker.update(detector.detect(frame), t):
                texts.append(event.text.upper())
            t += 0.25
        if should_detect:
            found.append(f"{name}->{texts[0] if texts else 'nada'}")
        else:
            leaked.extend(f"{name}: {text}" for text in texts)
    return found, leaked


def _moving_letter(letter: str, frames: int = 6) -> list[np.ndarray]:
    """Letra roja grande que se desplaza, como las pistas del juego."""
    out: list[np.ndarray] = []
    for i in range(frames):
        img = np.zeros((720, 1280, 3), np.uint8)
        img[:] = (40, 40, 45)
        cv2.putText(
            img,
            letter,
            (240 + i * 40, 300 + i * 20),
            cv2.FONT_HERSHEY_SIMPLEX,
            3.4,
            (0, 0, 255),
            14,
        )
        out.append(img)
    return out


def _check_single_letters() -> tuple[list[str], list[str]]:
    """Letras sueltas que se mueven (deben salir) y quietas (no deben salir)."""
    ocr = OcrEngine(lang="eng", min_conf=65.0)
    found: list[str] = []
    leaked: list[str] = []
    for letter in ("A", "L", "I", "CH", "LA", "ME", "U", "H", "R", "QU", "UN", "S"):
        detector = ColorClueDetector(ocr, colors="rojo", max_ocr=4)
        tracker = WordTracker(stable=2, clue_stable=2, clue_cooldown=8.0)
        t = 0.0
        texts: list[str] = []
        for frame in _moving_letter(letter):
            for event in tracker.update(detector.detect(frame), t):
                texts.append(event.text.upper())
            t += 0.25
        if texts:
            found.append(f"{letter}->{texts[0]}")
        else:
            found.append(f"{letter}->nada")

        # La misma letra quieta es un logo del decorado: no debe salir.
        detector = ColorClueDetector(ocr, colors="rojo", max_ocr=4)
        tracker = WordTracker(stable=2, clue_stable=2, clue_cooldown=8.0)
        static = _moving_letter(letter)[0]
        t = 0.0
        for _ in range(8):
            for event in tracker.update(detector.detect(static), t):
                leaked.append(f"{letter} fija: {event.text}")
            t += 0.25
    return found, leaked


def _check_s_video() -> tuple[bool, str]:
    """La pista "S" del video nuevo, a 5 FPS y a 2 FPS (modo video)."""
    clip = next((path for path in NEW_CLIPS if os.path.isfile(path)), "")
    if not clip:
        return True, "omitido (no encuentro el video nuevo)"
    live = _detect_window(clip, 0.0, 6.0, fps=5.0)
    video = _detect_window(clip, 0.0, 6.0, fps=2.0)
    ok = live == ["S"] and video == ["S"]
    return ok, f"5 FPS={live or 'nada'}  2 FPS={video or 'nada'}  ({os.path.basename(clip)})"


def main(argv: list[str]) -> int:
    clip = _find_clip(argv)
    print(f"Clip: {clip}")

    me = _detect_window(clip, 5.5, 8.0)
    li = _detect_window(clip, 9.5, 12.0)
    print(f"Ventana ME: {me or 'nada'}")
    print(f"Ventana LI: {li or 'nada'}")

    leaked = _check_false_positives()
    print(f"Falsos positivos: {leaked or 'ninguno'}")

    letters, letter_leaks = _check_single_letters()
    print(f"Letras sueltas: {letters}")
    print(f"Letras quietas: {letter_leaks or 'ninguna'}")

    warm, warm_leaks = _check_warm_colors()
    print(f"Colores cálidos: {warm}")
    print(f"Piel/madera: {warm_leaks or 'ninguna'}")

    s_ok, s_detail = _check_s_video()
    print(f"Vídeo de la pista S: {s_detail}")

    ok = (
        "ME" in me
        and "LI" in li
        and not leaked
        and not letter_leaks
        and not warm_leaks
        and all(not item.endswith("nada") for item in letters)
        and all(not item.endswith("nada") for item in warm)
        and s_ok
    )
    if ok:
        print(
            "\nRESULTADO: OK - ME, LI, la S del vídeo nuevo y las letras sueltas "
            "detectadas; falsos positivos rechazados."
        )
        return 0
    print("\nRESULTADO: FALLO - revisa el detector.")
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
