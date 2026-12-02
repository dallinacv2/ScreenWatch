"""Aplicación de escritorio: vigila una región o ventana y avisa de palabras."""

from __future__ import annotations

import os
import queue
import re
import threading
import time
import tkinter as tk
from datetime import datetime
from tkinter import filedialog, messagebox, ttk
from typing import Optional

import cv2
from PIL import Image, ImageTk

from .capture import (
    ScreenCapture,
    get_window_rect,
    list_windows,
    select_region,
    virtual_screen,
)
from .core import (
    APP_DIR,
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
from .share import ShareManager, copy_to_onedrive, onedrive_dir


# Nombre que se ve en la interfaz -> clave interna del color de la pista.
COLOR_CHOICES: dict[str, str] = {
    "Cualquiera": "auto",
    "Rojo": "rojo",
    "Naranja": "naranja",
    "Amarillo": "amarillo",
    "Verde": "verde",
    "Cian": "cian",
    "Azul": "azul",
    "Morado": "morado",
    "Magenta": "magenta",
}


class LiveApp:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title("ScreenWatch · vigilante de pantalla")
        self.root.geometry("1240x780")
        self.root.minsize(900, 600)

        self.region: Optional[tuple[int, int, int, int]] = None
        self.follow_hwnd: Optional[int] = None
        self.running = False
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._reset = threading.Event()
        self._queue: queue.Queue = queue.Queue(maxsize=2)

        self._events: list[Word] = []
        self._last_t = 0.0
        self._last_stats = (0.0, 0, 0, 0.0)
        self._last_frame: Optional[object] = None
        self._preview_img: Optional[ImageTk.PhotoImage] = None
        self._clue_count = 0
        self._frames = 0
        self._last_frame_at = 0.0
        self._session_dir: Optional[str] = None
        self._clue_log_path: Optional[str] = None
        self.auto_start_after_window = False
        self._share_manager: Optional[ShareManager] = None
        self._share_win: Optional[tk.Toplevel] = None
        self._share_queue: Optional[queue.Queue] = None
        self._share_polling = False
        self._share_buttons: list = []
        self._sync_onedrive = False
        self._onedrive_target: Optional[str] = None
        self._sync_lock = threading.Lock()
        self._sync_pending = False
        self._sync_thread: Optional[threading.Thread] = None

        self._fps = 5.0
        self._min_conf = 65.0
        self._use_clues = True

        self._build_ui()
        initial = virtual_screen()
        env_region = os.environ.get("SCREENWATCH_REGION", "").strip()
        if env_region:
            try:
                parts = [int(p) for p in env_region.replace("x", ",").split(",") if p.strip()]
                if len(parts) == 4 and parts[2] > 0 and parts[3] > 0:
                    initial = (parts[0], parts[1], parts[2], parts[3])
            except ValueError:
                pass
        self._set_region(initial, follow=False)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.after(80, self._poll)
        self.root.after(1000, self._heartbeat)

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        style = ttk.Style()
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure("Title.TLabel", font=("Segoe UI", 14, "bold"))
        style.configure("Accent.TButton", font=("Segoe UI", 10, "bold"))
        style.configure("Small.TLabel", foreground="#555")

        top = ttk.Frame(self.root, padding=(12, 10, 12, 6))
        top.pack(fill="x")

        title = ttk.Label(top, text="ScreenWatch", style="Title.TLabel")
        title.grid(row=0, column=0, sticky="w")
        subtitle = ttk.Label(
            top,
            text="Vigila una ventana o región y detecta las palabras que aparecen",
            style="Small.TLabel",
        )
        subtitle.grid(row=1, column=0, columnspan=8, sticky="w", pady=(0, 8))

        self.region_var = tk.StringVar(value="Región: toda la pantalla")
        region_label = ttk.Label(top, textvariable=self.region_var)
        region_label.grid(row=2, column=0, columnspan=2, sticky="w")

        self.follow_var = tk.BooleanVar(value=False)
        follow_check = ttk.Checkbutton(top, text="Seguir ventana", variable=self.follow_var)
        follow_check.grid(row=2, column=2, padx=(12, 6), sticky="w")

        ttk.Label(top, text="FPS:").grid(row=2, column=3, padx=(8, 2), sticky="e")
        self.fps_var = tk.DoubleVar(value=self._fps)
        fps_spin = ttk.Spinbox(
            top, from_=0.5, to=10.0, increment=0.5, width=5, textvariable=self.fps_var
        )
        fps_spin.grid(row=2, column=4, sticky="w")

        self.clues_var = tk.BooleanVar(value=True)
        clues_check = ttk.Checkbutton(top, text="Pistas de color", variable=self.clues_var)
        clues_check.grid(row=2, column=5, padx=(14, 6), sticky="w")

        ttk.Label(top, text="Confianza:").grid(row=2, column=6, padx=(8, 2), sticky="e")
        self.conf_var = tk.IntVar(value=int(self._min_conf))
        conf_spin = ttk.Spinbox(top, from_=30, to=95, increment=5, width=5, textvariable=self.conf_var)
        conf_spin.grid(row=2, column=7, sticky="w")

        ttk.Label(top, text="Color de pista:").grid(row=3, column=0, padx=(0, 4), pady=(6, 0), sticky="w")
        self.color_var = tk.StringVar(value="Rojo")
        self.color_combo = ttk.Combobox(
            top,
            textvariable=self.color_var,
            state="readonly",
            width=12,
            values=list(COLOR_CHOICES.keys()),
        )
        self.color_combo.grid(row=3, column=1, pady=(6, 0), sticky="w")
        ttk.Label(
            top,
            text="Rojo es lo más rápido. «Cualquiera» prueba todos los colores (más lento).",
            style="Small.TLabel",
        ).grid(row=3, column=2, columnspan=3, padx=(8, 0), pady=(6, 0), sticky="w")

        self.clue_only_var = tk.BooleanVar(value=True)
        clue_only_check = ttk.Checkbutton(
            top, text="Solo pistas", variable=self.clue_only_var
        )
        clue_only_check.grid(row=3, column=5, columnspan=3, padx=(12, 0), pady=(6, 0), sticky="w")

        actions = ttk.Frame(top)
        actions.grid(row=0, column=1, columnspan=7, rowspan=2, sticky="e")
        self.btn_region = ttk.Button(actions, text="Seleccionar región", command=self._choose_region)
        self.btn_region.pack(side="left", padx=4)
        self.btn_window = ttk.Button(actions, text="Elegir ventana…", command=self._choose_window)
        self.btn_window.pack(side="left", padx=4)
        self.btn_test = ttk.Button(actions, text="Probar captura", command=self._test_capture)
        self.btn_test.pack(side="left", padx=4)
        self.btn_start = ttk.Button(
            actions, text="▶ Iniciar", style="Accent.TButton", command=self._toggle
        )
        self.btn_start.pack(side="left", padx=(12, 4))
        self.btn_save = ttk.Button(actions, text="Guardar", command=self._save)
        self.btn_save.pack(side="left", padx=4)
        self.btn_view = ttk.Button(actions, text="Ver pistas", command=self._open_session)
        self.btn_view.pack(side="left", padx=4)
        self.btn_share = ttk.Button(actions, text="Compartir…", command=self._share_dialog)
        self.btn_share.pack(side="left", padx=4)

        body = ttk.Panedwindow(self.root, orient="horizontal")
        body.pack(fill="both", expand=True, padx=12, pady=6)

        left = ttk.LabelFrame(body, text="Vista previa", padding=6)
        body.add(left, weight=3)
        self.preview = tk.Label(
            left,
            text="Pulsa «Iniciar» para comenzar a vigilar",
            bg="#101418",
            fg="#8fa3b8",
            font=("Segoe UI", 12),
            anchor="center",
        )
        self.preview.pack(fill="both", expand=True)
        self.preview.bind("<Configure>", self._on_preview_resize)

        right = ttk.LabelFrame(body, text="Detecciones", padding=6)
        body.add(right, weight=2)

        log_frame = ttk.Frame(right)
        log_frame.pack(fill="both", expand=True)
        self.log = tk.Text(
            log_frame,
            wrap="word",
            bg="#0f1317",
            fg="#d7e1ea",
            insertbackground="#d7e1ea",
            relief="flat",
            font=("Consolas", 10),
            padx=8,
            pady=8,
        )
        scroll = ttk.Scrollbar(log_frame, orient="vertical", command=self.log.yview)
        self.log.configure(yscrollcommand=scroll.set)
        self.log.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")

        self.log.tag_config("time", foreground="#7d8b99")
        self.log.tag_config("word", foreground="#6ee7a8", font=("Consolas", 10, "bold"))
        self.log.tag_config("clue", foreground="#ff5a5a", font=("Consolas", 12, "bold"))
        self.log.tag_config("hint", foreground="#9aa8b5")
        self.log.tag_config("head", foreground="#ffffff", font=("Segoe UI", 10, "bold"))

        bottom = ttk.Frame(right)
        bottom.pack(fill="x", pady=(6, 0))
        ttk.Button(bottom, text="Copiar", command=self._copy).pack(side="left")
        ttk.Button(bottom, text="Limpiar", command=self._clear).pack(side="left", padx=6)
        self.autoscroll = tk.BooleanVar(value=True)
        ttk.Checkbutton(bottom, text="Auto-scroll", variable=self.autoscroll).pack(side="left", padx=6)

        self.status_var = tk.StringVar(value="Detenido")
        status = ttk.Frame(self.root, padding=(12, 4, 12, 8))
        status.pack(fill="x")
        ttk.Label(status, textvariable=self.status_var, style="Small.TLabel").pack(side="left")

        self._controls = [self.btn_region, self.btn_window, fps_spin, clues_check, conf_spin, follow_check, self.color_combo, clue_only_check]
        self.log.insert(
            tk.END,
            "Listo. Elige una ventana o región y pulsa Iniciar.\n"
            "Las pistas de color (por ejemplo ETE) se marcan en rojo.\n\n",
            "hint",
        )

    # ------------------------------------------------------------- helpers
    def _set_region(self, region: tuple[int, int, int, int], follow: bool = False) -> None:
        self.region = region
        if not follow:
            self.follow_hwnd = None
            self.follow_var.set(False)
        x, y, w, h = region
        self.region_var.set(f"Región: x={x} y={y} · {w}×{h}")

    def _current_region(self) -> Optional[tuple[int, int, int, int]]:
        if self.follow_var.get() and self.follow_hwnd:
            try:
                rect = get_window_rect(self.follow_hwnd)
                if rect[2] >= 20 and rect[3] >= 20:
                    return rect
            except Exception:
                pass
        return self.region

    def _choose_region(self) -> None:
        if self.running:
            return
        result = select_region(self.root)
        if result:
            self._set_region(result, follow=False)
            self.follow_var.set(False)
            self._log_head(f"Región seleccionada: {result[2]}×{result[3]} en ({result[0]}, {result[1]})")

    def _choose_window(self) -> None:
        if self.running:
            return
        win = tk.Toplevel(self.root)
        win.title("Elegir ventana")
        win.geometry("760x460")
        win.transient(self.root)
        win.grab_set()

        frame = ttk.Frame(win, padding=10)
        frame.pack(fill="both", expand=True)
        ttk.Label(
            frame,
            text="Selecciona la ventana del navegador o del reproductor:",
        ).pack(anchor="w", pady=(0, 6))

        columns = ("title", "rect")
        tree = ttk.Treeview(frame, columns=columns, show="headings", selectmode="browse")
        tree.heading("title", text="Ventana")
        tree.heading("rect", text="Posición")
        tree.column("title", width=540, anchor="w")
        tree.column("rect", width=160, anchor="w")
        tree.pack(fill="both", expand=True)
        scroll = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=scroll.set)
        scroll.place(relx=1.0, rely=0.15, relheight=0.78, anchor="ne")

        mapping: dict[str, dict] = {}

        def refresh() -> None:
            tree.delete(*tree.get_children())
            mapping.clear()
            for item in list_windows():
                iid = str(item["hwnd"])
                x, y, w, h = item["rect"]
                tree.insert("", "end", iid=iid, values=(item["title"], f"{w}×{h} en ({x}, {y})"))
                mapping[iid] = item

        def use_selected(_event=None) -> None:
            selection = tree.selection()
            if not selection:
                return
            item = mapping[selection[0]]
            self._set_region(item["rect"], follow=True)
            self.follow_hwnd = item["hwnd"]
            self.follow_var.set(True)
            self._log_head(f"Ventana: {item['title']}")
            win.destroy()
            if self.auto_start_after_window and not self.running:
                self.root.after(300, self._start_worker)

        tree.bind("<Double-1>", use_selected)
        btns = ttk.Frame(frame)
        btns.pack(fill="x", pady=(8, 0))
        ttk.Button(btns, text="Actualizar", command=refresh).pack(side="left")
        ttk.Button(btns, text="Usar ventana", command=use_selected).pack(side="right")
        ttk.Button(btns, text="Cancelar", command=win.destroy).pack(side="right", padx=6)
        refresh()

    def _log_head(self, text: str) -> None:
        self.log.insert(tk.END, f"\n— {text} —\n", "head")
        self.log.see(tk.END)

    # ------------------------------------------------------------- control
    def _toggle(self) -> None:
        if self.running:
            self._stop_worker()
        else:
            self._start_worker()

    def _start_worker(self) -> None:
        region = self._current_region() or virtual_screen()
        if region[2] < 20 or region[3] < 20:
            messagebox.showerror("Región no válida", "Selecciona una región o una ventana válida.")
            return

        self._fps = max(0.5, float(self.fps_var.get()))
        self._min_conf = float(self.conf_var.get())
        self._use_clues = bool(self.clues_var.get())
        self._clue_colors = COLOR_CHOICES.get(self.color_var.get(), "auto")
        self._clue_only = bool(self.clue_only_var.get())
        self._region = region

        try:
            ocr = OcrEngine(lang="eng", min_conf=self._min_conf)
        except FileNotFoundError as exc:
            messagebox.showerror("Falta Tesseract", str(exc))
            return

        self._ocr = ocr
        # El OCR de Tesseract tarda ~0,5 s por forma. En segundo plano la
        # pista se anuncia por silueta al instante y la lectura del OCR llega
        # después sin frenar el bucle.
        self._clue = ColorClueDetector(
            ocr, colors=self._clue_colors, max_ocr=4, async_ocr=True
        )
        self._events.clear()
        self._clue_count = 0
        self._frames = 0
        self._last_frame_at = 0.0
        self._last_t = 0.0
        self._stop.clear()
        self._reset.clear()
        self.running = True

        # Carpeta de la sesión: aquí se guardan las pistas en tiempo real.
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        self._session_dir = os.path.join(APP_DIR, "output", f"live_{stamp}")
        os.makedirs(os.path.join(self._session_dir, "pistas"), exist_ok=True)
        self._clue_log_path = os.path.join(self._session_dir, "pistas.txt")
        with open(self._clue_log_path, "w", encoding="utf-8") as fh:
            fh.write(f"# ScreenWatch en vivo - {datetime.now():%Y-%m-%d %H:%M:%S}\n")
            fh.write(
                f"# region={region} fps={self._fps:g} "
                f"color={self.color_var.get()} conf={self._min_conf:.0f}\n"
            )
            fh.write("tiempo;texto;confianza;color;imagen\n")

        self.btn_start.configure(text="■ Detener")
        for widget in self._controls:
            widget.configure(state="disabled")

        self.log.insert(tk.END, "\n=== VIGILANCIA INICIADA ===\n", "head")
        self.log.insert(
            tk.END,
            f"Región {region[2]}×{region[3]} · {self._fps:g} FPS · confianza {self._min_conf:.0f}% · color {self.color_var.get()}\n",
            "hint",
        )
        self.log.insert(tk.END, f"Pistas en vivo: {self._clue_log_path}\n", "hint")
        self.log.insert(tk.END, f"Carpeta: {self._session_dir}\n", "hint")
        self.log.insert(
            tk.END,
            f"Modo: {'solo pistas' if self._clue_only else 'pistas + texto general'}\n",
            "hint",
        )
        self.log.insert(
            tk.END,
            "Si no aparece nada, pulsa «Probar captura» para ver qué está viendo la app.\n\n",
            "hint",
        )
        if self._sync_onedrive:
            self._schedule_onedrive_sync()
        self._thread = threading.Thread(target=self._worker, daemon=True)
        self._thread.start()

    def _stop_worker(self) -> None:
        self._stop.set()
        self.running = False
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=3.0)
        self._thread = None
        self.btn_start.configure(text="▶ Iniciar")
        for widget in self._controls:
            widget.configure(state="normal")
        self.status_var.set("Detenido")
        self.log.insert(tk.END, "\n=== VIGILANCIA DETENIDA ===\n", "head")

    # ------------------------------------------------------------- worker
    def _worker(self) -> None:
        capture = ScreenCapture()
        tracker = WordTracker(stable=2, clue_stable=2, clue_cooldown=8.0)
        start = time.time()
        last_generic: list[Word] = []
        last_generic_t = -1e9
        last_snapshot_t = -1e9
        try:
            while not self._stop.is_set():
                if self._reset.is_set():
                    tracker.reset()
                    last_generic = []
                    last_generic_t = -1e9
                    self._reset.clear()

                region = self._current_region()
                if not region:
                    time.sleep(0.2)
                    continue

                t0 = time.time()
                try:
                    frame = capture.grab(region)
                except Exception as exc:  # región inválida, ventana cerrada, etc.
                    self._push_error(f"Error de captura: {exc}")
                    break

                t = time.time() - start
                clue_words: list[Word] = []
                generic_words: list[Word] = []
                try:
                    if self._use_clues:
                        clue_words = self._clue.detect(frame)
                    # El OCR general es caro: lo hacemos como mucho cada 2 s,
                    # para que el detector de pistas no se quede esperando.
                    # En modo "Solo pistas" ni siquiera se ejecuta.
                    if (not self._clue_only) and (t - last_generic_t >= 2.0):
                        generic_words = self._ocr.ocr_frame(
                            frame, min_conf=self._min_conf, min_len=3
                        )
                        last_generic = generic_words
                        last_generic_t = t
                except Exception as exc:
                    self._push_error(f"Error de OCR: {exc}")

                events = tracker.update(generic_words + clue_words, t)
                display_words = last_generic + clue_words
                annotated = annotate_frame(frame, display_words, t)
                # Guardar de vez en cuando lo que ve la app: sirve para
                # comprobar la región si una sesión acaba sin pistas.
                if t - last_snapshot_t >= 30.0:
                    try:
                        cv2.imwrite(
                            os.path.join(self._session_dir, "ultima_vista.jpg"),
                            annotated,
                        )
                    except OSError:
                        pass
                    last_snapshot_t = t
                elapsed = time.time() - t0
                payload = (annotated, events, display_words, t, elapsed)

                try:
                    self._queue.put_nowait(payload)
                except queue.Full:
                    try:
                        self._queue.get_nowait()
                    except queue.Empty:
                        pass
                    try:
                        self._queue.put_nowait(payload)
                    except queue.Full:
                        pass

                delay = max(0.0, (1.0 / max(0.1, self._fps)) - elapsed)
                self._stop.wait(delay)
        finally:
            capture.close()

    def _push_error(self, message: str) -> None:
        try:
            self._queue.put_nowait(("__error__", message))
        except queue.Full:
            pass

    # ------------------------------------------------------------- polling
    def _poll(self) -> None:
        try:
            while True:
                item = self._queue.get_nowait()
                if (
                    isinstance(item, tuple)
                    and item
                    and isinstance(item[0], str)
                    and item[0] == "__error__"
                ):
                    self._log_head(item[1])
                    continue
                annotated, events, words, t, elapsed = item
                self._last_t = t
                self._frames += 1
                self._last_frame_at = time.time()
                self._last_stats = (t, len(words), sum(1 for w in words if w.source == "clue"), elapsed)
                self._render_preview(annotated)
                for event in events:
                    self._log_event(event, annotated)
                self._update_status()
        except queue.Empty:
            pass
        self.root.after(60, self._poll)

    def _render_preview(self, frame) -> None:
        self._last_frame = frame
        lw = max(320, self.preview.winfo_width())
        lh = max(200, self.preview.winfo_height())
        h, w = frame.shape[:2]
        scale = min(lw / max(1, w), lh / max(1, h), 1.0)
        if scale < 1.0:
            disp = cv2.resize(frame, (max(1, int(w * scale)), max(1, int(h * scale))), interpolation=cv2.INTER_AREA)
        else:
            disp = frame
        rgb = cv2.cvtColor(disp, cv2.COLOR_BGR2RGB)
        self._preview_img = ImageTk.PhotoImage(Image.fromarray(rgb))
        self.preview.configure(image=self._preview_img, text="")

    def _on_preview_resize(self, _event) -> None:
        if self._last_frame is not None:
            self._render_preview(self._last_frame)

    def _log_event(self, event: Word, frame=None) -> None:
        self._events.append(event)
        ts = fmt_time(event.timestamp)
        if event.source == "clue":
            self._clue_count += 1
            self.log.insert(tk.END, f"[{ts}] ", "time")
            self.log.insert(tk.END, f"PISTA: {event.text}", "clue")
            self.log.insert(tk.END, f"  ({event.conf:.0f}% · {event.color})\n", "hint")
            suggestions = suggest_completions(event.text, 6)
            if suggestions:
                self.log.insert(tk.END, "        posibles: " + ", ".join(suggestions) + "\n", "hint")
            self._save_clue_realtime(event, frame)
            try:
                self.root.bell()
            except Exception:
                pass
        else:
            self.log.insert(tk.END, f"[{ts}] ", "time")
            self.log.insert(tk.END, event.text, "word")
            self.log.insert(tk.END, f"  ({event.conf:.0f}%)\n", "hint")
        if self.autoscroll.get():
            self.log.see(tk.END)

    def _save_clue_realtime(self, event: Word, frame) -> None:
        """Guarda el recorte de la pista y anota una línea en pistas.txt."""
        if not self._session_dir or not self._clue_log_path:
            return
        image_name = ""
        if frame is not None:
            pad = 64
            h, w = frame.shape[:2]
            x = max(0, event.x - pad)
            y = max(0, event.y - pad)
            x2 = min(w, event.x + event.w + pad)
            y2 = min(h, event.y + event.h + pad)
            if x2 > x and y2 > y:
                crop = frame[y:y2, x:x2].copy()
                scale = max(1.0, 400.0 / max(1, crop.shape[1]))
                if scale > 1.0:
                    crop = cv2.resize(
                        crop, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC
                    )
                safe = re.sub(r"[^0-9A-Za-z]", "", event.text) or "pista"
                image_name = (
                    f"pista_{fmt_time(event.timestamp).replace(':', '-')}"
                    f"_{safe}_{event.conf:.0f}.jpg"
                )
                try:
                    cv2.imwrite(
                        os.path.join(self._session_dir, "pistas", image_name), crop
                    )
                except Exception:
                    image_name = ""
        try:
            with open(self._clue_log_path, "a", encoding="utf-8") as fh:
                fh.write(
                    f"{fmt_time(event.timestamp)};{event.text};"
                    f"{event.conf:.1f};{event.color};{image_name}\n"
                )
        except OSError:
            pass
        if self._sync_onedrive:
            self._schedule_onedrive_sync()

    def _update_status(self) -> None:
        t, nwords, nclues, elapsed = self._last_stats
        region = self._current_region() or self.region or (0, 0, 0, 0)
        state = "VIGILANDO" if self.running else "Detenido"
        extra = f" · fotogramas={self._frames}"
        if self.running and self._last_frame_at:
            extra += f" · última captura hace {max(0.0, time.time() - self._last_frame_at):.0f} s"
        self.status_var.set(
            f"{state} · t={fmt_time(t)} · palabras={nwords} · pistas={nclues} · "
            f"OCR {elapsed * 1000:.0f} ms · región {region[2]}×{region[3]}{extra}"
        )

    def _heartbeat(self) -> None:
        """Refresca el estado aunque no lleguen fotogramas (captura atascada)."""
        if self.running:
            self._update_status()
        self.root.after(1000, self._heartbeat)

    def _test_capture(self) -> None:
        """Captura un fotograma y dice qué pista se ve ahora mismo.

        Sirve para comprobar la región y el detector sin esperar a que salga
        la pista. Guarda la imagen anotada y la muestra en la vista previa.
        """
        region = self._current_region()
        if not region:
            messagebox.showinfo(
                "Sin región",
                "Elige primero una ventana o una región de la pantalla.",
            )
            return
        self.status_var.set("Probando la captura…")
        self.root.update_idletasks()
        capture = ScreenCapture()
        try:
            frame = capture.grab(region)
        except Exception as exc:
            messagebox.showerror(
                "No se pudo capturar",
                f"No se pudo capturar la región seleccionada:\n{exc}",
            )
            self.status_var.set("Prueba de captura fallida")
            return
        finally:
            capture.close()

        words: list[Word] = []
        try:
            detector = getattr(self, "_clue", None) if self.running else None
            if detector is None:
                ocr = OcrEngine(lang="eng", min_conf=float(self.conf_var.get()))
                detector = ColorClueDetector(
                    ocr,
                    colors=COLOR_CHOICES.get(self.color_var.get(), "auto"),
                    max_ocr=4,
                )
            words = detector.detect(frame)
        except Exception as exc:
            self._log_head(f"Error al probar el detector: {exc}")

        annotated = annotate_frame(frame, words, 0.0)
        self._render_preview(annotated)

        target_dir = self._session_dir or os.path.join(APP_DIR, "output")
        os.makedirs(target_dir, exist_ok=True)
        path = os.path.join(target_dir, "prueba_captura.jpg")
        try:
            cv2.imwrite(path, annotated)
        except OSError:
            path = ""

        self._log_head(
            f"Prueba de captura: {region[2]}×{region[3]} px · "
            f"{'se ve la pista' if words else 'no hay pista de color ahora mismo'}"
        )
        for word in words:
            self.log.insert(
                tk.END,
                f"PISTA AHORA: {word.text} ({word.conf:.0f}% · {word.color})\n",
                "clue",
            )
        if not words:
            self.log.insert(
                tk.END,
                "Es normal si la pista todavía no ha salido. Si en la vista previa "
                "no ves el vídeo, cambia la región o elige la ventana del navegador.\n",
                "hint",
            )
        if path:
            self.log.insert(tk.END, f"Imagen de prueba: {path}\n", "hint")
        self.status_var.set(
            f"Prueba: {region[2]}×{region[3]} · "
            f"{'pista: ' + words[0].text if words else 'sin pistas ahora'}"
        )

    # ------------------------------------------------------------- acciones
    def _copy(self) -> None:
        text = self.log.get("1.0", tk.END)
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self.status_var.set("Registro copiado al portapapeles")

    def _clear(self) -> None:
        self.log.delete("1.0", tk.END)
        self._events.clear()
        self._clue_count = 0
        self._reset.set()
        self.log.insert(tk.END, "Registro limpio.\n\n", "hint")

    def _open_session(self) -> None:
        """Abre la carpeta de la sesión actual (o la de salidas) en el Explorador."""
        target = self._session_dir
        if not target or not os.path.isdir(target):
            target = os.path.join(APP_DIR, "output")
            if not os.path.isdir(target):
                messagebox.showinfo(
                    "Sin pistas todavía",
                    "Aún no hay pistas captadas. Pulsa «Iniciar» para empezar.",
                )
                return
        try:
            os.startfile(target)  # type: ignore[attr-defined]
        except Exception as exc:
            messagebox.showerror("No se pudo abrir", str(exc))

    # ------------------------------------------------------------ compartir
    def _current_session_for_share(self) -> Optional[str]:
        if self._session_dir and os.path.isdir(self._session_dir):
            return self._session_dir
        out = os.path.join(APP_DIR, "output")
        if not os.path.isdir(out):
            return None
        sessions = [
            os.path.join(out, name)
            for name in os.listdir(out)
            if os.path.isdir(os.path.join(out, name))
        ]
        if not sessions:
            return None
        return max(sessions, key=os.path.getmtime)

    def _share_dialog(self) -> None:
        if self._share_win is not None and self._share_win.winfo_exists():
            self._share_win.deiconify()
            self._share_win.lift()
            self._share_win.focus_force()
            return

        win = tk.Toplevel(self.root)
        self._share_win = win
        win.title("Compartir pistas")
        win.geometry("680x510")
        win.minsize(600, 460)
        win.transient(self.root)

        frame = ttk.Frame(win, padding=14)
        frame.pack(fill="both", expand=True)

        ttk.Label(frame, text="Compartir las pistas", style="Title.TLabel").pack(anchor="w")
        ttk.Label(
            frame,
            text="Mira las pistas desde el móvil u otro PC, sin copiar archivos.",
            style="Small.TLabel",
        ).pack(anchor="w", pady=(2, 10))

        folder = self._current_session_for_share() or os.path.join(APP_DIR, "output")
        ttk.Label(
            frame,
            text=f"Carpeta: {folder}",
            style="Small.TLabel",
            wraplength=610,
        ).pack(anchor="w")

        box = ttk.LabelFrame(frame, text="Enlace", padding=10)
        box.pack(fill="x", pady=12)
        self._share_link_var = tk.StringVar(value="(todavía no hay enlace)")
        entry = ttk.Entry(box, textvariable=self._share_link_var, state="readonly")
        entry.pack(fill="x")
        row = ttk.Frame(box)
        row.pack(fill="x", pady=(8, 0))
        ttk.Button(row, text="Copiar enlace", command=self._share_copy_link).pack(side="left")
        ttk.Button(row, text="Abrir en este PC", command=self._share_open_link).pack(
            side="left", padx=6
        )
        ttk.Button(row, text="Abrir enlace público", command=self._share_open_public).pack(
            side="left"
        )

        self._share_status_var = tk.StringVar(
            value="Elige «Enlace público» para verlo desde cualquier sitio, "
            "o «Red local» si el móvil está en la misma wifi."
        )
        ttk.Label(
            frame,
            textvariable=self._share_status_var,
            style="Small.TLabel",
            wraplength=610,
        ).pack(anchor="w")

        btns = ttk.Frame(frame)
        btns.pack(fill="x", pady=(14, 0))
        b_public = ttk.Button(
            btns,
            text="Enlace público (internet)",
            style="Accent.TButton",
            command=lambda: self._share_start(public=True),
        )
        b_public.pack(side="left")
        b_lan = ttk.Button(
            btns,
            text="Red local (misma wifi)",
            command=lambda: self._share_start(public=False),
        )
        b_lan.pack(side="left", padx=6)
        b_onedrive = ttk.Button(
            btns, text="Copiar a OneDrive", command=self._share_onedrive
        )
        b_onedrive.pack(side="left", padx=6)
        b_stop = ttk.Button(btns, text="Detener", command=self._share_stop)
        b_stop.pack(side="right")
        self._share_buttons = [b_public, b_lan, b_onedrive]

        sync_row = ttk.Frame(frame)
        sync_row.pack(fill="x", pady=(14, 0))
        self._sync_var = tk.BooleanVar(value=self._sync_onedrive)
        ttk.Checkbutton(
            sync_row,
            text="Sincronizar con OneDrive en tiempo real",
            variable=self._sync_var,
            command=self._toggle_onedrive_sync,
        ).pack(side="left")
        ttk.Button(
            sync_row, text="Abrir carpeta de OneDrive", command=self._open_onedrive
        ).pack(side="right")

        ttk.Label(
            frame,
            text=(
                "El enlace público lo puede abrir cualquiera que lo tenga: "
                "pulsa «Detener» cuando termines.\n"
                "El enlace de OneDrive se consigue con clic derecho en la carpeta → "
                "Compartir → Copiar vínculo."
            ),
            style="Small.TLabel",
            wraplength=610,
        ).pack(anchor="w", pady=(14, 0))

        if self._share_manager and self._share_manager.active:
            if self._share_manager.public_url:
                self._share_link_var.set(self._share_manager.public_url)
            elif self._share_manager.lan_url:
                self._share_link_var.set(self._share_manager.lan_url)
            elif self._share_manager.local_url:
                self._share_link_var.set(self._share_manager.local_url)
            self._share_status_var.set("Ya se está compartiendo.")

    def _set_share_busy(self, busy: bool) -> None:
        state = "disabled" if busy else "normal"
        for button in self._share_buttons:
            try:
                button.configure(state=state)
            except tk.TclError:
                pass

    def _share_start(self, public: bool) -> None:
        if self._share_manager is None or not self._share_manager.active:
            if self._share_manager is not None:
                self._share_manager.stop()
            self._share_manager = ShareManager()

        manager = self._share_manager
        q: queue.Queue = queue.Queue()
        self._share_queue = q
        self._share_status_var.set("Iniciando…")
        self._set_share_busy(True)

        def work() -> None:
            try:
                manager.start_server(lan=not public)
                if manager.local_url:
                    q.put(("status", f"Servidor local: {manager.local_url}"))
                if public:
                    url = manager.start_tunnel(status=lambda msg: q.put(("status", msg)))
                else:
                    url = manager.lan_url or manager.local_url or ""
                q.put(("done", url))
            except Exception as exc:  # noqa: BLE001 - se muestra al usuario
                q.put(("error", str(exc)))

        threading.Thread(target=work, daemon=True).start()
        if not self._share_polling:
            self._share_polling = True
            self.root.after(200, self._poll_share)

    def _share_onedrive(self) -> None:
        session = self._current_session_for_share()
        if not session:
            messagebox.showinfo(
                "Sin pistas todavía",
                "Aún no hay pistas captadas. Pulsa «Iniciar» para empezar.",
            )
            return
        q: queue.Queue = queue.Queue()
        self._share_queue = q
        self._share_status_var.set("Copiando a OneDrive…")
        self._set_share_busy(True)

        def work() -> None:
            try:
                target = copy_to_onedrive(
                    session, status=lambda msg: q.put(("status", msg))
                )
                q.put(("onedrive", target))
            except Exception as exc:  # noqa: BLE001
                q.put(("error", str(exc)))

        threading.Thread(target=work, daemon=True).start()
        if not self._share_polling:
            self._share_polling = True
            self.root.after(200, self._poll_share)

    def _poll_share(self) -> None:
        q = self._share_queue
        if q is None:
            self._share_polling = False
            return
        finished = False
        try:
            while True:
                kind, payload = q.get_nowait()
                if kind == "status":
                    self._share_status_var.set(payload)
                elif kind == "done":
                    self._share_link_var.set(payload)
                    manager = self._share_manager
                    if manager is not None and manager.dns_ok is False:
                        self._share_status_var.set(
                            "Enlace creado. Tu router no resuelve ese dominio: "
                            "pruébalo en el móvil con datos o pulsa «Abrir en este PC»."
                        )
                    else:
                        self._share_status_var.set(
                            "Listo. Copia el enlace y ábrelo en el móvil u otro PC."
                        )
                    if payload.startswith("http"):
                        try:
                            self.root.clipboard_clear()
                            self.root.clipboard_append(payload)
                            self._share_status_var.set(
                                self._share_status_var.get()
                                + " (enlace copiado al portapapeles)"
                            )
                        except tk.TclError:
                            pass
                    self._set_share_busy(False)
                    finished = True
                elif kind == "onedrive":
                    self._share_status_var.set(f"Copiado a OneDrive: {payload}")
                    self._set_share_busy(False)
                    finished = True
                    try:
                        os.startfile(payload)  # type: ignore[attr-defined]
                    except Exception:
                        pass
                    messagebox.showinfo(
                        "Copiado a OneDrive",
                        "Se copió la carpeta de pistas a OneDrive:\n\n"
                        f"{payload}\n\n"
                        "Para tener un enlace:\n"
                        "1. Espera a que OneDrive termine de sincronizar.\n"
                        "2. Clic derecho en la carpeta → Compartir → Copiar vínculo.",
                    )
                elif kind == "error":
                    self._share_status_var.set(f"Error: {payload}")
                    self._set_share_busy(False)
                    finished = True
                    messagebox.showerror("No se pudo compartir", payload)
        except queue.Empty:
            pass

        if finished:
            self._share_queue = None
            self._share_polling = False
            return
        if self._share_win is not None and self._share_win.winfo_exists():
            self.root.after(200, self._poll_share)
        else:
            self._share_polling = False

    def _share_copy_link(self) -> None:
        link = self._share_link_var.get().strip()
        if not link or link.startswith("("):
            self._share_status_var.set("Todavía no hay un enlace que copiar.")
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(link)
        self._share_status_var.set("Enlace copiado al portapapeles.")

    def _share_open_link(self) -> None:
        """Abre la página en este PC (siempre funciona, sin depender del DNS)."""
        manager = self._share_manager
        if manager is not None and manager.local_url:
            try:
                os.startfile(manager.local_url)  # type: ignore[attr-defined]
            except Exception as exc:
                messagebox.showerror("No se pudo abrir", str(exc))
            return
        link = self._share_link_var.get().strip()
        if not link or link.startswith("("):
            self._share_status_var.set("Todavía no hay un enlace que abrir.")
            return
        try:
            os.startfile(link)  # type: ignore[attr-defined]
        except Exception as exc:
            messagebox.showerror("No se pudo abrir", str(exc))

    def _share_open_public(self) -> None:
        link = self._share_link_var.get().strip()
        if not link.startswith("http"):
            self._share_status_var.set("Todavía no hay un enlace público.")
            return
        manager = self._share_manager
        if (
            manager is not None
            and manager.public_url
            and link == manager.public_url
            and manager.dns_ok is False
        ):
            if not messagebox.askyesno(
                "Aviso de DNS",
                "Tu router no resuelve este dominio, así que puede fallar en este "
                "PC.\n\nEl enlace sí funciona desde el móvil con datos u otra red.\n\n"
                "¿Quieres intentar abrirlo de todos modos?",
            ):
                return
        try:
            os.startfile(link)  # type: ignore[attr-defined]
        except Exception as exc:
            messagebox.showerror("No se pudo abrir", str(exc))

    def _share_stop(self) -> None:
        if self._share_manager is not None:
            self._share_manager.stop()
        if hasattr(self, "_share_link_var"):
            self._share_link_var.set("(compartir detenido)")
        if hasattr(self, "_share_status_var"):
            self._share_status_var.set("Se dejó de compartir.")
        self._set_share_busy(False)

    # ------------------------------------------------------- OneDrive (sync)
    def _toggle_onedrive_sync(self) -> None:
        if not self._sync_var.get():
            self._sync_onedrive = False
            if hasattr(self, "_share_status_var"):
                self._share_status_var.set("Sincronización con OneDrive desactivada.")
            return
        if not onedrive_dir():
            self._sync_var.set(False)
            self._sync_onedrive = False
            messagebox.showerror(
                "Sin OneDrive",
                "No se encontró OneDrive en este equipo. "
                "Usa el enlace público o instala OneDrive.",
            )
            return
        session = self._current_session_for_share()
        if not session:
            self._sync_var.set(False)
            self._sync_onedrive = False
            messagebox.showinfo(
                "Sin pistas todavía",
                "Aún no hay pistas captadas. Pulsa «Iniciar» para empezar.",
            )
            return
        self._sync_onedrive = True
        if hasattr(self, "_share_status_var"):
            self._share_status_var.set("Sincronizando con OneDrive en tiempo real…")
        self._schedule_onedrive_sync()

    def _schedule_onedrive_sync(self) -> None:
        if not self._sync_onedrive:
            return
        session = self._current_session_for_share()
        if not session:
            return
        with self._sync_lock:
            if self._sync_thread is not None and self._sync_thread.is_alive():
                self._sync_pending = True
                return
            self._sync_pending = False
            self._sync_thread = threading.Thread(
                target=self._run_onedrive_sync, args=(session,), daemon=True
            )
            self._sync_thread.start()

    def _run_onedrive_sync(self, session: str) -> None:
        while True:
            try:
                self._onedrive_target = copy_to_onedrive(session)
            except Exception as exc:  # noqa: BLE001 - se avisa en el registro
                self._push_error(f"OneDrive: {exc}")
                with self._sync_lock:
                    self._sync_pending = False
                return
            with self._sync_lock:
                if not self._sync_pending or not self._sync_onedrive:
                    self._sync_pending = False
                    return
                self._sync_pending = False

    def _open_onedrive(self) -> None:
        base = onedrive_dir()
        if not base:
            messagebox.showerror(
                "Sin OneDrive",
                "No se encontró OneDrive en este equipo.",
            )
            return
        target = self._onedrive_target or os.path.join(base, "ScreenWatch")
        os.makedirs(target, exist_ok=True)
        try:
            os.startfile(target)  # type: ignore[attr-defined]
        except Exception as exc:
            messagebox.showerror("No se pudo abrir", str(exc))

    def _save(self) -> None:
        if not self._events:
            messagebox.showinfo("Sin datos", "Todavía no hay detecciones para guardar.")
            return
        if self._session_dir:
            out_dir = self._session_dir
        else:
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            out_dir = os.path.join(APP_DIR, "output", f"live_{stamp}")
        os.makedirs(out_dir, exist_ok=True)
        # Una pista que entra por el borde se lee primero a medias ("I") y
        # luego entera ("LI"): al guardar nos quedamos con la versión buena.
        events = merge_clue_events(self._events)
        save_events_csv(events, os.path.join(out_dir, "detecciones.csv"))
        save_summary(
            events,
            os.path.join(out_dir, "resumen.txt"),
            title="ScreenWatch (vivo)",
            duration=self._last_t,
        )
        if self._last_frame is not None:
            cv2.imwrite(os.path.join(out_dir, "ultimo_fotograma.jpg"), self._last_frame)
        messagebox.showinfo("Guardado", f"Se guardó en:\n{out_dir}")
        try:
            os.startfile(out_dir)  # type: ignore[attr-defined]
        except Exception:
            pass

    def _on_close(self) -> None:
        if self.running:
            self._stop_worker()
        if self._share_manager is not None:
            self._share_manager.stop()
        self.root.destroy()


def run_live(
    only_clues: bool = False,
    ask_window: bool = False,
    auto_start: bool = False,
) -> None:
    root = tk.Tk()
    app = LiveApp(root)
    if only_clues:
        app.clue_only_var.set(True)
    app.auto_start_after_window = bool(auto_start)
    if ask_window:
        # Abre directamente el selector de ventanas al arrancar.
        root.after(250, app._choose_window)
    root.mainloop()
