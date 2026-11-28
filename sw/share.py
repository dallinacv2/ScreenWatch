"""Compartir las pistas por enlace: servidor local + túnel de Cloudflare.

Dos formas de ver las pistas desde otro sitio:

- **Red local**: un pequeño servidor HTTP sirve la carpeta ``output/`` y se
  accede con ``http://<ip-del-pc>:<puerto>`` desde el móvil u otro PC en la
  misma wifi.
- **Enlace público**: además se lanza un túnel rápido de Cloudflare
  (``cloudflared``) que da una URL ``https://algo.trycloudflare.com`` válida
  desde cualquier lugar, sin cuenta ni configuración.

El servidor solo sirve la carpeta de salidas de ScreenWatch; no expone el
resto del disco.
"""

from __future__ import annotations

import html
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable, Optional

from .core import APP_DIR

OUTPUT_DIR = os.path.join(APP_DIR, "output")
BIN_DIR = os.path.join(APP_DIR, "bin")
CLOUDFLARED_NAME = "cloudflared.exe" if os.name == "nt" else "cloudflared"
CLOUDFLARED_URL = (
    "https://github.com/cloudflare/cloudflared/releases/latest/download/"
    "cloudflared-windows-amd64.exe"
)

StatusCallback = Callable[[str], None]


# ---------------------------------------------------------------------------
# Utilidades
# ---------------------------------------------------------------------------


def local_ip() -> str:
    """IP de la red local (la primera que no sea loopback)."""
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.connect(("8.8.8.8", 80))
        ip = sock.getsockname()[0]
        sock.close()
        return ip
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if not ip.startswith("127."):
                return ip
    except OSError:
        pass
    return "127.0.0.1"


def free_port(preferred: int = 0) -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", preferred))
        return int(sock.getsockname()[1])


def host_resolves(host: str, timeout: float = 4.0) -> bool:
    """Comprueba si el DNS local resuelve un nombre (sin bloquear mucho)."""
    result = {"ok": False}

    def work() -> None:
        try:
            socket.getaddrinfo(host, 443)
            result["ok"] = True
        except OSError:
            pass

    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    thread.join(timeout)
    return bool(result["ok"])


def find_cloudflared() -> Optional[str]:
    """Busca cloudflared en PATH, en la carpeta del proyecto y en ``bin/``."""
    found = shutil.which("cloudflared")
    if found:
        return found
    candidates = [
        os.path.join(BIN_DIR, CLOUDFLARED_NAME),
        os.path.join(APP_DIR, CLOUDFLARED_NAME),
        os.path.join(os.path.dirname(os.path.abspath(__file__)), CLOUDFLARED_NAME),
    ]
    for path in candidates:
        if os.path.isfile(path):
            return path
    return None


def download_cloudflared(
    status: Optional[StatusCallback] = None,
    timeout: float = 180.0,
) -> str:
    """Descarga cloudflared.exe en ``bin/`` si no está ya."""
    existing = find_cloudflared()
    if existing:
        return existing
    if os.name != "nt":
        raise RuntimeError(
            "No se encontró cloudflared. Instálalo con: "
            "https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/downloads/"
        )
    os.makedirs(BIN_DIR, exist_ok=True)
    target = os.path.join(BIN_DIR, CLOUDFLARED_NAME)
    tmp = target + ".part"
    if status:
        status("Descargando el túnel de Cloudflare (unos 40 MB, solo la primera vez)…")

    last_pct = -1

    def _report(blocks: int, block_size: int, total: int) -> None:
        nonlocal last_pct
        if not status or total <= 0:
            return
        pct = min(100, int(blocks * block_size * 100 / total))
        # No saturar: avisar solo cuando cambia el porcentaje.
        if pct != last_pct and pct % 10 == 0:
            last_pct = pct
            status(f"Descargando túnel… {pct}%")

    try:
        urllib.request.urlretrieve(CLOUDFLARED_URL, tmp, reporthook=_report)
        os.replace(tmp, target)
    except Exception as exc:  # noqa: BLE001 - se informa al usuario
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
        raise RuntimeError(
            f"No se pudo descargar el túnel de Cloudflare: {exc}"
        ) from exc
    if status:
        status("Túnel descargado.")
    return target


# ---------------------------------------------------------------------------
# Página web
# ---------------------------------------------------------------------------

