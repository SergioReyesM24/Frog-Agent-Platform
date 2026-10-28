"""HTML entry point for the shared React application."""

from pathlib import Path
from typing import Literal

from fastapi.responses import HTMLResponse

_STATIC_ROOT = Path(__file__).with_name("static")


def frontend_page(
    *, setup_available: bool = True, section: Literal["runs", "setup", "repositories", "documentation"] = "runs"
) -> HTMLResponse:
    """Serve Vite's single entry for every page in the application."""
    index = _STATIC_ROOT / "index.html"
    if not index.is_file():
        return HTMLResponse("Frontend is not built", status_code=503)
    html = index.read_text(encoding="utf-8")
    html = html.replace(
        '<div id="root">',
        f'<div id="root" data-setup-available="{str(setup_available).lower()}" data-section="{section}">',
    )
    return HTMLResponse(html)
