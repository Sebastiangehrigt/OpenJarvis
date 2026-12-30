# Ergebnisbericht Strategieoptimierung

30. Dezember 2026. Virtuelles Kapital, kein Echtgeld.

## Ergebnis

**Es wurde keine Strategie mit nachweisbarem Gewinn gefunden.** Die neue Variante
verliert wesentlich langsamer als die alte, besteht die unabhängige Prüfung aber
nicht. Echtgeld ist damit nicht begründbar.

| 50 EUR Kapital, nach Kosten | 2025 | Jan.–Nov. 2026 |
|---|---|---|
| Originalregeln | −9,74 EUR, Budget nach 18 Tagen verbraucht | −9,55 EUR, nach 22 Tagen |
| Original mit Agentenfilter | −9,59 EUR, nach 3,5 Monaten | −9,56 EUR, nach gut 2 Monaten |
| Neue Trendstrategie | **−0,83 EUR**, 9 Trades | **−0,59 EUR**, 9 Trades |
| Nicht handeln | 0 EUR | 0 EUR |

„Verbraucht“ heißt: Ein weiterer Trade würde die Reserve von 30 EUR berühren.
Der kleinere Verlust der neuen Strategie kommt vor allem daher, dass sie selten
handelt.

## Warum die alte Strategie verliert

Ausgewertet wurden 5128 Signale von 2026 ohne Budgetgrenze.

- Nach einem 5-Minuten-Ausbruch folgt im Mittel **keine** Bewegung in
  Signalrichtung: −1,4 Basispunkte je Trade.
- Jeder Trade kostet 20 Basispunkte Gebühren und Slippage.
- 86 % der Trades enden am Zeitlimit von einer Stunde, bevor Stop oder Ziel
  erreicht sind.
- Kein Markt, keine Richtung, Tageszeit oder Volatilität ist nach Kosten positiv.
  Der Agentenfilter ändert daran nichts (−3,4 Basispunkte vor Kosten).

## Was geändert wurde

| | Alt | Neu (`4H/N55/2ATR/trend+technik`) |
|---|---|---|
| Einstieg | Ausbruch aus 20 Kerzen, 5 Minuten | Ausbruch aus 55 Kerzen, 4 Stunden |
| Trend-Agent | 15m, 1h, 4h | EMA 20/50 auf Tagesbasis |
| Technik-Agent | Grenzen für 1-%-Stop | Grenzen wachsen mit dem ATR-Stop |
| Stop | fest 1 % | 2 ATR (typisch 3 bis 6 %) |
| Ausstieg | Ziel 2 % oder nach 1 Stunde | Bruch der 27-Kerzen-Gegenspanne, Ziel 6R |

Gleich geblieben sind alle Risikogrenzen: eine Position, isoliert 2x, höchstens
0,25 EUR geplanter Verlust, 30 EUR Reserve.

## Wie Überoptimierung vermieden wurde

Hypothese, 24 Varianten, Zeiträume und Auswahlregel wurden im
[Prüfprotokoll](pruefprotokoll.md) festgelegt und ins Repository übertragen, bevor
Daten von 2022–2025 ausgewertet wurden. 2025 wurde genau einmal ausgewertet. Danach wurde
nichts mehr geändert.

## Unabhängige Backtests

Angaben in R; 1 R ist der geplante Verlust von 0,25 EUR. Konstantes Risiko, ohne
Mindestorder.

| Daten | Trades | Mittel je Trade | 90-%-Intervall | Doppelte Kosten | Profitfaktor |
|---|---|---|---|---|---|
| 2022–2024 (Auswahl) | 74 | +0,163 | −0,24 bis +0,62 | +0,078 | 1,25 |
| **2025 (Prüfung)** | 26 | **−0,206** | −0,87 bis +0,86 | −0,299 | 0,74 |
| Jan.–Nov. 2026 | 18 | −0,071 | −0,75 bis +0,77 | −0,181 | 0,91 |
| XRP, DOGE, BNB, LINK 2022–2026 | 141 | −0,010 | −0,28 bis +0,29 | −0,096 | 0,99 |

Alle Intervalle enthalten null. Gegen Trades mit zufälliger Richtung ist die
Strategie 2025 besser als 76 % der Zufallsläufe, 2026 nur besser als 44 %. Auch
das ist kein Beleg für ein nützliches Signal.

