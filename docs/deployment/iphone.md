# OpenJarvis nur mit dem iPhone nutzen (Render + Safari-App)

Diese Anleitung bringt OpenJarvis ohne eigenen Computer auf dein iPhone. Den
Server betreibt [Render](https://render.com/free) kostenlos, das Sprachmodell
kommt aus dem kostenlosen Kontingent der Google-Gemini-API, und deine Daten
liegen verschlüsselt in einem privaten GitHub-Repository. Auf dem iPhone
startest du OpenJarvis wie eine App vom Home-Bildschirm.

Alle Schritte gehen in Safari auf dem iPhone. Kosten: 0 €, solange du nichts
Kostenpflichtiges buchst (siehe [Kosten](#kosten-und-grenzen)).

```
iPhone (Home-Bildschirm-App, Passwort-Anmeldung)
        │  HTTPS
        ▼
Render Free Web Service ── OpenJarvis-Server, Web-App, Agenten + Zeitpläne
        │                       │                         │
        │ GEMINI_API_KEY        │ verschlüsselte Backups  │ hält sich selbst wach
        ▼                       ▼                         ▼
Google Gemini (Free Tier)   privates GitHub-Repo      /health alle 10 Min.
```

## Was der Server kann

| Funktion | Wie sie umgesetzt ist |
|---|---|
| Eigenes App-Symbol | Web-App-Manifest mit OpenJarvis-Symbol; „Zum Home-Bildschirm“ in Safari |
| Anmeldung mit Passwort | Anmeldeseite in der App; Passwort = `OPENJARVIS_API_KEY`. Nach 10 falschen Versuchen ist das Gerät 15 Minuten gesperrt |
| Agenten und Hintergrundaufgaben | laufen auf dem Server, auch wenn dein iPhone aus ist |
| Zeitgesteuerte Aufgaben | Agenten mit Zeitplan (Intervall oder Cron), Zeitzone Europe/Berlin |
| Dauerhafte Speicherung | Alle 10 Minuten (bei Änderungen) und beim Herunterfahren ein verschlüsselter Snapshot ins private Repo; beim Start wird der neueste Snapshot geladen |
| Automatischer Neustart | Render startet den Container neu, wenn er abstürzt oder `/health` fehlschlägt (auch wenn der Zeitplaner ausfällt) |
| Kostenkontrolle | Jede Modell-Anfrage (Chat, Agenten, Zeitpläne) läuft durch ein Budget: 60/Stunde, 400/Tag, 1 Mio. Tokens/Tag, 5 $/Monat geschätzt. Darüber antwortet der Server mit „Budget überschritten“ statt das Modell aufzurufen |
| Wach bleiben | Der Server ruft sich alle 10 Minuten selbst auf, damit Render ihn nicht schlafen legt |

## Was du brauchst

| Konto | Wofür | Kosten |
|---|---|---|
| GitHub (hast du schon) | Dein Fork `Sebastiangehrigt/OpenJarvis` und das private Daten-Repo `Sebastiangehrigt/openjarvis-data` (ist schon angelegt) | kostenlos |
| [Google AI Studio](https://aistudio.google.com/apikey) | Gemini-API-Schlüssel | kostenloses Kontingent |
| [Render](https://dashboard.render.com/register) | Hosting | Free-Plan |

Plane etwa 20 Minuten ein. Halte eine Notizen-App oder deinen Passwort-Manager
bereit: Du sammelst unterwegs drei Geheimnisse.

## Schritt 1: Gemini-Schlüssel erstellen

1. In Safari [aistudio.google.com/apikey](https://aistudio.google.com/apikey)
   öffnen und mit deinem Google-Konto anmelden.
2. Hast du schon einmal einen Schlüssel in einen Chat oder eine Nachricht
   kopiert, lösche ihn hier (Papierkorb-Symbol) und erstelle einen neuen.
3. **Create API key** tippen (falls gefragt: neues Projekt anlegen lassen).
4. Den Schlüssel kopieren und in deinem Passwort-Manager als
   „OpenJarvis Gemini“ speichern.

!!! warning "Kein Billing verknüpfen"
    Verknüpfe in AI Studio **kein Rechnungskonto (Billing)**. Dann bleibt der
    Schlüssel im kostenlosen Kontingent: Ist das Limit erreicht, kommt eine
    Fehlermeldung, aber keine Rechnung.

## Schritt 2: GitHub-Token für die Backups

Der Server braucht einen Schlüssel, der **nur** das Daten-Repo beschreiben darf.

1. In Safari [github.com/settings/personal-access-tokens/new](https://github.com/settings/personal-access-tokens/new)
   öffnen (oder: Profilbild → **Settings** → ganz unten **Developer settings**
   → **Personal access tokens** → **Fine-grained tokens** → **Generate new token**).
2. Ausfüllen:
   - **Token name:** `openjarvis-backup`
   - **Expiration:** die längste angebotene Dauer (z. B. 1 Jahr oder
     „No expiration“). Trage dir das Ablaufdatum in den Kalender ein.
   - **Repository access:** **Only select repositories** →
     `Sebastiangehrigt/openjarvis-data`
   - **Permissions** → **Repository permissions** → **Contents:**
     **Read and write**. Alles andere bleibt bei „No access“
     (Metadata: Read-only wird automatisch gesetzt).
3. **Generate token** tippen, den Token (beginnt mit `github_pat_`)
   kopieren und als „OpenJarvis Backup-Token“ speichern. GitHub zeigt ihn nur
   einmal an.

## Schritt 3: Passwort festlegen

Überlege dir ein Passwort für die Anmeldung, mindestens 12 Zeichen, am besten
vom Passwort-Manager erzeugt (z. B. in der Passwörter-App: **+** →
„Starkes Passwort“). Speichere es als „OpenJarvis Passwort“ mit der Website
`onrender.com`.

## Schritt 4: Server bei Render erstellen

1. [dashboard.render.com/register](https://dashboard.render.com/register)
   öffnen und **mit GitHub** registrieren bzw. anmelden. Wenn Render fragt,
   welchen Repositories es zugreifen darf: **Only select repositories** →
   `OpenJarvis` (das Daten-Repo braucht Render nicht).
2. Direkt [dashboard.render.com/blueprint/new](https://dashboard.render.com/blueprint/new)
   öffnen (oder **New** → **Blueprint**).
3. Das Repository `Sebastiangehrigt/OpenJarvis` auswählen → **Connect**.
4. **Blueprint Name:** `openjarvis`, **Branch:** `main`.
5. Render zeigt den Dienst `openjarvis-server` (Plan **Free**) und fragt nach
   drei Werten. Einfügen:

   | Feld | Wert |
   |---|---|
   | `OPENJARVIS_API_KEY` | dein Passwort aus Schritt 3 |
   | `GEMINI_API_KEY` | der Gemini-Schlüssel aus Schritt 1 |
   | `OPENJARVIS_BACKUP_GITHUB_TOKEN` | der GitHub-Token aus Schritt 2 |

6. Prüfen, dass beim Dienst **Free** steht, dann **Deploy Blueprint** tippen.
   Fragt Render nach einer Kreditkarte, brich ab und melde dich: Der Free-Plan
   braucht laut Render keine.
7. Der erste Build dauert etwa 10–20 Minuten. Unter **Dashboard** →
   `openjarvis-server` → **Events** siehst du den Fortschritt. Fertig ist er,
   wenn dort **Deploy live** steht.
8. Oben auf der Seite des Dienstes steht deine Adresse, z. B.
   `https://openjarvis-server-xxxx.onrender.com`. Speichere sie im
   Passwort-Manager beim Eintrag „OpenJarvis Passwort“.

## Schritt 5: Backup-Schlüssel sichern (wichtig)

Render hat für die Verschlüsselung der Backups einen zufälligen Schlüssel
erzeugt. Ohne ihn lassen sich die Backups nie wieder öffnen, z. B. wenn du den
Dienst einmal neu anlegst.

1. In Render `openjarvis-server` → **Environment** öffnen.
2. Bei `OPENJARVIS_BACKUP_KEY` auf das Auge tippen, den Wert kopieren und als
   „OpenJarvis Backup-Schlüssel“ im Passwort-Manager speichern.
3. Diesen Wert nie ändern: Neue Backups wären sonst nicht mehr mit den alten
   kompatibel.

## Schritt 6: Anmelden und als App installieren

1. Die Adresse aus Schritt 4 in Safari öffnen. War der Dienst gerade nicht
   erreichbar, kann der erste Aufruf etwa eine Minute dauern.
2. Es erscheint **Sign in to OpenJarvis**. Passwort eingeben (Safari bietet es
   aus dem Passwort-Manager an) → **Sign in**.
3. Unten auf **Teilen** (Quadrat mit Pfeil) tippen → **Zum Home-Bildschirm**
   → **Hinzufügen**. Ist „Als Web-App öffnen“ angeboten, eingeschaltet lassen.
4. OpenJarvis jetzt über das neue Symbol starten. Die App öffnet sich ohne
   Safari-Leisten. Falls sie nach dem Passwort fragt, einmal erneut anmelden:
   Die Home-Bildschirm-App hat einen eigenen Speicher.
5. Testnachricht schreiben, z. B. „Was kannst du für mich tun?“.

## Schritt 7: Prüfen, dass alles läuft

In der App rechts oben das Panel-Symbol (System) öffnen. Ganz oben im Abschnitt
**Server** siehst du:

- **Requests / Tokens today**: dein Verbrauch gegenüber dem Budget.
- **Backup: Active**: Backups funktionieren. Steht dort ein Fehler, prüfe den
  GitHub-Token (Schritt 2) – vor allem Repository-Auswahl und
  „Contents: Read and write“.

Nach etwa 10 Minuten erscheint in
[github.com/Sebastiangehrigt/openjarvis-data/releases](https://github.com/Sebastiangehrigt/openjarvis-data/releases)
ein Release `openjarvis-backup` mit einer Datei `openjarvis-home-….ojb`. Das
ist dein verschlüsseltes Backup; es enthält nur Daten, die sich seit dem
letzten Backup geändert haben, sonst wird nichts hochgeladen.

## Zeitgesteuerte Aufgaben anlegen

1. In der App das Menü (links oben) → **Agents** → **New Agent**.
2. Vorlage oder eigenen Agenten wählen, Anweisung eingeben (z. B. „Fasse mir
   jeden Morgen drei Ideen für den Tag zusammen“).
3. Bei **Schedule** wählen:
   - **Interval**: alle X Stunden/Minuten,
   - **Cron**: feste Zeiten, z. B. `0 7 * * *` = täglich 7:00 Uhr
     (Zeitzone Europe/Berlin).
4. Speichern. Der Agent läuft ab jetzt auf dem Server – auch wenn dein iPhone
   aus ist. Ergebnisse und Verlauf siehst du unter **Agents** beim jeweiligen
   Agenten.

Jede Ausführung zählt zum Budget. Ein Agent alle 10 Minuten verbraucht schon
144 Anfragen am Tag – wähle Intervalle sparsam.

### Einmalige Aufgaben über Telegram

Im freigegebenen Telegram-Chat (`OPENJARVIS_TELEGRAM_ALLOWED_CHAT_IDS`)
gibt es drei Befehle. Zeiten gelten für Europe/Berlin:

| Befehl | Wirkung |
|---|---|
| `/aufgabe 05:16 Wetterbericht für heute` | einmalige Aufgabe anlegen; auch `morgen 7:30`, `24.12. 18:00`, `in 20 min` |
| `/aufgaben` | offene Aufgaben mit ID anzeigen |
| `/abbrechen <ID>` | offene Aufgabe abbrechen |

Jarvis bestätigt eine Aufgabe erst, wenn sie gespeichert ist, und nennt dann
ihre 8-stellige ID. Zur fälligen Zeit läuft der Text wie eine normale
Chat-Nachricht durch den Assistenten, und die Antwort kommt in den Chat.
Jede Aufgabe läuft höchstens einmal. War der Server zur fälligen Zeit mehr
als eine Stunde nicht erreichbar, meldet Jarvis die Aufgabe als verpasst,
statt sie verspätet auszuführen. Andere Chats können keine Aufgaben anlegen.

### Wiederkehrende Erinnerungen über Telegram

Wiederkehrende Erinnerungen werden als einfacher Text verschickt, ohne
KI-Modell. Zeiten gelten für Europe/Berlin; Sommer- und Winterzeit werden
automatisch berücksichtigt.

| Befehl | Wirkung |
|---|---|
| `/wiederkehrend täglich 07:30 Tabletten` | jeden Tag |
| `/wiederkehrend werktags 07:00 Text` | Mo bis Fr (auch `wochenende`, `mo-fr`) |
| `/wiederkehrend wöchentlich mo,mi,fr 18:00 Text` | an bestimmten Wochentagen (auch `montags 18:00`) |
| `/wiederkehrend monatlich 1 09:00 Text` | einmal im Monat; Tag 29–31 fällt in kürzeren Monaten auf den letzten Tag |
| `/aufgaben` | alle offenen Aufgaben mit ID, Regel und nächstem Termin |
| `/bearbeiten <ID> werktags 06:45 Text` | Regel, Uhrzeit und Text ändern (bei einmaligen Aufgaben: neue Zeit und Text) |
| `/pausieren <ID>` / `/fortsetzen <ID>` | anhalten und wieder aufnehmen |
| `/löschen <ID>` | endgültig löschen (wie `/abbrechen`) |

Uhrzeiten zwischen 02:00 und 02:59 gibt es am Tag der Umstellung auf
Sommerzeit nicht; die Erinnerung kommt dann eine Stunde später. Bei der
Rückstellung im Herbst kommt sie nur einmal.

**Grenzen bei Ausfällen:**

- Jeder Termin wird nur einmal vergeben: Der nächste Termin wird
  gespeichert, bevor die Erinnerung rausgeht. Scheitert der Versand, fällt
  dieser eine Termin aus und wird nicht wiederholt.
- War der Server länger als eine Stunde weg, kommt für verpasste Termine
  eine einzige Meldung „verpasst“, danach geht es mit dem nächsten
  regulären Termin weiter. Verpasste Termine werden nicht nachgeholt.
- Auf Render Free wird der Speicher alle 10 Minuten und beim geordneten
  Herunterfahren gesichert. Nach einem Absturz kann der Stand bis zu
  10 Minuten zurückliegen; ein Termin aus diesem Zeitfenster kann dann ein
  zweites Mal kommen.
- Laufen kurzzeitig zwei Server (z. B. während eines Deployments), hat jeder
  seinen eigenen Speicher; in diesem Fenster ist eine doppelte Erinnerung
  möglich.

### Fristen und Termine mit proaktiven Erinnerungen

Jarvis meldet sich bei Fristen von selbst, ohne KI-Modell und ohne Kosten:

- `/frist morgen 14:00 Steuererklärung abgeben` legt eine Frist an
  (auch `/termin`). Priorität mit `!niedrig`, `!normal` (Standard), `!hoch`
  oder `!dringend`, z. B. `/frist 24.12. 18:00 !hoch Geschenke abholen`.
- Jarvis schickt eine Vorab-Erinnerung und eine zweite kurz vor dem Termin:
  niedrig 1 Tag / 30 Min., normal 1 Tag / 1 Std., hoch 2 Tage / 2 Std.,
  dringend 3 Tage / 2 Std. vorher. Ist die Frist näher, entfällt die erste.
- `/erledigt <ID>`: danach kommt keine Erinnerung mehr.
  `/fristen` zeigt alle offenen Fristen; sie erscheinen auch unter
  `/aufgaben`. `/löschen <ID>` entfernt eine Frist.
- `/ruhezeit 22:00-07:00` (oder `aus`): Erinnerungen in der Ruhezeit kommen
  zum Ende der Ruhezeit, oder kurz vor ihrem Beginn, wenn die Frist sonst
  vorbei wäre. `!dringend` kommt immer. Einmalige und wiederkehrende
  Aufgaben kommen weiterhin genau zur gewählten Zeit.
- `/name Sebastian` legt die persönliche Ansprache fest (alternativ die
  Umgebungsvariable `OPENJARVIS_USER_NAME`).

Grenzen: Jede Erinnerung wird vor dem Versand fest vergeben und höchstens
einmal gesendet; scheitert der Versand, wird sie nicht wiederholt. Fristen,
die mehr als einen Tag abgelaufen sind, werden still geschlossen (z. B. nach
einem längeren Serverausfall). Für Ausfälle und mehrere Instanzen gelten
dieselben Grenzen wie bei den Aufgaben (siehe 24/7-Betrieb).
### Sprachnachrichten (optional, offline)

Jarvis kann deutsche Sprachnachrichten verstehen und zusätzlich zur
Textantwort mit einer Sprachnachricht antworten. Alles läuft offline auf dem
Server: faster-whisper erkennt die Sprache, Piper spricht mit einer
deutschen Stimme (`de_DE-thorsten-medium`). Es fallen keine API-Kosten an.
Jarvis verarbeitet nur Sprachnachrichten, die du schickst; ein Mikrofon wird
nie abgehört.

Einschalten (beides nötig):

1. Image mit Sprachpaket bauen: Build-Argument `OPENJARVIS_VOICE_EXTRA=1`
   (macht das Image etwa 150 MB größer; Piper steht unter GPL-3.0).
2. Umgebungsvariable `OPENJARVIS_VOICE=1`. Optional:
   `OPENJARVIS_STT_MODEL` (Standard `tiny`; `base` ist genauer, braucht
   mehr RAM) und `OPENJARVIS_TTS_VOICE` (z. B. `de_DE-kerstin-low`).

Grenzen auf Render Free (512 MB RAM, wenig CPU): Sprachnachrichten bis
2 Minuten, gesprochene Antworten bis etwa 600 Zeichen, ein Sprachauftrag
gleichzeitig. Die Modelle (zusammen etwa 140 MB) werden beim ersten Einsatz
geladen; die erste Antwort kann deshalb deutlich länger dauern, und nach
jedem Neustart wird erneut geladen. Schlägt etwas fehl, antwortet Jarvis
als Text. Ohne `OPENJARVIS_VOICE` bleibt alles wie bisher; Sprachnachrichten
werden dann mit dem Hinweis beantwortet, als Text zu schreiben.

## Budget ändern

In Render `openjarvis-server` → **Environment** → **Edit**:

| Variable | Standard | Bedeutung |
|---|---|---|
| `OPENJARVIS_BUDGET_MAX_REQUESTS_PER_HOUR` | 60 | Modell-Anfragen pro Stunde |
| `OPENJARVIS_BUDGET_MAX_REQUESTS_PER_DAY` | 400 | Modell-Anfragen pro Tag (UTC) |
| `OPENJARVIS_BUDGET_MAX_TOKENS_PER_DAY` | 1000000 | Tokens pro Tag |
| `OPENJARVIS_BUDGET_MAX_COST_USD_PER_MONTH` | 5 | geschätzte Kosten nach Listenpreis; nur für Modelle mit bekanntem Preis |

**Save, rebuild, and deploy** bzw. **Save changes** tippen; Render startet
den Dienst neu. Der Zähler bleibt erhalten (er steckt im Backup). Solange kein
Billing bei Google verknüpft ist, entstehen ohnehin keine Kosten; das Budget
schützt dann vor allem dein Gratis-Kontingent.

## Kosten und Grenzen

- **Render Free:** 512 MB RAM, wenig CPU. 750 kostenlose Instanzstunden pro
  Monat – ein dauerhaft wacher Dienst braucht etwa 744. **Betreibe keinen
  zweiten Free-Dienst** in diesem Render-Konto, sonst reichen die Stunden
  nicht und Render pausiert die Dienste bis Monatsende.
- **Wachhalten:** Der Server ruft sich alle 10 Minuten selbst auf, damit
  Render ihn nicht nach 15 Minuten schlafen legt. Schläft er trotzdem ein
  (z. B. nach einem Neustart durch Render), weckt ihn der nächste Aufruf der
  App; das dauert etwa eine Minute. Zeitpläne, die in die Schlafphase fallen,
  laufen erst danach. Zusätzlich kann der optionale GitHub-Workflow unten
  den Dienst von außen wecken.
- **Datenstand bei Absturz:** Bei einem harten Absturz gehen höchstens die
  Änderungen der letzten 10 Minuten verloren. Bei normalen Neustarts und
  Deploys wird vorher noch ein Backup gespeichert.
- **Datenschutz:** Im Gratis-Kontingent darf Google deine Eingaben zur
  Produktverbesserung nutzen. Gib keine sensiblen Daten ein. Die Backups sind
  mit AES-256 verschlüsselt; GitHub sieht nur verschlüsselte Dateien.
- **Gemini-Modell:** `gemini-3.5-flash-lite`. Meldet der Chat „model not
  found“ oder „no longer available“, siehe Fehlerbehebung.

## Optional: Manuell wecken (GitHub Actions)

Der Server hält sich selbst wach (`OPENJARVIS_KEEPALIVE`). Ist er doch einmal
eingeschlafen, reicht es, die App zu öffnen; der erste Aufruf dauert dann
etwa eine Minute.

Alternativ ruft der Workflow `.github/workflows/keepalive.yml` einmalig
`/health` auf. Er läuft **nicht mehr automatisch** (der frühere
10-Minuten-Zeitplan hat zu einer Einschränkung von GitHub Actions für das
Repository geführt), sondern nur auf Knopfdruck:

1. Einmalig die Variable setzen:
   [github.com/Sebastiangehrigt/OpenJarvis/settings/variables/actions](https://github.com/Sebastiangehrigt/OpenJarvis/settings/variables/actions)
   → **New repository variable**, Name `OPENJARVIS_URL`, Wert deine
   Render-Adresse (`https://openjarvis-server-xxxx.onrender.com`).
2. Zum Wecken: Tab **Actions** → **Wake hosted OpenJarvis (manual)** →
   **Run workflow**.

## Fehlerbehebung

| Problem | Lösung |
|---|---|
| Build schlägt fehl | Render → `openjarvis-server` → **Events** → fehlgeschlagenen Deploy öffnen und die letzten Log-Zeilen ansehen. **Manual Deploy** → **Deploy latest commit** wiederholt den Build |
| „Wrong password.“ | Passwort exakt wie in Render unter `OPENJARVIS_API_KEY` eingeben (Groß-/Kleinschreibung) |
| „Too many wrong attempts“ | 15 Minuten warten |
| Seite lädt lange | Dienst wacht gerade auf; bis zu einer Minute warten |
| Antwort „budget exceeded“ | Budget erreicht; bis zur nächsten Stunde/zum nächsten Tag warten oder Limits erhöhen (siehe oben) |
| „model not found“ / „no longer available“ | In Render **Settings** → **Docker Command** das Modell nach `--model` ersetzen, z. B. durch `gemini-flash-lite-latest`, und speichern |
| Gemini-Fehler 429 / „quota“ | Gratis-Kontingent von Google aufgebraucht; später erneut versuchen. Dein Limit siehst du in AI Studio |
| Backup-Fehler im System-Panel | GitHub-Token abgelaufen oder falsch: neuen Token erstellen (Schritt 2) und in Render unter **Environment** bei `OPENJARVIS_BACKUP_GITHUB_TOKEN` ersetzen |
| Nach Neustart sind Daten weg und das Panel meldet „restore failed“ | Backups sind dann zum Schutz deaktiviert, damit das alte Backup nicht überschrieben wird. Prüfe Token und `OPENJARVIS_BACKUP_KEY` (muss der Wert aus Schritt 5 sein), dann **Manual Deploy** |

## Updates

Automatische Deploys sind aus (`autoDeploy: false`): Änderungen an `main`
gehen erst live, wenn du im Render-Dashboard **Manual Deploy** →
**Deploy latest commit** tippst. Vor jedem Neustart wird ein Backup
gespeichert und danach wiederhergestellt.
