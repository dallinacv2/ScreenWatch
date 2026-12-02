"""Analiza un clip y muestra que candidatos ve el detector, que lee el OCR.

Sirve para diagnosticar por que se pierde una pista (letra suelta, letra que
entra por el borde, destello de medio segundo...) sin depender de la app en
vivo.

Uso:
    python tests/analizar_clip.py "C:\\ruta\\clip.mp4" --fps 4 --start 0 --end 61

Escribe en la carpeta de salida:
    candidatos.csv    una fila por candidato y fotograma
    candidatos.jpg    recortes ampliados con el texto leido y la confianza
"""

from __future__ import annotations

import argparse
import csv
import os
import sys

import cv2
import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from sw.core import ColorClueDetector, OcrEngine, color_mask, parse_colors  # noqa: E402


def analizar(
    clip: str,
    fps: float,
    start: float,
    end: float,
    colors: str,
    salida: str,
    max_candidatos: int = 6,
) -> None:
    os.makedirs(salida, exist_ok=True)
    cap = cv2.VideoCapture(clip)
    if not cap.isOpened():
        raise RuntimeError(f"No se puede abrir el video: {clip}")
    video_fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
    ocr = OcrEngine(lang="eng", min_conf=40.0)
    det = ColorClueDetector(ocr, colors=colors, max_ocr=max_candidatos)
    bandas = parse_colors(colors)

    filas: list[dict] = []
    recortes: list[tuple[float, np.ndarray, str]] = []
    t = start
    while t <= end:
        cap.set(cv2.CAP_PROP_POS_FRAMES, int(round(t * video_fps)))
        ok, frame = cap.read()
        if not ok:
            break
        hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
        for color in bandas:
            mask = color_mask(frame, color, hsv=hsv)
            if not np.any(mask):
                continue
            comps, labels = det._components(mask)
            if not comps:
                continue
            cands = det._candidates(det._groups(comps))
            cands.sort(key=lambda c: c["score"], reverse=True)
            for cand in cands[:max_candidatos]:
                x, y, w, h = cand["bbox"]
                items = cand["items"]
                ids = [c["id"] for c in items]
                sub = np.isin(labels, ids).astype(np.uint8) * 255
                sub = sub[y : y + h, x : x + w]
                text, conf = ocr.ocr_binary_text(sub)
                text = "".join(ch for ch in text if ch.isalnum()).upper()
                pureza = (
                    det._red_purity(frame, cand, labels) if color == "rojo" else -1.0
                )
                solidez = sum(c["area"] for c in items) / max(1, w * h)
                borde = x <= 1 or (x + w) >= frame.shape[1] - 1
                filas.append(
                    {
                        "t": round(t, 2),
                        "color": color,
                        "x": x,
                        "y": y,
                        "w": w,
                        "h": h,
                        "aspecto": round(w / max(1, h), 2),
                        "letras": len(items),
                        "solidez": round(solidez, 2),
                        "pureza": round(pureza, 2),
                        "borde": int(borde),
                        "texto": text,
                        "conf": round(float(conf), 1),
                    }
                )
                if text:
                    recorte = frame[max(0, y - 6) : y + h + 6, max(0, x - 6) : x + w + 6]
                    if recorte.size:
                        recortes.append((t, recorte, f"{text} {conf:.0f}%"))
        t += 1.0 / fps
    cap.release()

    ruta_csv = os.path.join(salida, "candidatos.csv")
    with open(ruta_csv, "w", newline="", encoding="utf-8") as fh:
        campos = [
            "t",
            "color",
            "x",
            "y",
            "w",
            "h",
            "aspecto",
            "letras",
            "solidez",
            "pureza",
            "borde",
            "texto",
            "conf",
        ]
        writer = csv.DictWriter(fh, fieldnames=campos)
        writer.writeheader()
        writer.writerows(filas)

    if recortes:
        celdas = []
        for t, img, etiqueta in recortes[:120]:
            alto = 110
            escala = alto / max(1, img.shape[0])
            img = cv2.resize(img, (max(1, int(img.shape[1] * escala)), alto))
            lienzo = np.zeros((alto + 26, max(img.shape[1], 190), 3), np.uint8)
            lienzo[26:, : img.shape[1]] = img
            cv2.putText(
                lienzo,
                f"{t:.1f}s {etiqueta}",
                (4, 19),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.5,
                (0, 255, 255),
                1,
                cv2.LINE_AA,
            )
            celdas.append(lienzo)
        columnas = 6
        ancho = max(c.shape[1] for c in celdas)
        alto = max(c.shape[0] for c in celdas)
        while len(celdas) % columnas:
            celdas.append(np.zeros((alto, ancho, 3), np.uint8))
        filas_img = [
            np.hstack(celdas[i : i + columnas]) for i in range(0, len(celdas), columnas)
        ]
        cv2.imwrite(os.path.join(salida, "candidatos.jpg"), np.vstack(filas_img))

    print(f"Candidatos: {len(filas)}  (con texto: {len(recortes)})")
    print(f"CSV: {ruta_csv}")
    print(f"Recortes: {os.path.join(salida, 'candidatos.jpg')}")
    for fila in filas:
        if fila["texto"]:
            print(
                f"  t={fila['t']:6.2f} {fila['color']:8s} {fila['texto']:>6s} "
                f"{fila['conf']:5.1f}%  {fila['w']}x{fila['h']} "
                f"letras={fila['letras']} solidez={fila['solidez']} "
                f"pureza={fila['pureza']} borde={fila['borde']}"
            )


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("clip", help="Ruta del video a analizar")
    parser.add_argument("--fps", type=float, default=4.0)
    parser.add_argument("--start", type=float, default=0.0)
    parser.add_argument("--end", type=float, default=1e9)
    parser.add_argument("--colors", default="rojo")
    parser.add_argument(
        "--salida",
        default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "output", "analisis"),
    )
    args = parser.parse_args(argv[1:])
    analizar(
        args.clip,
        args.fps,
        args.start,
        args.end,
        args.colors,
        os.path.abspath(args.salida),
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
