#!/usr/bin/env python3
"""ScreenWatch: vigila una pantalla o procesa un vídeo y detecta palabras.

Uso rápido:
    python screenwatch.py live                      # abre la interfaz
    python screenwatch.py video "mi_video.mp4"      # analiza un vídeo

Subcomandos:
    live    Abre la ventana de vigilancia (captura en tiempo real).
    video   Procesa un archivo de vídeo y genera resultados.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from typing import Optional


def _parse_region(value: str) -> tuple[int, int, int, int]:
    parts = [p.strip() for p in value.replace("x", ",").split(",") if p.strip()]
    if len(parts) != 4:
        raise argparse.ArgumentTypeError(
            "La región debe tener el formato x,y,ancho,alto (por ejemplo 100,50,800,600)."
        )
    try:
        x, y, w, h = (int(p) for p in parts)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"Región no válida: {value}") from exc
    if w <= 0 or h <= 0:
        raise argparse.ArgumentTypeError("El ancho y el alto deben ser positivos.")
    return x, y, w, h


def _cmd_live(args: argparse.Namespace) -> int:
    from sw.live import run_live

    # La región inicial se puede pasar por argumento; el resto se ajusta en
    # la propia ventana.
    if args.region:
        os.environ["SCREENWATCH_REGION"] = ",".join(str(v) for v in args.region)
    run_live(
        only_clues=args.only_clues,
        ask_window=args.ask_window,
        auto_start=args.auto_start,
    )
    return 0


def _cmd_video(args: argparse.Namespace) -> int:
    from sw.core import APP_DIR
    from sw.video import process_video

    if not os.path.isfile(args.video):
        print(f"ERROR: no existe el vídeo: {args.video}", file=sys.stderr)
        return 2

    out_dir = args.out or os.path.join(
        APP_DIR,
        "output",
        os.path.splitext(os.path.basename(args.video))[0],
    )

    print(f"Analizando : {args.video}")
    print(f"Salida     : {out_dir}")
    print(f"Muestreo   : {args.fps:g} FPS (OCR general a {args.generic_fps:g} FPS)")
    print(f"Color pista: {args.clue_color}")
    print("Esto puede tardar; se irá mostrando el progreso...\n")

    result = process_video(
        args.video,
        out_dir,
        fps=args.fps,
        generic_fps=args.generic_fps,
        region=args.region,
        lang=args.lang,
        min_conf=args.min_conf,
        detect_clues=not args.no_clues,
        clue_colors=args.clue_color,
        annotate=not args.no_annotate,
        max_width=args.max_width,
        preview=args.preview,
    )

    clues = result.get("clues") or []
    if clues:
        print("\nPistas encontradas:")
        for clue in clues:
            print(f"  [{clue.timestamp:6.1f}s] {clue.text} (conf {clue.conf:.0f}%)")
    else:
        print("\nNo se detectaron pistas de color.")
    return 0


def _cmd_share(args: argparse.Namespace) -> int:
    from sw.share import OUTPUT_DIR, ShareManager

    os.makedirs(OUTPUT_DIR, exist_ok=True)
    manager = ShareManager()
    manager.start_server(lan=args.lan, port=args.port)

    url = manager.lan_url or manager.local_url or ""
    print(f"Servidor local: {manager.local_url}")
    if manager.lan_url:
        print(f"Red local     : {manager.lan_url}")

    if args.public:
        try:
            url = manager.start_tunnel(status=lambda msg: print(msg, flush=True))
        except RuntimeError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            manager.stop()
            return 3
    print(f"\nEnlace para compartir:\n  {url}\n")
    if args.public and manager.dns_ok is False:
        print(
            "AVISO: tu router no resuelve ese dominio. El enlace funciona desde el\n"
            "móvil con datos u otra red; en este PC usa el enlace local:\n"
            f"  {manager.local_url}\n"
        )
    print("Pulsa Ctrl+C para dejar de compartir.")

    # En este PC conviene abrir el enlace local: no depende del DNS del router.
    if args.open and manager.local_url:
        try:
            os.startfile(manager.local_url)  # type: ignore[attr-defined]
        except Exception:
            pass

    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        manager.stop()
        print("\nCompartir detenido.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="screenwatch",
        description="Vigila una pantalla o un vídeo y detecta las palabras que aparecen.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # -- live ---------------------------------------------------------------
    p_live = sub.add_parser("live", help="Abre la ventana de vigilancia en tiempo real.")
    p_live.add_argument(
        "--region",
        type=_parse_region,
        default=None,
        help="Región inicial x,y,ancho,alto (por defecto, toda la pantalla).",
    )
    p_live.add_argument(
        "--only-clues",
        action="store_true",
        help="Solo pistas: no hace OCR del texto general.",
    )
    p_live.add_argument(
        "--ask-window",
        action="store_true",
        help="Abre el selector de ventanas al arrancar.",
    )
    p_live.add_argument(
        "--auto-start",
        action="store_true",
        help="Empieza a vigilar en cuanto se elige la ventana.",
    )
    p_live.set_defaults(func=_cmd_live)

    # -- video --------------------------------------------------------------
    p_video = sub.add_parser("video", help="Procesa un archivo de vídeo.")
    p_video.add_argument("video", help="Ruta al vídeo que se quiere analizar.")
    p_video.add_argument(
        "-o",
        "--out",
        default=None,
        help="Carpeta de salida (por defecto output/<nombre_del_video>).",
    )
    p_video.add_argument(
        "--fps",
        type=float,
        default=2.0,
        help="Fotogramas por segundo a analizar (por defecto 2).",
    )
    p_video.add_argument(
        "--generic-fps",
        type=float,
        default=1.0,
        help="FPS del OCR de texto general; el detector de pistas va a --fps (por defecto 1).",
    )
    p_video.add_argument(
        "--region",
        type=_parse_region,
        default=None,
        help="Analiza solo una región x,y,ancho,alto del vídeo.",
    )
    p_video.add_argument(
        "--lang",
        default="eng",
        help="Idioma(s) de Tesseract, por ejemplo eng, spa o eng+spa (por defecto eng).",
    )
    p_video.add_argument(
        "--min-conf",
        type=float,
        default=65.0,
        help="Confianza mínima del OCR general (por defecto 65).",
    )
    p_video.add_argument(
        "--no-clues",
        action="store_true",
        help="Desactiva el detector de pistas de color.",
    )
    p_video.add_argument(
        "--clue-color",
        default="auto",
        help=(
            "Color de la pista: auto (cualquiera), rojo, naranja, amarillo, "
            "verde, cian, azul, morado o magenta. Combínalos con comas "
            "(por ejemplo rojo,verde). Por defecto: auto."
        ),
    )
    p_video.add_argument(
        "--no-annotate",
        action="store_true",
        help="No genera el vídeo anotado (más rápido).",
    )
    p_video.add_argument(
        "--max-width",
        type=int,
        default=None,
        help="Ancho máximo del vídeo de salida.",
    )
    p_video.add_argument(
        "--preview",
        action="store_true",
        help="Muestra una ventana con el vídeo mientras se procesa (Q para salir).",
    )
    p_video.set_defaults(func=_cmd_video)

    # -- share --------------------------------------------------------------
    p_share = sub.add_parser(
        "share",
        help="Comparte la carpeta de pistas con un enlace (red local o internet).",
    )
    p_share.add_argument(
        "--public",
        action="store_true",
        help="Crea un enlace público por internet con el túnel de Cloudflare.",
    )
    p_share.add_argument(
        "--lan",
        action="store_true",
        help="Permite el acceso desde otros equipos de la red local.",
    )
    p_share.add_argument(
        "--port",
        type=int,
        default=0,
        help="Puerto del servidor (por defecto, uno libre).",
    )
    p_share.add_argument(
        "--open",
        action="store_true",
        help="Abre el enlace en el navegador al crearlo.",
    )
    p_share.set_defaults(func=_cmd_share)

    return parser


def _ensure_dependencies() -> None:
    """Instala automáticamente las dependencias si faltan.

    Así la app se puede ejecutar en un PC nuevo con solo ``python screenwatch.py``:
    si falta alguna librería, se instala con pip y se vuelve a lanzar.
    """
    if getattr(sys, "frozen", False):
        # Versión empaquetada: Python y las librerías ya van dentro.
        return

    required = [
        ("cv2", "opencv-python"),
        ("numpy", "numpy"),
        ("PIL", "Pillow"),
        ("mss", "mss"),
    ]
    missing = []
    for module, package in required:
        try:
            __import__(module)
        except ImportError:
            missing.append(package)

    if not missing:
        return

    print("Faltan dependencias: " + ", ".join(missing))
    print("Instalándolas automáticamente (puede tardar un minuto la primera vez)...")
    import subprocess

    req = os.path.join(os.path.dirname(os.path.abspath(__file__)), "requirements.txt")
    try:
        if os.path.isfile(req):
            subprocess.check_call([sys.executable, "-m", "pip", "install", "-r", req])
        else:
            subprocess.check_call([sys.executable, "-m", "pip", "install", *missing])
    except subprocess.CalledProcessError as exc:
        print(f"ERROR: no se pudieron instalar las dependencias: {exc}")
        print("Prueba manualmente: python -m pip install -r requirements.txt")
        raise SystemExit(1)

    os.execv(sys.executable, [sys.executable] + sys.argv)


def main(argv: Optional[list[str]] = None) -> int:
    _ensure_dependencies()
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except KeyboardInterrupt:
        print("\nInterrumpido por el usuario.", file=sys.stderr)
        return 130
    except FileNotFoundError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    except RuntimeError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
