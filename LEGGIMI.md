# Gerard Podcast Sync

Trasforma canali e playlist YouTube in feed podcast solo audio (m4a) per qualunque app di podcast.
Quando aggiungi un podcast il computer scarica le puntate in anticipo, così sono già pronte quando il telefono
le chiede (ad esempio appena arrivi a casa).

Si usa da una finestra, uguale su **Windows** e su **Linux**: lista dei feed con stato e azioni, trasferimenti in
corso con le barre (blu = da YouTube, verde = al dispositivo) e registro. Entrambe le versioni sono portable:
nessuna installazione, nessun permesso di amministratore.

---

## Windows

Estrai `GerardPodcastSync.zip` dove vuoi e avvia **GerardPodcastSync.exe**. Dentro ci sono già
Python, yt-dlp e node.exe. Nella finestra c'è la casella "Avvia con Windows".

**Firewall**: il telefono deve poter raggiungere il PC sulla porta del programma (8765 se non l'hai cambiata).
Da PowerShell **come amministratore**:

    New-NetFirewallRule -DisplayName "Gerard Podcast Sync" -Direction Inbound -Protocol TCP -LocalPort 8765 -RemoteAddress LocalSubnet -Action Allow -Profile Domain,Private

## Linux

Scarica il pacchetto dalla pagina [Releases](https://github.com/gerardpepper/GerardPodSync/releases/latest):
`GerardPodcastSync-linux-x86_64.tar.gz` per PC Intel/AMD, `GerardPodcastSync-linux-aarch64.tar.gz` per
ARM 64 bit (Raspberry Pi 3/4/5 con sistema a 64 bit). Poi:

    tar -xzf GerardPodcastSync-linux-*.tar.gz
    ./gerard-podsync/gerard-podsync

Dentro c'è già tutto (Python, yt-dlp, PyAV, deno). Serve un desktop grafico; funziona con distribuzioni del 2020
o più recenti (Debian 11+, Ubuntu 20.04+, Linux Mint / LMDE, Raspberry Pi OS Bullseye+, Fedora, ecc.).

- Al primo avvio compare **Gerard Podcast Sync** nel menu delle applicazioni.
- La casella "Avvia all'accesso" lo fa partire da solo (ridotto a icona) quando entri nel desktop.
- I dati restano nella cartella `gerard-podsync/data`: per aggiornare basta estrarre il pacchetto nuovo sopra
  quello vecchio, a programma chiuso.
- Se il computer ha un firewall attivo, la porta (8765) va aperta per la rete di casa.

---

## Aggiungere un feed all'app di podcast
1. Copia l'indirizzo del feed (icona "copia" sulla riga), es. `http://192.168.x.x:8765/feed/nome-canale.xml`.
2. Nell'app di podcast: aggiungi podcast tramite URL e incolla l'indirizzo.
3. Il telefono deve poter raggiungere il computer (stessa rete, oppure una VPN come Tailscale).

Se nel registro non compare "Richiesta feed da …" quando aggiorni dall'app, il telefono non raggiunge il computer:
firewall, Wi-Fi che isola i dispositivi, oppure (iPhone) Impostazioni > app di podcast > "Rete locale" disattivato.

## Come funziona
- Ogni N minuti il programma controlla le nuove puntate (video riservati agli abbonati e live programmate sono esclusi).
- Il feed contiene **tutte** le puntate del canale/playlist.
- **Download in anticipo**: appena aggiungi un podcast, il programma scarica le puntate una alla volta, dalla più
  recente (nella colonna Stato: "Scarico le puntate (12 di 85)"); a ogni controllo scarica anche quelle nuove.
  Quando il telefono chiede una puntata già pronta, la riceve subito.
- **Cartella delle puntate**: di base `data\puntate` accanto al programma. Con **Cambia…** puoi sceglierne un'altra
  (anche su un altro disco): le puntate già scaricate vengono spostate lì. Accanto vedi spazio usato e libero.
  Se sul disco restano meno di 2 GB liberi, il download in anticipo si mette in pausa.
- **Cancella puntate scaricate** (icona con la scopa sulla riga): libera lo spazio di quel podcast. Le puntate
  restano nel feed: se il telefono ne chiede una, viene scaricata al momento (10-30 secondi). Da lì in poi vengono
  scaricate in anticipo solo le puntate nuove.
- Una puntata dell'ordine di un'ora occupa 40-130 MB.
- **Indirizzo e porta** si possono cambiare in alto nella finestra. Se li cambi, i feed nell'app di podcast vanno reinseriti.
- **Nomi doppi**: l'indirizzo del feed nasce dal nome (es. `doppiopasso-podcast`). Se aggiungi un feed con un nome
  già usato, il programma lo segnala e aggiunge una parte casuale (es. `doppiopasso-podcast-6622`).
- Se YouTube cambia qualcosa e i download smettono di funzionare: **Aggiorna componente YouTube** e riavvia.

## Per chi sviluppa
- `podcore.py` motore e server dei feed, `app.pyw` finestra (Windows e Linux), `assets/` icona.
- `build.py` crea la versione portable Windows in `dist\`; `build_linux.py` (serve Docker) crea quella Linux,
  `dist/GerardPodcastSync-linux-x86_64.tar.gz`, usando `linux/build-portable.sh`.
- Una nuova versione si pubblica con un tag (`git tag v1.0.2 && git push origin v1.0.2`): GitHub costruisce i
  pacchetti Linux (x86_64 e ARM64) e li allega alla Release da solo.
- Senza exe su Windows: `Avvia Gerard Podcast Sync.vbs` (usa il Python in `.venv\`).
