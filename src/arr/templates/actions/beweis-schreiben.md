---
name: beweis-schreiben
description: Aus Notizen einen vollständigen Beweis in LaTeX schreiben
submission: { format: artifact, name: beweis }
inputs: [file, folder]
skills: [sympy-check]
turns: 3
---
Schreibe aus den Notizen in den Eingaben einen vollständigen Beweis der Aussage, als
LaTeX-Datei `beweis.tex`. Jeder Schritt ist begründet; Rechnungen prüfst du mit
`sympy-check`.

Die Aussage für $n \equiv 3 \pmod{16}$ steht in den Notizen. Gib die Datei als Fassung von
`beweis` ab.
