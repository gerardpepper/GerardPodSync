"""Costruisce la versione portable in dist\\GerardPodcastSync (e lo zip).

Uso:  .venv\\Scripts\\python build.py
"""
import os
import shutil
import subprocess
import sys

import yt_dlp
import yt_dlp_ejs

HERE = os.path.dirname(os.path.abspath(__file__))
NAME = "GerardPodcastSync"
OUT = os.path.join(HERE, "dist", NAME)


def main():
    subprocess.check_call([
        sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--windowed", "--onedir",
        "--name", NAME,
        "--collect-submodules", "yt_dlp",   # analisi delle dipendenze di yt-dlp
        "--collect-all", "yt_dlp_ejs",
        "--collect-all", "av",
        "--collect-data", "certifi",
        "--add-data", os.path.join(HERE, "web") + os.pathsep + "web",   # pagina di gestione
        "--distpath", os.path.join(HERE, "dist"),
        "--workpath", os.path.join(HERE, "build"),
        "--specpath", os.path.join(HERE, "build"),
        os.path.join(HERE, "app.pyw"),
    ], cwd=HERE)

    # yt-dlp anche come cartella esterna, così si può aggiornare senza ricostruire l'exe
    lib = os.path.join(OUT, "lib")
    for mod in (yt_dlp, yt_dlp_ejs):
        src = os.path.dirname(mod.__file__)
        shutil.copytree(src, os.path.join(lib, os.path.basename(src)), dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns("__pycache__"))

    # node.exe per le verifiche JavaScript di YouTube
    node = shutil.which("node")
    if not node:
        sys.exit("node.exe non trovato: installa Node.js e riprova")
    os.makedirs(os.path.join(OUT, "bin"), exist_ok=True)
    shutil.copy2(node, os.path.join(OUT, "bin", "node.exe"))

    # configurazione e feed già presenti (senza audio)
    for sub in ("config.json", "feeds"):
        src = os.path.join(HERE, "data", sub)
        dst = os.path.join(OUT, "data", sub)
        if os.path.isdir(src):
            shutil.copytree(src, dst, dirs_exist_ok=True)
        elif os.path.exists(src):
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy2(src, dst)

    shutil.copy2(os.path.join(HERE, "LEGGIMI.md"), os.path.join(OUT, "LEGGIMI.md"))
    zip_path = shutil.make_archive(os.path.join(HERE, "dist", NAME), "zip", os.path.join(HERE, "dist"), NAME)
    print("\nPronto:", OUT, "\nZip:", zip_path)


if __name__ == "__main__":
    main()
