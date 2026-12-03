"""Gerard Podcast Sync - finestra di gestione (Windows e Linux)."""
import os
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import font as tkfont
from tkinter import filedialog, messagebox, simpledialog, ttk

import podcore

APP_NAME = "Gerard Podcast Sync"
WINDOWS = sys.platform == "win32"
UI = "Segoe UI" if WINDOWS else "DejaVu Sans"            # carattere dell'interfaccia
MONO = "Consolas" if WINDOWS else "DejaVu Sans Mono"     # carattere del registro
ASSETS = os.path.join(getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__))), "assets")
if WINDOWS:
    STARTUP_FILE = os.path.join(os.environ.get("APPDATA", ""), r"Microsoft\Windows\Start Menu\Programs\Startup",
                                "GerardPodcastSync.vbs")
else:  # Linux: avvio automatico all'accesso (standard dei desktop: Cinnamon, GNOME, KDE, XFCE...)
    _XDG_CONFIG = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    _XDG_DATA = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    STARTUP_FILE = os.path.join(_XDG_CONFIG, "autostart", "gerard-podsync.desktop")
    MENU_FILE = os.path.join(_XDG_DATA, "applications", "gerard-podsync.desktop")


def launch_command(minimized=False):
    """Comando che avvia questo programma (exe portable oppure python app.pyw)."""
    if podcore.FROZEN:
        cmd = [sys.executable]
    elif WINDOWS:
        cmd = [os.path.join(os.path.dirname(sys.executable), "pythonw.exe"), os.path.abspath(__file__)]
    else:
        cmd = [sys.executable, os.path.abspath(__file__)]
    return cmd + (["--minimized"] if minimized else [])


def desktop_entry(minimized=False):
    """Voce per il menu e per l'avvio automatico su Linux (formato .desktop)."""
    exec_line = " ".join('"' + a + '"' if " " in a else a for a in launch_command(minimized))
    return ("[Desktop Entry]\nType=Application\nName=Gerard Podcast Sync\n"
            "Comment=Feed podcast solo audio da canali e playlist YouTube\n"
            f"Exec={exec_line}\nIcon={os.path.join(ASSETS, 'icon.png')}\nTerminal=false\n"
            "Categories=AudioVideo;Audio;Network;\nStartupWMClass=gerard-podsync\n")


def write_desktop_file(path, content):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)
    os.chmod(path, 0o755)


def icon_font():
    """Font delle icone di Windows (11: Segoe Fluent Icons, 10: Segoe MDL2 Assets)."""
    fams = set(tkfont.families())
    for fam in ("Segoe Fluent Icons", "Segoe MDL2 Assets"):
        if fam in fams:
            return (fam, 12)
    return None


ICON_COPY, ICON_DONE = "", ""


class Tooltip:
    """Piccolo suggerimento che compare passando il mouse sopra un widget."""

    def __init__(self, widget, text):
        self.widget, self.text, self.tip, self._job = widget, text, None, None
        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Leave>", self.hide, add="+")

    def _schedule(self, _e=None):
        self._job = self.widget.after(350, self.show)

    def show(self, text=None):
        self.hide()
        if text:
            self.text = text
        w = self.widget
        y = w.winfo_rooty() + w.winfo_height() + 4
        self.tip = tw = tk.Toplevel(w)
        tw.wm_overrideredirect(True)
        tw.wm_attributes("-topmost", True)
        tk.Label(tw, text=self.text, bg="#2b2b2b", fg="white", padx=8, pady=4, justify="left",
                 font=(UI, 9)).pack()
        tw.update_idletasks()
        tip_w = tw.winfo_width()
        # allineato a sinistra del widget, oppure a destra se il widget sta nella metà destra della finestra
        top = w.winfo_toplevel()
        left, right = top.winfo_rootx(), top.winfo_rootx() + top.winfo_width()
        if w.winfo_rootx() - left > (right - left) / 2:
            x = w.winfo_rootx() + w.winfo_width() - tip_w
        else:
            x = w.winfo_rootx()
        x = max(left + 4, min(x, right - tip_w - 4))        # dentro la finestra se ci sta
        x = max(0, min(x, w.winfo_screenwidth() - tip_w))   # comunque dentro lo schermo
        tw.wm_geometry(f"+{x}+{y}")

    def hide(self, _e=None):
        if self._job:
            self.widget.after_cancel(self._job)
            self._job = None
        if self.tip:
            self.tip.destroy()
            self.tip = None


