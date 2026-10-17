"""The pointer glow opens each pixel and closes it through the same stages."""

import json
import shutil
import subprocess

import pytest

from app.paths import PROJECT_ROOT


@pytest.mark.skipif(shutil.which("node") is None, reason="Node executes browser pointer effect")
def test_pointer_glow_closes_from_its_last_open_stage():
    script = (PROJECT_ROOT / "app/web/ui/pointer-glow.js").read_text(encoding="utf-8")
    harness = r"""
const vm = require('node:vm');
const script = require('node:fs').readFileSync(0, 'utf8');
let scheduled;
let callbackId = 0;
let rectangles = [];
const listeners = {};
const context = {
  setTransform() {}, clearRect() {}, fillRect(x, y, width, height) {
    rectangles.push({x, y, width, height});
  }
};
const canvas = {
  className: '', setAttribute() {}, getContext() { return context; },
  getBoundingClientRect() { return {left: 0, top: 0, right: 300, bottom: 300,
    width: 300, height: 300}; }, remove() {}
};
const document = {
  readyState: 'complete', documentElement: {}, body: {append() {}},
  getElementById() { return {}; }, createElement() { return canvas; },
  addEventListener(name, callback) { listeners[name] = callback; }
};
const window = {
  devicePixelRatio: 1,
  matchMedia(query) { return {matches: query.includes('hover: hover')}; },
  addEventListener(name, callback) { listeners[name] = callback; },
  requestAnimationFrame(callback) { scheduled = callback; return ++callbackId; }
};
const style = {getPropertyValue() { return '#a4df7d'; }};
vm.runInNewContext(script, {document, window,
  getComputedStyle() { return style; }, Math});

function tick(time) {
  rectangles = [];
  const callback = scheduled;
  scheduled = null;
  callback(time);
  return rectangles.find(rect => Math.abs(rect.x + rect.width / 2 - 108) < 0.01 &&
    Math.abs(rect.y + rect.height / 2 - 108) < 0.01) || null;
}
listeners.pointermove({clientX: 108, clientY: 108});
const opening = [tick(0), tick(70), tick(140)];
listeners.pointermove({clientX: 350, clientY: 108});
const closing = [tick(220), tick(290), tick(360), tick(431)];
console.log(JSON.stringify({opening, closing}));
"""
    result = subprocess.run(
        ["node", "-e", harness], input=script, text=True, encoding="utf-8",
        capture_output=True, check=True, timeout=15,
    )
    state = json.loads(result.stdout)

    assert [(rect["width"], rect["height"]) for rect in state["opening"]] == [
        (8, 1), (8, 2), (8, 3),
    ]
    assert [(rect["width"], rect["height"]) for rect in state["closing"][:3]] == [
        (8, 3), (8, 2), (8, 1),
    ]
    assert state["closing"][3] is None
