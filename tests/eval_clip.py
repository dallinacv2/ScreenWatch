"""Evalua el detector de pistas sobre un clip y resume lo que detecta.

Uso:
    python tests/eval_clip.py "C:\\ruta\\clip.mp4" --fps 3 --start 5 --end 18

Imprime cada lectura (texto, confianza, posicion, tiempo) y los eventos que
anunciaria el WordTracker. Sirve para comparar versiones del detector.
"""

from __future__ import annotations

import argparse
import os
import sys
import time

import cv2

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from sw.core import ColorClueDetector, OcrEngine, WordTracker  # noqa: E402


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("clip")
    parser.add_argument("--fps", type=float, default=3.0)
    parser.add_argument("--start", type=float, default=0.0)
    parser.add_argument("--end", type=float, default=1e9)
    parser.add_argument("--colors", default="rojo")
    parser.add_argument(
        "--async",
        dest="async_ocr",
        action="store_true",
        help="Simula el modo en vivo: OCR en segundo plano y ritmo en tiempo real",
    )
    args = parser.parse_args(argv[1:])

    cap = cv2.VideoCapture(args.clip)
    if not cap.isOpened():
        raise RuntimeError(f"No se puede abrir: {args.clip}")
    video_fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
    ocr = OcrEngine(lang="eng", min_conf=65.0)
    detector = ColorClueDetector(
        ocr, colors=args.colors, max_ocr=4, async_ocr=args.async_ocr
    )
    tracker = WordTracker(stable=2, clue_stable=2, clue_cooldown=8.0)

    lecturas: list[tuple[float, str, float, int, int]] = []
    eventos: list[tuple[float, str, float]] = []
    frames = 0
    t0 = time.perf_counter()
    # Se avanza por el vídeo fotograma a fotograma (grab) y solo se procesa
    # uno de cada N. Buscar (set) en cada paso era lentísimo y falseaba el
    # ritmo medido.
    cap.set(cv2.CAP_PROP_POS_FRAMES, int(round(args.start * video_fps)))
    step = max(1, int(round(video_fps / max(0.1, args.fps))))
    t = args.start
    while t <= args.end:
        if frames:
            for _ in range(step - 1):
                cap.grab()
        ok, frame = cap.read()
        if not ok:
            break
        if args.async_ocr:
            t = time.perf_counter() - t0 + args.start
        words = detector.detect(frame, t)
        for w in words:
            lecturas.append((round(t, 2), w.text, round(w.conf, 1), w.x, w.y))
        for ev in tracker.update(words, t):
            eventos.append((round(t, 2), ev.text, round(ev.conf, 1)))
        frames += 1
        t += 1.0 / args.fps
        if args.async_ocr:
            # Ritmo real: si el detector tarda mas que el periodo, no se duerme.
            remaining = (frames / args.fps) - (time.perf_counter() - t0)
            if remaining > 0:
                time.sleep(remaining)
    cap.release()
    el = time.perf_counter() - t0

    print(f"frames={frames}  tiempo={el:.1f}s  ritmo_real={frames / max(el, 1e-6):.2f} FPS")
    print(f"lecturas={len(lecturas)}")
    for row in lecturas:
        print(f"  t={row[0]:6.2f}  {row[1]:>6s} {row[2]:5.1f}%  ({row[3]},{row[4]})")
    print(f"eventos={len(eventos)}")
    for row in eventos:
        print(f"  PISTA t={row[0]:6.2f}  {row[1]}  {row[2]:.1f}%")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
