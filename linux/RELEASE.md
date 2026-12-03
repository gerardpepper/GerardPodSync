## Linux

Scarica il pacchetto adatto al tuo processore:
- `GerardPodcastSync-linux-x86_64.tar.gz` per PC Intel/AMD
- `GerardPodcastSync-linux-aarch64.tar.gz` per ARM 64 bit (Raspberry Pi 3/4/5 con sistema a 64 bit)

Poi sulla macchina Linux:

```bash
tar -xzf GerardPodcastSync-linux-*.tar.gz
./gerard-podsync/gerard-podsync
```

Si apre la stessa finestra della versione Windows. Dentro c'è già tutto (Python, yt-dlp, PyAV, deno): non serve
installare niente né usare sudo. Al primo avvio il programma compare nel menu delle applicazioni; la casella
"Avvia all'accesso" lo fa partire da solo quando entri nel desktop.

Per aggiornare: chiudi il programma ed estrai il pacchetto nuovo sopra quello vecchio (i dati restano).

Funziona con distribuzioni del 2020 o più recenti (Debian 11+, Ubuntu 20.04+, Linux Mint / LMDE,
Raspberry Pi OS Bullseye+). Dettagli nel file LEGGIMI.md.
