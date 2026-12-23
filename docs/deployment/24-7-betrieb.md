# 24/7-Betrieb und Roadmap (Stand: 22.12.2026)

Ziel: ein persönlicher Assistent, der dauerhaft auf einem Server läuft und nur
vom iPhone aus gesteuert wird (Telegram als Hauptkanal, die installierbare
Web-App als zweiter Weg).

## 1. Was heute vorhanden ist

| Baustein | Stand | Ort |
|---|---|---|
| Telegram (Antworten, Allowlist, `telegram:default` für geplante Läufe) | fertig | `channels/telegram.py`, `tools/channel_tools.py` |
| Scheduler (cron/interval), Aufgaben in SQLite (`agents.db`) | fertig | `agents/scheduler.py`, `agents/manager.py` |
| `/health` (503 bei totem Modell-Backend oder Scheduler, meldet Kanalstatus) | fertig | `server/routes.py` |
| Kanal-Watchdog: verbindet Telegram nach Ausfall mit Backoff neu | neu | `server/channel_watchdog.py` |
| Verschlüsselte Backups von `OPENJARVIS_HOME` in ein privates GitHub-Repo | fertig | `server/persistence.py` |
| Keepalive gegen Einschlafen (Render Free) | fertig | `server/keepalive.py` |
| Kostenbremse für jeden Modellaufruf | fertig | `server/budget.py` |
| Log-Schwärzung (Tokens, Zugangsdaten, E-Mail-Adressen), auch für Drittbibliotheken und uvicorn | neu | `cli/log_config.py`, `security/credential_stripper.py` |
| systemd: Neustart immer, Health-Check-Timer | neu | `deploy/systemd/` |
| Docker Compose: dauerhaftes Daten-Volume, Healthcheck | neu | `deploy/docker/docker-compose.yml` |

## 2. Betriebsvarianten und Kosten

| Variante | Kosten | Zuverlässigkeit | Bemerkung |
|---|---|---|---|
| Render Free (aktuell) | 0 € | mittel | Dateisystem flüchtig (Backups alle 10 min), Keepalive nötig, ~744 von 750 Freistunden/Monat, Neustarts bei jedem Deploy |
| Kleiner VPS (z. B. 2 vCPU/2–4 GB) mit systemd | ca. 4–6 €/Monat | hoch | dauerhafte Festplatte, kein Einschlafen, keine Freistunden-Grenze; empfohlen für echten 24/7-Betrieb |
| Oracle Cloud Always Free (ARM) | 0 € | mittel–hoch | Verfügbarkeit von Kapazität schwankt, Konto kann bei Inaktivität eingeschränkt werden |
| Eigener Rechner/Raspberry Pi | Strom | abhängig vom Heimnetz | kein öffentlicher Port nötig, da Telegram per Long Polling arbeitet |

Telegram braucht keinen öffentlichen Webhook: Long Polling funktioniert auch
hinter NAT. Die Web-App braucht dagegen einen erreichbaren Port (oder einen
Tunnel).

## 3. Einrichtung auf einem VPS (systemd)

```bash
sudo cp deploy/systemd/openjarvis.service deploy/systemd/openjarvis-healthcheck.* /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now openjarvis openjarvis-healthcheck.timer
```

**Wichtig für das Gedächtnis:** `uv sync --extra server` installiert die
native Erweiterung `openjarvis_rust` nicht. Ohne sie ist das
Gedächtnis-Backend nicht verfügbar (`MemoryBackendUnavailable`). Auf dem VPS
einmalig bauen (braucht rustc ≥ 1.88), das Docker-Image macht das schon:

```bash
uv run maturin develop --release -m rust/crates/openjarvis-python/Cargo.toml
uv run python -c "from openjarvis._rust_bridge import RUST_AVAILABLE; print(RUST_AVAILABLE)"
```

`/etc/openjarvis/env` (Modus 0600, nie ins Repo):

```
OPENJARVIS_API_KEY=<eigener Schlüssel>
OPENJARVIS_CHANNEL=telegram
TELEGRAM_BOT_TOKEN=<Bot-Token>
OPENJARVIS_TELEGRAM_ALLOWED_CHAT_IDS=<genau eine Chat-ID>
OPENROUTER_API_KEY=<Schlüssel eines kostenlosen Modells>
OPENJARVIS_BUDGET_MAX_COST_USD_PER_MONTH=5
```