_CSS = """
:root { color-scheme: dark; }
* { box-sizing: border-box; }
body {
  margin: 0; padding: 18px;
  font-family: "Segoe UI", system-ui, -apple-system, sans-serif;
  background: #0d1117; color: #d7e1ea;
}
h1 { font-size: 22px; margin: 0 0 4px; }
h2 { font-size: 17px; margin: 0 0 2px; }
a { color: #58b6ff; text-decoration: none; }
a:hover { text-decoration: underline; }
.sub { color: #8b98a5; font-size: 13px; margin-bottom: 18px; }
.card {
  background: #151b23; border: 1px solid #232c37; border-radius: 12px;
  padding: 14px 16px; margin-bottom: 14px;
}
.meta { color: #8b98a5; font-size: 12px; margin-bottom: 10px; }
table { width: 100%; border-collapse: collapse; font-size: 14px; }
th, td { text-align: left; padding: 6px 8px; border-bottom: 1px solid #232c37; }
th { color: #8b98a5; font-weight: 600; font-size: 12px; text-transform: uppercase; }
.clue { color: #ff6b6b; font-weight: 700; font-size: 16px; }
.pill {
  display: inline-block; padding: 1px 8px; border-radius: 99px;
  background: #232c37; color: #9fb0c0; font-size: 11px;
}
.gallery { display: flex; flex-wrap: wrap; gap: 10px; margin-top: 12px; }
.gallery a { display: block; }
.gallery img {
  height: 86px; max-width: 240px; object-fit: contain;
  background: #000; border: 1px solid #2b3542; border-radius: 8px;
  padding: 4px;
}
.empty { color: #8b98a5; font-size: 14px; }
.footer { color: #66727e; font-size: 12px; margin-top: 22px; }
.badge {
  display: inline-block; background: #1f6feb22; border: 1px solid #1f6feb66;
  color: #79b8ff; border-radius: 8px; padding: 2px 8px; font-size: 12px;
}
"""


def _esc(value: object) -> str:
    return html.escape(str(value), quote=True)


def _fmt_mtime(path: str) -> str:
    try:
        return time.strftime("%d/%m/%Y %H:%M", time.localtime(os.path.getmtime(path)))
    except OSError:
        return ""


def _parse_live_clues(session: str) -> list[dict[str, str]]:
    """Lee ``pistas.txt`` (modo en vivo): tiempo;texto;conf;color;imagen."""
    path = os.path.join(session, "pistas.txt")
    rows: list[dict[str, str]] = []
    if not os.path.isfile(path):
        return rows
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip().lstrip("\ufeff")
                if not line or line.startswith("#"):
                    continue
                parts = line.split(";")
                if len(parts) < 5 or parts[0].strip() == "tiempo":
                    continue
                rows.append(
                    {
                        "time": parts[0],
                        "text": parts[1],
                        "conf": parts[2],
                        "color": parts[3],
                        "image": parts[4],
                        "folder": "pistas",
                    }
                )
    except OSError:
        pass
    rows.sort(key=lambda r: _time_to_seconds(r.get("time", "")))
    return rows


def _parse_video_clues(session: str) -> list[dict[str, str]]:
    """Lee ``detecciones.csv`` (modo vídeo) y deja solo las pistas."""
    path = os.path.join(session, "detecciones.csv")
    rows: list[dict[str, str]] = []
    if not os.path.isfile(path):
        return rows
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            lines = [ln.strip() for ln in fh if ln.strip()]
    except OSError:
        return rows
    if not lines:
        return rows
    header = [h.strip().lstrip("\ufeff") for h in lines[0].split(";")]
    for line in lines[1:]:
        parts = [p.strip() for p in line.split(";")]
        if len(parts) < len(header):
            parts += [""] * (len(header) - len(parts))
        row = dict(zip(header, parts))
        if row.get("fuente", "").lower() != "clue":
            continue
        try:
            seconds = float(row.get("tiempo", "0") or 0)
        except ValueError:
            seconds = 0.0
        # El recorte de la pista se guarda como pista_<tiempo>_<texto>.jpg
        # en la carpeta clues/: lo enlazamos si existe.
        image_name = ""
        clues_dir = os.path.join(session, "clues")
        if os.path.isdir(clues_dir):
            prefix = f"pista_{seconds:06.1f}"
            try:
                for name in os.listdir(clues_dir):
                    if name.startswith(prefix) and name.lower().endswith((".jpg", ".jpeg", ".png")):
                        image_name = name
                        break
            except OSError:
                pass
        rows.append(
            {
                "time": _fmt_seconds(seconds),
                "text": row.get("texto", ""),
                "conf": row.get("confianza", ""),
                "color": row.get("color", ""),
                "image": image_name,
                "folder": "clues",
            }
        )
    rows.sort(key=lambda r: _time_to_seconds(r.get("time", "")))
    return rows


