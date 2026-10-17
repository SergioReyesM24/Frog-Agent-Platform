"""The shared theme survives navigation and works without browser storage."""

import json
import shutil
import subprocess

import pytest

from app.paths import PROJECT_ROOT


@pytest.mark.skipif(shutil.which("node") is None, reason="Node executes browser theme logic")
@pytest.mark.parametrize("storage_available", [True, False])
def test_theme_navigation_and_storage_fallback(storage_available):
    script = (PROJECT_ROOT / "app/web/ui/theme.js").read_text(encoding="utf-8")
    harness = r"""
const vm = require('node:vm');
const script = require('node:fs').readFileSync(0, 'utf8');
let saved = 'dark';
const storageAvailable = process.argv[1] === 'true';
const storage = {
  getItem() { if (!storageAvailable) throw Error('Storage blocked'); return saved; },
  setItem(key, value) { if (!storageAvailable) throw Error('Storage blocked'); saved = value; }
};
function openPage() {
  const callbacks = {};
  const button = {setAttribute(key, value) { this[key] = value; },
    addEventListener(event, callback) { callbacks[event] = callback; }};
  const label = {};
  const document = {documentElement: {dataset: {}}, querySelector() { return null; },
    getElementById(id) { return id === 'theme-toggle' ? button : label; },
    addEventListener(event, callback) { callbacks[event] = callback; }};
  vm.runInNewContext(script, {document, localStorage: storage});
  callbacks.DOMContentLoaded();
  return {document, button, label, click: callbacks.click};
}
const page = openPage();
const initial = page.document.documentElement.dataset.theme;
page.click();
console.log(JSON.stringify({initial, selected:page.document.documentElement.dataset.theme,
  pressed:page.button['aria-pressed'], label:page.label.textContent,
  nextPage:openPage().document.documentElement.dataset.theme}));
"""
    result = subprocess.run(
        ["node", "-e", harness, str(storage_available).lower()],
        input=script, text=True, encoding="utf-8", capture_output=True,
        check=True, timeout=15,
    )
    state = json.loads(result.stdout)
    assert state == (
        {"initial": "dark", "selected": "light", "pressed": "false",
         "label": "Tema oscuro", "nextPage": "light"}
        if storage_available else
        {"initial": "light", "selected": "dark", "pressed": "true",
         "label": "Tema claro", "nextPage": "light"}
    )