- **Neustarts:** `Restart=always` deckt Abstürze ab, der Timer startet einen hängenden Prozess neu, wenn `/health` dreimal scheitert.
- **Aufgaben:** Sie liegen in `~/.openjarvis/agents.db` auf der Festplatte; Backups sind dort optional.

Auf Render: die auskommentierten Telegram-Variablen in `render.yaml` im
Dashboard setzen, dann hängt der Bot nicht mehr davon ab, dass `config.toml`
aus dem Backup wiederhergestellt wurde.

## 4. Bekannte Lücken im Dauerbetrieb

1. **Verpasste Termine:** Läufe, die während einer Ausfallzeit fällig waren, werden nicht nachgeholt; Intervall-Agenten starten nach einem Neustart erst nach einem vollen Intervall.
2. **Backup-Fenster:** Auf Render gehen bei einem Absturz bis zu 10 Minuten an Änderungen verloren (beim geordneten Herunterfahren wird gesichert).
3. **Nur ein Prozess:** Läuft ein zweiter Server mit demselben Bot-Token, meldet Telegram 409 Conflict. Pro Bot-Token also nur eine Instanz.
4. **Kein Alarm aufs iPhone:** Bei Ausfall gibt es noch keine Benachrichtigung. Ein GitHub-Actions-Zeitplan scheidet aus (siehe Lücke 5); geeignet ist ein externer kostenloser Uptime-Monitor mit App- oder E-Mail-Benachrichtigung, der `/health` alle paar Minuten abfragt.
5. **CI eingeschränkt:** GitHub hat Actions für das Repository wegen der Actions-Nutzung eingeschränkt; seit dem 10.12. laufen keine Workflows (auch nicht für Pull Requests). Hauptursache war der 10-Minuten-Zeitplan von `keepalive.yml`, der nur noch manuell startet. Bis die Einschränkung aufgehoben ist, Änderungen lokal testen.

## 5. Nächste Erweiterungen (noch nicht umgesetzt)

### Langzeitgedächtnis
- **Vorhanden:** `memory/service.py` (Hintergrund-Extraktion von Fakten), `memory/store.py`, Memory-Tools (`memory_*`).
- **Nächste Schritte:**
  - im Server aktivieren
  - Speicherort in die Backups aufnehmen (liegt bereits unter `OPENJARVIS_HOME`)
  - Datenschutzfilter vor dem Speichern prüfen
  - Telegram-Befehle „merke dir …“ und „vergiss …“
- **Kosten:** Extraktion läuft über dasselbe Modell, das Budget greift.

### Autonome Agenten
- **Vorhanden:** Scheduler, `proactive_agent.py`, `morning_digest.py`, Freigaben (`server/approval_routes.py`), Fähigkeiten-Richtlinie (`security/capabilities.py`).
- **Nächste Schritte:**
  - einen Agenten „Tagesbriefing“ (cron 07:00, `channel_send` an `telegram:default`) anlegen
  - riskante Aktionen grundsätzlich über Freigabe per Telegram-Antwort (ja/nein) laufen lassen
  - Nachholen verpasster Läufe (siehe Lücke 1)

### Kalender und E-Mail
- **Vorhanden:**
  - Kalender: `connectors/gcalendar.py`, `apple_calendar.py`, `outlook.py`
  - E-Mail: `gmail.py`, `gmail_imap.py`, `imap.py`
  - Aufgaben: `google_tasks.py`
  - OAuth: `oauth.py`
- **Nächste Schritte:**
  - Lesezugriff zuerst: IMAP mit App-Passwort ist ohne Google-Cloud-Projekt am einfachsten
  - Senden und Termine anlegen nur mit Freigabe
  - Zugangsdaten nur als Umgebungsvariablen oder Secrets, nie in `config.toml` im Backup-Repo
- **Kosten:** 0 € (Google- und IMAP-APIs kostenlos im privaten Rahmen).

### Automatisierte TikTok-Videoproduktion
- **Vorhanden:** nichts Spezifisches; Sprachausgabe (TTS) und Spracherkennung sind vorhanden (`speech/`).
- **Benötigt:**
  - Skript-Generierung (Modell)
  - Sprachausgabe (lokales TTS, z. B. Piper, kostenlos)
  - Bild/Video: Vorlagen und Stock-Material mit `ffmpeg`, kein bezahlter Videogenerator
  - Untertitel (Whisper lokal)
  - Rendering braucht CPU/RAM; auf Render Free nicht praktikabel, eher VPS oder eigener Rechner
