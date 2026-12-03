#!/usr/bin/env bash
# Costruisce la versione portable Linux con finestra (nessuna installazione, nessun sudo):
#   dist/GerardPodcastSync-linux-<processore>.tar.gz
#
# Va eseguito dentro un container con una glibc vecchia, così l'eseguibile funziona anche su
# distribuzioni non recenti. Da Windows o da Linux, nella cartella del progetto:
#
#   docker run --rm -v "$PWD:/src" -w /src python:3.12-slim-bullseye bash linux/build-portable.sh
#
# (oppure:  python build_linux.py)
set -euo pipefail

NAME=gerard-podsync
ARCH=$(uname -m)
SRC=$(pwd)
WORK=/tmp/gps-build
OUT="$WORK/dist/$NAME"

rm -rf "$WORK" && mkdir -p "$WORK"
# Debian 11 è a fine supporto: i suoi pacchetti sono ora su archive.debian.org
if grep -q bullseye /etc/os-release; then
  printf '%s\n' "deb http://archive.debian.org/debian bullseye main" \
                "deb http://archive.debian.org/debian-security bullseye-security main" > /etc/apt/sources.list
  rm -f /etc/apt/sources.list.d/*
fi
# objdump serve a PyInstaller, Tcl/Tk alla finestra
apt-get update -qq && apt-get install -y -qq --no-install-recommends binutils libtk8.6 libtcl8.6 >/dev/null
python -c "import tkinter; tkinter.Tcl()"  # verifica che tkinter funzioni
python -m pip install -q --root-user-action=ignore --upgrade pip
python -m pip install -q --root-user-action=ignore pyinstaller "yt-dlp[default]" av deno

cd "$WORK"
python -m PyInstaller --noconfirm --clean --onedir --windowed --name "$NAME" \
  --collect-submodules yt_dlp --collect-all yt_dlp_ejs --collect-all av --collect-data certifi \
  --add-data "$SRC/assets:assets" \
  --distpath "$WORK/dist" --workpath "$WORK/build" --specpath "$WORK/build" \
  "$SRC/app.pyw"

# yt-dlp anche come cartella esterna: il pulsante «Aggiorna componente YouTube» lo sostituisce lì
mkdir -p "$OUT/lib" "$OUT/bin"
python - "$OUT/lib" <<'EOF'
import os, shutil, sys, yt_dlp, yt_dlp_ejs
for mod in (yt_dlp, yt_dlp_ejs):
    src = os.path.dirname(mod.__file__)
    shutil.copytree(src, os.path.join(sys.argv[1], os.path.basename(src)),
                    ignore=shutil.ignore_patterns("__pycache__"))
EOF
# deno: il motore JavaScript che serve a yt-dlp con YouTube
cp "$(python -c 'import deno; print(deno.find_deno_bin())')" "$OUT/bin/deno"
chmod 755 "$OUT/bin/deno" "$OUT/$NAME"
cp "$SRC/LEGGIMI.md" "$OUT/"

mkdir -p "$SRC/dist"
TAR="$SRC/dist/GerardPodcastSync-linux-$ARCH.tar.gz"
tar -czf "$TAR" -C "$WORK/dist" "$NAME"
chmod 666 "$TAR" 2>/dev/null || true
echo
echo "Pronto: $TAR ($(du -h "$TAR" | cut -f1))"
