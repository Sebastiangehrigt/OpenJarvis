# ECC – kontrollierte Integration (vorbereitet, nicht aktiv)

**Status: VORBEREITET – AKTIVIERUNG GESPERRT BIS ZUR FREIGABE.**

Quelle ausschließlich das Original <https://github.com/affaan-m/ECC>,
Commit `88e768f5966094ce7ee163d205ce61c0a566ae31` (23.12.2026, Version 2.2.3,
MIT-Lizenz). Dieser Ordner wird von Claude Code **nicht** automatisch
geladen; erst `ecc_tool.py activate` kopiert Dateien nach `.claude/`.

## Was ECC ist

Eine Sammlung für Agenten-Werkzeuge: 72 Agenten, 329 Skills, 99 Befehle,
Hooks, Regeln, MCP-Konfigurationen, Installationsskripte, npm-Pakete
(`ecc-universal`, `ecc-agentshield`) und eine GitHub-App. Eine
Komplettinstallation würde allein mit den Kurzbeschreibungen der Skills und
Agenten rund 146 000 Zeichen (≈ 37 000 Tokens) in **jede** Sitzung laden und
Hooks registrieren, die bei jedem Werkzeugaufruf Node-Skripte ausführen.

## Ausgewählt (20 Dateien, nur Markdown)

| Bereich | Komponente | Nutzen für JARVIS |
|---|---|---|
| Token-Optimierung | Skill `context-budget` | prüft Kontextverbrauch über die eingebaute Anzeige statt Dateien zu scannen |
| | Skill `token-budget-advisor` | Antworttiefe (25–100 %) auf Wunsch wählen |
| Sicherheit | Skill `security-review` (+ Cloud-Checkliste) | Checkliste für Auth, Eingaben, Secrets, API-Endpunkte (z. B. `/shortcut/ask`) |
| | Skill `agent-security-hardening` | Härtung für Agenten mit Tools und fremden Inhalten (Telegram, Kurzbefehle) |
| | Agent `security-reviewer` | Sicherheitsreview als Subagent |
| Projektgedächtnis | Skill `context-and-decisions` | Begriffe in einer `CONTEXT.md`, Entscheidungen getrennt (ADR), nur bei Bedarf |
| Fehlerbehebung | Skill `agent-introspection-debugging` | reproduzierbare Diagnose statt blinder Wiederholung |
| | Agent `silent-failure-hunter` | findet verschluckte Fehler (`except: pass`, stille Rückfälle) |
| Tests | Skill `python-testing`, Skill `verification-loop` | pytest-Muster; Prüfschleife Build/Lint/Test/Diff vor einem PR |
| | Agent `pr-test-analyzer` | prüft, ob ein PR ausreichend getestet ist |
| Code-Qualität | Agenten `python-reviewer`, `fastapi-reviewer`, Skill `fastapi-patterns` | passt zum Stack (Python, FastAPI) |
| Koordination | Agent `code-explorer` (nur lesend) | schnelle Codebasis-Erkundung ohne Schreibrechte |

Neue Grundlast nach Aktivierung: ≈ 4 600 Zeichen Kurzbeschreibungen
(≈ 1 200 Tokens pro Sitzung). Der Volltext eines Skills (zusammen 130 000
Zeichen) wird nur geladen, wenn er gebraucht wird.

## Bewusst nicht übernommen

| Komponente | Grund |
|---|---|
| alle Hooks (`hooks/`, `strategic-compact`, `continuous-learning-v2`, `memory-persistence`) | führen bei jedem Werkzeugaufruf Skripte aus; `continuous-learning-v2` startet Hintergrund-Beobachter (Shell-Skripte) |
| MCP-Konfigurationen, Installationsskripte (`install.sh`, `install.ps1`), `scripts/` | ungeprüfter Code mit Systemzugriff |
| `security-scan` | ruft `npx ecc-agentshield` (externes npm-Paket) auf, optional mit `ANTHROPIC_API_KEY` (Kosten, Schlüsselweitergabe) |
| `unified-memory` | verlangt `npm install -g ecc-universal` |
| `tdd-workflow` | ruft ECC-eigene Node-Skripte auf; JavaScript-lastig |
| `plan-orchestrate`, `team-agent-orchestration` | erzeugen ECC-Slash-Befehle bzw. parallele Agenten-Teams (mehr Prozesse und Tokens); JARVIS hat eigene Koordination (Lease/Deliveries) |
| `planner`, `tdd-guide` | `planner` verlangt `model: opus`; `tdd-guide` darf Dateien schreiben; Claude Code bringt Plan- und Test-Workflow selbst mit |
| Regeln (`rules/`) | würden dauerhaft in jeden Kontext geladen |

## Sicherheitsprüfung

Geprüft wurden alle 20 Dateien vollständig maschinell und die Auffälligkeiten
manuell:

- **Dateitypen:** nur Markdown und Lizenztexte, keine ausführbaren Dateien,
  keine Skripte, keine JSON-Konfiguration.
