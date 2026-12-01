"""Overlay: a panel of full height that lies over the page (research-docs/11 §3.5, „legt sich
über die Seite, leicht wieder zu verlassen“).

A native modal `<dialog class="dlg act-overlay">` at the right edge: the page behind stays as it
was. It closes with its close button, „Abbrechen“ in the footer and Esc; focus starts on the
heading and returns to the trigger afterwards (`arr.openDialog`, `arr.closeDialog` in arr.js,
docs/08 K8, §7.6, §7.7). ⌘↩ clicks the button marked `data-primary` (arr.js, 1.5 s after
opening). Styles in `static/actions.css`.
"""

import itertools
from collections.abc import Callable
from typing import Any

from nicegui import ui

from arr.service.gui.app import STATIC_DIR, STATIC_URL
from arr.service.gui.components.base import button, esc, raw

_ids = itertools.count(1)


def use_actions_css() -> None:
    """Load the styles of the overlay, the start mask and the input selection once per page,
    so the building blocks look right on any page (review B9 of W4c-01)."""
    client = ui.context.client
    if getattr(client, "_arr_actions_css", False):
        return
    client._arr_actions_css = True  # type: ignore[attr-defined]
    version = int(max(p.stat().st_mtime for p in STATIC_DIR.iterdir()))
    ui.add_head_html(f'<link rel="stylesheet" href="{STATIC_URL}/actions.css?v={version}">')


class Overlay:
    """The frame of an overlay: head with title and close button, scrolling body, footer."""

    def __init__(self, *, marker: str = "overlay", on_closed: Callable[[], Any] | None = None):
        use_actions_css()
        self.id = f"overlay-{next(_ids)}"
        self.heading_id = f"{self.id}-h"
        self.element = (
            ui.element("dialog")
            .classes("dlg act-overlay")
            .props(f'id="{self.id}" aria-modal="true" aria-labelledby="{self.heading_id}"')
        )
        self.element.mark(marker)
        if on_closed is not None:
            self.element.on("close", lambda _e: on_closed())
        with self.element:
            with ui.element("div").classes("ov-head"):
                self.title = raw("", tag="div", classes="ov-title")
                button(
                    "×",
                    js=f"() => arr.closeDialog('{self.id}')",
                    classes="icon-btn ov-close",
                    title="Schließen (Esc)",
                ).props('aria-label="Schließen"').mark(f"{marker}-close")
            self.body = ui.element("div").classes("ov-body")
            self.footer = ui.element("div").classes("ov-foot")

    def set_title(self, title: str, sub: str = "") -> None:
        """The heading (focused on open) and a line under it."""
        sub_html = f'<span class="faint small">{esc(sub)}</span>' if sub else ""
        self.title.set_content(
            f'<h2 id="{self.heading_id}" tabindex="-1">{esc(title)}</h2>{sub_html}'
        )

    def open(self) -> None:
        """Show the overlay; arr.js focuses the heading and remembers the trigger."""
        self.element.client.run_javascript(
            f"arr.openDialog('{self.id}', '{self.heading_id}'); "
            f"if (arr.overlayTop) arr.overlayTop('{self.id}');"
        )

    def close(self) -> None:
        """Close it; arr.js gives the focus back to the trigger."""
        self.element.client.run_javascript(f"arr.closeDialog('{self.id}')")

    def cancel_button(self, label: str = "Abbrechen") -> ui.element:
        """A button that closes the overlay in the browser (no roundtrip)."""
        return button(label, js=f"() => arr.closeDialog('{self.id}')")
