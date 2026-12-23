# Cronologia e notifiche di movimento LegacyCam

Gli esempi si riferiscono a una telecamera. Usa gli identificativi della tua istanza, visibili nel dispositivo LegacyCam in Home Assistant.

| Identificativo di esempio | Entità da scegliere |
| --- | --- |
| `camera.legacycam` | Telecamera LegacyCam |
| `binary_sensor.legacycam_online` | LegacyCam Online |
| `binary_sensor.legacycam_motion` | LegacyCam Motion |
| `switch.legacycam_motion_detection` | LegacyCam Motion Detection |
| `notify.mobile_app_mio_telefono` | Azione di notifica dell’app Companion sul telefono |

## Cronologia

1. Copia [motion-history.yaml](motion-history.yaml) nella directory di configurazione di Home Assistant.
2. Sostituisci i tre identificativi di connettività, rilevamento e movimento. Per più telecamere, duplica la voce sotto `- sensor:` e assegna a ciascuna un nome e identificativi `unique_id` e `default_entity_id` propri.
3. Aggiungi questa riga a `configuration.yaml`, accanto agli eventuali include template esistenti.

   ```yaml
   template legacycam_history: !include motion-history.yaml
   ```

4. Verifica la configurazione e ricarica le entità Template oppure riavvia Home Assistant. Aggiungi [history-card.yaml](history-card.yaml) come card manuale e aggiorna gli ID se li hai personalizzati.

Lo storico parte dall’attivazione del sensore. La card distingue movimento, nessun movimento, rilevamento spento, telecamera offline e dati non disponibili. Attiva **Motion Detection** per registrare i cambiamenti di movimento.

## Cronologia di volti e persone

LegacyCam crea automaticamente i sensori **LegacyCam Faces Found** e **LegacyCam People Found** per ogni telecamera. Non servono sensori template. Ogni valore conta i rilevamenti nell’ultimo fotogramma analizzato. Il valore `0` indica una risposta valida senza rilevamenti. Il sensore è `unavailable` quando il rilevamento corrispondente è spento, la telecamera è offline o il servizio locale non risponde.

Aggiungi i due sensori alla card diagnostica oppure usa [vision-history-card.yaml](vision-history-card.yaml). Sostituisci gli ID di esempio con quelli elencati nel dispositivo LegacyCam. Ripeti per ogni telecamera. Il Recorder di Home Assistant registra gli stati dall’attivazione della nuova versione.

## Notifiche sul telefono

Crea un’automazione vuota, apri **Modifica in YAML** e incolla [motion-notification.yaml](motion-notification.yaml). Aggiorna il sensore di movimento, l’azione `notify.mobile_app_…` e l’ID della camera nell’URL. Ogni automazione manda un avviso al primo movimento e aspetta un minuto prima di accettarne un altro.

L’esempio include un’anteprima Android caricata dall’app Companion quando riceve l’avviso. Su iPhone puoi rimuovere `image` o configurare [un allegato dinamico](https://companion.home-assistant.io/docs/notifications/dynamic-content/). Il telefono deve poter raggiungere Home Assistant per caricare l’immagine o aprire il pannello al tocco. Per più telecamere usa un `tag` diverso per ciascuna.

Le notifiche funzionano anche con registrazione e timestamp spenti, purché il rilevamento sia attivo.
