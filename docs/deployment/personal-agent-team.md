# JARVIS: persönliches Agententeam (V1, optional)

Diese Erweiterung bleibt durch `OPENJARVIS_PERSONAL_TEAM` standardmäßig aus.
Sie benötigt keine neuen Python-Pakete, Modell-API-Schlüssel, Cloud-Dienste,
Worker-Prozesse oder Hintergrundjobs. Sie ruft keine KI-Modelle auf. Sie
verwendet die vorhandenen Telegram- und iPhone-Schnittstellen.

## Aufgaben und Delegation

Der Koordinator startet pro unterstütztem Auftrag einen Fachagenten aus
festem Code. Dieser legt selbst passende Hilfsagenten an, delegiert die
Berechnung, Sortierung oder Redaktion, erhält das Ergebnis und lässt es
von einem getrennten Prüfagenten kontrollieren.

| Agent | Auftrag | Hilfsagent |
|---|---|---|
| Aufgaben | Aufgaben nach expliziten Prioritäten ordnen | Sortierung |
| Budget | Einnahmen, Ausgaben, Saldo in exakten Eurocent berechnen | Rechner |
| Content | Drei-Tage-Plan als feste Vorlage erstellen | Redaktion |

Alle drei Fachagenten delegieren anschließend an einen Prüfagenten. Der
Koordinator gibt die geprüften Ergebnisse und in Telegram die tatsächliche
Delegationskette zurück. Das sind deterministische Arbeitsinstanzen,
keine frei denkenden LLMs. Sie erstellen keine neuen Programme, ändern
keine Berechtigungen und erledigen keine externen Aufgaben wie Zahlungen,
Veröffentlichungen oder E-Mails.

## Telegram

Nur ein privater Chat in der vorhandenen Chat-Allowlist kann die Befehle
nutzen. Bei deaktivierter Funktion wird ein Team-Befehl ausdrücklich
abgelehnt. Auch Fehler gehen nie an das allgemeine Modell weiter.

- `/team` – Hilfe
- `/team status` – verfügbare Agentenvorlagen und Grenzen
- `/team plan !hoch Rechnung zahlen; Einkauf; !niedrig Ideen sammeln`
- `/team budget 2500; 800; 120,50` – erster Betrag Einnahmen, Rest Ausgaben
- `/team content Supermarkt-Tipps`

Die Antworten kommen als lautlose Klartext-Nachrichten. Normale
Erinnerungen verwenden weiterhin die bestehenden Befehle `/aufgabe`,
`/wiederkehrend` und `/frist`. Ein Team-Auftrag wird nicht als
Dauerauftrag gespeichert; er ist nur für sofortige Ausführung vorgesehen.

## iPhone

Der vorhandene, separat freizugebende Kurzbefehl aus PR #15 bleibt
unverändert. Wenn dessen authentifizierter Endpunkt eingerichtet und das
Team später aktiviert wurde, kann man z. B. diktieren:

- „Team Status“
- „Team Aufgaben wichtig Rechnung bezahlen, dann Einkauf“
- „Team Budget 2500 Euro Ausgaben 800 und 120,50“
- „Team Content Supermarkt-Tipps“

Die Antworten werden im bestehenden Antwortfeld zurückgegeben und können
vom iPhone vorgelesen werden. Sprachbefehle müssen ausdrücklich mit
„Team“ (optional „Jarvis, Team“) beginnen. Die normalen Befehle und
Anfragelimits bleiben erhalten. Team-Befehle zählen nicht zum Modelllimit;
unbekannte Team-Befehle werden ohne Modell beantwortet.

## Sicherheitsgrenzen

- Höchstens 6 Instanzen pro Auftrag, maximale Delegationstiefe 2.
- Erlaubte Rollen und Eltern-Kind-Beziehungen fest im Code.
- Eingaben beschränkt, keine Shell, keine Netzwerk- oder Datenbankzugriffe
  in den Agenten, keine API-Schlüssel, keine privaten Konten, keine
  selbstständige Änderung des Codes.
- Agenten und Eingaben werden nicht dauerhaft gespeichert. Die bestehende
  Kurzbefehls-Antwort-Deduplizierung hält Antworten vorübergehend im Speicher.
- Ein Auftrag wird nur auf Anforderung ausgeführt, nicht im Hintergrund.
- Keine modelbasierte Ersatzverarbeitung bei unbekannten/fehlerhaften
  Team-Anfragen. Kein zusätzlicher kostenpflichtiger Anbieter.

## Freigabe und Test

1. Erst Claudes vorhandene PR-Kette überprüfen und in vorgesehener
   Reihenfolge integrieren. Diesen Entwurf danach erneut prüfen.
2. In einer getrennten Testumgebung die Projekttests ausführen und
   Telegram sowie einen echten iPhone-Kurzbefehl mit Testdaten probieren.
3. Erst nach ausdrücklicher Freigabe: `OPENJARVIS_PERSONAL_TEAM=1` in
   Render setzen. Die Änderung kann einen Neustart auslösen.
4. Zum Abschalten die Variable entfernen oder auf `0` setzen.

Lokale fokussierte Tests:

```sh
PYTHONPATH=src python -m unittest discover -s tests/channels -p test_personal_team.py -v
PYTHONPATH=src python -m unittest discover -s tests/server -p test_shortcut_personal_team.py -v
```

Der laufende Render-Dienst bleibt zur Vorbereitung unangetastet.
