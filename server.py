"""Gerard Podcast Sync senza finestra (servizio Linux, ma funziona anche su Windows).

    python server.py                    avvia il servizio
    python server.py password           imposta (o rimuove) la password della pagina di gestione
    python server.py list               elenca i feed
    python server.py add URL [NOME]     aggiunge un canale o una playlist
    python server.py remove ID          rimuove un feed

Opzioni:  --data-dir CARTELLA  (oppure la variabile GPS_DATA_DIR)

Se il servizio è già in esecuzione, i comandi gli parlano attraverso la sua API locale
(127.0.0.1), così non si rischia che servizio e comando si sovrascrivano i file a vicenda.
"""
import argparse
import getpass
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
    args = p.parse_args()

    if args.data_dir:
        os.environ["GPS_DATA_DIR"] = os.path.abspath(args.data_dir)
    import podcore  # dopo aver scelto la cartella dei dati

    cmd = args.cmd or "run"
    if cmd == "run":
        return run(podcore)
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
