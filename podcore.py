"""Motore: legge canali/playlist YouTube, scarica l'audio e serve i feed RSS."""
import collections
import hashlib
import html
import importlib.machinery
import json
import os
import re
import secrets
import shutil
import socket
import sys
import threading
import time
import unicodedata
import urllib.parse
from email.utils import formatdate
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

FROZEN = getattr(sys, "frozen", False)
BASE = os.path.dirname(sys.executable if FROZEN else os.path.abspath(__file__))
BIN = os.path.join(BASE, "bin")  # node.exe nella versione portable
LIB = os.path.join(BASE, "lib")  # yt-dlp aggiornabile nella versione portable


class _LibFinder:
    """Nella versione portable carica yt-dlp dalla cartella lib/ (aggiornabile) invece che dall'exe."""
    PKGS = ("yt_dlp", "yt_dlp_ejs")

    @classmethod
    def find_spec(cls, name, path=None, target=None):
        if name.split(".")[0] not in cls.PKGS or not os.path.isdir(os.path.join(LIB, name.split(".")[0])):
            return None
        return importlib.machinery.PathFinder.find_spec(name, path if "." in name else [LIB])


if FROZEN:
    sys.meta_path.insert(0, _LibFinder)

import av  # noqa: E402
import yt_dlp  # noqa: E402

DATA = os.environ.get("GPS_DATA_DIR") or os.path.join(BASE, "data")
DEFAULT_AUDIO = os.path.join(DATA, "puntate")  # cartella predefinita delle puntate scaricate
AUDIO = DEFAULT_AUDIO                           # quella in uso (si può cambiare dalla finestra)
OLD_CACHE = os.path.join(DATA, "audio")         # cache temporanea delle versioni precedenti
META = os.path.join(DATA, "feeds")
CONFIG = os.path.join(DATA, "config.json")

DEFAULT_CONFIG = {"port": 8765, "refresh_minutes": 60, "feeds": []}
MIN_FREE_BYTES = 2 * 1024 ** 3   # sotto i 2 GB liberi il download in anticipo si ferma
RETRY_FAILED = 6 * 3600          # una puntata che non si scarica viene riprovata dopo 6 ore
SKIP_AVAILABILITY = {"subscriber_only", "premium_only", "needs_auth"}


LOG_LINES = collections.deque(maxlen=500)  # ultime righe del registro


def log(msg):  # la finestra la sostituisce con la sua
    if sys.stdout:
        print(msg, flush=True)


def _log(msg):
    LOG_LINES.append((time.time(), msg))
    log(msg)


# ---------------------------------------------------------------- utilità

def find_js_runtime():
    """Motore JavaScript per yt-dlp (serve a superare le protezioni di YouTube): (nome, percorso)."""
    for name, exe in (("node", "node.exe"), ("deno", "deno")):  # versioni portable Windows / Linux
        local = os.path.join(BIN, exe)
        if os.path.isfile(local):
            return name, local
    pydir = os.path.dirname(sys.executable)                   # deno installato con pip nello stesso venv
    for name in ("deno", "deno.exe"):
        if os.path.exists(os.path.join(pydir, name)):
            return "deno", os.path.join(pydir, name)
    try:
        import deno  # pacchetto PyPI «deno»
        return "deno", deno.find_deno_bin()
    except Exception:  # noqa: BLE001
        pass
    if shutil.which("node"):
        return "node", shutil.which("node")
    if shutil.which("deno"):
        return "deno", shutil.which("deno")
    return None, None


JS_NAME, JS_PATH = find_js_runtime()
NODE = JS_PATH  # compatibilità con la finestra Windows


def ydl_opts(**extra):
    opts = {
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "fixup": "never",
        "http_headers": {"Accept-Language": "it-IT,it;q=0.9"},
        "js_runtimes": {JS_NAME: {"path": JS_PATH}} if JS_NAME else {"deno": {}},
    }
    opts.update(extra)
    return opts


def remux_m4a(src, dst):
    """Trasforma l'm4a 'DASH' di YouTube in un m4a normale, leggibile da tutti i player (anche iOS)."""
    with av.open(src) as inp, av.open(dst, "w", format="ipod", options={"movflags": "faststart"}) as out:
        s = inp.streams.audio[0]
        o = out.add_stream_from_template(s)
        for pkt in inp.demux(s):
            if pkt.dts is None:
                continue
            pkt.stream = o
            out.mux(pkt)


def update_ytdlp_portable():
    """Versione portable: scarica da PyPI l'ultima yt-dlp (e yt-dlp-ejs) nella cartella lib/."""
    import io
    import urllib.request
    import zipfile
    versions = []
    for pkg, top in (("yt-dlp", "yt_dlp"), ("yt-dlp-ejs", "yt_dlp_ejs")):
        with urllib.request.urlopen(f"https://pypi.org/pypi/{pkg}/json", timeout=30) as r:
            meta = json.load(r)
        wheel = next(u for u in meta["urls"] if u["packagetype"] == "bdist_wheel")
        with urllib.request.urlopen(wheel["url"], timeout=120) as r:
            data = r.read()
        if hashlib.sha256(data).hexdigest() != wheel["digests"]["sha256"]:
            raise RuntimeError(f"{pkg}: verifica dell'integrità fallita")
        staging = os.path.join(LIB, top + ".new")
        shutil.rmtree(staging, ignore_errors=True)
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            for n in z.namelist():
                if n.startswith(top + "/"):
                    z.extract(n, staging)
        dest = os.path.join(LIB, top)
        shutil.rmtree(dest, ignore_errors=True)
        os.replace(os.path.join(staging, top), dest)
        shutil.rmtree(staging, ignore_errors=True)
        versions.append(f"{pkg} {meta['info']['version']}")
    return ", ".join(versions)


