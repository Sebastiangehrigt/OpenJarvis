# OpenJarvis nur mit dem iPhone nutzen (Safari)

Diese Anleitung bringt OpenJarvis ohne eigenen Computer auf dein iPhone:
Der Server läuft kostenlos bei [Render](https://render.com/free), das Sprachmodell
kommt aus dem kostenlosen Kontingent der Google-Gemini-API, und du chattest in
Safari – auf Wunsch als App-Symbol auf dem Homescreen.

Alles lässt sich in Safari auf dem iPhone erledigen. Kosten: 0 €.

```
iPhone (Safari / Homescreen-App)
        │  HTTPS + OPENJARVIS_API_KEY
        ▼
Render Free Web Service  ──  OpenJarvis-Server + Web-Oberfläche (Docker)
        │  GEMINI_API_KEY
        ▼
Google Gemini API (Free Tier)
```

## Was du brauchst

| Konto | Wofür | Kosten |
|---|---|---|
| GitHub (hast du schon) | Dein Fork mit diesem Code | kostenlos |
| [Google AI Studio](https://aistudio.google.com/apikey) | Gemini-API-Schlüssel | kostenloses Kontingent, keine Kreditkarte |
| [Render](https://dashboard.render.com/register) | Hosting des Servers | Free-Plan, laut Render keine Kreditkarte nötig |

!!! warning "Keine Rechnungen auslösen"
    - Im Google AI Studio **kein Rechnungskonto (Billing) verknüpfen** – dann
      bleibt der Schlüssel im kostenlosen Kontingent. Wird das Tageslimit
      erreicht, kommt eine Fehlermeldung statt einer Rechnung.
    - Bei Render den Plan **Free** lassen und keine Disk hinzufügen.

## Schritt 1 – Gemini-Schlüssel holen (2 Minuten)

1. In Safari <https://aistudio.google.com/apikey> öffnen und mit einem
   Google-Konto anmelden.
2. **Create API key** tippen und den Schlüssel kopieren (in die Zwischenablage
   oder in die Notizen-App).

## Schritt 2 – Server bei Render starten (ca. 15–25 Minuten Build)

1. In Safari <https://dashboard.render.com> öffnen und mit **GitHub** anmelden.
   Render den Zugriff auf dein Repository `OpenJarvis` erlauben.
2. **New → Blueprint** wählen und dein Repository auswählen.
   - Branch: den Branch mit diesen Änderungen (nach dem Merge `main`).
   - Render liest automatisch die Datei `render.yaml`.
3. Render fragt nach `GEMINI_API_KEY` → den Schlüssel aus Schritt 1 einfügen.
4. **Apply / Deploy Blueprint** tippen. Der erste Build dauert länger (Frontend,
   Python-Pakete und eine Rust-Erweiterung werden gebaut).
5. Wenn der Dienst **Live** ist, steht oben die Adresse, z. B.
   `https://openjarvis-server-xxxx.onrender.com`.

## Schritt 3 – Zugangsschlüssel abholen

Der Server ist mit einem automatisch erzeugten Schlüssel geschützt, damit
niemand sonst dein Gemini-Kontingent verbraucht.

1. Im Render-Dashboard den Dienst `openjarvis-server` → **Environment** öffnen.
2. Den Wert von `OPENJARVIS_API_KEY` anzeigen und kopieren.

## Schritt 4 – In Safari öffnen

Variante A (am bequemsten): Diese Adresse einmal öffnen – Schlüssel hinten anfügen:

```
https://openjarvis-server-xxxx.onrender.com/#key=DEIN_OPENJARVIS_API_KEY
```

Der Teil nach `#` wird nie an den Server geschickt. Die Web-Oberfläche speichert
den Schlüssel lokal in Safari und entfernt ihn sofort aus der Adresszeile.

Variante B: Die Adresse ohne `#key=…` öffnen. Oben erscheint
„This server requires an API key.“ – Schlüssel einfügen und **Save** tippen.

## Schritt 5 – Als App auf den Homescreen

In Safari auf **Teilen** → **Zum Home-Bildschirm** tippen. OpenJarvis startet
dann im Vollbild wie eine App (die Oberfläche ist eine PWA).

## Gut zu wissen

- **Erster Aufruf nach Pause dauert ~1 Minute.** Render legt Free-Dienste nach
  15 Minuten ohne Anfragen schlafen und weckt sie beim nächsten Aufruf.
- **Chatverläufe** liegen im Speicher von Safari auf deinem iPhone, nicht auf
  dem Server. Einstellungen auf dem Server (z. B. verbundene Datenquellen)
  gehen beim Schlafen/Neustart des Free-Dienstes verloren.
- **Anderes Modell:** In `render.yaml` die Zeile `dockerCommand` anpassen,
  z. B. `--model gemini-flash-latest` (stärker, niedrigere Gratis-Limits) oder einen
  kostenlosen OpenRouter-Eintrag `--model openrouter/<anbieter>/<modell>:free`
  mit `OPENROUTER_API_KEY` statt `GEMINI_API_KEY`. Render baut nach jedem Push
  automatisch neu.
- **Datenschutz:** Anders als im lokalen OpenJarvis-Betrieb gehen deine
  Nachrichten an Google. Im kostenlosen Gemini-Kontingent darf Google Eingaben
  laut seinen Bedingungen zur Verbesserung seiner Produkte verwenden – keine
  sensiblen Daten eingeben.
- **Sicherheit:** Den `OPENJARVIS_API_KEY` wie ein Passwort behandeln. Bei
  Verdacht in Render unter **Environment** einen neuen Wert setzen.

## Fehlerbehebung

| Meldung | Ursache / Lösung |
|---|---|
| „Cannot reach OpenJarvis backend“ | Dienst schläft oder baut noch – eine Minute warten, neu laden. |
| „This server requires an API key.“ bleibt | Falscher `OPENJARVIS_API_KEY` – erneut aus Render kopieren. |
| `API key not valid` im Chat | `GEMINI_API_KEY` in Render → Environment prüfen. |
| `429` / `RESOURCE_EXHAUSTED` | Gratis-Tageslimit erreicht – ab ca. 9 Uhr (Mitternacht Pazifikzeit) geht es wieder. |
| `404 … no longer available` / `model not found` | Modellname veraltet – Google nennt in der Meldung das Nachfolgemodell; dieses bei `--model` eintragen. Alternativ die Aliase `gemini-flash-lite-latest` / `gemini-flash-latest`. |
