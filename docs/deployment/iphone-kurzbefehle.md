# JARVIS per Sprache: Apple-Kurzbefehl „Jarvis“

Das iPhone erkennt deine Sprache und liest die Antwort vor. JARVIS bekommt
nur den erkannten Text über HTTPS (`POST /shortcut/ask`), führt den Auftrag
aus und antwortet kurz auf Deutsch („Erledigt, Master. …“). Es fallen keine
zusätzlichen Kosten an; freie Fragen nutzen das eingestellte Modell und
zählen gegen dessen Budget.

## Was JARVIS per Sprache erledigt

| Du sagst | JARVIS macht |
|---|---|
| „Erinnere mich morgen um 7 Uhr an den Müll“ | speichert eine Erinnerung; sie kommt zur Zeit per Telegram (ohne KI-Modell) |
| „Erinnere mich in 20 Minuten an den Tee“ | dito |
| „Termin am 24. Dezember um 18 Uhr Geschenke abholen, wichtig“ | speichert eine Frist mit Vorab- und zweiter Erinnerung (`wichtig` = hoch, `dringend` = dringend) |
| „Was steht an?“ | sagt die Anzahl offener Einträge und schickt die Liste still per Telegram |
| alles andere | fragt den Chat-Agenten, Antwort höchstens zwei Sätze |

JARVIS bestätigt nur, was wirklich gespeichert wurde; sonst sagt er „Das hat
leider nicht geklappt“ mit dem Grund. Erinnerungen brauchen Telegram mit
genau einer Chat-ID in `OPENJARVIS_TELEGRAM_ALLOWED_CHAT_IDS`.

## Schritt 1: Gerätetoken erzeugen (nur auf dem iPhone)

Das Token ist das Passwort deines iPhones. Der Server speichert nur seinen
SHA-256-Hash. Lege dafür einmalig einen Hilfs-Kurzbefehl an:

1. **Kurzbefehle** → **+** → Name „Jarvis Token“.
2. Aktion **Zufallszahl** (0 bis 999999999) fünfmal hinzufügen.
3. Aktion **Text**: die fünf Zufallszahlen aneinanderhängen (Variablen
   antippen), ohne Leerzeichen. Das ist das **Token**.
4. Aktion **Hash generieren** (Eingabe: Text, Typ **SHA256**). Das ist der
   **Hash**.
5. Aktion **Notiz erstellen** mit Token und Hash, oder beide in den
   Passwortmanager legen.
6. Ausführen, danach den Hilfs-Kurzbefehl löschen.

Alternativ am Rechner: `uv run python -m openjarvis.server.shortcut_routes`.

## Schritt 2: Hash beim Server eintragen (erst nach Freigabe)

Render-Dashboard → `openjarvis-server` → **Environment** →
`OPENJARVIS_SHORTCUT_TOKEN_HASHES` = der Hash (mehrere Geräte durch Komma
getrennt). Speichern startet den Dienst neu. Ohne diese Variable ist die
Schnittstelle abgeschaltet (Antwort 404).

**Widerrufen:** den Hash aus der Variablen entfernen; das Token ist sofort
nach dem Neustart wertlos. Für ein neues iPhone einfach ein neues Token
erzeugen.

Optional: `OPENJARVIS_SHORTCUT_ADDRESS` (Anrede, Standard „Master“),
`OPENJARVIS_SHORTCUT_PER_MINUTE` (6), `OPENJARVIS_SHORTCUT_PER_DAY` (100),
`OPENJARVIS_SHORTCUT_AGENT_PER_DAY` (30 freie Fragen pro Tag).

## Schritt 3: Kurzbefehl „Jarvis“ anlegen

**Kurzbefehle** → **+** → oben den Namen **Jarvis** eingeben. Dann diese
Aktionen in dieser Reihenfolge:

1. **Text diktieren**: Sprache **Deutsch (Deutschland)**, Zuhören beenden
   **Nach Pause**.
2. **Datum formatieren**: Datum **Aktuelles Datum**, Format **ISO 8601**,
   **Uhrzeit einschließen** an. Das ist die Auftragsnummer gegen doppelte
   Ausführung.