- **Veröffentlichung:** Die TikTok Content Posting API erfordert eine registrierte App mit Prüfung durch TikTok. Bis dahin: fertiges Video per Telegram ans iPhone schicken und dort manuell hochladen.
- **Rechtliches:** Rechte an Musik und Material sowie die Kennzeichnung von KI-Inhalten beachten.

## 6. Reihenfolge für einen günstigen 24/7-Betrieb

1. Telegram-Variablen auf Render setzen (sofort, 0 €), Kanalstatus über `/health` prüfen.
2. Zeitplan von `keepalive.yml` entfernen (Lücke 5) und die Aufhebung der Actions-Einschränkung abwarten bzw. beim GitHub-Support anfragen.
3. Ausfall-Benachrichtigung über einen externen kostenlosen Uptime-Monitor (0 €).
4. Bei Bedarf an echter Dauerverfügbarkeit: kleinen VPS mit systemd-Units aus `deploy/systemd/` (ca. 5 €/Monat).
5. Dann: Tagesbriefing-Agent → Langzeitgedächtnis → Kalender/E-Mail lesend → Freigaben → TikTok-Pipeline lokal.

## Schutz vor doppelten Ausführungen (Lease und Deliveries)

Telegram-Aufgaben und der Agenten-Scheduler nutzen einen gemeinsamen
Koordinationsspeicher (`openjarvis.coordination`):

- **Lease:** Nur die Instanz, die die Sperre `telegram-tasks` bzw.
  `agent-scheduler` hält, führt Aufgaben aus. Die Sperre läuft nach
  90 Sekunden ab, wird alle 30 Sekunden erneuert und nutzt die Uhr der
  Datenbank.
- **Deliveries:** Vor jeder Ausführung wird ein eindeutiger Schlüssel
  eingetragen (`telegram:<ID>:<Termin>`, `agent:<ID>:cron:<Zeit>`). Nur wer
  ihn als Erster einträgt, führt aus; das gilt auch, wenn zwei Instanzen
  gleichzeitig glauben, die Sperre zu halten.
- **Speicher:** Ohne `OPENJARVIS_COORDINATION_URL` eine lokale Datei
  `coordination.db` (schützt nur auf einem Host). Mit
  `OPENJARVIS_COORDINATION_URL=postgresql://…` eine gemeinsame
  Postgres-Datenbank (z. B. kostenloser Tarif eines Anbieters oder
  selbst betrieben); dafür ist das Extra `coordination` nötig, das im
  Docker-Image enthalten ist. Der Wert ist ein Zugangsdatum und gehört nur
  in das Secrets-Feld des Hosters.
- **Ausfall des Speichers:** Ist die Datenbank nicht erreichbar, wird nichts
  ausgeführt (fail closed); der nächste Durchlauf versucht es erneut. Ist
  eine URL gesetzt, aber der Treiber fehlt, pausieren geplante Aufgaben mit
  einer Fehlermeldung im Log; es gibt keinen stillen Rückfall auf lokalen
  Speicher.

**Verbleibende Risiken:**

- Ohne gemeinsame Datenbank (Standard) sehen sich zwei Render-Instanzen
  während eines Deployments nicht; doppelte Erinnerungen bleiben dort
  möglich.
- Höchstens einmal statt mindestens einmal: Bricht der Server nach dem
  Eintrag in `deliveries`, aber vor dem Versand ab, fällt dieser Termin aus.
- Ist die Datenbank länger als eine Stunde weg, werden fällige Termine als
  verpasst gemeldet statt ausgeführt.
- Intervall-Agenten haben je Instanz leicht verschiedene Startzeiten; für sie
  schützt vor allem die Lease, der Schlüssel nur grob (Zeitfenster).
- Dauert ein Agentenlauf länger als die Lease (90 s), kann eine zweite
  Instanz die Sperre übernehmen und *andere* fällige Agenten starten;
  derselbe Cron-Termin läuft dank Deliveries trotzdem nur einmal.
- Telegram-Polling selbst ist nicht an die Lease gebunden; bei zwei
  Instanzen bleibt der harmlose `getUpdates`-Konflikt.
- Die Tabelle `coordination_deliveries` wächst um einen kleinen Eintrag pro
  Termin; ein Aufräumen alter Einträge ist noch nicht eingebaut.
