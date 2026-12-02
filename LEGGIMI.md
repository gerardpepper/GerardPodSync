# Gerard Podcast Sync

Trasforma canali e playlist YouTube in feed podcast solo audio (m4a) per iCatcher o qualunque app podcast.
Il PC fa solo da "ponte": le puntate si scaricano sul telefono, non restano su Windows.

## Avvio (versione portable)
Estrai `GerardPodcastSync.zip` dove vuoi e avvia **GerardPodcastSync.exe**. Non serve installare niente:
dentro ci sono già Python, yt-dlp e node.exe. Nella finestra c'è la casella "Avvia con Windows".

## Aggiungere un feed in iCatcher
1. Nella finestra seleziona il feed e premi **Copia indirizzo feed** (es. `http://192.168.x.x:8765/feed/nome-canale.xml`).
2. In iCatcher: aggiungi podcast tramite URL e incolla l'indirizzo.
3. Il telefono deve essere sulla stessa rete Wi-Fi del PC.

## Firewall di Windows
Il telefono deve poter raggiungere il PC sulla porta del programma (8765 se non l'hai cambiata).
Da PowerShell **come amministratore** (sostituisci la porta se l'hai cambiata):

    New-NetFirewallRule -DisplayName "Gerard Podcast Sync" -Direction Inbound -Protocol TCP -LocalPort 8765 -RemoteAddress LocalSubnet -Action Allow -Profile Domain,Private

Nel registro in basso compare una riga per ogni richiesta che arriva dal telefono: se non compare nulla,
il telefono non raggiunge il PC (firewall, Wi-Fi che isola i dispositivi, oppure su iPhone
Impostazioni > iCatcher > "Rete locale" disattivato).

## Come funziona
- Ogni N minuti il programma controlla le nuove puntate (video riservati agli abbonati e live programmate sono esclusi).
- Il feed contiene **tutte** le puntate del canale/playlist.
- Quando iCatcher scarica una puntata, il PC prende l'audio da YouTube (circa 10-30 secondi) e lo passa al telefono.
  Il file temporaneo sul PC viene cancellato da solo 2 ore dopo, e comunque a ogni riavvio del programma.
- In `data\` restano solo la configurazione e l'elenco delle puntate: spegnendo e riaccendendo il PC
  il feed riparte con tutte le puntate.
- **Indirizzo e porta** si cambiano in alto nella finestra. Se li cambi, i feed in iCatcher vanno reinseriti.
- **Nomi doppi**: l'indirizzo del feed nasce dal nome (es. `doppiopasso-podcast`). Se aggiungi un feed con un nome
  già usato, il programma lo segnala e aggiunge una parte casuale (es. `doppiopasso-podcast-6622`).
- Se YouTube cambia qualcosa e i download smettono di funzionare, premi **Aggiorna yt-dlp** e riavvia.

## Per chi sviluppa
- `app.pyw` finestra, `podcore.py` motore, `build.py` crea la versione portable in `dist\`.
- Senza exe: `Avvia Gerard Podcast Sync.vbs` (usa il Python in `.venv\`).