3. **Inhalte von URL abrufen**:
   - URL: `https://<dein-dienst>.onrender.com/shortcut/ask`
   - **Mehr anzeigen** → Methode **POST**
   - Header:
     - `Authorization` = `Bearer <TOKEN>` (Wort *Bearer*, Leerzeichen, Token)
     - `Idempotency-Key` = *Formatiertes Datum* (Variable aus Schritt 2)
   - Hauptteil der Anfrage **JSON**, Feld **Text**: Schlüssel `text`, Wert
     *Diktierter Text* (Variable aus Schritt 1)
4. **Wörterbuchwert abrufen**: Wert für Schlüssel `reply` in *Inhalte der URL*.
5. **Text sprechen**: *Wörterbuchwert*; unter **Mehr anzeigen** eine deutsche
   Stimme wählen (z. B. Siri-Stimme).

Das Token steht nur in diesem Kurzbefehl, nie in der URL. **Teile den
Kurzbefehl nicht** (ein iCloud-Link würde das Token mitgeben).

## Schritt 4: Aktivierungswort „Jarvis“

- **Mit Siri:** „Hey Siri, Jarvis“ (bzw. „Siri, Jarvis“) startet den
  Kurzbefehl, weil er so heißt. Dann deinen Auftrag sprechen.
- **Ohne „Siri“ (iOS 18 oder neuer):** **Einstellungen** →
  **Bedienungshilfen** → **Sprachkurzbefehle** → **Sprachkurzbefehle
  einrichten** → **Aktion: Kurzbefehl „Jarvis“** → Phrase **„Jarvis“**
  dreimal einsprechen. Danach genügt „Jarvis“. Die Erkennung läuft auf dem
  iPhone; JARVIS selbst hört nie mit.
- Zusätzlich möglich: Kurzbefehl auf die **Aktionstaste** legen oder als
  Widget auf den Home-Bildschirm.

## Schritt 5: Telegram-Töne

JARVIS schickt gewöhnliche Antworten **lautlos**; nur Erinnerungen, Fristen,
verpasste Aufgaben und Meldungen geplanter Agenten klingeln. So stellst du
deinen JARVIS-Ton ein:

1. Ton-Datei (kurz, unter 5 Sekunden) in irgendeinen Telegram-Chat schicken,
   lange drücken → **Als Benachrichtigungston speichern**.
2. Chat mit dem JARVIS-Bot → Name oben antippen → **Benachrichtigungen** →
   **Ton** → deinen Ton wählen.

Abschalten der Lautlos-Antworten: `OPENJARVIS_TELEGRAM_SILENT_REPLIES=0`.

## Prüfen

„Jarvis“ → „Erinnere mich in 2 Minuten an den Test“. JARVIS sagt
„Erledigt, Master. …“, zwei Minuten später klingelt Telegram.

## Sicherheit und Grenzen

- Eigenes Token pro Gerät, nur als Hash auf dem Server, widerrufbar; nach
  10 Fehlversuchen ist die Quelle 10 Minuten gesperrt. Tokens erscheinen in
  keinem Log.
- Doppelte Aufträge: gleiche Auftragsnummer wird nur einmal ausgeführt (mit
  gemeinsamer Koordinations-Datenbank auch über mehrere Instanzen); gleicher
  Text innerhalb von 20 Sekunden ebenfalls.
- Kosten: Anfrage- und Tageslimits, höchstens 500 Zeichen, kurze Antworten,
  dazu die bestehenden `OPENJARVIS_BUDGET_*`-Limits.
- Render Free schläft nach 15 Minuten ohne Anfrage; der erste Aufruf kann
  dann bis zu einer Minute dauern und im Kurzbefehl abbrechen. Einfach
  wiederholen: dank Auftragsnummer bzw. 20-Sekunden-Fenster wird nichts
  doppelt gespeichert, sofern der erste Aufruf noch ankam.
- Sprache wird nur verstanden, wenn du den Kurzbefehl startest.
