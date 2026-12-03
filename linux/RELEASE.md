## Novità
- **Download in anticipo**: appena aggiungi un podcast le puntate vengono scaricate sul computer, dalla più
  recente, e a ogni controllo anche quelle nuove. Quando il telefono le chiede sono già pronte.
- **Cartella delle puntate** con "Cambia…" (anche su un altro disco), "Apri" e lo spazio usato e libero.
- **Cancella puntate scaricate** (icona con la scopa): libera spazio; da lì in poi scarica in anticipo solo le nuove.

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
