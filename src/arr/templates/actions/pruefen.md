---
name: pruefen
description: Einen Beweis unabhängig prüfen und ein Gutachten abgeben
submission: { format: review }
inputs: [file, submission]
skills: [sympy-check]
turns: 1
---
Prüfe die Fassung des Beweises in den Eingaben unabhängig. Prüfe jeden Schritt: Stimmt er,
folgt er aus dem Vorigen, sind alle Fälle abgedeckt, werden die Voraussetzungen benutzt?

Rechnungen prüfst du mit dem Skill `sympy-check`, nicht im Kopf. Gib dein Gutachten ab.
