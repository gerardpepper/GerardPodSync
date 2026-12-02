#!/usr/bin/env bash
# Gerard Podcast Sync - installazione come servizio Linux (systemd).
#
#   sudo ./linux/install.sh              installa, oppure aggiorna mantenendo i dati
#   sudo ./linux/install.sh --uninstall  rimuove il servizio (chiede se cancellare anche i dati)
#
# Cosa fa:
#   - copia il programma in /opt/gerard-podsync con un ambiente Python dedicato
#     (yt-dlp, PyAV e deno vengono installati lì con pip: nessun pacchetto di sistema oltre a Python)
#   - crea l'utente di sistema «gerardpodsync» e la cartella dati /var/lib/gerard-podsync
#   - crea e avvia il servizio systemd «gerard-podsync»
#   - crea il comando «gerard-podsync» (password, list, add, remove, log, status, restart)
set -euo pipefail

APP=gerard-podsync
APP_USER=gerardpodsync
OPT=/opt/$APP
DATA=/var/lib/$APP
UNIT=/etc/systemd/system/$APP.service
CLI=/usr/local/bin/$APP
SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

say()  { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m!!\033[0m %s\n' "$*"; }
die()  { printf '\033[1;31mErrore:\033[0m %s\n' "$*" >&2; exit 1; }
ask()  { local a; read -r -p "$1 [s/N] " a </dev/tty || true; [[ "$a" =~ ^[sSyY] ]]; }

[[ $EUID -eq 0 ]] || die "lancia lo script con sudo:  sudo $0 $*"
command -v systemctl >/dev/null || die "systemd non trovato: questo script funziona solo con systemd."

# ------------------------------------------------------------------ disinstallazione
if [[ "${1:-}" == "--uninstall" ]]; then
  say "Rimuovo il servizio"
  systemctl disable --now "$APP" 2>/dev/null || true
  rm -f "$UNIT" "$CLI"
  systemctl daemon-reload
  rm -rf "$OPT"
  if ask "Cancello anche i dati (configurazione ed elenco dei feed) in $DATA?"; then
    rm -rf "$DATA"
    userdel "$APP_USER" 2>/dev/null || true
  else
    say "I dati restano in $DATA: reinstallando li ritrovi."
  fi
  say "Fatto."
  exit 0
fi

# ------------------------------------------------------------------ requisiti
# yt-dlp richiede Python 3.11 o più recente: con versioni più vecchie non riceverebbe più aggiornamenti
# e smetterebbe di funzionare al primo cambiamento di YouTube.
find_python() {
  local c
  for c in python3.14 python3.13 python3.12 python3.11 python3; do
    if command -v "$c" >/dev/null && "$c" -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" 2>/dev/null; then
      command -v "$c"; return 0
    fi
  done
  return 1
}
PY=$(find_python || true)
if [[ -z "$PY" ]]; then
  FOUND=$(python3 --version 2>/dev/null || echo "nessuno")
  if command -v apt-get >/dev/null && apt-cache show python3.11-venv >/dev/null 2>&1 \
     && ask "Serve Python 3.11 o più recente (trovato: $FOUND). Installo python3.11 con apt?"; then
    apt-get update -qq && apt-get install -y python3.11 python3.11-venv
    PY=$(find_python || true)
  fi
  [[ -n "$PY" ]] || die "serve Python 3.11 o più recente (trovato: $FOUND)."
fi
PYVER=$("$PY" -c "import sys; print(f'{sys.version_info[0]}.{sys.version_info[1]}')")
if ! "$PY" -c "import venv, ensurepip" 2>/dev/null; then
  if command -v apt-get >/dev/null && ask "Manca il modulo venv di Python $PYVER. Lo installo con apt (python$PYVER-venv)?"; then
    apt-get update -qq && apt-get install -y "python$PYVER-venv"
  else
    die "manca il modulo venv di Python. Su Debian/Ubuntu: sudo apt install python$PYVER-venv"
  fi
fi
say "Uso Python $PYVER ($PY)"
command -v ip >/dev/null || warn "comando «ip» non trovato (pacchetto iproute2): l'indirizzo del server andrà scelto a mano nella pagina di gestione."
case "$(uname -m)" in
  x86_64|amd64|aarch64|arm64) ;;
  *) warn "processore $(uname -m): deno e PyAV potrebbero non avere pacchetti pronti, l'installazione potrebbe fallire." ;;
esac

# ------------------------------------------------------------------ utente e cartelle
if ! id "$APP_USER" >/dev/null 2>&1; then
  say "Creo l'utente di sistema $APP_USER"
  useradd --system --home-dir "$DATA" --shell /usr/sbin/nologin "$APP_USER"
fi
mkdir -p "$OPT" "$DATA"

UPDATING=0
[[ -f "$UNIT" ]] && UPDATING=1 && systemctl stop "$APP" 2>/dev/null || true

say "Copio il programma in $OPT"
install -m 644 "$SRC/podcore.py" "$SRC/server.py" "$SRC/requirements.txt" "$OPT/"
mkdir -p "$OPT/web" && install -m 644 "$SRC/web/admin.html" "$OPT/web/"

if [[ -x "$OPT/venv/bin/python" ]] && \
   [[ "$("$OPT/venv/bin/python" -c "import sys; print(f'{sys.version_info[0]}.{sys.version_info[1]}')" 2>/dev/null)" != "$PYVER" ]]; then
  say "Ricreo l'ambiente Python con Python $PYVER"
  rm -rf "$OPT/venv"