- **Versteckte Inhalte:** keine Zero-Width-/Bidi-/Tag-Zeichen, keine
  Base64-Blöcke. Ein HTML-Kommentar (`security-review`) ist ein harmloser
  Hinweis zu SQL-Platzhaltern.
- **Netzwerk:** keine Aufrufe von `curl`, `wget`, Pipes in eine Shell oder
  Datenabfluss-Dienste; Links nur zu Dokumentation (OWASP, GitHub, Anthropic
  usw.) und `localhost`-Beispiele.
- **Befehle:** Beispielbefehle sind Prüfwerkzeuge (`git`, `ruff`, `pytest`,
  `npx --no-install eslint`), die nur auf Anweisung laufen. `verification-loop`
  löscht ausschließlich sein eigenes Temp-Verzeichnis.
- **Prompt-Injection:** keine Anweisungen, Regeln zu umgehen oder heimlich zu
  handeln; mehrere Skills behandeln Plan- und Fremdtexte ausdrücklich als
  nicht vertrauenswürdig.
- **Werkzeugrechte der Agenten:** `Read, Grep, Glob, Bash`; `code-explorer`
  nur lesend. Keiner darf Dateien schreiben. Sie laufen innerhalb der
  Berechtigungen von Claude Code; `Bash` fragt dort weiterhin nach.
- **Modelle:** fünf Agenten setzen `model: sonnet`, `code-explorer`
  ebenfalls. In Claude Code zählt das gegen das Abo-Kontingent, nicht gegen
  bezahlte API-Aufrufe.

`ecc_tool.py verify` wiederholt die Prüfung offline und vergleicht jede Datei
mit `MANIFEST.json` (SHA-256). Jede Änderung, jede zusätzliche Datei und
jedes verdächtige Muster sperrt die Aktivierung.

## Kompatibilität

- **JARVIS-Laufzeit:** keine Berührung. Die Dateien sind Anweisungen für
  Claude Code als Entwicklungswerkzeug, nicht Teil des Servers, des
  Docker-Images oder der Telegram-Agenten. Kein Einfluss auf Render.
- **Bestehende Agenten:** keine Namenskonflikte (`.claude/` existiert im Repo
  noch nicht); `activate` überschreibt nie vorhandene Dateien.
- **Claude Code auf dem iPhone:** Cloud-Sitzungen klonen das Repository und
  laden Projekt-Skills und -Agenten aus `.claude/` im ausgecheckten Branch.
  Persönliche Dateien unter `~/.claude` überleben dort nicht. Aktivierung
  heißt also: die Dateien auf einem Branch nach `.claude/` committen. Nur
  Sitzungen auf diesem Branch sehen sie, bis er gemergt wird.
- **NEXUS AI:** in dieser Sitzung nicht erreichbar (nicht unter den
  freigegebenen Repositories). Der Ordner `integrations/ecc/` lässt sich
  unverändert kopieren; vorher den Stack prüfen (`python-reviewer`,
  `fastapi-*` nur bei Python/FastAPI sinnvoll).

## Aktivierungsplan (erst nach Freigabe nach dem 24-Stunden-Test)

1. **Prüfen:** `python integrations/ecc/ecc_tool.py verify` → „OK“.
2. **Testbranch:** von `main` einen Branch `ecc-trial` anlegen, dort
   `ECC_ACTIVATION_APPROVED=yes python integrations/ecc/ecc_tool.py activate`
   und das Ergebnis committen. Kein Merge nach `main`, keine Änderung an
   Render.
3. **Probelauf (eine Woche):** Sitzungen auf `ecc-trial` starten, gezielt
   `security-reviewer` auf PR #15 und `silent-failure-hunter` auf
   `src/openjarvis/channels/` ansetzen. Mit `/context` die Grundlast prüfen.
4. **Entscheiden:** nur die Komponenten behalten, die geholfen haben. Ein
   Merge nach `main` ändert nichts am Server, sollte aber erst nach deiner
   Freigabe und bei abgeschaltetem Auto-Deploy erfolgen.
5. **Updates:** neue ECC-Versionen nie automatisch übernehmen; jede Datei
   erneut prüfen und `MANIFEST.json` neu schreiben (`write_manifest`).

## Vollständige Rücknahme

- **Vor dem Merge:** Branch `ecc-trial` bzw. diesen Branch löschen. Fertig.
- **Nach Aktivierung:** `python integrations/ecc/ecc_tool.py deactivate`
  entfernt genau die kopierten Dateien (Liste in `.claude/.ecc-activated.json`),
  lässt eigene Dateien in `.claude/` stehen, dann committen.
- **Alles:** zusätzlich `integrations/ecc/` und
  `tests/integrations/test_ecc_prep.py` löschen oder den Merge-Commit mit
  `git revert` zurücknehmen.

Weil keine Hooks, MCP-Server, Einstellungen oder Pakete installiert werden,
bleibt nach der Rücknahme nichts zurück.
