# Rilevamento di volti e persone

Il servizio locale riceve da LegacyCam un fotogramma JPEG al secondo per telecamera abilitata. Usa la cascata frontale Haar di OpenCV per i volti e il suo modello HOG/SVM per le persone. Restituisce le coordinate dei riquadri. Il rilevamento è generico e non identifica le persone. La precisione dipende anche dalla risoluzione e dalla posizione del soggetto.

## Home Assistant Container

Aggiungi il servizio a un progetto Compose in cui condivida la rete Docker con Home Assistant. Conserva questa directory accanto al file Compose come `detector/`.

```yaml
services:
  legacycam-detector:
    build: ./detector
    restart: unless-stopped
```

Per una rete condivisa, usa `http://legacycam-detector:8091/detect` nelle opzioni di LegacyCam. Se Home Assistant usa la rete host su Linux, pubblica la porta del servizio solo su `127.0.0.1:8091` e configura `http://127.0.0.1:8091/detect`.

Apri **LegacyCam → Configura → Rilevamento** e attiva **Rileva volti** o **Rileva persone**. In **Indicatori video** scegli quali riquadri mostrare in diretta e quali salvare nei nuovi video. Il servizio non accede all'indirizzo della telecamera.

Per la versione di Home Assistant in uso, il servizio è fornito come contenitore Docker separato. Gli indicatori di movimento, il timestamp e le registrazioni funzionano anche senza il servizio.