def _fmt_seconds(seconds: float) -> str:
    minutes, sec = divmod(max(0.0, seconds), 60)
    return f"{int(minutes):02d}:{sec:04.1f}"
def _time_to_seconds(value: str) -> float:
    """Convierte 'MM:SS.d' o 'SS.d' a segundos para ordenar cronológicamente."""
    value = (value or "").strip()
    if not value:
        return 0.0
    try:
        if ":" in value:
            parts = value.split(":")
            return int(parts[0]) * 60 + float(parts[1])
        return float(value)
    except ValueError:
        return 0.0


def _session_images(session: str) -> list[tuple[str, str]]:
    """Devuelve [(nombre, ruta_relativa)] de los JPG de la sesión."""
    images: list[tuple[str, str]] = []
    for folder in ("pistas", "clues"):
        base = os.path.join(session, folder)
        if not os.path.isdir(base):
            continue
        for name in sorted(os.listdir(base)):
            if name.lower().endswith((".jpg", ".jpeg", ".png")):
                images.append((name, os.path.join(folder, name).replace(os.sep, "/")))
    return images


def _session_links(session: str, session_name: str) -> list[tuple[str, str]]:
    links: list[tuple[str, str]] = []
    quoted = urllib.parse.quote(session_name)
    for filename, label in (
        ("pistas.txt", "pistas.txt"),
        ("detecciones.csv", "detecciones.csv"),
        ("resumen.txt", "resumen.txt"),
    ):
        if os.path.isfile(os.path.join(session, filename)):
            links.append((label, f"/files/{quoted}/{filename}"))
    for name, rel in _session_images(session):
        links.append((name, f"/files/{quoted}/{urllib.parse.quote(rel)}"))
    return links


def _render_clue_rows(rows: list[dict[str, str]], session_name: str) -> str:
    if not rows:
        return '<p class="empty">Todavía no hay pistas en esta sesión.</p>'
    quoted = urllib.parse.quote(session_name)
    out = [
        "<table><tr><th>Hora</th><th>Pista</th><th>Conf.</th><th>Color</th><th>Imagen</th></tr>"
    ]
    for row in rows:
        image = row.get("image", "")
        folder = row.get("folder", "pistas")
        if image:
            img_url = f"/files/{quoted}/{folder}/{urllib.parse.quote(image)}"
            img_cell = (
                f'<a href="{img_url}">'
                f'<img src="{img_url}" alt="{_esc(image)}" '
                f'style="height:72px;max-width:200px;object-fit:contain;'
                f'background:#000;border:1px solid #2b3542;border-radius:6px;padding:3px"></a>'
            )
        else:
            img_cell = ""
        out.append(
            "<tr>"
            f'<td class="meta">{_esc(row.get("time", ""))}</td>'
            f'<td class="clue">{_esc(row.get("text", ""))}</td>'
            f'<td>{_esc(row.get("conf", ""))}</td>'
            f'<td><span class="pill">{_esc(row.get("color", "") or "—")}</span></td>'
            f"<td>{img_cell}</td>"
            "</tr>"
        )
    out.append("</table>")
    return "".join(out)


def _render_gallery(images: list[tuple[str, str]], session_name: str) -> str:
    if not images:
        return ""
    quoted = urllib.parse.quote(session_name)
    parts = ['<div class="gallery">']
    for name, rel in images:
        url = f"/files/{quoted}/{urllib.parse.quote(rel)}"
        parts.append(
            f'<a href="{url}" title="{_esc(name)}"><img src="{url}" alt="{_esc(name)}" loading="lazy"></a>'
        )
    parts.append("</div>")
    return "".join(parts)


