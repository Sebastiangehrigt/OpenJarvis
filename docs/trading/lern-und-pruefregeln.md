# Trading: prospektive Lern- und Prüfregeln (Demo-only)
Stand 30.12.2026 · Für Claude, alle Trading-Agenten und Supervisor.

## Ziel und Grenze
Die bisherige Strategie hat in den unabhängigen Prüfperioden keine positive Nettoerwartung belegt. Ein Gewinn kann nicht garantiert werden. Erst evidenzbasierte Verbesserung, dann eine unabhängige Prüfung unter neuen Marktbedingungen. Echtgeld bleibt technisch ausgeschlossen: keine Live-Keys, keine Live-Orders, keine Auszahlungen, keine kostenpflichtigen Dienste, keine Produktionsänderung. Auch ein bestandenes Demo-Experiment erlaubt keine automatische Echtgeldfreigabe. Der Nutzer entscheidet und erteilt etwaige reale Einzelorders selbst.

## Agenten und Supervisor
1. Marktdaten: Nur abgeschlossene Kerzen, Zeitstempel in UTC, keine Daten aus der Zukunft; fehlende oder inkonsistente Daten sperren neue Trades.
2. Strategie/Trend: Formuliere genau eine plausible neue Hypothese und messbare Bedingungen. Verwende 2022–2026 nur zur Forschung; die bisherigen Holdouts sind verbraucht. Über die positive Stichprobe in Seitwärtsphasen darf als Hypothese nachgedacht werden, nicht als nachgewiesene Regel.
3. Technikanalyse: Logge Signale und Ablehnungen einheitlich; keine rückwirkend geänderten Schwellen.
4. Risiko: Unabhängige Prüfung von €50 virtuellem Startkapital, €30 Reserve, maximal einer gleichzeitig offenen Position, isoliert höchstens 2x, und bereits bestehendem strengeren Trade-Risikobudget; Kontogröße, Mindestorder, Gebühren, Funding und Slippage berücksichtigen. Keine Risikoerhöhung zur Überwindung von Mindestordern.
5. Ausführung: Nur Paper oder separate Bitget-Demo-API. Fehlende Demo-Authentifizierung, unklare Orders, fehlender Schutz oder Datenfehler blockieren neue Orders. Vorhandene Positionen sicher abgleichen und schützen; keine blind wiederholten Orders.
6. Monitoring/Review: Prüfe nach jedem Trade Ergebnis nach Kosten und ob die vorab festgelegten Regeln eingehalten wurden. Lerne durch dokumentierte Hypothesen und Fehlerursachen, ändere keine aktive Strategie während der Auswertung.
Supervisor: Freigabe ausschließlich für vorab registrierte, risikokonforme Demo-Experimente. Strategie-, Kosten- und Risikoregeln versionieren. Jeder Fehler oder unklarer Zustand führt zum Stopp neuer Orderversuche. Die Agenten sind derzeit deterministische Softwarekomponenten, kein sich selbst trainierendes Modell. Statistische Befunde ersetzen keine Sicherheitsprüfung.

## Vor dem nächsten Experiment
- Prüfe und korrigiere Funding-Horizont für mehrtägige Positionen; Kosten bis zum tatsächlichen Ausstieg und konservative Annahmen.
- Offene Positionen am Testende mit klarer Bewertungsmethode einschließlich Ausstiegskosten bilanzieren. Mark-to-market-Drawdown auch zwischen Signalen messen.
- Persistente, voneinander getrennte Konten je Strategie und Experiment. Kein Reset zum Verschleiern von Verlusten. Demo-Kontostand der Börse ist nicht das virtuelle €50-Risikobudget. Keine Demo-Order freigeben, solange die virtuelle Reserve nicht unabhängig und korrekt durchgesetzt ist.
- Reproduzierbare Tests zur Datentrennung, Mindestorder, Funding, Drawdown, Verlustgrenze, Neustart/Reconciliation und Order-Schutz; zusätzlich prüfen, dass keinerlei Anfrage im Live-Modus möglich ist.

## Vorabregistrierung und Evaluation
Vor dem ersten neuen Test mit Marktdaten ab 01.01.2027 in einem datierten Commit fixieren: Hypothese, exakte Ein-/Ausstiegsregeln, Auswahlkriterien, Datenuniversum und -quelle, Kostenmodell (beide Seiten, Spread/Slippage, Funding, Mindestorder), Bewertungseinheit, Laufzeit, Stopkriterien, Vergleichsgruppen und Stichprobenplan. Laufende Parameter nicht auf Basis der Prüfung umstellen. Jede Änderung ist ein neues, separat registriertes Experiment mit unverbrauchten späteren Daten.
- Vergleiche getrennte €50 Paper-Ledger der bisherigen und neuen Strategie mit Nicht-Handeln. Berichte Nettoerwartungswert je Trade, Kontowert nach Kosten, Verlustserie, Maximaldrawdown, Kosten, Mindestorder-Ablehnungen, offene Positionen und Zahl der abgeschlossenen Trades. Prüfe auch einen passenden Zufallsbenchmark.
- Vorgeschlagene konservative Mindestschwelle für hinreichende Evidenz: mindestens sechs Monate Beobachtungszeit UND mindestens 100 ausreichend unabhängige abgeschlossene Trades; positive untere 95%-Konfidenzgrenze der Nettoerwartung (Block-Bootstrap unter Berücksichtigung abhängiger/überlappender Trades), positives tatsächliches €50-Ledger, positive Sensitivität bei doppelten Kosten sowie keine Überschreitung der Risikogrenze. Eine sinnvolle Abbruchregel bei Risiken vorab fixieren; kein wiederholtes Zwischenprüfen zwecks Erfolgserklärung.
- Zu wenige Trades = unzureichende Evidenz, nicht Erfolg. Wenige Demo-Gewinne sind kein Nachweis. Die aktuelle Variante hat etwa neun Trades pro Jahr mit €50; ein belastbarer Nachweis kann entsprechend lange dauern. Kein erzwungener Handel. 
- Demo-Exchange-Verbindung zunächst read-only prüfen. Getrennte, vom Eigentümer erstellte Demo-Keys ausschließlich in privatem Secret-Speicher; keine realen Keys, keine Secrets in Code, Chats, Agentenprompts oder Logs. Die Demo-API erfordert den Header `paptrading: 1` (https://www.bitget.com/docs/classic/demo-trading/rest-api). Der technische Verbindungs-/Schutztest ist getrennt von Profitabilitätsnachweis. Ein erfolgreicher Demo-Test ist keine Gewinnzusage.

## Bericht
Supervisor veröffentlicht nur nachvollziehbare Resultate: Strategieversion/Commit, Zeitraum, Quelle, Datenlücken, Netto-P&L pro Ledger, Zahl Trades, Sicherheitsereignisse, Scope der durchgeführten Tests. Nicht nachgewiesene Punkte explizit offen lassen. Bestehende JARVIS-Produktion unverändert.