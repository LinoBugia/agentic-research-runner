# Codeplan – Ablauf

> Einzige Datei aus `umsetzung/` im Git (Workflow 01 v1.2). Codeplan, Aufträge, Berichte und Reviews liegen nur lokal im Haupt-Ordner.

Wellen und Aufträge mit ihren Abhängigkeiten. Pfeile zeigen, was worauf aufbaut; Aufträge untereinander ohne Pfeil laufen parallel.

```text
Welle 0   W0-01 Gerüst ─┬─► W0-02 Spike Claude ──┐
                        ├─► W0-03 Spike Codex ───┤
                        └─► W0-04 Spike Infra ───┤
          W0-05 UX-Konzept (startet sofort) ─────┴──► M0 + UX-Abnahme 1
                                │
Welle 1   W1-01 Kern-Schnittstellen ─┬─► W1-02 Workfolder & RunPreparer
                                     ├─► W1-03 Room (Gruppenchats)
                                     ├─► W1-04 Events, FakeBackend, Usage
                                     └─► W1-05 PolicyEngine
          W1-06 API-Vertrag + Gerüst ──► W1-07 Run-Detail-MVP ──► W1-08 übrige Screens ──► UX-Abnahme 2
                                │
Welle 2   W2-01 ClaudeBackend ─┐
          W2-02 CodexBackend  ─┼──► W2-05 CLI + Live-E2E ──► M1
          W2-03 RunManager + Chat-Taktung ─► W2-04 Topologien + Finalizer ─┘
                                │
Welle 3   W3-00 Codex-E19 Variante 2 ──► (vor W3-04 und W3-05)
          W3-01 Service ─┬─► W3-02 GUI: Runs live, Neuer Run ─────┐
                         ├─► W3-03 Freigabe-Inbox end-to-end ─────┤
                         ├─► W3-04 Workfolder, Projekte (+W3-00) ─┼──► UX-Abnahme 3
                         └─► W3-05 Auth-Profile (+W3-00) ─────────┘
                                │
Welle 4   W4-00 Pflicht-Überträge ─┬─► W4-01 MCP-Bridge + Run-Start-Freigabe ─► W4-04 Aufsichts-Agent ─┐
          W4-02 Skills-Seite ──────┤                                                                ├─► W4-06 E2E
                                   └─► W4-03 exploration, review ─────────────► W4-05 Start-Skills ──┘
                                │
Welle 4b  W4b-00 Ist-Erhebung ─► W4b-01 Abgaben ─► W4b-02a Schema (Tor) ─┬─► W4b-02b Runner ─┬─► W4b-03 Kanäle ─────┬─► W4b-04 moderated ──┐
                                                                         │                   └─► W4b-09 Entscheider ┤                      │
                                                                         ├─► W4b-05a Ordner (+W5-00) ───────────────┼─► W4b-06a Vorlagen ──┼─► W4b-06b Rückbau ─► W4b-08 E2E
                                                                         └─► W4b-05b Kontext ───────────────────────┴─► W4b-07 Oberfläche ─┘
                                │
Welle 4c  W4c-01 Prototyp Actions ──┬─► Tor 1 ─┬─► W4c-03 Action-Dateien ─► W4c-04 Action-Run ─► W4c-05 Start-Maske ─┬─► Tor 2 ─► W4c-07 Parameter ─► W4c-08 Tests der Projektseite
          W4c-02 Prototyp Projekte ─┘          └─► W4c-06 Projektseite ─────────────────────────────────────────────┘
          Flows (Zuschnitt folgt): Konzept ─► Prototyp Phasen-Definition ─► Umbau des Runners ─► moderated ─► Doku, Live-Läufe ─► M2
                                │
Welle 5   W5-00 Spike eigener macOS-Benutzer (parallel zu 4b) ─► W5-03 Robustheit + Härtung ─┐
          W5-01 Usage & Speicher ───────────────────────────────────────────┼─► W5-04 Usability-Test + Feinschliff ─► M3 = v1
          W5-02 Onboarding ─────────────────────────────────────────────────┘
          W5-05 Oberfläche auf Englisch
```

Welle 4: W4-01 und W4-03 starten, wenn W4-00 und W4-02 gemerged sind; W4-05 braucht W4-02 und W4-03.

Welle 4b (Phasen-Baukasten, eingefügt am 13.11.2026): Ein Run besteht aus Agenten und Phasen mit Actions und Gates; die fünf bisherigen Topologien werden zu Vorlagen. Die Welle ist seit dem 27.11.2026 abgeschlossen.

Zuschnitt der Welle 4b vom 17.11.2026: Nach dem Torauftrag W4b-02a (Schema) laufen Runner (W4b-02b), Ordner (W4b-05a) und Kontext (W4b-05b) nebeneinander. W4b-03 und W4b-09 brauchen den Runner, W4b-04 braucht W4b-03. W4b-06 ist seit dem 22.11.2026 geteilt: W4b-06a (Vorlagen) braucht W4b-03, W4b-05a und W4b-05b und läuft neben W4b-04 und W4b-07; W4b-06b (Rückbau der alten Topologien) folgt, wenn die drei gemerged sind; W4b-07 braucht W4b-03, W4b-05b und W4b-09. Der Spike W5-00 läuft von Anfang an parallel, sein Ergebnis geht in W4b-05a ein.

Welle 4c (eingefügt am 27.11.2026): Klarheit bei Namen, Ansichten und Dateiformaten nach den ersten Live-Läufen. Teil 1 ist gebaut (Stand 04.12.2026): Actions als einzelne Dateien mit Parametern, die allein als Run starten, mit Eingaben aus dem Projekt und aus früheren Runs, dazu die Projektseite; beschrieben in [docs/action-loop.md](../docs/action-loop.md). Nach zwei Prototypen (W4c-01, W4c-02) und der Durchsicht am Tor 1 liefen W4c-03 und W4c-06 nebeneinander; W4c-04 und W4c-05 bauen auf W4c-03 auf. Tor 2 war der erste echte Action-Run, W4c-07 seine Nacharbeit. W4c-08 macht die Tests der Projektseite vom Tempo des Rechners unabhängig; am Produkt ändert es nichts. Teil 2 sind die Flows auf der Grundlage der Actions: Konzept, Prototyp der Phasen-Definition, Umbau des Runners, danach `moderated` als eigener Teil. Der Zuschnitt in Aufträge folgt. Der Meilenstein M2 liegt am Ende dieser Welle.

Welle 5: W5-05 (Oberfläche auf Englisch) ist am 04.12.2026 dazugekommen.
