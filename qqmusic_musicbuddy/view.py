"""Render the authorized, locally installed QQ view in a credentialless child frame."""

from __future__ import annotations

import hashlib
import json
import secrets
from pathlib import Path
from zipfile import BadZipFile, ZipFile

WEB_DIR = Path(__file__).with_name("web")
VIEW_FILE = "musicbuddy-view.zip"
MAX_ASSET_SIZE = 4 * 1024 * 1024


def _load_assets(storage: Path) -> dict[str, str]:
    """Only accept the reviewed version, including files already installed on the server."""
    hashes = json.loads((WEB_DIR / "assets.json").read_text(encoding="utf-8"))
    assets = {}
    try:
        with ZipFile(storage / VIEW_FILE) as bundle:
            for name, expected in hashes.items():
                with bundle.open(name) as source:
                    data = source.read(MAX_ASSET_SIZE + 1)
                if len(data) > MAX_ASSET_SIZE or hashlib.sha256(data).hexdigest() != expected:
                    raise ValueError("Unexpected QQ view version")
                assets[name] = data.decode("utf-8")
    except (KeyError, BadZipFile, RuntimeError) as err:
        raise ValueError("Invalid QQ view archive") from err
    return assets


def render_frame(storage: Path) -> str:
    """Inline verified resources so the child never receives the provider page address."""
    assets = _load_assets(storage)
    template = (WEB_DIR / "frame.html").read_text(encoding="utf-8")
    adapter = (WEB_DIR / "bridge-frame.js").read_text(encoding="utf-8")
    nonce = secrets.token_urlsafe(24)
    styles = []
    bootstrap = []
    modules = []
    for name, content in assets.items():
        if name.endswith(".css"):
            styles.append("<style>" + content + "</style>")
        elif name.endswith(".js"):
            if name.startswith("ai_radio.chunk."):
                # This pinned view initializes and resets its scene to "default".
                # Seed both paths from the isolated bridge, keeping QQ's own scene
                # picker and new-dialog handler intact.
                content = content.replace(
                    'useState)("default")',
                    'useState)(window.__musicbuddyScene||"default")',
                ).replace(
                    'ce.current=!1,x("default")',
                    'ce.current=!1,x(window.__musicbuddyScene||"default")',
                )
            target = bootstrap if name.endswith((".bundle.js", ".min.js")) else modules
            target.append(content)
    # The adapter replaces the host callbacks between the runtime and view modules.
    scripts = []
    for event, parts in (("runtime", bootstrap), ("modules", modules)):
        code = "\n;\n".join(parts)
        scripts.append(
            f'document.addEventListener("musicbuddy:{event}", function(){{\n'
            f"{code}\n}}, {{once:true}});"
        )
    scripts.append(adapter)
    script = "\n".join(scripts).replace("</script", r"<\/script")
    return (
        template.replace("__NONCE__", nonce)
        .replace("<!-- local styles -->", "\n".join(styles))
        .replace("<!-- local scripts -->", f'<script nonce="{nonce}">{script}</script>')
    )
