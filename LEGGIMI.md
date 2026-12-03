# Gerard Podcast Sync

Trasforma canali e playlist YouTube in feed podcast solo audio (m4a) per qualunque app di podcast.
Il computer fa solo da "ponte": le puntate si scaricano sul telefono, non restano sul computer.

Funziona in tre modi:
- **Windows**: programma con finestra (versione portable, nessuna installazione);
- **Linux portable**: un archivio da estrarre e avviare come utente normale, **senza sudo**;
- **Linux servizio**: installato con sudo come servizio di sistema sempre acceso.

Su Linux si gestisce dalla **pagina web**, apribile anche dal telefono.

La pagina web c'è anche nella versione Windows (pulsante "Apri pagina web").

---

## Windows

Estrai `GerardPodcastSync.zip` dove vuoi e avvia **GerardPodcastSync.exe**. Dentro ci sono già
Python, yt-dlp e node.exe. Nella finestra c'è la casella "Avvia con Windows".

**Firewall**: il telefono deve poter raggiungere il PC sulla porta del programma (8765 se non l'hai cambiata).
Da PowerShell **come amministratore**:

    New-NetFirewallRule -DisplayName "Gerard Podcast Sync" -Direction Inbound -Protocol TCP -LocalPort 8765 -RemoteAddress LocalSubnet -Action Allow -Profile Domain,Private

## Linux portable (senza sudo)

Scarica il pacchetto dalla pagina [Releases](https://github.com/gerardpepper/GerardPodSync/releases/latest):
`GerardPodcastSync-linux-x86_64.tar.gz` per PC e server Intel/AMD, `GerardPodcastSync-linux-aarch64.tar.gz` per
ARM 64 bit (Raspberry Pi 3/4/5 con sistema a 64 bit). Poi sulla macchina Linux:

    tar -xzf GerardPodcastSync-linux-*.tar.gz
    cd gerard-podsync
    ./gerard-podsync start

Dentro c'è già tutto (Python, yt-dlp, PyAV, deno): non serve installare niente. Funziona con distribuzioni del 2020
o più recenti (Debian 11+, Ubuntu 20.04+, Raspberry Pi OS Bullseye+, Fedora, ecc.).

Una nuova versione si pubblica con un tag (`git tag v1.0.1 && git push origin v1.0.1`): GitHub costruisce i due
pacchetti e li allega alla Release da solo.
I dati restano nella cartella `data` accanto al programma.

| Comando | Cosa fa |
|---|---|
| `./gerard-podsync start` | avvia in background e stampa l'indirizzo della pagina |
| `./gerard-podsync stop` | ferma |
| `./gerard-podsync status` | dice se è avviato e lo stato dei feed |
| `./gerard-podsync log` | registro in tempo reale (Ctrl+C per uscire) |
| `./gerard-podsync autostart on` | avvio automatico a ogni accensione (`off` per toglierlo) |
| `./gerard-podsync password` | imposta la password della pagina, per aprirla dal telefono |
| `./gerard-podsync list` / `add URL [NOME]` / `remove ID` | gestione dei feed da terminale |
| `./gerard-podsync run` | avvia in primo piano (si ferma con Ctrl+C) |

L'avvio automatico usa `cron` (`@reboot`), quindi non servono permessi di amministratore. Se il computer ha un
firewall attivo, la porta (8765) va aperta da chi lo amministra.

## Linux servizio (con sudo)

Serve una distribuzione con **systemd** e **Python 3.11 o più recente** (Debian 12, Ubuntu 24.04,
Raspberry Pi OS Bookworm e successive vanno bene). Su Ubuntu 22.04, che ha Python 3.10, lo script propone di
installare `python3.11`. Processori: x86_64 oppure ARM 64 bit (aarch64).

    git clone https://github.com/gerardpepper/GerardPodSync.git
    cd GerardPodSync
    sudo ./linux/install.sh

Lo script:
- copia il programma in `/opt/gerard-podsync` e installa lì yt-dlp, PyAV e deno (con pip, niente pacchetti di sistema
  a parte il modulo venv di Python, che propone di installare se manca);
- crea l'utente di sistema `gerardpodsync` e la cartella dati `/var/lib/gerard-podsync`;
- crea e avvia il servizio `gerard-podsync`, che riparte da solo a ogni accensione;
- chiede una password per la pagina di gestione e, se il firewall `ufw` è attivo, se aprire la porta alla rete locale.

Alla fine stampa l'indirizzo della pagina, ad esempio `http://192.168.1.20:8765/admin`.

**Aggiornare**: `git pull` e di nuovo `sudo ./linux/install.sh` (i dati restano).
**Disinstallare**: `sudo ./linux/install.sh --uninstall`.

Comandi utili:

| Comando | Cosa fa |
|---|---|
| `gerard-podsync log` | registro in tempo reale |
| `gerard-podsync status` | stato del servizio |
| `sudo gerard-podsync restart` | riavvia il servizio |
| `sudo gerard-podsync password` | imposta o rimuove la password della pagina |
| `sudo gerard-podsync list` | elenca i feed |
| `sudo gerard-podsync add URL [NOME]` | aggiunge un canale o una playlist |
| `sudo gerard-podsync remove ID` | rimuove un feed |

## La pagina di gestione (`/admin`)

Le stesse funzioni della finestra Windows: lista dei feed con stato, aggiungi/rinomina/aggiorna/copia/rimuovi,
trasferimenti in corso con le barre (blu = da YouTube, verde = al dispositivo), registro e impostazioni
(indirizzo, porta, intervallo dei controlli, password, aggiornamento del componente YouTube).

**Accesso**: dal computer su cui gira il programma si apre sempre. Da altri dispositivi solo dopo aver impostato
una **password** (nelle Impostazioni della pagina, oppure `sudo gerard-podsync password` su Linux).
Senza password la pagina risponde "gestione non disponibile". I feed e l'audio invece sono sempre raggiungibili
dalla rete, altrimenti l'app di podcast non potrebbe scaricarli.

La pagina usa http semplice: va bene in casa, ma non esporla su Internet.

---

## Aggiungere un feed all'app di podcast
1. Copia l'indirizzo del feed (icona "copia" sulla riga), es. `http://192.168.x.x:8765/feed/nome-canale.xml`.
2. Nell'app di podcast: aggiungi podcast tramite URL e incolla l'indirizzo.
3. Il telefono deve essere sulla stessa rete del computer.

Se nel registro non compare "Richiesta feed da …" quando aggiorni dall'app, il telefono non raggiunge il computer:
firewall, Wi-Fi che isola i dispositivi, oppure (iPhone) Impostazioni > app di podcast > "Rete locale" disattivato.

## Come funziona
- Ogni N minuti il programma controlla le nuove puntate (video riservati agli abbonati e live programmate sono esclusi).
- Il feed contiene **tutte** le puntate del canale/playlist.
- Quando l'app scarica una puntata, il computer prende l'audio da YouTube (circa 10-30 secondi) e lo passa al telefono.
  Il file temporaneo viene cancellato da solo 2 ore dopo, e comunque a ogni riavvio del programma.
- Restano salvati solo la configurazione e l'elenco delle puntate: spegnendo e riaccendendo il feed riparte com'era.
- **Indirizzo e porta** si possono cambiare. Se li cambi, i feed nell'app di podcast vanno reinseriti.
- **Nomi doppi**: l'indirizzo del feed nasce dal nome (es. `doppiopasso-podcast`). Se aggiungi un feed con un nome
  già usato, il programma lo segnala e aggiunge una parte casuale (es. `doppiopasso-podcast-6622`).
- Se YouTube cambia qualcosa e i download smettono di funzionare: **Aggiorna componente YouTube** e riavvia.

## Per chi sviluppa
- `podcore.py` motore e server web, `web/admin.html` pagina di gestione, `app.pyw` finestra Windows,
  `server.py` avvio senza finestra e comandi da terminale, `linux/install.sh` installazione come servizio.
- `build.py` crea la versione portable Windows in `dist\`; `build_linux.py` (serve Docker) crea quella Linux,
  `dist/GerardPodcastSync-linux-x86_64.tar.gz`, usando `linux/build-portable.sh`.
- Senza exe su Windows: `Avvia Gerard Podcast Sync.vbs` (usa il Python in `.venv\`).
- Prova del servizio senza installarlo: `python server.py --data-dir ./prova`.