### Marktphasen

Gemessen an der BTC-Bewegung der 60 Tage vor dem Einstieg (Grenze 15 %).

| Mittel in R (Trades) | Aufwärts | Seitwärts | Abwärts |
|---|---|---|---|
| 2022–2024 | +0,44 (29) | +0,13 (30) | −0,31 (15) |
| 2025 | −1,05 (5) | +0,27 (16) | −0,88 (5) |
| 2026 | −1,04 (5) | +0,94 (8) | −0,72 (5) |
| Vier weitere Coins | −0,16 (45) | +0,23 (71) | −0,40 (25) |

Seitwärtsphasen sind überall positiv. Das fiel erst nach der Prüfung auf und
beruht auf wenigen Trades. Es ist eine Idee für neue Daten, keine Handelsregel.

### Annahmen

Gebühr 0,06 % und Slippage 0,04 % je Seite, bei Stops 0,05 % zusätzlich, Funding
0,01 % je 8 Stunden immer als Kosten. Kontraktgrößen und EUR-Kurs sind für alle
Jahre die heutigen. BTC fiel 2025 um 6 % und 2026 um 32 %.

## Einschränkung durch die Kontogröße

Weite Stops und höchstens 0,25 EUR Verlust ergeben Positionen von oft nur
4 bis 8 EUR. Von den Signalen, die Trend und Technik freigaben, waren deshalb
2025 rund 89 % und 2026 rund 72 % zu klein für die Mindestorder. Ein höheres Limit würde mehr Trades
erlauben, aber keinen Vorteil schaffen, sondern den Verlust vergrößern.

## Simulation mit 50 EUR

Gestartet am 30.12.2026 um 10:00 UTC mit echten Kursen und der neuen Strategie.
Sie dient der Beobachtung, nicht als Empfehlung.

```bash
jarvis trading run --kapital 50 --strategie 4H/N55/2ATR/trend+technik
jarvis trading status --kapital 50
```

- Zu erwarten sind etwa **neun Trades im Jahr**. Aussagen über Gewinn oder Verlust
  sind frühestens nach vielen Monaten möglich.
- Von den 50 EUR bleiben 30 EUR Reserve. Neue Trades enden, sobald sie
  die Reserve berühren würden.
- Die gestartete Simulation läuft in der Cloud-Sitzung und endet mit ihr. Für den
  Dauerbetrieb den Befehl auf dem eigenen Rechner starten oder in die Vorlage aus
  `deploy/trading/` eintragen.

## Sicherheitsprüfung

| Mechanismus | Nachweis |
|---|---|
| Kein Echtgeld | `--mode live` existiert nicht; private Anfragen tragen immer den Demo-Header |
| Absturz mit offener Position | Prozess hart beendet; Position nach Neustart erkannt und Schutz bestätigt |
| Notabschaltung | Echter Prozess schloss die Position im nächsten Zyklus und blieb gesperrt |
| Freigabe | Bei offener Position verweigert |
| Doppelstart | Zweiter Prozess abgewiesen |
| Autoneustart | Laufende Simulation hart beendet; nach 15 Sekunden wieder aktiv |
| Verpasste Ausstiege | Nach Ausfall werden alle zwischenzeitlichen Kerzen geprüft |
| Live gleich Backtest | Zwei getrennte Umsetzungen liefern gleiche Ein- und Ausstiege |
| Tests der Tests | 39 eingebaute Fehler in Sicherheits- und Backtestlogik, alle erkannt |

125 automatische Tests bestehen. Weiterhin ungeprüft sind Orders an der
Bitget-Demo-Börse, weil dafür ein Demo-Schlüssel nötig ist.

## Nachrechnen

Die Skripte liegen in `scripts/trading/`. `daten_laden.py ORDNER/hist` lädt die
Kurse (etwa 30 Minuten), danach `auswahl.py ORDNER` und `pruefung.py ORDNER`.

## Empfehlung

1. Kein Echtgeld einsetzen, auch nicht in kleinem Umfang.
2. Die Simulation als Technik- und Betriebstest laufen lassen.
3. Neue Strategieideen erst auf Daten ab 2027 prüfen. Weitere Varianten auf den
   bekannten Jahren würden früher oder später zufällig gut aussehen.
