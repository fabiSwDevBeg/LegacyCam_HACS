# Rilevamento di volti e persone

Il servizio locale riceve da LegacyCam un fotogramma JPEG al secondo per telecamera abilitata. Usa la cascata frontale Haar di OpenCV per i volti e **YOLOX-S**, addestrato su COCO, per le persone. Restituisce le coordinate dei riquadri senza identificare le persone. La precisione dipende anche dalla risoluzione e dalla posizione del soggetto. [Modello YOLOX-S di OpenCV Zoo](https://huggingface.co/opencv/object_detection_yolox)

La build scarica i pesi ufficiali e ne verifica il checksum. L’inferenza usa la CPU del server e funziona in locale.

## Aggiornamento di un servizio esistente

Sostituisci i file del rilevatore nella directory usata come contesto di build da Compose. Dalla directory del progetto, ricostruisci e riavvia soltanto il servizio.

```bash
docker compose up -d --build --no-deps legacycam-detector
```

L'endpoint rimane `http://legacycam-detector:8091/detect` e la risposta contiene i riquadri per `faces` e `people`.

### Sensibilità delle persone

La soglia iniziale è `0.45`. Se serve tararla, imposta `LEGACYCAM_PERSON_CONFIDENCE` nell'ambiente del servizio Compose. Un valore più alto filtra rilevamenti meno sicuri. Un valore più basso può recuperare persone parzialmente visibili e aumentare i falsi positivi. Cambia la soglia dopo aver verificato una scena vuota e una persona seduta nella stessa inquadratura.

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