def index_page(root: str) -> str:
    sessions: list[str] = []
    if os.path.isdir(root):
        for name in os.listdir(root):
            path = os.path.join(root, name)
            if os.path.isdir(path):
                sessions.append(name)
    sessions.sort(key=lambda n: os.path.getmtime(os.path.join(root, n)), reverse=True)

    # Preparar la información y ocultar sesiones vacías (sin pistas ni imágenes)
    # para que la página no se llene de sesiones recién empezadas.
    entries: list[tuple[str, list[dict[str, str]], list[tuple[str, str]]]] = []
    for name in sessions:
        session = os.path.join(root, name)
        rows = _parse_live_clues(session) or _parse_video_clues(session)
        images = _session_images(session)
        if rows or images:
            entries.append((name, rows, images))
    if not entries and sessions:
        name = sessions[0]
        session = os.path.join(root, name)
        entries.append(
            (name, _parse_live_clues(session) or _parse_video_clues(session), _session_images(session))
        )

    cards: list[str] = []
    total_clues = 0
    for position, (name, rows, images) in enumerate(entries):
        session = os.path.join(root, name)
        total_clues += len(rows)
        links = _session_links(session, name)
        link_html = " · ".join(
            f'<a href="{url}">{_esc(label)}</a>' for label, url in links[:6]
        )
        # La sesión más reciente muestra todas las pistas; las demás, un resumen.
        shown = rows if position == 0 else rows[:5]
        gallery = _render_gallery(images[:8], name) if position == 0 else ""
        more = ""
        if position == 0 and len(images) > 8:
            more += (
                f'<div class="meta" style="margin-top:8px">'
                f'<a href="/s/{urllib.parse.quote(name)}/">Ver las {len(images)} imágenes →</a>'
                "</div>"
            )
        if position != 0 and len(rows) > len(shown):
            more += (
                f'<div class="meta" style="margin-top:8px">'
                f'<a href="/s/{urllib.parse.quote(name)}/">Ver las {len(rows)} pistas →</a>'
                "</div>"
            )
        cards.append(
            '<div class="card">'
            f'<h2><a href="/s/{urllib.parse.quote(name)}/">{_esc(name)}</a></h2>'
            f'<div class="meta">{_fmt_mtime(session)} · {len(rows)} pistas · '
            f"{len(images)} imágenes</div>"
            f"{_render_clue_rows(shown, name)}"
            + gallery
            + more
            + (f'<div class="meta" style="margin-top:10px">{link_html}</div>' if link_html else "")
            + "</div>"
        )

    body = "".join(cards) if cards else (
        '<div class="card"><p class="empty">Aún no hay sesiones. '
        "Cuando empieces a vigilar, aquí aparecerán las pistas.</p></div>"
    )
    return (
        "<!doctype html><html lang='es'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width, initial-scale=1'>"
        "<meta http-equiv='refresh' content='15'>"
        "<title>ScreenWatch · Pistas</title>"
        f"<style>{_CSS}</style></head><body>"
        "<h1>ScreenWatch · Pistas</h1>"
        f'<div class="sub"><span class="badge">{len(sessions)} sesiones · '
        f"{total_clues} pistas</span> · se actualiza solo cada 15 s</div>"
        f"{body}"
        '<div class="footer">Compartido desde tu PC con ScreenWatch. '
        "Solo se muestra la carpeta de pistas.</div>"
        "</body></html>"
    )


def session_page(session: str, name: str) -> str:
    rows = _parse_live_clues(session) or _parse_video_clues(session)
    images = _session_images(session)
    links = _session_links(session, name)
    link_html = " · ".join(
        f'<a href="{url}">{_esc(label)}</a>' for label, url in links[:8]
    )
    return (
        "<!doctype html><html lang='es'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width, initial-scale=1'>"
        "<meta http-equiv='refresh' content='15'>"
        f"<title>{_esc(name)} · ScreenWatch</title>"
        f"<style>{_CSS}</style></head><body>"
        '<div class="sub"><a href="/">← Todas las sesiones</a></div>'
        f"<h1>{_esc(name)}</h1>"
        f'<div class="sub">{_fmt_mtime(session)} · {len(rows)} pistas · '
        f"{len(images)} imágenes</div>"
        f'<div class="card">{_render_clue_rows(rows, name)}'
        f"{_render_gallery(images, name)}</div>"
        + (f'<div class="card"><div class="meta">{link_html}</div></div>' if link_html else "")
        + '<div class="footer">Se actualiza solo cada 15 s.</div>'
        "</body></html>"
    )


# ---------------------------------------------------------------------------
# Servidor HTTP
# ---------------------------------------------------------------------------

_MIME = {
    ".html": "text/html; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
    ".csv": "text/csv; charset=utf-8",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".mp4": "video/mp4",
    ".webm": "video/webm",
}


