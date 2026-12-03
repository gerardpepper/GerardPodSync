"""Motore: legge canali/playlist YouTube, scarica l'audio e serve i feed RSS."""
import base64
import collections
import hashlib
import hmac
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

WEB_DIR = os.path.join(getattr(sys, "_MEIPASS", BASE), "web")  # pagina di gestione (anche dentro l'exe)
DATA = os.environ.get("GPS_DATA_DIR") or os.path.join(BASE, "data")  # su Linux la sceglie il servizio
AUDIO = os.path.join(DATA, "audio")
META = os.path.join(DATA, "feeds")
CONFIG = os.path.join(DATA, "config.json")

DEFAULT_CONFIG = {"port": 8765, "refresh_minutes": 60, "feeds": []}
CACHE_SECONDS = 2 * 3600  # un file audio viene cancellato 2 ore dopo l'ultima richiesta
SKIP_AVAILABILITY = {"subscriber_only", "premium_only", "needs_auth"}


LOG_LINES = collections.deque(maxlen=500)  # ultime righe del registro, lette dalla pagina web


def log(msg):  # la finestra Windows la sostituisce con la sua
    if sys.stdout:
        print(msg, flush=True)  # su Linux finisce nel journal di systemd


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
            self.cfg["feeds"].append({"id": prepared["id"], "url": prepared["url"], "name": prepared["name"]})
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

    # --- password della pagina di gestione (salvata solo come hash)
    def set_password(self, password):
        if not password:
            self.set_option("admin_password", None)
            return
        salt = secrets.token_bytes(16)
        digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 200_000)
        self.set_option("admin_password", {"salt": salt.hex(), "hash": digest.hex()})

    def has_password(self):
        return bool(self.cfg.get("admin_password"))

    def check_password(self, password):
        p = self.cfg.get("admin_password")
        if not p:
            return False
        digest = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(p["salt"]), 200_000)
        return hmac.compare_digest(digest.hex(), p["hash"])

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

    @property
    def supervised(self):
        """Vero se il riavvio dalla pagina è possibile: servizio systemd (basta uscire, systemd lo fa ripartire)
        oppure versione portable Linux avviata con «gerard-podsync start» (il programma si rilancia da solo)."""
        return bool(os.environ.get("INVOCATION_ID") or os.environ.get("GPS_BACKGROUND"))

    def _restart_process(self):
        if os.environ.get("INVOCATION_ID"):
            os._exit(0)  # systemd lo fa ripartire
        # versione avviata con «start»: si rilancia al posto di sé stessa (stesso PID, stesso registro)
        self._stop_server()
        sys.stdout.flush()
        argv = sys.argv if FROZEN else [sys.executable] + sys.argv  # exe portable / python server.py
        os.execv(sys.executable, argv)

    def api_state(self, host):
        """Tutto quello che serve alla pagina di gestione, in un colpo solo."""
        if host.split(":")[0] in ("127.0.0.1", "localhost", "[::1]") or self.cfg.get("host"):
            host = f"{local_ip(self.cfg)}:{self.cfg['port']}"  # l'indirizzo da dare al telefono, non quello locale
        feeds = []
        for f in self.feeds():
            st = self.store(f["id"])
            level, short, long = self.feed_status(f["id"])
            feeds.append({"id": f["id"], "name": f.get("name") or st.data["title"] or f["id"],
                          "kind": "Playlist" if "list=" in f["url"] else "Canale", "url": f["url"],
                          "episodes": len(st.data["episodes"]), "feed_url": f"http://{host}/feed/{f['id']}.xml",
                          "status": {"level": level, "text": short, "detail": long}})
        transfers = [{k: v for k, v in t.items() if k != "last"} for t in self.transfers.snapshot()]
        return {
            "app": "Gerard Podcast Sync", "feeds": feeds, "transfers": transfers,
            "log": [[time.strftime("%H:%M:%S", time.localtime(ts)), m] for ts, m in list(LOG_LINES)[-200:]],
            "status": self.status, "next_check": self.next_check,
            "settings": {"port": self.cfg["port"], "refresh_minutes": self.cfg["refresh_minutes"],
                         "host": self.cfg.get("host") or "", "addresses": [list(x) for x in local_ips_cached()],
                         "has_password": self.has_password()},
            "ytdlp": yt_dlp.version.__version__, "supervised": self.supervised, "platform": sys.platform,
        }

    def api_post(self, path, body, handler):
        """Azioni richieste dalla pagina di gestione. ValueError = messaggio da mostrare all'utente."""
        m = re.fullmatch(r"/api/feeds/([\w@-]+)/(rename|refresh|delete)", path)
        if m:
            fid, action = m.groups()
            f = self.feed(fid)
            if not f:
                raise ValueError("Feed non trovato.")
            name = f.get("name") or fid
            if action == "rename":
                self.rename_feed(fid, str(body.get("name", "")))
                _log(f"Nome cambiato: «{name}» → «{body.get('name', '')}»")
            elif action == "refresh":
                _log(f"Cerco nuove puntate di «{name}»…")
                self.refresh_feed_async(fid)
            else:
                self.remove_feed(fid, delete_files=True)
                _log(f"Rimosso «{name}»")
            return {"ok": True}
        if path == "/api/feeds":
            res = self.prepare_feed(str(body.get("url", "")), str(body.get("name", "")))
            self.add_feed(res)
            _log(f"Aggiunto «{res['name']}» - lettura puntate in corso…")
            return {"ok": True, "id": res["id"], "name": res["name"], "duplicate": res["duplicate"]}
        if path == "/api/refresh-all":
            _log("Cerco nuove puntate in tutti i feed…")
            self.refresh_now()
            return {"ok": True}
        if path == "/api/settings":
            if "refresh_minutes" in body:
                v = int(body["refresh_minutes"])
                if not 5 <= v <= 1440:
                    raise ValueError("L'intervallo deve essere tra 5 e 1440 minuti.")
                self.set_option("refresh_minutes", v)
            if "host" in body:
                self.set_option("host", str(body["host"]).strip() or None)
            if "port" in body:
                port = int(body["port"])
                if not 1024 <= port <= 65535:
                    raise ValueError("La porta deve essere tra 1024 e 65535.")
                if port != self.cfg["port"]:
                    probe = socket.socket()
                    if sys.platform != "win32":
                        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                    try:
                        probe.bind(("0.0.0.0", port))
                    except OSError:
                        raise ValueError(f"La porta {port} è già usata da un altro programma.")
                    finally:
                        probe.close()
                    # la risposta parte prima del cambio, altrimenti la pagina non la riceverebbe
                    threading.Timer(0.5, lambda: self.change_port(port)).start()
                    return {"ok": True, "new_port": port}
            return {"ok": True}
        if path == "/api/password":
            pwd = str(body.get("password", ""))
            if pwd and len(pwd) < 6:
                raise ValueError("La password deve avere almeno 6 caratteri.")
            self.set_password(pwd)
            _log("Password della pagina di gestione " + ("impostata" if pwd else "rimossa"))
            return {"ok": True}
        if path == "/api/update-ytdlp":
            _log("Aggiornamento del componente YouTube in corso…")
            msg = self.update_ytdlp()
            _log(msg)
            return {"ok": True, "message": msg}
        if path == "/api/restart":
            if not self.supervised:
                raise ValueError("Il riavvio da qui funziona solo quando il programma gira come servizio.")
            _log("Riavvio del servizio…")
            threading.Timer(0.5, self._restart_process).start()
            return {"ok": True}
        raise ValueError("Azione sconosciuta.")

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
        nxt = f"\nprossimo controllo {when(self.next_check)}" if self.next_check else ""
        return "idle", f"In ascolto{nxt}", info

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

    # --- cache temporanea: i file servono solo durante il download dal telefono
    def clean_cache(self, max_age=CACHE_SECONDS):
        now = time.time()
        for root, _dirs, files in os.walk(AUDIO):
            for name in files:
                fp = os.path.join(root, name)
                try:
                    if now - os.path.getmtime(fp) > max_age:
                        os.remove(fp)
                except OSError:
                    pass  # in uso: riprova al giro dopo

    def _cleaner(self):
        while not self._stop.wait(600):
            self.clean_cache()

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

            # --- accesso alla pagina di gestione
            def _is_local(self):
                return self.client_address[0] in ("127.0.0.1", "::1")

            def _authorized(self):
                """Dal PC stesso sempre; dalla rete solo con la password (se non è impostata, mai)."""
                if self._is_local():
                    return True
                auth = self.headers.get("Authorization") or ""
                if engine.has_password() and auth.startswith("Basic "):
                    try:
                        _user, _, pwd = base64.b64decode(auth[6:]).decode("utf-8").partition(":")
                    except (ValueError, UnicodeDecodeError):
                        pwd = ""
                    if engine.check_password(pwd):
                        return True
                    time.sleep(1)  # rallenta chi prova password a caso
                if engine.has_password():
                    body = "Password richiesta".encode()
                    self.send_response(401)
                    self.send_header("WWW-Authenticate", 'Basic realm="Gerard Podcast Sync", charset="UTF-8"')
                    self.send_header("Content-Type", "text/plain; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    msg = ("<!doctype html><meta charset=utf-8><body style='font-family:sans-serif;padding:20px'>"
                           "<h2>Gestione non disponibile da questo dispositivo</h2>"
                           "<p>Per usare la pagina di gestione da un altro dispositivo imposta prima una password.<br>"
                           "Su Linux: <code>sudo gerard-podsync password</code><br>"
                           "Su Windows: apri la pagina dal PC stesso e impostala nelle Impostazioni.</p>")
                    self._send(403, "text/html; charset=utf-8", msg.encode(), False)
                return False

            def _json(self, obj, code=200):
                self._send(code, "application/json; charset=utf-8", json.dumps(obj).encode(), False)

            def do_POST(self):
                path = urllib.parse.urlparse(self.path).path
                if not path.startswith("/api/"):
                    return self._send(404, "text/plain", b"not found", False)
                if not self._authorized():
                    return
                if self.headers.get("X-GPS") != "1":  # blocca richieste fatte da altri siti (CSRF)
                    return self._json({"error": "richiesta non valida"}, 400)
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                    body = json.loads(self.rfile.read(length) or b"{}") if length else {}
                    return self._json(engine.api_post(path, body, self))
                except ValueError as ex:
                    return self._json({"error": str(ex)}, 400)
                except Exception as ex:  # noqa: BLE001
                    _log(f"Errore nella gestione ({path}): {ex}")
                    return self._json({"error": str(ex)}, 500)

            def do_GET(self, head=False):
                host = self.headers.get("Host") or f"{local_ip(engine.cfg)}:{engine.cfg['port']}"
                path = urllib.parse.urlparse(self.path).path
                if not self._is_local() and path.startswith(("/feed/", "/audio/")):
                    what = "feed" if path.startswith("/feed/") else "audio"
                    _log(f"Richiesta {what} da {self.client_address[0]} ({self.command} {path})")
                try:
                    if path in ("/admin", "/admin/"):
                        if self._authorized():
                            with open(os.path.join(WEB_DIR, "admin.html"), "rb") as fh:
                                page = fh.read()
                            self._send(200, "text/html; charset=utf-8", page, head)
                        return
                    if path == "/api/state":
                        if self._authorized():
                            self._json(engine.api_state(host))
                        return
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
        self.clean_cache(0)  # all'avvio la cache temporanea riparte vuota
        threading.Thread(target=self._scheduler, daemon=True).start()
        threading.Thread(target=self._cleaner, daemon=True).start()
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
                f"<p><a href='/admin'>Pagina di gestione &rarr;</a></p>"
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
