---
name: ideen
description: Verschiedene Ansätze zu einer Frage vorschlagen
submission: { format: list }
inputs: []
skills: []
turns: 1
params:
  n: { default: 5, min: 1, max: 10, doc: Wie viele Ansätze der Agent vorschlägt. }
---
Schlage {{n}} verschiedene Ansätze zur Frage im Zusatz vor. Je Ansatz ein Eintrag der Liste:
ein Titel und drei bis fünf Sätze (Idee, erster konkreter Schritt, woran man nach kurzer
Arbeit sieht, ob er trägt).
