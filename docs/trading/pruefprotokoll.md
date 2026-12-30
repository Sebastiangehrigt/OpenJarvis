# Prüfprotokoll Strategieoptimierung

Festgelegt am 30.12.2026, **vor** der Auswertung der Jahre 2022–2025.
Die Reihenfolge ist in der Git-Historie nachvollziehbar.

## Ausgangslage

Auf den bereits bekannten Daten von 2026 bringt der 5-Minuten-Ausbruch vor Kosten
−1,4 Basispunkte je Trade (5128 Signale, t = −1,6). Hin und zurück kostet ein
Trade 20 Basispunkte. 86 % der Trades enden am Zeitlimit von einer Stunde. Kein
Markt, keine Richtung, Tageszeit oder Volatilität ist nach Kosten positiv.

## Hypothese

Trendfolge auf höheren Zeitebenen: Die Bewegung je Trade wächst, die Kosten
bleiben gleich. Einstieg beim Ausbruch aus der Spanne der letzten N Kerzen,
Stop als Vielfaches der ATR, Ausstieg beim Bruch der Gegenspanne über N/2 Kerzen,
fernes Ziel bei 6R. Keine weiteren Ideen werden getestet.

## Varianten (24, alle werden berichtet)

| Größe | Werte |
|---|---|
| Zeitebene | 1h, 4h |
| Spanne N | 20, 55 |
| Stop | 2 ATR, 3 ATR |
| Filter | keine; Trend-Agent (EMA 20/50 der nächsthöheren Ebene); Trend- und Technik-Agent |

## Daten

| Zeitraum | Zweck |
|---|---|
| 2022–2023 | Entwicklung |
| 2024 | Auswahl |
| 2025 | **Prüfung, genau eine Auswertung** |
| Jan.–Nov. 2026 | Zusatzprüfung; für die alte Strategie bereits gesehen |
| XRP, DOGE, BNB, LINK 2022–2026 | Zusatzprüfung auf nie benutzten Märkten |

## Kosten

Gebühr 0,06 % und Slippage 0,04 % je Seite, bei Stops 0,05 % zusätzlich, Funding
0,01 % je 8 Stunden immer zulasten der Position. Gegenprobe mit doppelten Kosten.
Einstieg zur Eröffnung der Folgekerze. Stop vor Ziel in derselben Kerze.

## Auswahlregel

1. Eine Variante muss 2022–2023 und 2024 im Mittel je Trade netto positiv sein.
2. Punktzahl = kleinerer t-Wert der beiden Zeiträume.
3. Es zählt der Mittelwert dieser Punktzahl über die Variante und alle Nachbarn,
   die sich in genau einer Größe unterscheiden. Einzelne Ausreißer gewinnen so nicht.
4. Bestanden heißt: 2025 netto positiv, auch bei doppelten Kosten. **Belegt** heißt
   zusätzlich: Untergrenze des 90-%-Intervalls (Bootstrap über Monate) über null.
5. Nach der Prüfung wird nichts mehr geändert.

## Unverändert

Eine Position, isoliert 2x, höchstens 0,25 EUR geplanter Verlust, 30 EUR Reserve,
Mindestorder, SL/TP an der Börse, Notabschaltung, kein Echtgeldmodus.

## Eintrag 1: Auswahl (30.12.2026, vor der Auswertung von 2025)

Gewählt nach Regel 1–3: **`4H/N55/2ATR/trend+technik`**. Alle 24 Ergebnisse stehen in
`auswahl-2022-2024.json`. Alle zwölf 4h-Varianten waren 2022–2023 positiv, von den
zwölf 1h-Varianten war keine in beiden Zeiträumen überzeugend. Die gewählte Variante
hat nur 74 Trades und t-Werte um 0,5: ein Hinweis, kein Nachweis.

## Eintrag 2: Prüfung (30.12.2026, einmalig ausgewertet)

**Nicht bestanden.** 2025: 26 Trades, −0,206 R je Trade (90-%-Intervall −0,87 bis
+0,86), bei doppelten Kosten −0,299 R. Nach Regel 5 wird die Variante nicht
nachgebessert. Rohdaten: `pruefung.json`.

Damit sind 2025 und 2026 verbraucht. Eine neue Idee braucht neue Daten, also
Kurse ab Januar 2027.