class FeedList(tk.Frame):
    """Lista dei feed con i pulsanti d'azione (icone) su ogni riga."""
    COLS = (("Nome", 3), ("Tipo", 0), ("Puntate", 0), ("Stato", 3), ("Indirizzo del feed", 4))
    # colore del pallino e del testo per ogni livello di stato del feed
    LEVELS = {"idle": ("#2e9e44", "#444"), "busy": ("#2f6fde", "#1a4f8b"), "send": ("#2e9e44", "#1e6b2e"),
              "error": ("#c62828", "#c62828"), "off": ("#999", "#777")}
    BG, ALT, SEL = "#ffffff", "#f7f7f9", "#dbe9fb"

    def __init__(self, parent, on_refresh, on_edit, on_copy, on_clean, on_remove):
        super().__init__(parent, bg="#d0d0d0", bd=0)
        self.ifont = icon_font()
        #           chiave     icona     riserva  suggerimento                                   azione      colore     sfondo hover
        self.actions = [
            ("refresh", "", "⟳", "Cerca subito nuove puntate di questo feed", on_refresh, "#1a4f8b", "#cfe0f7"),
            ("edit", "", "✎", "Modifica il nome del feed (l'indirizzo non cambia)", on_edit, "#1a4f8b", "#cfe0f7"),
            ("copy", ICON_COPY, "❐", "Copia l'indirizzo del feed negli appunti", self._copy, "#1a4f8b", "#cfe0f7"),
            ("clean", "\uEA99", "⌫", "Cancella le puntate scaricate su questo computer per liberare spazio.\n"
             "Restano nel feed; da ora vengono scaricate in anticipo solo le puntate nuove.",
             on_clean, "#8a5a00", "#fbecc8"),
            ("remove", "", "✕", "Rimuovi questo feed (e le sue puntate scaricate)", on_remove, "#b42318", "#fbdada"),
        ]
        self.on_copy, self.on_edit = on_copy, on_edit
        self.selection = None
        self.rows = {}  # fid -> {"cells": [...], "btns": {key: (label, tooltip)}, "index": n}
        canvas = tk.Canvas(self, bg=self.BG, highlightthickness=0, height=140)
        sb = ttk.Scrollbar(self, orient="vertical", command=canvas.yview)
        self.inner = tk.Frame(canvas, bg=self.BG)
        self.inner.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
        win = canvas.create_window((0, 0), window=self.inner, anchor="nw")
        canvas.bind("<Configure>", lambda e: canvas.itemconfigure(win, width=e.width))
        canvas.configure(yscrollcommand=sb.set)
        canvas.pack(side="left", fill="both", expand=True, padx=1, pady=1)
        sb.pack(side="right", fill="y")
        canvas.bind_all("<MouseWheel>", lambda e: canvas.yview_scroll(-e.delta // 120, "units")
                        if str(e.widget).startswith(str(canvas)) else None)
        for btn, step in (("<Button-4>", -1), ("<Button-5>", 1)):  # rotellina su Linux
            canvas.bind_all(btn, lambda e, s=step: canvas.yview_scroll(s, "units")
                            if str(e.widget).startswith(str(canvas)) else None)
        head = {"bg": "#eef0f3", "fg": "#333", "anchor": "w", "padx": 8, "pady": 5, "font": (UI, 9, "bold")}
        for c, (title, weight) in enumerate(self.COLS):
            tk.Label(self.inner, text=title, **head).grid(row=0, column=c, sticky="nsew")
            self.inner.grid_columnconfigure(c, weight=weight)
        tk.Label(self.inner, text="Azioni", **dict(head, anchor="center")).grid(
            row=0, column=len(self.COLS), columnspan=len(self.actions), sticky="nsew")
        self.ncols = len(self.COLS) + len(self.actions)
        self.empty = tk.Label(self.inner, text="Nessun feed: premi «Aggiungi…» per inserire un canale o una playlist.",
                              bg=self.BG, fg="#777", pady=20)

    def _glyph(self, icon, fallback):
        return icon if self.ifont else fallback

    def set_rows(self, rows):
        ids = [r[0] for r in rows]
        for fid in list(self.rows):
            if fid not in ids:
                for w in self.rows.pop(fid)["cells"]:
                    w.destroy()
        for i, (fid, name, kind, eps, status, url) in enumerate(rows, start=1):
            if fid not in self.rows:
                self._make_row(fid)
            r = self.rows[fid]
            for w, val in zip([r["cells"][k] for k in (0, 1, 2, 4)], (name, kind, eps, url)):
                if w.cget("text") != str(val):
                    w.configure(text=val)
            level, short, long = status
            dot_color, text_color = self.LEVELS.get(level, self.LEVELS["idle"])
            if r["status_txt"].cget("text") != short or r["status_txt"].cget("fg") != text_color:
                r["status_txt"].configure(text=short, fg=text_color)
                r["status_dot"].configure(fg=dot_color)
            r["status_tip"].text = long
            for c, w in enumerate(r["cells"]):
                w.grid(row=i, column=c, sticky="nsew")
            r["index"] = i
        if self.selection not in self.rows:
            self.selection = None
        if rows:
            self.empty.grid_forget()
        else:
            self.empty.grid(row=1, column=0, columnspan=self.ncols)
        self._paint()

    def _make_row(self, fid):
        cells, btns = [], {}
        status = {}
        for c in range(5):
            if c == 3:  # Stato: pallino colorato + testo, in un riquadro
                lab = tk.Frame(self.inner)
                status["dot"] = tk.Label(lab, text="●", font=(UI, 10), padx=0)
                status["dot"].pack(side="left", anchor="n", padx=(8, 4), pady=(3, 0))
                status["txt"] = tk.Label(lab, anchor="w", justify="left", wraplength=170, font=(UI, 9))
                status["txt"].pack(side="left", fill="x", pady=4)
                status["tip"] = Tooltip(status["txt"], "")
                parts = (lab, status["dot"], status["txt"])
            else:
                lab = tk.Label(self.inner, anchor="w" if c in (0, 1, 4) else "center", padx=8, pady=6,
                               font=(UI, 9), fg="#1a4f8b" if c == 4 else "#222")
                parts = (lab,)
            for w in parts:
                w.bind("<Button-1>", lambda e, f=fid: self.select(f), add="+")
                w.bind("<Double-1>", lambda e, f=fid: self.on_edit(f), add="+")
            cells.append(lab)
        for key, icon, fallback, tiptext, cb, fg, hover in self.actions:
            btn = tk.Label(self.inner, text=self._glyph(icon, fallback), font=self.ifont or (UI, 12),
                           fg=fg, padx=7, pady=4, cursor="hand2")
            tip = Tooltip(btn, tiptext)
            btn.bind("<Enter>", lambda e, b=btn, h=hover: b.configure(bg=h), add="+")
            btn.bind("<Leave>", lambda e: self._paint(), add="+")
            btn.bind("<Button-1>", lambda e, f=fid, cb=cb, t=tip: (t.hide(), self.select(f), cb(f)))
            cells.append(btn)
            btns[key] = (btn, tip)
        self.rows[fid] = {"cells": cells, "btns": btns, "index": 0, "status_dot": status["dot"],
                          "status_txt": status["txt"], "status_tip": status["tip"]}

    def _copy(self, fid):
        self.on_copy(fid)
        btn, tip = self.rows[fid]["btns"]["copy"]
        btn.configure(text=self._glyph(ICON_DONE, "✓"), fg="#1e7e34")
        tip.show("Copiato!")

        def back():
            if btn.winfo_exists():
                btn.configure(text=self._glyph(ICON_COPY, "❐"), fg="#1a4f8b")
                tip.hide()
                tip.text = "Copia l'indirizzo del feed negli appunti"
        btn.after(1500, back)

    def select(self, fid):
        self.selection = fid if fid in self.rows else None
        self._paint()

    def _paint(self):
        for fid, r in self.rows.items():
            bg = self.SEL if fid == self.selection else (self.ALT if r["index"] % 2 == 0 else self.BG)
            for w in r["cells"]:
                w.configure(bg=bg)
            r["status_dot"].configure(bg=bg)
            r["status_txt"].configure(bg=bg)


def mb(n):
    return f"{n / 1048576:.1f} MB"


def gb(n):
    return f"{n / 1024 ** 3:.1f} GB" if n >= 1024 ** 3 else f"{n / 1048576:.0f} MB"


class Bar(tk.Canvas):
    """Barra di avanzamento colorata con la scritta al centro."""

    def __init__(self, parent, color, width=230, **kw):
        super().__init__(parent, width=width, height=20, highlightthickness=0, **kw)
        self.color = color
        self._last = None

    def show(self, frac, text, color=None):
        state = (round(frac, 3), text, color)
        if state == self._last:
            return
        self._last = state
        self.delete("all")
        w, h = int(self["width"]), int(self["height"])
        self.create_rectangle(0, 2, w - 1, h - 2, fill="#e9ecef", outline="#cfd4da")
        if frac > 0:
            self.create_rectangle(1, 3, max(2, int((w - 2) * min(frac, 1.0))), h - 3,
                                  fill=color or self.color, outline="")
        self.create_text(w // 2, h // 2, text=text, font=(UI, 8), fill="#1b1b1b")


class TransferPanel(tk.Frame):
    """Trasferimenti in corso: download da YouTube (blu) e invio al dispositivo (verde)."""
    BLUE, GREEN, RED, ORANGE = "#7fb0f5", "#76cc86", "#f0a0a0", "#f3c76b"   # riempimento delle barre
    TXT_GREEN, TXT_RED, TXT_ORANGE = "#2e8b3e", "#c62828", "#b06f00"        # testo della colonna Stato
    HEAD = ("Puntata", "Dispositivo", "Download da YouTube", "Invio al dispositivo", "Stato")

    def __init__(self, parent, engine):
        super().__init__(parent)
        self.eng = engine
        self.rows = {}
        ttk.Label(self, text="Trasferimenti in corso", font=(UI, 10, "bold")).pack(anchor="w")
        box = tk.Frame(self, bg="#d0d0d0")
        box.pack(fill="x", pady=(4, 0))
        self.grid_ = tk.Frame(box, bg="#ffffff")
        self.grid_.pack(fill="x", padx=1, pady=1)
        head = {"bg": "#eef0f3", "fg": "#333", "anchor": "w", "padx": 8, "pady": 5, "font": (UI, 9, "bold")}
        for c, t in enumerate(self.HEAD):
            tk.Label(self.grid_, text=t, **head).grid(row=0, column=c, sticky="nsew")
        # larghezze minime: anche a tabella vuota le intestazioni restano al loro posto
        self.grid_.grid_columnconfigure(0, weight=1, minsize=300)
        for c, w in ((1, 130), (2, 242), (3, 242), (4, 180)):
            self.grid_.grid_columnconfigure(c, weight=0, minsize=w)
        self.empty = tk.Label(self.grid_, text="Nessun trasferimento in corso. Le puntate compaiono qui quando "
                                               "un'app di podcast le richiede.", bg="#ffffff", fg="#777", pady=10)
        self.empty.grid(row=1, column=0, columnspan=len(self.HEAD))

    def update_view(self):
        snap = self.eng.transfers.snapshot()
        keys = [(t["ip"], t["fid"], t["vid"]) for t in snap]
        for k in list(self.rows):
            if k not in keys:
                for w in self.rows.pop(k)["widgets"]:
                    w.destroy()
        for i, t in enumerate(snap, start=1):
            k = (t["ip"], t["fid"], t["vid"])
            r = self.rows.get(k) or self._make_row(k)
            title = t["title"] if len(t["title"]) <= 80 else t["title"][:78].rstrip() + "…"
            r["title"].configure(text=title)
            r["tip"].text = f"{t['title']}\n{t['feed']}"
            r["dev"].configure(text=t["ip"] + (f"\n{t['client']}" if t["client"] else ""))
            self._fill(r, t)
            for c, w in enumerate(r["widgets"]):
                w.grid(row=i, column=c, sticky="nsew" if c != 2 and c != 3 else "w", padx=(0, 6) if c in (2, 3) else 0)
        if snap:
            self.empty.grid_forget()
        else:
            self.empty.grid(row=1, column=0, columnspan=len(self.HEAD))

    def _make_row(self, k):
        cell = {"bg": "#ffffff", "anchor": "w", "padx": 8, "pady": 4, "font": (UI, 9), "justify": "left"}
        title = tk.Label(self.grid_, wraplength=290, **cell)
        dev = tk.Label(self.grid_, **dict(cell, fg="#555"))
        yt = Bar(self.grid_, self.BLUE, bg="#ffffff")
        up = Bar(self.grid_, self.GREEN, bg="#ffffff")
        state = tk.Label(self.grid_, **cell)
        self.rows[k] = {"title": title, "dev": dev, "yt": yt, "up": up, "state": state,
                        "tip": Tooltip(title, ""), "widgets": [title, dev, yt, up, state]}
        return self.rows[k]

    def _fill(self, r, t):
        y = t["yt"]
        if y["state"] == "errore":
            r["yt"].show(1.0, "errore", self.RED)
        elif y["state"] == "pronto":
            r["yt"].show(1.0, f"pronto · {mb(y['total'])}" if y["total"] else "pronto")
        elif y["state"] == "preparazione":
            r["yt"].show(1.0, "preparo il file audio…")
        elif y["total"]:
            frac = y["done"] / y["total"]
            txt = f"{frac:.0%} · {mb(y['done'])} di {mb(y['total'])}"
            if y["speed"]:
                txt += f" · {y['speed'] / 1048576:.1f} MB/s"
            r["yt"].show(frac, txt)
        else:
            r["yt"].show(0, "contatto YouTube…" if y["state"] == "download" else "—")

        if t["size"]:
            frac = t["pos"] / t["size"]
            txt = f"{frac:.0%} · {mb(t['pos'])} di {mb(t['size'])}"
            if t["up_speed"]:
                txt += f" · {t['up_speed'] / 1048576:.1f} MB/s"
            r["up"].show(frac, txt, self.ORANGE if t["state"] == "interrotto" else None)
        else:
            r["up"].show(0, "in attesa")

        if y["state"] == "errore":
            text, color = "Errore nel download da YouTube", self.TXT_RED
        elif t["state"] == "completato":
            text, color = "Completato", self.TXT_GREEN
        elif t["state"] == "interrotto":
            text, color = "Interrotto dal dispositivo", self.TXT_ORANGE
        elif t["state"] == "invio":
            text, color = "Invio al dispositivo", "#222"
        elif y["state"] == "download":
            text, color = "Scarico da YouTube", "#222"
        elif y["state"] == "preparazione":
            text, color = "Preparo il file audio", "#222"
        else:
            text, color = "In attesa del dispositivo", "#555"
        r["state"].configure(text=text, fg=color)


class FeedDialog(tk.Toplevel):
    def __init__(self, parent, title, url="", name="", edit=False):
        super().__init__(parent)
        self.title(title)
        self.resizable(False, False)
        self.transient(parent)
        self.result = None
        pad = {"padx": 8, "pady": 4}
        ttk.Label(self, text="Link del canale o della playlist YouTube:").grid(row=0, column=0, columnspan=2, sticky="w", **pad)
        self.url = ttk.Entry(self, width=60)
        self.url.insert(0, url)
        self.url.grid(row=1, column=0, columnspan=2, sticky="we", **pad)
        if edit:
            self.url.state(["disabled"])
        ttk.Label(self, text="Nome (vuoto = automatico):").grid(row=2, column=0, sticky="w", **pad)
        self.name = ttk.Entry(self, width=35)
        self.name.insert(0, name)
        self.name.grid(row=2, column=1, sticky="we", **pad)
        b = ttk.Frame(self)
        b.grid(row=5, column=0, columnspan=2, sticky="e", **pad)
        ttk.Button(b, text="Annulla", command=self.destroy).pack(side="right", padx=4)
        ttk.Button(b, text="OK", command=self.ok).pack(side="right")
        self.bind("<Return>", lambda e: self.ok())
        self.bind("<Escape>", lambda e: self.destroy())
        for entry in (self.url, self.name):  # Ctrl+A = seleziona tutto (su Linux Tk lo usa per «inizio riga»)
            entry.bind("<Control-a>", self._select_all)
            entry.bind("<Control-A>", self._select_all)
        first = self.name if edit else self.url
        first.focus_set()
        first.select_range(0, "end")  # così si sovrascrive scrivendo
        first.icursor("end")
        self.wait_visibility()  # su Linux grab_set fallisce se la finestra non è ancora visibile
        first.focus_force()     # la tastiera va subito al dialogo, qualunque sia il desktop
        self.grab_set()
        self.wait_window()

    @staticmethod
    def _select_all(event):
        event.widget.select_range(0, "end")
        event.widget.icursor("end")
        return "break"

    def ok(self):
        url = self.url.get().strip()
        if not url:
            messagebox.showwarning(APP_NAME, "Inserisci il link.", parent=self)
            return
        self.result = (url, self.name.get().strip())
        self.destroy()


class App:
    def __init__(self, root, engine):
        self.root, self.eng = root, engine
        self.logq = queue.Queue()
        self._dirty = True
        podcore.log = self._show_log
        engine.on_change = self._mark_dirty

        root.title(APP_NAME)
        root.geometry("1100x760")
        root.minsize(900, 600)
        try:
            ttk.Style().theme_use("vista" if WINDOWS else "clam")
        except tk.TclError:
            pass
        try:
            self._icon = tk.PhotoImage(file=os.path.join(ASSETS, "icon.png"))
            root.iconphoto(True, self._icon)
        except tk.TclError:
            pass

        top = ttk.Frame(root, padding=(10, 8))
        top.pack(fill="x")
        ttk.Label(top, text="Indirizzo del PC:", font=(UI, 10, "bold")).pack(side="left")
        self.ips = podcore.local_ips()
        self.ip_choices = [f"{ip}   ({alias})" if alias else ip for ip, alias in self.ips]
        self.ipbox = ttk.Combobox(top, values=self.ip_choices, state="readonly", width=42)
        cur = podcore.local_ip(engine.cfg)
        idx = next((i for i, (ip, _a) in enumerate(self.ips) if ip == cur), 0)
        self.ipbox.current(idx)
        self.ipbox.bind("<<ComboboxSelected>>", self.choose_ip)
        self.ipbox.pack(side="left", padx=6)
        ttk.Label(top, text="Porta:", font=(UI, 10, "bold")).pack(side="left", padx=(12, 0))
        self.port = ttk.Spinbox(top, from_=1024, to=65535, width=7)
        self.port.set(engine.cfg["port"])
        self.port.pack(side="left", padx=4)
        ttk.Button(top, text="Applica", command=self.apply_port).pack(side="left")

        self.list = FeedList(root, on_refresh=self.refresh_one, on_edit=self.edit, on_copy=self.copy,
                             on_clean=self.clean, on_remove=self.remove)
        self.list.pack(fill="both", expand=True, padx=10)

        bar = ttk.Frame(root, padding=(10, 6))
        bar.pack(fill="x")
        ttk.Button(bar, text="Aggiungi…", command=self.add).pack(side="left", padx=(0, 6))
        b = ttk.Button(bar, text="Aggiorna tutti", command=self.refresh_all)
        b.pack(side="left", padx=(0, 6))
        Tooltip(b, "Cerca subito nuove puntate in tutti i feed")

        opt = ttk.Frame(root, padding=(10, 0))
        opt.pack(fill="x")
        ttk.Label(opt, text="Controlla nuove puntate ogni").pack(side="left")
        self.every = ttk.Spinbox(opt, from_=5, to=1440, width=5, command=self.save_every)
        self.every.set(engine.cfg["refresh_minutes"])
        self.every.bind("<FocusOut>", lambda e: self.save_every())
        self.every.pack(side="left", padx=4)
        ttk.Label(opt, text="minuti").pack(side="left")
        self.autostart = tk.BooleanVar(value=os.path.exists(STARTUP_FILE))
        ttk.Checkbutton(opt, text="Avvia con Windows" if WINDOWS else "Avvia all'accesso", variable=self.autostart,
                        command=self.toggle_autostart).pack(side="left", padx=20)
        b = ttk.Button(opt, text="Aggiorna componente YouTube", command=self.update_ytdlp)
        b.pack(side="right")
        Tooltip(b, "Scarica l'ultima versione di yt-dlp, il componente che legge i video da YouTube.\n"
                   "YouTube cambia spesso: se le puntate smettono di scaricarsi, premi qui e riavvia il programma.")

        folder = ttk.Frame(root, padding=(10, 6, 10, 0))
        folder.pack(fill="x")
        ttk.Label(folder, text="Cartella delle puntate:").pack(side="left")
        self.folder_lbl = ttk.Label(folder, foreground="#1a4f8b")
        self.folder_lbl.pack(side="left", padx=6)
        b = ttk.Button(folder, text="Cambia…", command=self.change_folder)
        b.pack(side="left")
        Tooltip(b, "Scegli un'altra cartella (anche su un altro disco): le puntate già scaricate vengono spostate lì")
        ttk.Button(folder, text="Apri", command=self.open_folder).pack(side="left", padx=6)
        self.space_lbl = ttk.Label(folder, foreground="#444")
        self.space_lbl.pack(side="right")
        self._space_at = 0

        self.transfers = TransferPanel(root, engine)
        self.transfers.pack(fill="x", padx=10, pady=(12, 0))

        ttk.Label(root, text="Registro", font=(UI, 10, "bold")).pack(anchor="w", padx=10, pady=(10, 0))
        self.logbox = tk.Text(root, height=8, state="disabled", font=(MONO, 9), bg="#f6f6f6", relief="flat")
        self.logbox.pack(fill="both", expand=True, padx=10, pady=(4, 0))
        self.status = ttk.Label(root, padding=(10, 4), foreground="#444")
        self.status.pack(fill="x")

        if not podcore.NODE:
            self._log("ATTENZIONE: motore JavaScript (node o deno) non trovato: YouTube potrebbe rifiutare i download.")
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.tick()

    # --- helpers
    def _show_log(self, msg):
        self.logq.put(time.strftime("%H:%M:%S ") + msg)

    def _log(self, msg):
        podcore._log(msg)

    def _mark_dirty(self):
        self._dirty = True

    def tick(self):
        while not self.logq.empty():
            line = self.logq.get()
            self.logbox.configure(state="normal")
            self.logbox.insert("end", line + "\n")
            if int(self.logbox.index("end").split(".")[0]) > 500:
                self.logbox.delete("1.0", "100.0")
            self.logbox.see("end")
            self.logbox.configure(state="disabled")
        self._dirty = False
        self.refresh_view()  # sempre: stato dei feed e trasferimenti cambiano anche da soli
        self.transfers.update_view()
        self.root.after(400, self.tick)

    def refresh_view(self):
        rows = []
        for f in self.eng.feeds():
            st = self.eng.store(f["id"])
            rows.append((f["id"], f.get("name") or st.data["title"] or "(in lettura…)",
                         "Playlist" if "list=" in f["url"] else "Canale",
                         len(st.data["episodes"]), self.eng.feed_status(f["id"]), self.eng.feed_url(f["id"])))
        self.list.set_rows(rows)
        self.status.configure(text=self.eng.status)
        if time.time() - self._space_at > 2:  # spazio su disco: ogni 2 secondi basta
            self._space_at = time.time()
            self.folder_lbl.configure(text=podcore.AUDIO)
            try:
                used, free = self.eng.disk_info()
                n = self.eng.downloaded_stats()[0]
                self.space_lbl.configure(text=f"{n} puntate pronte · {gb(used)} usati · {gb(free)} liberi su questo disco")
            except OSError:
                self.space_lbl.configure(text="")

    # --- actions
    def add(self):
        d = FeedDialog(self.root, "Aggiungi canale o playlist")
        if not d.result:
            return
        self._log(f"Controllo il link {d.result[0]}…")
        self.root.configure(cursor="watch")

        def work():
            try:
                res = self.eng.prepare_feed(*d.result)
            except Exception as e:  # noqa: BLE001
                res = e
            self.root.after(0, lambda: self._finish_add(res))
        threading.Thread(target=work, daemon=True).start()

    def _finish_add(self, res):
        self.root.configure(cursor="")
        if isinstance(res, Exception):
            messagebox.showwarning(APP_NAME, str(res))
            return
        if res["duplicate"]:
            messagebox.showinfo(APP_NAME, f"Esiste già un feed chiamato «{res['name']}».\n\n"
                                          f"Lo aggiungo comunque, con un indirizzo diverso:\n"
                                          f"{self.eng.feed_url(res['id'])}")
        try:
            fid = self.eng.add_feed(res)
        except ValueError as e:
            messagebox.showwarning(APP_NAME, str(e))
            return
        self._log(f"Aggiunto «{res['name']}» - lettura puntate in corso…")
        self.refresh_view()
        self.list.select(fid)

    def apply_port(self):
        try:
            port = int(self.port.get())
            if not 1024 <= port <= 65535:
                raise ValueError
        except ValueError:
            messagebox.showwarning(APP_NAME, "La porta deve essere un numero tra 1024 e 65535.")
            return
        if port == self.eng.cfg["port"]:
            return
        try:
            self.eng.change_port(port)
        except OSError:
            messagebox.showwarning(APP_NAME, f"La porta {port} è già usata da un altro programma.")
            self.port.set(self.eng.cfg["port"])
            return
        messagebox.showinfo(APP_NAME, f"Ora il programma usa la porta {port}.\n\n"
                                      "Gli indirizzi dei feed sono cambiati: se li avevi aggiunti alla tua app di podcast, "
                                      "reinseriscili con il nuovo indirizzo.\n"
                                      "Se hai aggiunto una regola nel firewall per la vecchia porta, va aggiornata.")
        self.refresh_view()

    def edit(self, fid):
        f = self.eng.feed(fid)
        d = FeedDialog(self.root, "Modifica", f["url"], f.get("name", ""), edit=True)
        if d.result:
            with podcore._cfg_lock:
                for ff in self.eng.cfg["feeds"]:
                    if ff["id"] == fid:
                        ff["name"] = d.result[1]
                podcore.save_config(self.eng.cfg)
            self.refresh_view()

    def refresh_one(self, fid):
        name = self.eng.feed(fid).get("name") or fid
        self._log(f"Cerco nuove puntate di «{name}»…")
        self.eng.refresh_feed_async(fid)

    def refresh_all(self):
        self._log("Cerco nuove puntate in tutti i feed…")
        self.eng.refresh_now()

    def clean(self, fid):
        name = self.eng.feed(fid).get("name") or fid
        n, size = self.eng.downloaded_stats(fid)
        if not n:
            messagebox.showinfo(APP_NAME, f"Per «{name}» non ci sono puntate scaricate su questo computer.")
            return
        if not messagebox.askyesno(APP_NAME, f"Cancellare le {n} puntate scaricate di «{name}» ({gb(size)})?\n\n"
                                              "Restano nel feed: se il telefono ne chiede una, viene scaricata al momento.\n"
                                              "Da ora vengono scaricate in anticipo solo le puntate nuove."):
            return
        n, size = self.eng.delete_downloads(fid)
        self._log(f"[{name}] cancellate {n} puntate scaricate ({gb(size)} liberati)")
        self._space_at = 0
        self.refresh_view()

    def change_folder(self):
        new = filedialog.askdirectory(title="Cartella delle puntate", initialdir=podcore.AUDIO, mustexist=False)
        if not new:
            return
        try:
            self.eng.set_audio_dir(new)
        except ValueError as e:
            messagebox.showwarning(APP_NAME, str(e))
            return
        self._space_at = 0

    def open_folder(self):
        os.makedirs(podcore.AUDIO, exist_ok=True)
        if WINDOWS:
            os.startfile(podcore.AUDIO)  # noqa: S606
        else:
            env = dict(os.environ)
            if "LD_LIBRARY_PATH_ORIG" in env:  # versione portable: senza le sue librerie interne
                env["LD_LIBRARY_PATH"] = env.pop("LD_LIBRARY_PATH_ORIG")
            elif podcore.FROZEN:
                env.pop("LD_LIBRARY_PATH", None)
            subprocess.Popen(["xdg-open", podcore.AUDIO], env=env, start_new_session=True,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def remove(self, fid):
        name = self.eng.feed(fid).get("name") or fid
        if not messagebox.askyesno(APP_NAME, f"Rimuovere «{name}»?\nVengono cancellate anche le sue puntate scaricate.\n"
                                              "Se lo avevi aggiunto alla tua app di podcast, smetterà di aggiornarsi."):
            return
        self.eng.remove_feed(fid, delete_files=True)
        self.refresh_view()

    def copy(self, fid):
        self.root.clipboard_clear()
        self.root.clipboard_append(self.eng.feed_url(fid))
        self._log("Indirizzo copiato: " + self.eng.feed_url(fid))

    def choose_ip(self, _event=None):
        ip = self.ips[self.ipbox.current()][0]
        self.eng.set_option("host", ip)
        self._log(f"Indirizzo impostato: {ip}. Se avevi già aggiunto il feed alla tua app di podcast, reinseriscilo con il nuovo indirizzo.")
        self.refresh_view()

    def save_every(self):
        try:
            v = max(5, int(self.every.get()))
        except ValueError:
            return
        if v != self.eng.cfg["refresh_minutes"]:
            self.eng.set_option("refresh_minutes", v)

    def toggle_autostart(self):
        if not WINDOWS:
            if self.autostart.get():
                write_desktop_file(STARTUP_FILE, desktop_entry(minimized=True))
                self._log("Avvio automatico all'accesso attivato")
            else:
                try:
                    os.remove(STARTUP_FILE)
                except OSError:
                    pass
                self._log("Avvio automatico all'accesso disattivato")
            return
        if self.autostart.get():
            if podcore.FROZEN:
                cmd = f'""{sys.executable}"" --minimized'
            else:
                pyw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
                cmd = f'""{pyw}"" ""{os.path.abspath(__file__)}"" --minimized'
            with open(STARTUP_FILE, "w", encoding="utf-8") as f:
                f.write(f'CreateObject("WScript.Shell").Run "{cmd}", 7, False\n')
            self._log("Avvio automatico con Windows attivato")
        else:
            try:
                os.remove(STARTUP_FILE)
            except OSError:
                pass
            self._log("Avvio automatico con Windows disattivato")

    def update_ytdlp(self):
        def run():
            self._log("Aggiornamento yt-dlp in corso…")
            if podcore.FROZEN:
                try:
                    self._log("Installato: " + podcore.update_ytdlp_portable() + ". Riavvia il programma per usarlo.")
                except Exception as e:  # noqa: BLE001
                    self._log(f"Aggiornamento fallito: {e}")
                return
            py = os.path.join(os.path.dirname(sys.executable), "python.exe") if WINDOWS else sys.executable
            r = subprocess.run([py, "-m", "pip", "install", "-U", "yt-dlp[default]"], capture_output=True,
                               text=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            self._log("yt-dlp aggiornato: riavvia il programma per usarlo." if r.returncode == 0
                      else "Aggiornamento fallito: " + r.stderr[-300:])
        threading.Thread(target=run, daemon=True).start()

    def on_close(self):
        if messagebox.askokcancel(APP_NAME, "Chiudendo il programma i feed non saranno raggiungibili finché non lo riapri.\n"
                                            "L'elenco delle puntate resta salvato.\n\nChiudere?"):
            self.eng.stop()
            self.root.destroy()


def main():
    if not WINDOWS and podcore.FROZEN:
        try:  # voce «Gerard Podcast Sync» nel menu delle applicazioni (aggiornata se la cartella si sposta)
            entry = desktop_entry()
            if not os.path.exists(MENU_FILE) or open(MENU_FILE, encoding="utf-8").read() != entry:
                write_desktop_file(MENU_FILE, entry)
        except OSError:
            pass
    root = tk.Tk(className="gerard-podsync")
    engine = podcore.Engine()
    app = App(root, engine)
    while True:
        try:
            engine.start()
            break
        except OSError:
            root.withdraw()
            port = simpledialog.askinteger(
                APP_NAME, f"La porta {engine.cfg['port']} è già in uso: forse il programma è già aperto\n"
                          "(controlla la barra delle applicazioni).\n\nPer usare un'altra porta scrivila qui, "
                          "altrimenti premi Annulla:", minvalue=1024, maxvalue=65535)
            if not port:
                root.destroy()
                return
            engine.set_option("port", port)
            app.port.set(port)
            root.deiconify()
    if "--minimized" in sys.argv:
        root.iconify()
    root.mainloop()


if __name__ == "__main__":
    main()
