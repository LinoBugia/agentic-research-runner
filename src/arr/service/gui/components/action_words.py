"""Words of the actions for the pages and the building blocks (start mask, input selection):
German names of the input kinds, providers and deciders, counts with singular and plural, and
which provider a model belongs to. No logic of the prototype, so the building blocks do not
depend on `mock_actions.py` (review B9 of W4c-01). Words after docs/08 §8 and docs/11 §4.2."""

from arr.models import Decider, Provider
from arr.service.api_models import InputKind

KIND_WORD = {
    InputKind.FILE: "Datei",
    InputKind.FOLDER: "Ordner",
    InputKind.RUN: "Run",
    InputKind.PHASE: "Phase",
    InputKind.SUBMISSION: "Abgabe",
    InputKind.CHANNEL: "Kanal",
    InputKind.TRANSCRIPT: "Protokoll",
}
"""German word of each input kind."""

DECIDER_WORD = {
    Decider.USER: "du",
    Decider.GATEKEEPER: "Aufsichts-Agent",
    Decider.GATEKEEPER_THEN_USER: "Aufsichts-Agent, bei Zweifel du",
}
PROVIDER_WORD = {Provider.CLAUDE: "Claude", Provider.CODEX: "ChatGPT (Codex)"}


def count_text(n: int, one: str, many: str) -> str:
    """„1 Datei“, „3 Dateien“."""
    return f"{n} {one if n == 1 else many}"


def provider_of_model(model: str) -> Provider:
    """The provider a model belongs to: the gpt models are ChatGPT (Codex), the rest Claude."""
    return Provider.CODEX if model.startswith("gpt") else Provider.CLAUDE
