"""Procesa un vídeo como si fuera una pantalla en vivo.

Genera:
  * annotated.mp4  -> vídeo con las cajas y las pistas marcadas.
  * detecciones.csv -> todas las detecciones con tiempo y posición.
  * resumen.txt     -> resumen legible y posibles completaciones.
  * clues/          -> recortes de las pistas encontradas.
"""

from __future__ import annotations

import os
from typing import Optional

import cv2
import numpy as np

from .core import (
    ColorClueDetector,
    OcrEngine,
    Word,
    WordTracker,
    annotate_frame,
    fmt_time,
    merge_clue_events,
    save_events_csv,
    save_summary,
    suggest_completions,
)


def _save_clue_crop(frame: np.ndarray, event: Word, out_dir: str) -> Optional[str]:
    pad = 64
    x = max(0, event.x - pad)
    y = max(0, event.y - pad)
    x2 = min(frame.shape[1], event.x + event.w + pad)
    y2 = min(frame.shape[0], event.y + event.h + pad)
    if x2 <= x or y2 <= y:
        return None
    crop = frame[y:y2, x:x2].copy()
    # Ampliamos para que se vea bien en el resumen, pero sin perder el
    # contexto que rodea a la pista.
    scale = max(1.0, 400.0 / max(1, crop.shape[1]))
    if scale > 1.0:
        crop = cv2.resize(crop, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
    name = f"pista_{event.timestamp:06.1f}_{event.text}.jpg"
    path = os.path.join(out_dir, "clues", name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    cv2.imwrite(path, crop)
    return path


def _clue_contact_sheet(clue_paths: list[tuple[str, Word]], out_path: str) -> None:
    if not clue_paths:
        return
    tiles = []
    for path, event in clue_paths[:12]:
        img = cv2.imread(path)
        if img is None:
            continue
        target_w = 360
        scale = target_w / max(1, img.shape[1])
        img = cv2.resize(img, (target_w, max(1, int(img.shape[0] * scale))), interpolation=cv2.INTER_AREA)
        canvas = np.zeros((img.shape[0] + 30, target_w, 3), dtype=np.uint8)
        canvas[: img.shape[0]] = img
        cv2.putText(
            canvas,
            f"{fmt_time(event.timestamp)}  {event.text}  ({event.conf:.0f}%)",
            (8, canvas.shape[0] - 8),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.55,
            (0, 0, 255),
            1,
            cv2.LINE_AA,
        )
        tiles.append(canvas)
    if not tiles:
        return
    # Los recortes pueden tener alturas distintas: se igualan para poder
    # pegarlos en una cuadrícula sin que falle np.hstack.
    tile_h = max(t.shape[0] for t in tiles)
    fixed: list[np.ndarray] = []
    for tile in tiles:
        canvas = np.zeros((tile_h, tile.shape[1], 3), dtype=np.uint8)
        canvas[: tile.shape[0]] = tile
        fixed.append(canvas)
    blank = np.zeros_like(fixed[0])
    rows = []
    for i in range(0, len(fixed), 3):
        row = fixed[i : i + 3]
        while len(row) < 3:
            row.append(blank)
        rows.append(np.hstack(row))
    sheet = np.vstack(rows)
    cv2.imwrite(out_path, sheet)


def process_video(
    path: str,
    out_dir: str,
    fps: float = 2.0,
    generic_fps: float = 1.0,
    region: Optional[tuple[int, int, int, int]] = None,
    lang: str = "eng",
    min_conf: float = 65.0,
    detect_clues: bool = True,
    clue_colors: str = "auto",
    annotate: bool = True,
    max_width: Optional[int] = None,
    preview: bool = False,
) -> dict:
    os.makedirs(out_dir, exist_ok=True)
    cap = cv2.VideoCapture(path)
    if not cap.isOpened():
        raise FileNotFoundError(f"No se pudo abrir el vídeo: {path}")

    src_fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    duration = total_frames / src_fps if src_fps else 0.0

    ok, first = cap.read()
    if not ok:
        cap.release()
        raise RuntimeError("El vídeo no contiene fotogramas.")
    if region:
        rx, ry, rw, rh = region
        first = first[ry : ry + rh, rx : rx + rw]
    out_h, out_w = first.shape[:2]
    if max_width and out_w > max_width:
        scale = max_width / out_w
        out_w = int(out_w * scale)
        out_h = int(out_h * scale)

    fourcc = cv2.VideoWriter_fourcc(*"mp4v")
    video_path = os.path.join(out_dir, "annotated.mp4")
    writer = cv2.VideoWriter(video_path, fourcc, src_fps, (out_w, out_h)) if annotate else None

    ocr = OcrEngine(lang=lang, min_conf=min_conf)
    clue_detector = ColorClueDetector(ocr, colors=clue_colors, max_ocr=4) if detect_clues else None
    tracker = WordTracker(stable=2, clue_stable=2, clue_cooldown=8.0)

    step = max(1, int(round(src_fps / max(0.1, fps))))
    generic_every = max(1, int(round(max(0.1, fps) / max(0.1, generic_fps))))
    events: list[Word] = []
    current_words: list[Word] = []
    current_events: list[Word] = []
    last_generic: list[Word] = []
    clue_paths: list[tuple[str, Word]] = []
    samples = 0

    # Volvemos al inicio: el primer fotograma se usó para medir.
    cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
    index = 0
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        if region:
            rx, ry, rw, rh = region
            frame = frame[ry : ry + rh, rx : rx + rw]
        if frame.size == 0:
            index += 1
            continue

        t = index / src_fps
        if index % step == 0:
            samples += 1
            clue_words = (
                clue_detector.detect(frame, t) if clue_detector is not None else []
            )
            generic_words: list[Word] = []
            if (samples - 1) % generic_every == 0:
                generic_words = ocr.ocr_frame(frame, min_conf=min_conf, min_len=3)
                last_generic = generic_words
            new_events = tracker.update(generic_words + clue_words, t)
            events.extend(new_events)
            current_words = last_generic + clue_words
            current_events = new_events

            for event in new_events:
                if event.source == "clue":
                    crop_path = _save_clue_crop(frame, event, out_dir)
                    if crop_path:
                        clue_paths.append((crop_path, event))
                    print(
                        f"  [{fmt_time(t)}] PISTA: {event.text} "
                        f"(conf {event.conf:.0f}%, {event.color})"
                    )
                else:
                    print(f"  [{fmt_time(t)}] {event.text} (conf {event.conf:.0f}%)")

            if samples % 10 == 0:
                print(
                    f"  ... {fmt_time(t)} / {fmt_time(duration)} · "
                    f"{samples} muestras · {len(events)} eventos"
                )

        if writer is not None:
            highlight = [e for e in current_events if t - e.timestamp < 2.0]
            out_frame = annotate_frame(frame, current_words, t, highlight=highlight)
            if (out_frame.shape[1], out_frame.shape[0]) != (out_w, out_h):
                out_frame = cv2.resize(out_frame, (out_w, out_h), interpolation=cv2.INTER_AREA)
            writer.write(out_frame)

        if preview:
            view = frame.copy()
            if view.shape[1] > 1100:
                scale = 1100 / view.shape[1]
                view = cv2.resize(view, None, fx=scale, fy=scale)
            cv2.imshow("ScreenWatch · vídeo", view)
            if cv2.waitKey(1) & 0xFF == ord("q"):
                break

        index += 1

    cap.release()
    if writer is not None:
        writer.release()
    if preview:
        cv2.destroyAllWindows()

    csv_path = os.path.join(out_dir, "detecciones.csv")
    summary_path = os.path.join(out_dir, "resumen.txt")
    save_events_csv(events, csv_path)
    summary = save_summary(
        events,
        summary_path,
        title=f"ScreenWatch · {os.path.basename(path)}",
        duration=duration,
    )
    if clue_paths:
        _clue_contact_sheet(clue_paths, os.path.join(out_dir, "clues", "contacto.jpg"))

    merged_clues = merge_clue_events([e for e in events if e.source == "clue"])
    suggestions = suggest_completions(merged_clues[-1].text) if merged_clues else []

    print("\n" + summary)
    if suggestions:
        print("Sugerencias:", ", ".join(suggestions))
    print(f"\nVídeo anotado : {video_path if annotate else '(desactivado)'}")
    print(f"Detecciones   : {csv_path}")
    print(f"Resumen       : {summary_path}")

    return {
        "video": video_path if annotate else None,
        "csv": csv_path,
        "summary": summary_path,
        "events": events,
        "clues": merged_clues,
        "suggestions": suggestions,
        "duration": duration,
        "samples": samples,
    }