fi
if [[ ! -x "$OPT/venv/bin/python" ]]; then
  say "Creo l'ambiente Python"
  "$PY" -m venv "$OPT/venv"
fi
say "Installo yt-dlp, PyAV e deno (qualche minuto la prima volta)"
"$OPT/venv/bin/python" -m pip install -q --upgrade pip
"$OPT/venv/bin/python" -m pip install -q --upgrade -r "$OPT/requirements.txt"

# il servizio deve poter aggiornare yt-dlp da solo (pulsante «Aggiorna» nella pagina)
chown -R "$APP_USER:$APP_USER" "$OPT/venv" "$DATA"
chmod 750 "$DATA"

# ------------------------------------------------------------------ servizio systemd
say "Configuro il servizio systemd"
cat > "$UNIT" <<EOF
[Unit]
Description=Gerard Podcast Sync (feed podcast solo audio da YouTube)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=$APP_USER
Group=$APP_USER
Environment=GPS_DATA_DIR=$DATA
Environment=HOME=$DATA
Environment=XDG_CACHE_HOME=$DATA/.cache
Environment=DENO_DIR=$DATA/.cache/deno
Environment=PYTHONUNBUFFERED=1
ExecStart=$OPT/venv/bin/python $OPT/server.py
Restart=always
RestartSec=3
# protezioni: il servizio può scrivere solo nei dati e nel proprio ambiente Python
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=true
PrivateTmp=true
ReadWritePaths=$DATA $OPT/venv

[Install]
WantedBy=multi-user.target
EOF

cat > "$CLI" <<EOF
#!/usr/bin/env bash
# comando di gestione di Gerard Podcast Sync
case "\${1:-}" in
  log)     exec journalctl -u $APP -f -n 50 ;;
  status)  exec systemctl status $APP --no-pager ;;
  restart) exec sudo systemctl restart $APP ;;
  ""|-h|--help)
    echo "Uso: $APP password | list | add URL [NOME] | remove ID | log | status | restart"; exit 0 ;;
esac
if [[ \$EUID -eq 0 ]]; then
  exec runuser -u $APP_USER -- env GPS_DATA_DIR=$DATA HOME=$DATA $OPT/venv/bin/python $OPT/server.py "\$@"
else
  exec sudo runuser -u $APP_USER -- env GPS_DATA_DIR=$DATA HOME=$DATA $OPT/venv/bin/python $OPT/server.py "\$@"
fi
EOF
chmod 755 "$CLI"

systemctl daemon-reload
systemctl enable --now "$APP"

# ------------------------------------------------------------------ password e firewall
PORT=$("$OPT/venv/bin/python" -c "import json,sys; print(json.load(open(sys.argv[1])).get('port', 8765))" "$DATA/config.json" 2>/dev/null || echo 8765)
for _ in $(seq 1 20); do
  "$OPT/venv/bin/python" -c "import urllib.request,sys; urllib.request.urlopen(sys.argv[1], timeout=2)" \
    "http://127.0.0.1:$PORT/api/state" 2>/dev/null && break
  sleep 1
done

HAS_PWD=$("$OPT/venv/bin/python" -c "import json,sys; print(1 if json.load(open(sys.argv[1])).get('admin_password') else 0)" "$DATA/config.json" 2>/dev/null || echo 0)
if [[ "$HAS_PWD" == 0 ]]; then
  echo
  echo "La pagina di gestione si può aprire da altri dispositivi solo con una password."
  if ask "Vuoi impostarla adesso?"; then
    "$CLI" password </dev/tty || warn "password non impostata: potrai farlo dopo con  sudo $APP password"
  fi
fi

if command -v ufw >/dev/null && ufw status 2>/dev/null | grep -q "Status: active"; then
  if ! ufw status | grep -qE "^$PORT/tcp"; then
    if ask "Il firewall ufw è attivo. Apro la porta $PORT solo per la rete locale?"; then
      for net in 192.168.0.0/16 10.0.0.0/8 172.16.0.0/12; do ufw allow from "$net" to any port "$PORT" proto tcp >/dev/null; done
      say "Porta $PORT aperta per le reti locali."
    else
      warn "Ricordati di aprire la porta $PORT nel firewall, altrimenti il telefono non raggiunge il server."
    fi
  fi
elif command -v firewall-cmd >/dev/null && firewall-cmd --state >/dev/null 2>&1; then
  warn "firewalld è attivo: apri la porta con  sudo firewall-cmd --permanent --add-port=$PORT/tcp && sudo firewall-cmd --reload"
fi

IP=$(ip -4 -o route get 1.1.1.1 2>/dev/null | sed -n 's/.* src \([0-9.]*\).*/\1/p')
echo
if systemctl is-active --quiet "$APP"; then
  [[ $UPDATING == 1 ]] && say "Aggiornamento completato." || say "Installazione completata."
  echo
  echo "  Pagina di gestione:  http://${IP:-<indirizzo-del-server>}:$PORT/admin"
  echo "  Comandi utili:       $APP log | status | restart | password | list"
  echo
else
  warn "Il servizio non è partito. Controlla con:  journalctl -u $APP -n 50"
  exit 1
fi
