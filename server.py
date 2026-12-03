"""Gerard Podcast Sync senza finestra (servizio Linux, ma funziona anche su Windows).

    python server.py                    avvia il servizio
    python server.py password           imposta (o rimuove) la password della pagina di gestione
    python server.py list               elenca i feed
    python server.py add URL [NOME]     aggiunge un canale o una playlist
    python server.py remove ID          rimuove un feed

Versione portable Linux (senza sudo), stessi comandi più:
    gerard-podsync start                avvia in background (registro in data/registro.log)
    gerard-podsync stop | status | log  ferma / stato / registro in tempo reale
    gerard-podsync autostart on|off     avvio automatico all'accensione del computer

Opzioni:  --data-dir CARTELLA  (oppure la variabile GPS_DATA_DIR)

Se il servizio è già in esecuzione, i comandi gli parlano attraverso la sua API locale
(127.0.0.1), così non si rischia che servizio e comando si sovrascrivano i file a vicenda.
"""
import argparse
import getpass
import shlex
import shutil
import subprocess
import time
import json
import os
import signal
import sys
import threading
import urllib.error
import urllib.request


def main():
    p = argparse.ArgumentParser(description="Gerard Podcast Sync: feed podcast solo audio da YouTube")
    p.add_argument("--data-dir", help="cartella dei dati (configurazione ed elenco puntate)")
    sub = p.add_subparsers(dest="cmd")
    sub.add_parser("run", help="avvia il servizio (predefinito)")
    sub.add_parser("password", help="imposta o rimuove la password della pagina di gestione")
    sub.add_parser("list", help="elenca i feed")
    a = sub.add_parser("add", help="aggiunge un canale o una playlist YouTube")
    a.add_argument("url")
    a.add_argument("name", nargs="?", default="")
    r = sub.add_parser("remove", help="rimuove un feed")
    r.add_argument("id")
    sub.add_parser("start", help="avvia in background")
    sub.add_parser("stop", help="ferma il programma avviato con start")
    sub.add_parser("status", help="dice se il programma è in esecuzione")
    sub.add_parser("log", help="mostra il registro in tempo reale")
    au = sub.add_parser("autostart", help="avvio automatico all'accensione (on/off)")
    au.add_argument("mode", choices=["on", "off"])
    args = p.parse_args()

    if args.data_dir:
        os.environ["GPS_DATA_DIR"] = os.path.abspath(args.data_dir)
    import podcore  # dopo aver scelto la cartella dei dati

    cmd = args.cmd or "run"
    if cmd == "run":
        return run(podcore)
    if cmd in ("start", "stop", "status", "log", "autostart"):
        return background(podcore, cmd, getattr(args, "mode", None))
    cfg = podcore.load_config()
    base = f"http://127.0.0.1:{cfg['port']}"
    running = service_running(base)

    if cmd == "password":
        pwd = getpass.getpass("Nuova password (almeno 6 caratteri, vuota = rimuovi): ")
        if pwd:
            if len(pwd) < 6:
                sys.exit("La password deve avere almeno 6 caratteri.")
            if getpass.getpass("Ripeti la password: ") != pwd:
                sys.exit("Le due password non coincidono.")
        if running:
            call(base, "/api/password", {"password": pwd})
        else:
            podcore.Engine().set_password(pwd)
        print("Password impostata." if pwd else "Password rimossa: la gestione si apre solo da questo computer.")
    elif cmd == "list":
        if running:
            feeds = get_state(base)["feeds"]
            for f in feeds:
                print(f"{f['id']:32} {f['episodes']:4} puntate  {f['name']}\n{'':32} {f['feed_url']}  [{f['status']['text']}]")
        else:
            for f in cfg["feeds"]:
                print(f"{f['id']:32} {f.get('name', '')}\n{'':32} {f['url']}")
        if not cfg["feeds"]:
            print("Nessun feed.")
    elif cmd == "add":
        if running:
            res = call(base, "/api/feeds", {"url": args.url, "name": args.name})
        else:
            eng = podcore.Engine()
            prepared = eng.prepare_feed(args.url, args.name)
            eng.add_feed(prepared)
            res = {"id": prepared["id"], "name": prepared["name"], "duplicate": prepared["duplicate"]}
        if res.get("duplicate"):
            print(f"Attenzione: esiste già un feed chiamato «{res['name']}», questo ha un indirizzo diverso.")
        print(f"Aggiunto «{res['name']}»: http://<indirizzo>:{cfg['port']}/feed/{res['id']}.xml")
    elif cmd == "remove":
        if running:
            call(base, f"/api/feeds/{args.id}/delete", {})
        else:
            podcore.Engine().remove_feed(args.id, delete_files=True)
        print("Feed rimosso.")


def run(podcore):
    eng = podcore.Engine()
    try:
        eng.start()
    except OSError as ex:
        sys.exit(f"Impossibile usare la porta {eng.cfg['port']}: {ex}")
    host = podcore.local_ip(eng.cfg)
    podcore._log(f"Pagina di gestione: http://{host}:{eng.cfg['port']}/admin"
                 + ("" if eng.has_password() else "  (imposta una password per aprirla da altri dispositivi)"))
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    while not stop.wait(1):
        pass
    podcore._log("Arresto in corso…")
    eng.stop()


# --- avvio in background senza systemd (versione portable Linux, nessun permesso di amministratore)
def self_command(*extra):
    """Comando per rilanciare questo programma (eseguibile portable oppure python server.py)."""
    if getattr(sys, "frozen", False):
        base = [sys.executable]
    else:
        base = [sys.executable, os.path.abspath(__file__)]
    data = os.environ.get("GPS_DATA_DIR")
    return base + (["--data-dir", data] if data else []) + list(extra)


