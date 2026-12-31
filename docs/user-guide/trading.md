# Demo-Trading (Bitget)

Sechs regelbasierte Agenten und ein Supervisor handeln BTC, ETH und SOL mit
Spielgeld. Einen Echtgeldmodus gibt es im Code nicht. Der Dienst läuft getrennt
vom JARVIS-Server, nutzt kein KI-Modell und verschickt keine Nachrichten.

!!! danger "Nicht mit echtem Geld verwenden"
    Die Originalregeln verlieren im Backtest den Großteil des Budgets. Auch die
    neue Trendstrategie besteht die unabhängige Prüfung nicht. Siehe
    [Ergebnisbericht](../trading/ergebnisbericht.md).

## Schnellstart

```bash
jarvis trading run                      # Papierhandel mit echten Kursen, ohne Konto
jarvis trading status                   # Budget, Position, Alarme
jarvis trading log                      # jede Entscheidung mit Begründung
jarvis trading kill "Grund"             # Notabschaltung, bleibt nach Neustart aktiv
jarvis trading unlock --reason "..."    # nur manuell, nach Prüfung
jarvis trading backtest --days 360
```

Trendstrategie mit 50 EUR virtuellem Kapital (eigenes Konto, eigener Zustand;
`--kapital 50` auch bei `status`, `log`, `kill` und `unlock` angeben):

```bash
jarvis trading run --kapital 50 --strategie 4H/N55/2ATR/trend+technik
```

Für getrennte prospektive Papierexperimente immer einen eigenen Namen verwenden:

```bash
jarvis trading run --kapital 50 --experiment kandidat-a --strategie 4H/N55/2ATR/trend+technik
jarvis trading status --kapital 50 --experiment kandidat-a
```

Der Name darf nur Kleinbuchstaben, Zahlen und Bindestriche enthalten. Auch
`log`, `kill` und `unlock` brauchen denselben Namen und dasselbe Kapital.
Der bisherige Paper-Zustand bleibt unverändert. Demo erlaubt keine Experimente.
Neue Strategien und die Entscheidung über Gewinnfähigkeit folgen den
[Lern- und Prüfregeln](../trading/lern-und-pruefregeln.md).

## Aktueller Marktbericht für die eigene Prüfung (nur lesen)

```bash
jarvis trading analyze --symbol BTCUSDT
```

