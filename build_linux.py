"""Costruisce la versione portable Linux con Docker: dist/GerardPodcastSync-linux-x86_64.tar.gz

Uso:  python build_linux.py            (serve Docker; funziona da Windows e da Linux)
      python build_linux.py arm64      versione per processori ARM 64 bit (serve l'emulazione ARM in Docker)
"""
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
IMAGE = "python:3.12-slim-bullseye"  # glibc 2.31: funziona su Debian 11+, Ubuntu 20.04+ e simili


def main():
    platform = "linux/arm64" if "arm64" in sys.argv[1:] else "linux/amd64"
    env = dict(os.environ, MSYS_NO_PATHCONV="1")
    subprocess.check_call(["docker", "run", "--rm", "--platform", platform, "-v", f"{HERE}:/src", "-w", "/src",
                           IMAGE, "bash", "linux/build-portable.sh"], env=env)


if __name__ == "__main__":
    main()