def pid_alive(pid):
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    try:  # dopo un riavvio del computer lo stesso numero può appartenere a un altro processo
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            cmdline = f.read()
        return b"gerard-podsync" in cmdline or b"server.py" in cmdline
    except OSError:
        return True  # /proc non disponibile: ci si fida del numero


def background(podcore, cmd, mode=None):
    pidfile = os.path.join(podcore.DATA, "server.pid")
    logfile = os.path.join(podcore.DATA, "registro.log")
    try:
        with open(pidfile) as f:
            pid = int(f.read().strip())
    except (OSError, ValueError):
        pid = None
    if pid and not pid_alive(pid):
        pid = None
    cfg = podcore.load_config()
    base = f"http://127.0.0.1:{cfg['port']}"

    if cmd == "start":
        if pid:
            print(f"È già in esecuzione (PID {pid}).")
            return
        if service_running(base):
            sys.exit(f"La porta {cfg['port']} risponde già: il programma è già avviato in un altro modo (servizio?).")
        os.makedirs(podcore.DATA, exist_ok=True)
        if os.path.exists(logfile) and os.path.getsize(logfile) > 5 * 1024 * 1024:
            os.replace(logfile, logfile + ".1")  # il registro non cresce all'infinito
        env = dict(os.environ, GPS_BACKGROUND="1", PYTHONUNBUFFERED="1")
        with open(logfile, "ab") as out, open(os.devnull, "rb") as nul:
            p = subprocess.Popen(self_command("run"), stdin=nul, stdout=out, stderr=subprocess.STDOUT,
                                 env=env, start_new_session=True, cwd=podcore.DATA)
        with open(pidfile, "w") as f:
            f.write(str(p.pid))
        for _ in range(60):
            if service_running(base):
                break
            if p.poll() is not None:
                sys.exit("Non sono riuscito ad avviarlo. Ultime righe del registro:\n" + tail(logfile, 10))
            time.sleep(0.5)
        print(f"Avviato (PID {p.pid}). Pagina di gestione: http://{podcore.local_ip(cfg)}:{cfg['port']}/admin")
        print(f"Registro: {logfile}")
    elif cmd == "stop":
        if not pid:
            print("Non è in esecuzione.")
            return
        os.kill(pid, signal.SIGTERM)
        for _ in range(40):
            if not pid_alive(pid):
                break
            time.sleep(0.25)
        else:
            os.kill(pid, signal.SIGKILL)
        try:
            os.remove(pidfile)
        except OSError:
            pass
        print("Fermato.")
    elif cmd == "status":
        if pid and service_running(base):
            st = get_state(base)
            print(f"In esecuzione (PID {pid}) sulla porta {cfg['port']}. {st['status']}")
            for f in st["feeds"]:
                print(f"  {f['name']}: {f['episodes']} puntate - {f['status']['text'].replace(chr(10), ', ')}")
        elif pid:
            print(f"Il processo c'è (PID {pid}) ma non risponde sulla porta {cfg['port']}.")
        else:
            print("Non è in esecuzione." + (" Sulla porta però risponde qualcosa: forse è avviato come servizio."
                                            if service_running(base) else ""))
        print("Avvio automatico: " + ("attivo" if autostart_line() in crontab_read() else "non attivo"))
    elif cmd == "log":
        if not os.path.exists(logfile):
            sys.exit("Nessun registro: avvia prima il programma con «start».")
        print(tail(logfile, 50), end="")
        try:
            with open(logfile, encoding="utf-8", errors="replace") as f:
                f.seek(0, 2)
                while True:
                    line = f.readline()
                    if line:
                        print(line, end="", flush=True)
                    else:
                        time.sleep(0.5)
        except KeyboardInterrupt:
            pass
    elif cmd == "autostart":
        autostart(mode == "on")


def tail(path, n):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return "".join(f.readlines()[-n:])
    except OSError:
        return ""


def autostart_line():
    return "@reboot " + " ".join(shlex.quote(a) for a in self_command("start")) + "  # gerard-podsync"


def crontab_read():
    if not shutil.which("crontab"):
        return ""
    r = subprocess.run(["crontab", "-l"], capture_output=True, text=True)
    return r.stdout if r.returncode == 0 else ""


def autostart(on):
    """Avvio all'accensione con cron (@reboot): non servono permessi di amministratore."""
    if not shutil.which("crontab"):
        sys.exit("Su questo sistema manca il comando «crontab», quindi l'avvio automatico non si può attivare da qui.\n"
                 "In alternativa: installazione come servizio con  sudo ./linux/install.sh")
    lines = [ln for ln in crontab_read().splitlines() if not ln.rstrip().endswith("# gerard-podsync")]
    if on:
        lines.append(autostart_line())
    r = subprocess.run(["crontab", "-"], input="\n".join(lines) + "\n", text=True, capture_output=True)
    if r.returncode != 0:
        sys.exit("crontab non ha accettato la modifica: " + r.stderr.strip())
    print("Avvio automatico attivato: partirà da solo a ogni accensione." if on else "Avvio automatico disattivato.")


# --- dialogo con il servizio in esecuzione
def service_running(base):
    try:
        with urllib.request.urlopen(base + "/api/state", timeout=3) as r:
            return r.status == 200
    except (urllib.error.URLError, OSError):
        return False


def get_state(base):
    with urllib.request.urlopen(base + "/api/state", timeout=10) as r:
        return json.load(r)


def call(base, path, body):
    req = urllib.request.Request(base + path, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "X-GPS": "1"})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return json.load(r)
    except urllib.error.HTTPError as ex:
        try:
            msg = json.load(ex).get("error")
        except ValueError:
            msg = str(ex)
        sys.exit(f"Errore: {msg}")


if __name__ == "__main__":
    main()