Auch `ETHUSDT` und `SOLUSDT` sind unterstützt. Der einmalige Bericht
nutzt aktuelle öffentliche **USDT-Futures-Daten des echten Markts**;
er benötigt weder einen Bitget-Zugang noch API-Schlüssel, Geld oder ein
KI-Modell. Er zeigt Zeitstempel in UTC, letzten Kurs, Bid/Ask, Spread,
24-Stunden-Tickervolumen, Volumen der letzten geschlossenen 5-Minuten-Kerze,
Funding und die Indikatoren der geschlossenen 4-Stunden-/Tageskerzen.
Die Daten stammen aus den offiziellen [öffentlichen Bitget-Marktdaten](https://www.bitget.com/docs/catalog/market/market-data)
und [Funding-Daten](https://www.bitget.com/docs/catalog/market/derivatives).

Die Referenzregel und ihre Zusatzchecks werden nur als beobachtbares
Regelverhalten ausgewertet. Das Ergebnis enthält immer
`KEINE HANDELSFREIGABE`, denn die historische Prüfserie zeigte nach Kosten
Verluste. Selbst ein positives Regelsignal belegt keinen Gewinnvorteil.
Bei fehlenden, widersprüchlichen oder zu alten Marktdaten bricht der Befehl
mit Exit-Code 1 ab und gibt keinen unvollständigen Bericht aus.

Der Bericht prüft keinen Kontostand oder persönliche Positionen und
errechnet weder Ordergröße noch Ein- oder Ausstiegspreis. Er kann keinen
Handelsauftrag öffnen, schließen, übertragen oder ausführen. Er instanziiert
keinen Konto-Client und nimmt keine Konto- oder Hebeländerungen vor.
Eine eventuelle Entscheidung und Eingabe in der offiziellen Bitget-
Oberfläche muss der Nutzer selbst vornehmen. Der Demo-Zugang und dessen
Selbsttest bleiben davon getrennt.

## Bitget Demo einrichten

1. Bei Bitget in den Demo-Modus wechseln und dort einen **Demo-API-Schlüssel**
   anlegen. Einziges Recht: Unified-Trading-Handel (`uta_trade`). Schlüssel mit
   Verwaltungs- oder Auszahlungsrecht lehnt der Risiko-Agent ab.
2. Das Demo-Konto auf Unified und One-Way stellen. Für BTC, ETH und SOL
   **isolierte Margin mit 2x** wählen. Keine anderen Positionen oder Orders.
3. Schlüssel in `~/.openjarvis/trading/demo.env` eintragen, dann
   `chmod 600` auf die Datei. Nie in Code oder Chat.

    ```bash
    BITGET_DEMO_API_KEY=...
    BITGET_DEMO_API_SECRET=...
    BITGET_DEMO_API_PASSPHRASE=...
    ```

4. Nacheinander ausführen:

    ```bash
    set -a; . ~/.openjarvis/trading/demo.env; set +a
    jarvis trading check --mode demo --kapital 50
    jarvis trading selftest --mode demo --kapital 50
    ```

    Der erste Befehl liest nur: Er verweigert unzulässige Rechte, falsche
    Kontomodi, offene Positionen/Orders, zu niedrigen Saldo, nicht handelbare
    oder falsch konfigurierte Kontrakte, ungültige Marktdaten und zu hohe
    Gebühren. Keine Order und keine Kontoeinstellung wird verändert.

    Der zweite Befehl öffnet erst nach manueller Bestätigung eine kleine
    Spielgeld-Position, weist SL/TP an der Börse nach, schließt und rechnet ab.
    Ohne vollständigen Erfolg wird kein Selbsttest-Nachweis gespeichert.
    Bei fehlendem Schutz wird geschlossen und der Handel gesperrt.

5. Erst nach erfolgreichem technischen Selbsttest und vorab protokollierter
   Strategie einen Demo-Dauerlauf als prospektiven Test beauftragen:

    ```bash
    jarvis trading run --mode demo --kapital 50 --strategie 4H/N55/2ATR/trend+technik
    jarvis trading status --mode demo --kapital 50
    ```

    Die gezeigte Variante ist nur ein technisches Beispiel, kein empfohlenes
    Gewinner-System. Bisher getestete Strategien haben keinen Gewinnnachweis.
    Ein erfolgreicher technischer Selbsttest ist ebenfalls kein Gewinnnachweis.

**Virtuelles Budget:** 50 EUR insgesamt, davon 20 EUR als lokales aktives
Handelsbudget und 30 EUR als geschützte Reserve. Der Dienst stoppt neue
Einstiege bereits bei 2,50 EUR aktivem Restbudget. Die 50 EUR sind eine
interne Rechengröße, keine Einzahlung; der separate Bitget-Demo-Saldo wird
zusätzlich geprüft. `--kapital 50` und ohne diese Option verwenden bewusst
dasselbe Demo-Journal. Andere Demo-Kapitalwerte sind nicht zugelassen. Der
bestehende Stand wird nicht auf 50 EUR zurückgesetzt. Kurssprünge, Kosten
und Funding können geplante Verluste übersteigen.

Der Selbsttest-Nachweis ist technisch an das Demo-Journal und genau die
geprüften Demo-Zugangsdaten gebunden. Ohne Nachweis gibt es keine neuen
automatischen Demo-Einstiege; nur beim bekannten Zugang kann ein
unterbrochener Selbsttest weiter abgeglichen werden. Bei Schlüsselwechsel
den bisherigen Zugang und das Journal erst sauber abgleichen. Keine
Journaldateien löschen oder zurücksetzen, um die Prüfung zu umgehen.

## Agenten

| Nr. | Agent | Aufgabe |
|---|---|---|
| 1 | Marktdaten | Nur geschlossene, lückenlose, aktuelle und synchrone Kerzen |
| 2 | Technik | RSI, MACD, EMA 20/50, ATR, Volumen, Unterstützung/Widerstand (1h) |
| 3 | Trend | EMA 20/50 auf 15m, 1h, 4h; zwei von drei müssen passen |
| 4 | Risiko | Konto, Rechte, Reserve, EUR-Kurs, Gebühr, Spread, Funding, Mindestorder, Größe |
| 5 | Ausführung | Einziger Agent mit Schreibzugriff; Journal vor Versand, Schutzprüfung |
| 6 | Überwachung | Abgleich von Position, Orders, SL/TP und Abrechnung in jedem Zyklus |

Der Supervisor startet jeden Zyklus mit Agent 6. Ein Einstieg braucht die
Zustimmung aller Agenten. Das Signal kommt allein aus der Originalregel; Technik
und Trend können es nur ablehnen. Mit `--ohne-filter` gelten nur die
Originalregeln.

## Sicherheitsregeln

- **Unverändert aus `Jarvis_Bitget.py`:** 20 EUR Budget, Ausbruch über 20 Kerzen,
  Stop 1 %, Ziel 2 %, Ende nach 12 Kerzen, höchstens 0,25 EUR geplanter Verlust,
  Stopp bei 2,50 EUR. Kurssprünge können den geplanten Verlust übersteigen.
- **Demo erzwungen:** Jede private Anfrage trägt `paptrading: 1`. Erreichbar
  sind nur 11 Endpunkte, darunter keine Transfers, Auszahlungen, Kredite,
  Margin-Zuführungen oder Kontoeinstellungsänderungen.
- **30 EUR Reserve:** Ein Einstieg, nach dem weniger als 30 EUR frei wären,
  wird abgelehnt. Demo-Einstiegsgrößen verwenden nur das separat gebuchte
  aktive Budget (anfangs 20 EUR), nicht den größeren Börsensaldo.
- **Zeitüberschreitung:** Orders werden nie erneut gesendet, nur anhand ihrer ID
  abgefragt. Bitget verwirft sie 5 Sekunden nach dem Absenden.
- **Fehlender Schutz:** Sperren, reduce-only schließen, Alarm.
- **Alarme** stehen in `status` und im Protokoll. Es gibt keine Push-Nachricht.
- **Gesperrt** heißt: keine Einstiege, offene Positionen werden beim gebundenen
  Demo-Zugang weiter überwacht. Die Schlüsselbindung verhindert Abgleich an
  einem fremden Konto.

## Als Dienst

Vorlagen liegen in `deploy/trading/` für systemd (Linux) und launchd (macOS).
Beide starten nach einem Absturz neu und laufen zunächst im Papiermodus. Nichts
davon wird automatisch installiert. Ein Watchdog beendet den Prozess, wenn die
Schleife fünf Minuten hängt. `jarvis trading health` liefert Exit-Code 1, wenn
der Heartbeat fehlt oder Fehler sich häufen.

## Ergebnisse

Stand: 29. Dezember 2026, nur Originalregeln. Die Optimierung vom 30. Dezember
steht im [Ergebnisbericht](../trading/ergebnisbericht.md).

### Backtest

5-Minuten-Kerzen von Bitget (echter Markt), je Zeitraum neu mit 20 EUR. Kosten
0,1 % je Seite plus Funding, immer zulasten der Position. Die Parameter wurden
vorab festgelegt und nicht angepasst.

Entwicklung: 20.01.–17.09.2026. Prüfung: 17.09.–29.12.2026.

| Variante | Zeitraum | Trades | Netto | Max. Drawdown | Trefferquote | Vor Kosten | Kosten |
|---|---|---|---|---|---|---|---|
| Original | Entwicklung | 657 | −14,58 EUR | 72,9 % | 26,3 % | −3,37 EUR | 11,21 EUR |
| Original | Prüfung | 858 | −14,93 EUR | 75,0 % | 27,0 % | +0,58 EUR | 15,50 EUR |
| Mit Agenten | Entwicklung | 485 | −11,60 EUR | 58,4 % | 30,7 % | −2,63 EUR | 8,97 EUR |
| Mit Agenten | Prüfung | 274 | −7,23 EUR | 37,9 % | 33,9 % | −0,12 EUR | 7,12 EUR |

Bei doppelten Kosten liegt das Netto zwischen −10,23 und −14,90 EUR.

- Schon vor Kosten ist kein verlässlicher Vorteil erkennbar.
- Die Agenten verringern den Verlust vor allem, weil sie weniger handeln.
- Beide Originalläufe endeten faktisch bei rund 5 EUR, weil das Budget unter die
  Mindestorder fiel. Das begrenzt den Verlust, nicht die Strategie.

Grenzen: 5-Minuten-Kerzen zeigen den Verlauf innerhalb der Kerze nicht (bei
Stop und Ziel in derselben Kerze zählt der Stop). Kontraktdaten und EUR-Kurs sind
die heutigen, keine historischen.

### Tests

Automatische Tests in `tests/trading/`:

| Bereich | Geprüft |
|---|---|
| Originalregeln | Signale, Größe und Ausstiege stimmen mit der Originaldatei überein |
| Backtest | Kein Blick in die Zukunft; auf Zufallsdaten kein Gewinn |
| Ausfälle | Zeitüberschreitung vor/nach Eingang, API-Ausfall, Absturz beim Senden, Neustart |
| Orders | Teilfüllung, Slippage, Doppelsignal, verwaiste und fremde Orders |
| Schutz | Fehlender, falscher oder unvollständiger SL/TP, spätere Löschung |
| Sperren | Notabschaltung über Neustart, Verlustgrenze, zweiter Prozess, Watchdog |
| Zugang | Signatur, Demo-Zwang, Endpunktliste, keine Schlüssel in Fehlermeldungen |

- Gegenprobe: 26 absichtlich eingebaute Fehler in der Sicherheitslogik wurden
  alle erkannt.
- Echter Prozess: Sperre gegen Doppelstart, `kill -9`, Neustart und
  Notabschaltung haben funktioniert.
- Papiermodus mit echten Kursen: `selftest` vollständig durchlaufen; ein
  reales SOL-Signal wurde wegen Slippage abgelehnt.

### Noch nicht geprüft

- **Orders an der Bitget-Demo-Börse.** Dafür ist ein Demo-Schlüssel nötig. Geprüft
  sind nur öffentliche Demo-Daten und dass alle privaten Endpunkte existieren.
- **Rückmeldung der SL/TP** (Menge, Preise) bei angehängten Orders: `selftest`.
- **Automatisches Nachschießen:** Die API-Antwort enthält dazu kein Feld. Der
  Adapter schaltet es nie ein; bitte im Demo-Konto prüfen, dass es aus ist.
- **Hebel setzen:** Der Demo-Adapter ändert keine Kontoeinstellungen mehr.
  Deshalb isolierte Margin mit 2x vorab im Demo-Konto einstellen.

### Unterschiede im Demo-Markt

Bitget Demo ist ein eigener Markt. In einer Stichprobe wichen die Kurse um bis
zu 0,3 % vom echten Markt ab. Der Spread lag bei ETH und SOL zeitweise über der
Grenze von 0,05 %; solche Einstiege werden abgelehnt. Demo-Ergebnisse sind daher
nicht auf den echten Markt übertragbar.

### Regionale Verfügbarkeit

Ungeklärt, wichtig vor jeder Entscheidung über Echtgeld:

- Bitget meldet eine
  [MiCAR-Zulassung durch die österreichische FMA](https://www.bitget.com/support/articles/12560603903802).
  Ein [Register-Tracker](https://casptracker.eu/de/boerse/bitget/) führte Bitget
  im Oktober 2026 noch nicht.
- MiCAR deckt Krypto-Futures nach
  [Angaben Dritter](https://comparic.pl/bitget-uzyskal-licencje-mica-w-austrii-co-to-oznacza-dla-polskich-inwestorow/)
  nicht ab; dafür wäre eine weitere Erlaubnis nötig.
- [Drittquellen](https://www.kagels-trading.de/bitget-erfahrung/) berichten, dass
  Bitget seit Januar 2026 keine neuen Konten aus Deutschland annimmt.

Die Seiten waren aus der Entwicklungsumgebung nicht abrufbar; die Angaben
stammen aus Suchergebnissen. Bitte direkt bei Bitget prüfen.