def slugify(text):
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40] or "feed"


def fetch_title(url):
    """Nome del canale o della playlist (lettura veloce, solo la prima voce)."""
    with yt_dlp.YoutubeDL(ydl_opts(extract_flat="in_playlist", playlistend=1)) as ydl:
        info = ydl.extract_info(normalize_url(url), download=False)
    if "list=" in normalize_url(url):
        return info.get("title") or ""
    return re.sub(r"\s*-\s*Videos$", "", info.get("channel") or info.get("uploader") or info.get("title") or "")


def local_ips():
    """Indirizzi IPv4 del PC, schede reali (Wi-Fi/Ethernet) prima di quelle virtuali."""
    found = []
    try:
        import subprocess
        if os.name == "nt":
            out = subprocess.run(
                ["powershell", "-NoProfile", "-Command",
                 "Get-NetIPAddress -AddressFamily IPv4 | ForEach-Object { $_.InterfaceAlias + '|' + $_.IPAddress }"],
                capture_output=True, text=True, timeout=15,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
            pairs = [line.strip().rpartition("|")[::2] for line in out.splitlines()]
        else:  # Linux: «2: eth0    inet 192.168.1.5/24 brd ...»
            out = subprocess.run(["ip", "-4", "-o", "addr", "show"], capture_output=True, text=True, timeout=15).stdout
            pairs = [(m.group(1), m.group(2)) for m in re.finditer(r"^\d+:\s+(\S+)\s+inet\s+([\d.]+)", out, re.M)]
        virtual_re = (r"vEthernet|Virtual|VMware|VirtualBox|WSL|Hyper-V|Bluetooth|"
                      r"^docker|^br-|^veth|^virbr|^lxc|^cni|^flannel|^podman|"
                      r"Tailscale|^tun|^tap|^wg|^zt|^ppp")  # VPN: il telefono sul Wi-Fi non le vede
        for alias, ip in pairs:
            if ip and not ip.startswith(("127.", "169.254.")):
                virtual = re.search(virtual_re, alias, re.I)
                found.append((1 if virtual else 0, 0 if re.search(r"Wi-?Fi|WLAN|^wl", alias, re.I) else 1, ip, alias))
    except Exception:  # noqa: BLE001
        pass
    found.sort()
    ips = [(ip, alias) for *_, ip, alias in found]
    if not ips:
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(("10.255.255.255", 1))
            ips = [(s.getsockname()[0], "")]
            s.close()
        except OSError:
            ips = [("127.0.0.1", "")]
    return ips


_IPS = None


def local_ips_cached():
    global _IPS
    if _IPS is None:
        _IPS = local_ips()
    return _IPS


def local_ip(cfg=None):
    global _IPS
    if cfg and cfg.get("host"):
        return cfg["host"]
    if _IPS is None:
        _IPS = local_ips()
    return _IPS[0][0]


def normalize_url(url):
    url = url.strip()
    if "list=" in url:
        q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        return "https://www.youtube.com/playlist?list=" + q["list"][0]
    m = re.match(r"(https?://(?:www\.|m\.)?youtube\.com/(?:@[^/?#]+|channel/[^/?#]+|c/[^/?#]+|user/[^/?#]+))", url)
    if m:
        return m.group(1).replace("m.youtube", "www.youtube") + "/videos"
    if url.startswith("@"):
        return "https://www.youtube.com/" + url + "/videos"
    return url


def make_id(name, taken=()):
    """Indirizzo leggibile dal nome; se è già usato aggiunge una parte casuale. Ritorna (id, era_doppio)."""
    base = slugify(name)
    if base not in taken:
        return base, False
    while True:
        fid = f"{base}-{secrets.token_hex(2)}"
        if fid not in taken:
            return fid, True


# ---------------------------------------------------------------- config / dati

_cfg_lock = threading.RLock()


def load_config():
    os.makedirs(DATA, exist_ok=True)
    if os.path.exists(CONFIG):
        with open(CONFIG, encoding="utf-8") as f:
            cfg = json.load(f)
        for k, v in DEFAULT_CONFIG.items():
            cfg.setdefault(k, v)
        return cfg
    save_config(dict(DEFAULT_CONFIG))
    return dict(DEFAULT_CONFIG)


def save_config(cfg):
    _atomic_json(CONFIG, cfg)


def _atomic_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


class FeedStore:
    """Metadati di un feed salvati su disco (data/feeds/<id>.json)."""

    def __init__(self, fid):
        self.fid = fid
        self.path = os.path.join(META, fid + ".json")
        self.lock = threading.RLock()
        self.data = {"title": "", "description": "", "image": "", "link": "",
                     "episodes": {}, "skipped": {}, "order": [], "last_refresh": 0}
        if os.path.exists(self.path):
            with open(self.path, encoding="utf-8") as f:
                self.data.update(json.load(f))

    def save(self):
        with self.lock:
            _atomic_json(self.path, self.data)

    def audio_path(self, vid):
        return os.path.join(AUDIO, self.fid, vid + ".m4a")

    def has_audio(self, vid):
        return os.path.exists(self.audio_path(vid))

    def sorted_episodes(self):
        with self.lock:
            eps = list(self.data["episodes"].values())
        return sorted(eps, key=lambda e: e.get("timestamp") or 0, reverse=True)

    def downloaded_count(self):
        return sum(1 for v in list(self.data["episodes"]) if self.has_audio(v))


class Transfers:
    """Avanzamento dei trasferimenti in corso, letto dalla finestra.

    Per ogni puntata: il download da YouTube (condiviso se più dispositivi chiedono la stessa puntata).
    Per ogni coppia dispositivo + puntata: l'invio al dispositivo.
    """
    KEEP_DONE = 20      # secondi in cui una riga completata resta visibile
    KEEP_IDLE = 120     # secondi senza attività dopo cui una riga sparisce comunque

    def __init__(self):
        self.lock = threading.Lock()
        self.yt = {}     # (fid, vid) -> {"done", "total", "speed", "state"}
        self.rows = {}   # (ip, fid, vid) -> dict

    def yt_update(self, fid, vid, **kw):
        with self.lock:
            self.yt.setdefault((fid, vid), {"done": 0, "total": 0, "speed": 0.0, "state": "download"}).update(kw)
            for (ip, f, v), r in self.rows.items():
                if (f, v) == (fid, vid):
                    r["last"] = time.time()

    def begin(self, ip, fid, vid, title, feed, client):
        with self.lock:
            r = self.rows.get((ip, fid, vid))
            if r is None:
                r = self.rows[(ip, fid, vid)] = {
                    "ip": ip, "fid": fid, "vid": vid, "title": title, "feed": feed, "client": client,
                    "pos": 0, "size": 0, "state": "attesa", "samples": [], "last": time.time(), "ended": None}
            r.update(last=time.time(), ended=None, client=client or r["client"])
            if r["state"] in ("completato", "interrotto"):
                r.update(state="attesa", pos=0, samples=[])
            return r

    def sending(self, r, pos, size):
        now = time.time()
        with self.lock:
            r.update(pos=max(r["pos"], pos), size=size, state="invio", last=now)
            r["samples"].append((now, r["pos"]))
            r["samples"] = [s for s in r["samples"] if now - s[0] <= 4]

    def finished(self, r, ok):
        with self.lock:
            if r["size"] and r["pos"] >= r["size"]:
                r["state"] = "completato"
            elif not ok:
                r["state"] = "interrotto"
            else:
                r["state"] = "attesa"  # il dispositivo ha chiesto solo un pezzo: probabilmente ne chiederà altri
            r["last"] = time.time()
            if r["state"] in ("completato", "interrotto"):
                r["ended"] = time.time()

    def snapshot(self):
        """Copia delle righe da mostrare (e pulizia di quelle vecchie)."""
        now = time.time()
        out = []
        with self.lock:
            for key, r in list(self.rows.items()):
                if (r["ended"] and now - r["ended"] > self.KEEP_DONE) or now - r["last"] > self.KEEP_IDLE:
                    del self.rows[key]
                    continue
                s = r["samples"]
                speed = (s[-1][1] - s[0][1]) / (s[-1][0] - s[0][0]) if len(s) > 1 and s[-1][0] > s[0][0] else 0.0
                if r["state"] != "invio":
                    speed = 0.0
                yt = dict(self.yt.get((r["fid"], r["vid"]), {"done": 0, "total": 0, "speed": 0.0, "state": "attesa"}))
                out.append({**{k: v for k, v in r.items() if k != "samples"}, "up_speed": speed, "yt": yt})
            used = {(r["fid"], r["vid"]) for r in self.rows.values()}
            for k in [k for k in self.yt if k not in used and self.yt[k]["state"] != "download"]:
                del self.yt[k]
        return out


# ---------------------------------------------------------------- engine

class Engine:
    def __init__(self):
        self.cfg = load_config()
        self.stores = {}
        self._dl_locks = {}
        self._dl_guard = threading.Lock()
        self._busy = threading.Lock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self.on_change = lambda: None
        self.server = None
        self.status = "In attesa"
        self.transfers = Transfers()
        self.feed_state = {}     # fid -> {"state": idle|queued|checking|error, "text", "error"}
        self.next_check = None   # quando partirà il prossimo controllo automatico
        # download in anticipo delle puntate
        self.prefetch = None     # {"fid", "vid", "title", "pos", "total"} mentre scarica
        self.prefetch_note = ""  # motivo per cui è in pausa (es. disco pieno)
        self.moving = ""         # testo mostrato mentre sposta le puntate in un'altra cartella
        self._pf_wake = threading.Event()
        self._pf_failed = {}     # (fid, vid) -> quando è fallito l'ultimo tentativo
        self._dir_cond = threading.Condition()  # niente download mentre si cambia cartella
        self._active_dl = 0
        self._moving_files = False
        global AUDIO
        AUDIO = self.cfg.get("episodes_dir") or DEFAULT_AUDIO

    # --- feed management
    def store(self, fid):
        if fid not in self.stores:
            self.stores[fid] = FeedStore(fid)
        return self.stores[fid]

    def feeds(self):
        with _cfg_lock:
            return list(self.cfg["feeds"])

    def feed(self, fid):
        for f in self.feeds():
            if f["id"] == fid:
                return f
        return None

    def prepare_feed(self, url, name=""):
        """Controlla il link e prepara l'indirizzo del feed (può richiedere qualche secondo).
        Ritorna {url, name, id, duplicate}: duplicate = esiste già un feed con lo stesso nome."""
        url = normalize_url(url)
        if any(f["url"] == url for f in self.feeds()):
            raise ValueError("Questo canale/playlist è già presente.")
        name = name.strip()
        if not name:
            try:
                name = fetch_title(url)
            except yt_dlp.utils.DownloadError as ex:
                raise ValueError(f"Link non valido o non raggiungibile:\n{str(ex)[:200]}") from ex
        taken = {f["id"] for f in self.feeds()}
        fid, duplicate = make_id(name or url, taken)
        return {"url": url, "name": name, "id": fid, "duplicate": duplicate}

    def add_feed(self, prepared):
        with _cfg_lock:
            if any(f["id"] == prepared["id"] for f in self.cfg["feeds"]):
                raise ValueError("Indirizzo del feed già usato.")
            self.cfg["feeds"].append({"id": prepared["id"], "url": prepared["url"], "name": prepared["name"],
                                      "keep_from": 0})  # 0 = scarica in anticipo tutte le puntate
            save_config(self.cfg)
        self.refresh_now()
        return prepared["id"]

    def change_port(self, port):
        """Riavvia il server su un'altra porta; se la porta è occupata torna alla precedente."""
        old = int(self.cfg["port"])
        if port == old:
            return
        self._stop_server()
        try:
            self._start_server(port)
        except OSError:
            self._start_server(old)
            raise
        self.set_option("port", port)
        _log(f"Server spostato sulla porta {port}. Se avevi aggiunto i feed alla tua app di podcast, reinseriscili con il nuovo indirizzo.")

    def remove_feed(self, fid, delete_files=False):
        with _cfg_lock:
            self.cfg["feeds"] = [f for f in self.cfg["feeds"] if f["id"] != fid]
            save_config(self.cfg)
        self.stores.pop(fid, None)
        if delete_files:
            shutil.rmtree(os.path.join(AUDIO, fid), ignore_errors=True)
            try:
                os.remove(os.path.join(META, fid + ".json"))
            except OSError:
                pass

    def set_option(self, key, value):
        with _cfg_lock:
            self.cfg[key] = value
            save_config(self.cfg)

    def rename_feed(self, fid, name):
        """Cambia il nome mostrato; l'indirizzo del feed resta lo stesso."""
        with _cfg_lock:
            for f in self.cfg["feeds"]:
                if f["id"] == fid:
                    f["name"] = name.strip()
            save_config(self.cfg)
        self.on_change()

    def update_ytdlp(self):
        """Aggiorna yt-dlp (serve riavviare il programma per usarlo). Ritorna il messaggio per l'utente."""
        if FROZEN:
            return "Installato: " + update_ytdlp_portable() + ". Riavvia il programma per usarlo."
        import subprocess
        r = subprocess.run([sys.executable, "-m", "pip", "install", "-U", "yt-dlp[default]"], capture_output=True,
                           text=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if r.returncode != 0:
            raise RuntimeError(r.stderr[-300:] or "pip non riuscito")
        return "Componente YouTube aggiornato: riavvia il programma per usarlo."

    def feed_url(self, fid, host=None):
        host = host or f"{local_ip(self.cfg)}:{self.cfg['port']}"
        return f"http://{host}/feed/{fid}.xml"

    # --- refresh
    def refresh_now(self):
        self._wake.set()

    def refresh_feed_async(self, fid):
        """Aggiorna un solo feed in background (aspetta se è in corso un altro aggiornamento)."""
        self._set_state(fid, "queued", "In coda per il controllo")

        def run():
            with self._busy:
                f = self.feed(fid)
                if not f:
                    return
                if self._refresh_guarded(f):
                    n = len(self.store(fid).data["episodes"])
                    _log(f"[{f.get('name') or fid}] aggiornato: {n} puntate")
                self.status = "Aggiornato alle " + time.strftime("%H:%M")
                self.on_change()
        threading.Thread(target=run, daemon=True).start()

    def _scheduler(self):
        while not self._stop.is_set():
            try:
                self.refresh_all()
            except Exception as e:  # noqa: BLE001
                _log(f"Errore aggiornamento: {e}")
            wait = max(5, self.cfg.get("refresh_minutes", 60)) * 60
            self.next_check = time.time() + wait
            self.on_change()
            self._wake.wait(timeout=wait)
            self._wake.clear()

    def refresh_all(self):
        self.next_check = None
        for f in self.feeds():
            self._set_state(f["id"], "queued", "In coda per il controllo")
        with self._busy:
            for f in self.feeds():
                if self._stop.is_set():
                    return
                self._refresh_guarded(f)
            self.status = "Aggiornato alle " + time.strftime("%H:%M")
            self.on_change()

    # --- stato di ciascun feed (mostrato nella lista)
    def _set_state(self, fid, state, text="", error=""):
        self.feed_state[fid] = {"state": state, "text": text, "error": error}
        self.on_change()

    def _refresh_guarded(self, f):
        try:
            self.refresh_feed(f)
            self._set_state(f["id"], "idle")
            return True
        except Exception as e:  # noqa: BLE001
            msg = str(e).replace("ERROR: ", "").strip()
            _log(f"[{f.get('name') or f['id']}] errore: {msg}")
            self._set_state(f["id"], "error", error=msg)
            return False

    def feed_status(self, fid):
        """(livello, testo breve, testo lungo) per la colonna Stato.
        livello: busy | send | error | idle | off"""
        st = self.store(fid)
        active = [t for t in self.transfers.snapshot() if t["fid"] == fid]
        last = st.data.get("last_refresh")
        when = lambda ts: time.strftime("%H:%M", time.localtime(ts)) if ts else "mai"  # noqa: E731
        info = f"Ultimo controllo: {when(last)}"
        if self.next_check:
            info += f"\nProssimo controllo: {when(self.next_check)}"
        sending = [t for t in active if t["state"] == "invio"]
        fetching = [t for t in active if t["yt"]["state"] in ("download", "preparazione")]
        fs = self.feed_state.get(fid, {"state": "idle"})
        if fetching:
            return "busy", "Scarico da YouTube", info
        if sending:
            n = len({t["ip"] for t in sending})
            return "send", f"Invio a {n} dispositiv{'o' if n == 1 else 'i'}", info
        if fs["state"] in ("checking", "queued"):
            return "busy", fs["text"], info
        if fs["state"] == "error":
            return "error", "Errore nel controllo\n(dettagli: passa qui sopra)", f"{fs['error'][:300]}\n\n{info}"
        if not st.data["episodes"] and not last:
            return "busy", "In attesa del primo controllo", info
        ready, size = self.downloaded_stats(fid)
        info += f"\nPuntate pronte su questo computer: {ready} ({size / 1024 ** 3:.1f} GB)\nCartella: {AUDIO}"
        if self.moving:
            return "busy", self.moving, info
        pf = self.prefetch
        if pf and pf["fid"] == fid:
            yt = self.transfers.yt.get((fid, pf["vid"]), {})
            pct = f" · {yt['done'] / yt['total']:.0%}" if yt.get("total") else ""
            return "busy", f"Scarico le puntate ({pf['pos']} di {pf['total']}){pct}", f"In corso: {pf['title']}\n\n{info}"
        todo = len(self.prefetch_todo(fid))
        if todo and self.prefetch_note:
            return "error", self.prefetch_note, info
        if todo:
            return "busy", f"In coda: {todo} puntate da scaricare", info
        nxt = f", prossimo controllo {when(self.next_check)}" if self.next_check else ""
        return "idle", f"In ascolto\n{ready} pronte{nxt}", info

    def refresh_feed(self, f):
        st = self.store(f["id"])
        label = f.get("name") or st.data["title"] or f["url"]
        self.status = f"Controllo {label}…"
        self._set_state(f["id"], "checking", "Controllo nuove puntate…")
        with yt_dlp.YoutubeDL(ydl_opts(extract_flat="in_playlist")) as ydl:
            info = ydl.extract_info(f["url"], download=False)
        entries = [e for e in (info.get("entries") or []) if e and e.get("id")]
        if "list=" in f["url"]:
            title = info.get("title") or label
        else:
            title = info.get("channel") or info.get("uploader") or info.get("title") or label
            title = re.sub(r"\s*-\s*Videos$", "", title)
        thumbs = [t for t in (info.get("thumbnails") or []) if t.get("url")]
        square = [t for t in thumbs if t.get("width") and t.get("width") == t.get("height")]
        with st.lock:
            st.data["title"] = title
            st.data["description"] = info.get("description") or f"Audio di {title} da YouTube"
            st.data["link"] = info.get("webpage_url") or f["url"]
            if square or thumbs:
                st.data["image"] = max(square or thumbs, key=lambda t: t.get("width") or 0)["url"]
            st.data["order"] = [e["id"] for e in entries]
        if not f.get("name"):
            with _cfg_lock:
                for ff in self.cfg["feeds"]:
                    if ff["id"] == f["id"]:
                        ff["name"] = title
                save_config(self.cfg)
            label = title

        new = [e for e in entries if e["id"] not in st.data["episodes"]
               and e["id"] not in st.data["skipped"]
               and e.get("availability") not in SKIP_AVAILABILITY]
        for e in entries:
            if e.get("availability") in SKIP_AVAILABILITY and e["id"] not in st.data["skipped"]:
                st.data["skipped"][e["id"]] = e.get("availability")
        if new:
            _log(f"[{label}] {len(new)} puntate nuove da leggere")
        for i, e in enumerate(new, 1):
            if self._stop.is_set():
                break
            self.status = f"{label}: lettura puntata {i}/{len(new)}"
            self._set_state(f["id"], "checking", f"Leggo le puntate nuove ({i} di {len(new)})")
            self._read_episode(st, e["id"])
            if i % 10 == 0:
                st.save()
                self.on_change()
        st.data["last_refresh"] = time.time()
        st.save()
        self.on_change()
        self._pf_wake.set()

    def _read_episode(self, st, vid):
        try:
            with yt_dlp.YoutubeDL(ydl_opts(format="bestaudio[ext=m4a]/bestaudio")) as ydl:
                v = ydl.extract_info("https://www.youtube.com/watch?v=" + vid, download=False)
        except yt_dlp.utils.DownloadError as ex:
            msg = str(ex)
            if re.search(r"abbonati|members|subscriber|privat|Private", msg, re.I):
                st.data["skipped"][vid] = "non pubblico"
            elif re.search(r"premiere|live event|will begin|inizierà", msg, re.I):
                pass  # riprova al prossimo giro
            else:
                _log(f"Impossibile leggere {vid}: {msg[:150]}")
            return
        if v.get("live_status") in ("is_upcoming", "is_live"):
            return
        if v.get("availability") in SKIP_AVAILABILITY:
            st.data["skipped"][vid] = v["availability"]
            return
        ts = v.get("timestamp") or v.get("release_timestamp")
        if not ts and v.get("upload_date"):
            ts = time.mktime(time.strptime(v["upload_date"], "%Y%m%d"))
        with st.lock:
            st.data["episodes"][vid] = {
                "id": vid,
                "title": v.get("title") or vid,
                "description": v.get("description") or "",
                "timestamp": ts or 0,
                "duration": v.get("duration") or 0,
                "image": v.get("thumbnail") or "",
                "size": v.get("filesize") or v.get("filesize_approx") or 0,
                "url": v.get("webpage_url") or "https://www.youtube.com/watch?v=" + vid,
            }

    # --- download
    def download(self, st, vid):
        # più download possono andare insieme; solo lo spostamento della cartella li fa aspettare
        with self._dir_cond:
            while self._moving_files:
                self._dir_cond.wait()
            self._active_dl += 1
        try:
            return self._download(st, vid)
        finally:
            with self._dir_cond:
                self._active_dl -= 1
                self._dir_cond.notify_all()

    def _download(self, st, vid):
        with self._dl_guard:
            lock = self._dl_locks.setdefault((st.fid, vid), threading.Lock())
        tr = self.transfers
        with lock:
            final = st.audio_path(vid)
            if os.path.exists(final):
                size = os.path.getsize(final)
                tr.yt_update(st.fid, vid, done=size, total=size, speed=0.0, state="pronto")
                return final
            tmpdir = os.path.join(AUDIO, st.fid, ".tmp")
            os.makedirs(tmpdir, exist_ok=True)
            raw = os.path.join(tmpdir, vid + ".raw.m4a")

            def hook(d):
                if d.get("status") == "downloading":
                    tr.yt_update(st.fid, vid, done=d.get("downloaded_bytes") or 0,
                                 total=d.get("total_bytes") or d.get("total_bytes_estimate") or 0,
                                 speed=d.get("speed") or 0.0, state="download")

            tr.yt_update(st.fid, vid, done=0, total=0, speed=0.0, state="download")
            opts = ydl_opts(format="bestaudio[ext=m4a]", outtmpl=raw, progress_hooks=[hook])
            title = st.data["episodes"].get(vid, {}).get("title", vid)
            _log(f"Scarico da YouTube «{title}»…")
            try:
                with yt_dlp.YoutubeDL(opts) as ydl:
                    ydl.download(["https://www.youtube.com/watch?v=" + vid])
                if not os.path.exists(raw):
                    raise RuntimeError("file audio non trovato dopo il download")
            except Exception:
                tr.yt_update(st.fid, vid, state="errore", speed=0.0)
                raise
            tr.yt_update(st.fid, vid, state="preparazione", speed=0.0)
            fixed = os.path.join(tmpdir, vid + ".m4a")
            try:
                remux_m4a(raw, fixed)
                os.remove(raw)
            except Exception as ex:  # noqa: BLE001
                _log(f"Remux non riuscito ({ex}), uso il file originale")
                fixed = raw
            os.replace(fixed, final)
            size = os.path.getsize(final)
            tr.yt_update(st.fid, vid, done=size, total=size, speed=0.0, state="pronto")
            with st.lock:
                if vid in st.data["episodes"]:
                    st.data["episodes"][vid]["size"] = os.path.getsize(final)
            st.save()
            _log(f"Pronta «{title}» ({os.path.getsize(final) // 1048576} MB)")
            self.on_change()
            return final

    # --- puntate scaricate su questo computer
    def clean_partials(self):
        """All'avvio: via i download rimasti a metà e la cache delle versioni precedenti."""
        shutil.rmtree(OLD_CACHE, ignore_errors=True)
        if os.path.isdir(AUDIO):
            for fid in os.listdir(AUDIO):
                shutil.rmtree(os.path.join(AUDIO, fid, ".tmp"), ignore_errors=True)

    def downloaded_stats(self, fid=None):
        """(numero di puntate pronte, byte occupati) per un feed, o per tutti se fid è None."""
        count = size = 0
        for f in ([fid] if fid else [f["id"] for f in self.feeds()]):
            folder = os.path.join(AUDIO, f)
            try:
                names = os.listdir(folder)
            except OSError:
                continue
            for n in names:
                if n.endswith(".m4a"):
                    try:
                        size += os.path.getsize(os.path.join(folder, n))
                        count += 1
                    except OSError:
                        pass
        return count, size

    def disk_info(self):
        """(byte occupati dalle puntate, byte liberi sul disco della cartella)."""
        os.makedirs(AUDIO, exist_ok=True)
        return self.downloaded_stats()[1], shutil.disk_usage(AUDIO).free

    def prefetch_todo(self, fid):
        """Puntate da scaricare in anticipo per un feed, dalla più recente."""
        f = self.feed(fid)
        if not f:
            return []
        keep_from = f.get("keep_from", 0)
        now = time.time()
        st = self.store(fid)
        return [ep for ep in st.sorted_episodes()
                if (ep.get("timestamp") or 0) > keep_from and not st.has_audio(ep["id"])
                and now - self._pf_failed.get((fid, ep["id"]), 0) > RETRY_FAILED]

    def _prefetcher(self):
        """Scarica in anticipo le puntate, una alla volta, così sono pronte quando il telefono le chiede."""
        while not self._stop.is_set():
            self._pf_wake.wait(timeout=300)
            self._pf_wake.clear()
            while not self._stop.is_set():
                if self._busy.locked() or self.moving:  # prima finisce il controllo / lo spostamento
                    self._stop.wait(5)
                    continue
                job = next(((f, todo) for f in self.feeds() for todo in [self.prefetch_todo(f["id"])] if todo), None)
                if not job:
                    break
                f, todo = job
                try:
                    free = shutil.disk_usage(os.path.dirname(AUDIO) if not os.path.isdir(AUDIO) else AUDIO).free
                except OSError:
                    free = MIN_FREE_BYTES + 1
                if free < MIN_FREE_BYTES:
                    if not self.prefetch_note:
                        self.prefetch_note = "Disco quasi pieno:\ndownload in pausa"
                        _log(f"Spazio libero sotto i {MIN_FREE_BYTES // 1024 ** 3} GB: il download in anticipo è in pausa. "
                             "Libera spazio (icona «cancella puntate scaricate») o cambia cartella.")
                        self.on_change()
                    self._pf_wake.wait(timeout=600)
                    self._pf_wake.clear()
                    continue
                self.prefetch_note = ""
                st = self.store(f["id"])
                ep = todo[0]
                eligible = [e for e in st.sorted_episodes() if (e.get("timestamp") or 0) > f.get("keep_from", 0)]
                self.prefetch = {"fid": f["id"], "vid": ep["id"], "title": ep["title"],
                                 "pos": len(eligible) - len(todo) + 1, "total": len(eligible)}
                self.on_change()
                try:
                    self.download(st, ep["id"])
                except Exception as ex:  # noqa: BLE001
                    self._pf_failed[(f["id"], ep["id"])] = time.time()
                    _log(f"Non riesco a scaricare «{ep['title']}»: {str(ex).replace('ERROR: ', '')[:150]}")
                finally:
                    self.prefetch = None
                # se nel frattempo l'utente ha cancellato le puntate scaricate, questa non va tenuta
                ff = self.feed(f["id"])
                if ff is None or (ep.get("timestamp") or 0) <= ff.get("keep_from", 0):
                    try:
                        os.remove(st.audio_path(ep["id"]))
                    except OSError:
                        pass
                self.on_change()

    def delete_downloads(self, fid):
        """Cancella le puntate scaricate di un feed. Restano nel feed; da ora si scaricano in anticipo
        solo le puntate nuove (le altre, se il telefono le chiede, si scaricano al momento)."""
        st = self.store(fid)
        newest = max((ep.get("timestamp") or 0 for ep in st.data["episodes"].values()), default=0)
        with _cfg_lock:
            for f in self.cfg["feeds"]:
                if f["id"] == fid:
                    f["keep_from"] = max(newest, f.get("keep_from", 0))
            save_config(self.cfg)
        count, size = self.downloaded_stats(fid)
        folder = os.path.join(AUDIO, fid)
        for n in os.listdir(folder) if os.path.isdir(folder) else []:
            if n.endswith(".m4a"):
                try:
                    os.remove(os.path.join(folder, n))
                except OSError:
                    pass  # in uso (il telefono la sta scaricando): resta
        self.on_change()
        return count, size

    def set_audio_dir(self, new_dir):
        """Sposta le puntate in un'altra cartella (in background). ValueError se la cartella non va bene."""
        new_dir = os.path.abspath(new_dir)
        old = AUDIO
        if os.path.normcase(new_dir) == os.path.normcase(old):
            return
        if os.path.normcase(new_dir).startswith(os.path.normcase(old) + os.sep):
            raise ValueError("La nuova cartella non può stare dentro quella attuale.")
        try:
            os.makedirs(new_dir, exist_ok=True)
            probe = os.path.join(new_dir, ".prova-scrittura")
            with open(probe, "w") as fh:
                fh.write("ok")
            os.remove(probe)
        except OSError as ex:
            raise ValueError(f"Non posso scrivere in questa cartella:\n{ex}") from ex

        def move():
            global AUDIO
            self.moving = "Sposto le puntate nella nuova cartella…"
            self.on_change()
            with self._dir_cond:  # blocca i nuovi download e aspetta che finiscano quelli in corso
                self._moving_files = True
                while self._active_dl:
                    self._dir_cond.wait()
            moved = 0
            try:
                for fid in os.listdir(old) if os.path.isdir(old) else []:
                    src = os.path.join(old, fid)
                    if not os.path.isdir(src):
                        continue
                    dst = os.path.join(new_dir, fid)
                    os.makedirs(dst, exist_ok=True)
                    for n in os.listdir(src):
                        if n.endswith(".m4a"):
                            shutil.move(os.path.join(src, n), os.path.join(dst, n))
                            moved += 1
                    shutil.rmtree(src, ignore_errors=True)
                AUDIO = new_dir
                self.set_option("episodes_dir", None if new_dir == DEFAULT_AUDIO else new_dir)
                _log(f"Puntate spostate in {new_dir} ({moved} file)")
            except OSError as ex:
                _log(f"Spostamento non riuscito: {ex}. Le puntate già spostate sono in {new_dir}, le altre in {old}.")
            finally:
                with self._dir_cond:
                    self._moving_files = False
                    self._dir_cond.notify_all()
                self.moving = ""
                self.on_change()
                self._pf_wake.set()
        threading.Thread(target=move, daemon=True).start()

    # --- RSS
    def build_rss(self, fid, host):
        st = self.store(fid)
        f = self.feed(fid) or {}
        title = f.get("name") or st.data["title"] or fid
        e = html.escape
        items = []
        for ep in st.sorted_episodes():
            dur = int(ep.get("duration") or 0)
            desc = ep.get("description", "") + f"\n\nVideo originale: {ep['url']}"
            items.append(f"""  <item>
   <title>{e(ep['title'])}</title>
   <guid isPermaLink="false">yt:{ep['id']}</guid>
   <link>{e(ep['url'])}</link>
   <pubDate>{formatdate(ep.get('timestamp') or 0, usegmt=True)}</pubDate>
   <description>{e(desc)}</description>
   <enclosure url="http://{host}/audio/{fid}/{ep['id']}.m4a" length="{int(ep.get('size') or 0)}" type="audio/mp4"/>
   <itunes:duration>{dur // 3600:02d}:{dur % 3600 // 60:02d}:{dur % 60:02d}</itunes:duration>
   {f'<itunes:image href="{e(ep["image"])}"/>' if ep.get("image") else ''}
  </item>""")
        img = st.data.get("image")
        return f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd">
 <channel>
  <title>{e(title)}</title>
  <link>{e(st.data.get('link') or '')}</link>
  <description>{e(st.data.get('description') or title)}</description>
  <language>it</language>
  <itunes:author>{e(st.data['title'] or title)}</itunes:author>
  {f'<itunes:image href="{e(img)}"/><image><url>{e(img)}</url><title>{e(title)}</title><link>{e(st.data.get("link") or "")}</link></image>' if img else ''}
{chr(10).join(items)}
 </channel>
</rss>
"""

    # --- server
    def start(self):
        os.makedirs(AUDIO, exist_ok=True)
        engine = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def do_HEAD(self):
                self.do_GET(head=True)

            def do_GET(self, head=False):
                host = self.headers.get("Host") or f"{local_ip(engine.cfg)}:{engine.cfg['port']}"
                path = urllib.parse.urlparse(self.path).path
                if self.client_address[0] not in ("127.0.0.1", "::1") and path.startswith(("/feed/", "/audio/")):
                    what = "feed" if path.startswith("/feed/") else "audio"
                    _log(f"Richiesta {what} da {self.client_address[0]} ({self.command} {path})")
                try:
                    if path in ("/", "/index.html"):
                        return self._send(200, "text/html; charset=utf-8", engine.index_html(host).encode(), head)
                    m = re.fullmatch(r"/feed/([\w@-]+)\.xml", path)
                    if m and engine.feed(m.group(1)):
                        return self._send(200, "application/rss+xml; charset=utf-8",
                                          engine.build_rss(m.group(1), host).encode(), head)
                    m = re.fullmatch(r"/audio/([\w@-]+)/([\w-]{11})\.m4a", path)
                    if m and engine.feed(m.group(1)):
                        st = engine.store(m.group(1))
                        if m.group(2) not in st.data["episodes"]:
                            return self._send(404, "text/plain", b"not found", head)
                        vid = m.group(2)
                        ep = st.data["episodes"][vid]
                        f = engine.feed(m.group(1))
                        ua = (self.headers.get("User-Agent") or "").split(" ")[0].split("/")[0]
                        row = engine.transfers.begin(self.client_address[0], st.fid, vid, ep["title"],
                                                     f.get("name") or st.data["title"], ua)
                        fp = engine.download(st, vid)
                        if head:
                            return self._send_file(fp, head)
                        ok = False
                        try:
                            self._send_file(fp, head, row)
                            ok = True
                        finally:
                            engine.transfers.finished(row, ok)
                        return
                    self._send(404, "text/plain", b"not found", head)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    pass
                except Exception as ex:  # noqa: BLE001
                    _log(f"Errore richiesta {path}: {ex}")
                    try:
                        self._send(500, "text/plain", str(ex).encode(), head)
                    except OSError:
                        pass

            def _send(self, code, ctype, body, head):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if not head:
                    self.wfile.write(body)

            def _send_file(self, fp, head, row=None):
                os.utime(fp)  # rinvia la pulizia finché il telefono lo sta scaricando
                size = os.path.getsize(fp)
                start, end = 0, size - 1
                rng = self.headers.get("Range")
                m = re.match(r"bytes=(\d*)-(\d*)", rng or "")
                if m and (m.group(1) or m.group(2)):
                    if m.group(1):
                        start = int(m.group(1))
                        end = int(m.group(2)) if m.group(2) else size - 1
                    else:
                        start = max(0, size - int(m.group(2)))
                    end = min(end, size - 1)
                    if start > end:
                        self.send_response(416)
                        self.send_header("Content-Range", f"bytes */{size}")
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    self.send_response(206)
                    self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                else:
                    self.send_response(200)
                self.send_header("Content-Type", "audio/mp4")
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(end - start + 1))
                self.end_headers()
                if head:
                    return
                with open(fp, "rb") as fh:
                    fh.seek(start)
                    left = end - start + 1
                    pos = start
                    while left > 0:
                        chunk = fh.read(min(65536, left))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        left -= len(chunk)
                        pos += len(chunk)
                        if row is not None:
                            engine.transfers.sending(row, pos, size)
                try:
                    os.utime(fp)
                except OSError:
                    pass

        self._handler = Handler
        self._start_server(int(self.cfg["port"]))
        self.clean_partials()
        threading.Thread(target=self._scheduler, daemon=True).start()
        threading.Thread(target=self._prefetcher, daemon=True).start()
        self._pf_wake.set()
        where = "cartella lib" if os.path.abspath(yt_dlp.__file__).startswith(LIB) else "interno"
        _log(f"yt-dlp {yt_dlp.version.__version__} ({where})")
        _log(f"Server attivo su http://{local_ip(self.cfg)}:{self.cfg['port']}/ - ogni richiesta dal telefono comparirà qui")

    def _start_server(self, port):
        class Server(ThreadingHTTPServer):
            daemon_threads = True
            # Linux: senza questa opzione, dopo un riavvio la porta resta "occupata" per circa un minuto.
            # Windows: va tenuta spenta, lì permetterebbe due istanze sulla stessa porta.
            allow_reuse_address = sys.platform != "win32"

            def handle_error(self, request, client_address):
                if not isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError)):
                    super().handle_error(request, client_address)  # un dispositivo che si scollega è normale

        self.server = Server(("0.0.0.0", port), self._handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def _stop_server(self):
        if self.server:
            self.server.shutdown()
            self.server.server_close()
            self.server = None

    def stop(self):
        self._stop.set()
        self._wake.set()
        self._stop_server()

    def index_html(self, host):
        rows = "".join(
            f"<li><b>{html.escape(f.get('name') or f['id'])}</b><br>"
            f"<a href='/feed/{f['id']}.xml'>http://{host}/feed/{f['id']}.xml</a></li>"
            for f in self.feeds())
        return (f"<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width'>"
                f"<title>Gerard Podcast Sync</title><body style='font-family:sans-serif;padding:16px'>"
                f"<h2>Gerard Podcast Sync</h2><p>Copia l'indirizzo del feed e aggiungilo alla tua app di podcast (di solito: Aggiungi podcast &rarr; tramite URL).</p>"
                f"<ul>{rows or '<li>Nessun feed</li>'}</ul>"
                f"<p style='color:#888;font-size:12px'>yt-dlp {yt_dlp.version.__version__} "
                f"({'cartella lib' if os.path.abspath(yt_dlp.__file__).startswith(LIB) else 'interno'})</p>")


if __name__ == "__main__":  # modalità senza finestra (test)
    eng = Engine()
    eng.start()
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        eng.stop()