class _Handler(BaseHTTPRequestHandler):
    root = OUTPUT_DIR

    def log_message(self, fmt: str, *args: object) -> None:  # silencio
        pass

    def _send_html(self, body: str, code: int = 200) -> None:
        data = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _resolve(self, relative: str) -> Optional[str]:
        root = os.path.realpath(self.root)
        candidate = os.path.realpath(os.path.join(root, relative.replace("/", os.sep)))
        if candidate != root and not candidate.startswith(root + os.sep):
            return None
        return candidate

    def _send_file(self, path: str) -> None:
        if not os.path.isfile(path):
            self.send_error(404, "No encontrado")
            return
        size = os.path.getsize(path)
        ext = os.path.splitext(path)[1].lower()
        ctype = _MIME.get(ext, "application/octet-stream")

        start, end = 0, size - 1
        range_header = self.headers.get("Range")
        if range_header and size > 0:
            match = re.match(r"bytes=(\d*)-(\d*)", range_header)
            if match:
                if match.group(1):
                    start = int(match.group(1))
                if match.group(2):
                    end = min(size - 1, int(match.group(2)))
                if start > end or start >= size:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.end_headers()
                    return
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        else:
            self.send_response(200)

        length = end - start + 1
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(length))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        try:
            with open(path, "rb") as fh:
                fh.seek(start)
                remaining = length
                while remaining > 0:
                    chunk = fh.read(min(65536, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_GET(self) -> None:  # noqa: N802 - API de BaseHTTPRequestHandler
        parsed = urllib.parse.urlparse(self.path)
        path = urllib.parse.unquote(parsed.path)
        if path in ("/", "/index.html"):
            self._send_html(index_page(self.root))
            return
        if path == "/health":
            self._send_html("ok")
            return
        if path.startswith("/s/"):
            name = path[len("/s/"):].strip("/")
            session = self._resolve(name)
            if session and os.path.isdir(session):
                self._send_html(session_page(session, name))
            else:
                self.send_error(404, "Sesión no encontrada")
            return
        if path.startswith("/files/"):
            relative = path[len("/files/"):]
            target = self._resolve(relative)
            if target:
                self._send_file(target)
            else:
                self.send_error(403, "Ruta no permitida")
            return
        self.send_error(404, "No encontrado")


# ---------------------------------------------------------------------------
# Gestor de compartir
# ---------------------------------------------------------------------------


class ShareManager:
    """Levanta el servidor y, opcionalmente, el túnel público."""

    def __init__(self, root: str = OUTPUT_DIR) -> None:
        self.root = root
        self.server: Optional[ThreadingHTTPServer] = None
        self.tunnel: Optional[subprocess.Popen] = None
        self.public_url: Optional[str] = None
        self.local_url: Optional[str] = None
        self.lan_url: Optional[str] = None
        self.port: Optional[int] = None
        self.dns_ok: Optional[bool] = None
        self._bound_lan = False
        self._tunnel_thread: Optional[threading.Thread] = None

    # -- servidor -----------------------------------------------------------
    def start_server(self, lan: bool = False, port: int = 0) -> str:
        if self.server and self._bound_lan == lan:
            return self.local_url or ""
        if self.server:
            # Cambiar entre 127.0.0.1 y 0.0.0.0 sin cambiar de puerto (el túnel
            # sigue apuntando al mismo sitio).
            keep_port = self.port or 0
            self._close_server()
            port = keep_port
        handler = type("Handler", (_Handler,), {"root": self.root})
        bind = "0.0.0.0" if lan else "127.0.0.1"
        chosen = port or free_port()
        self.server = ThreadingHTTPServer((bind, chosen), handler)
        self.server.daemon_threads = True
        self.port = chosen
        self._bound_lan = lan
        self.local_url = f"http://127.0.0.1:{chosen}/"
        self.lan_url = f"http://{local_ip()}:{chosen}/" if lan else None
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        return self.local_url

    def _close_server(self) -> None:
        server = self.server
        self.server = None
        if server:
            try:
                server.shutdown()
                server.server_close()
            except Exception:
                pass
        self.local_url = None
        self.lan_url = None
        self.port = None

    # -- túnel --------------------------------------------------------------
    def start_tunnel(
        self,
        status: Optional[StatusCallback] = None,
        timeout: float = 60.0,
    ) -> str:
        if self.public_url:
            return self.public_url
        if not self.server:
            raise RuntimeError("Primero hay que iniciar el servidor local.")
        if status:
            status("Preparando el túnel de Cloudflare…")
        self.dns_ok = None
        exe = download_cloudflared(status)
        if status:
            status("Abriendo el enlace público…")
        flags = 0x08000000 if os.name == "nt" else 0
        self.tunnel = subprocess.Popen(
            [exe, "tunnel", "--url", f"http://127.0.0.1:{self.port}", "--no-autoupdate"],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=flags,
        )

        url_found = threading.Event()

        def _watch() -> None:
            assert self.tunnel is not None and self.tunnel.stdout is not None
            # Seguir leyendo siempre: si dejamos el tubo sin vaciar, cloudflared
            # puede bloquearse cuando se llena el búfer de logs.
            for line in self.tunnel.stdout:
                if self.public_url:
                    continue
                match = re.search(r"https://[-a-z0-9]+\.trycloudflare\.com", line)
                if match:
                    self.public_url = match.group(0)
                    url_found.set()
            url_found.set()

        self._tunnel_thread = threading.Thread(target=_watch, daemon=True)
        self._tunnel_thread.start()
        url_found.wait(timeout)
        if not self.public_url:
            self.stop_tunnel()
            raise RuntimeError(
                "Cloudflare no devolvió un enlace a tiempo. "
                "Comprueba la conexión a internet o usa la opción de OneDrive."
            )
        if status:
            status("Enlace público listo.")
        # Comprobar si el DNS local resuelve el dominio: en algunas redes el
        # router no resuelve *.trycloudflare.com (el enlace sí funciona fuera).
        self.dns_ok = host_resolves(urllib.parse.urlparse(self.public_url).hostname or "")
        return self.public_url

    def stop_tunnel(self) -> None:
        proc = self.tunnel
        self.tunnel = None
        self.public_url = None
        if proc and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

    def stop(self) -> None:
        self.stop_tunnel()
        self._close_server()
        self.dns_ok = None
        self._bound_lan = False

    @property
    def active(self) -> bool:
        return self.server is not None


# ---------------------------------------------------------------------------
# OneDrive
# ---------------------------------------------------------------------------


def onedrive_dir() -> Optional[str]:
    """Carpeta raíz de OneDrive, si está instalada."""
    env = os.environ.get("OneDrive")
    if env and os.path.isdir(env):
        return env
    home = os.path.expanduser("~")
    for name in os.listdir(home) if os.path.isdir(home) else []:
        if name.lower().startswith("onedrive") and os.path.isdir(os.path.join(home, name)):
            return os.path.join(home, name)
    return None


_SKIP_EXT = {".mp4", ".webm", ".mkv", ".avi", ".mov", ".m4v"}
_MAX_COPY_BYTES = 20 * 1024 * 1024


def _skip_for_onedrive(path: str) -> bool:
    """Evita subir vídeos grandes: en OneDrive solo interesan las pistas."""
    if os.path.splitext(path)[1].lower() in _SKIP_EXT:
        return True
    try:
        return os.path.getsize(path) > _MAX_COPY_BYTES
    except OSError:
        return True


def _copy_tree(src: str, dst: str, include_video: bool) -> int:
    copied = 0
    for entry in os.listdir(src):
        source = os.path.join(src, entry)
        target = os.path.join(dst, entry)
        if os.path.isdir(source):
            os.makedirs(target, exist_ok=True)
            copied += _copy_tree(source, target, include_video)
            continue
        if not include_video and _skip_for_onedrive(source):
            continue
        try:
            shutil.copy2(source, target)
            copied += 1
        except OSError:
            continue
    return copied


def copy_to_onedrive(
    session: str,
    status: Optional[StatusCallback] = None,
    include_video: bool = False,
) -> str:
    """Copia una sesión a OneDrive y devuelve la carpeta destino."""
    base = onedrive_dir()
    if not base:
        raise RuntimeError(
            "No se encontró OneDrive en este equipo. "
            "Usa el enlace público o instala OneDrive."
        )
    name = os.path.basename(os.path.normpath(session))
    target = os.path.join(base, "ScreenWatch", name)
    os.makedirs(target, exist_ok=True)
    if status:
        status("Copiando pistas a OneDrive…")
    copied = _copy_tree(session, target, include_video)
    if status:
        status(f"Copiado a OneDrive ({copied} archivos).")
    return target
