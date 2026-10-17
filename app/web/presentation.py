"""Shared document chrome for the monitor and configuration wizard."""

from pathlib import Path
from typing import Literal

from fastapi.responses import HTMLResponse

_WEB_ROOT = Path(__file__).parent


def platform_page(
    document: Path, *, section: Literal["runs", "setup", "repositories"], setup_available: bool = True
) -> HTMLResponse:
    html = document.read_text(encoding="utf-8")
    shell = (_WEB_ROOT / "shell.html").read_text(encoding="utf-8")
    shell = shell.replace("{{runs_current}}", 'aria-current="page"' if section == "runs" else "")
    shell = shell.replace("{{setup_current}}", 'aria-current="page"' if section == "setup" else "")
    shell = shell.replace("{{repositories_current}}", 'aria-current="page"' if section == "repositories" else "")
    shell = shell.replace(
        "{{setup_link}}",
        'href="/setup"' if setup_available else 'aria-disabled="true" title="Inicia la plataforma con una ruta de configuración"',
    )
    icon = '<link rel="icon" type="image/png" sizes="256x256" href="/ui-assets/frog-agent-mark.png">'
    html = html.replace('<link rel="icon" href="data:,">', icon).replace(
        '<link rel="icon" href="data:," />', icon
    )
    html = html.replace(
        "</head>", '<link rel="stylesheet" href="/ui-assets/platform.css"></head>'
    )
    html = html.replace("<head>", '<head><script src="/ui-assets/theme.js"></script>')
    html = html.replace(
        "<body>",
        '<body class="platform-page">'
        + shell
        + '<div id="platform-content" class="platform-content" tabindex="-1">',
    )
    return HTMLResponse(html.replace("</body>", "</div></body>"))
