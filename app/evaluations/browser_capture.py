"""Copied into an isolated capture directory for the evaluator's Playwright script."""
import json
import uuid
from pathlib import Path


def capture(page, criterion_id, label):
    """Capture the current viewport with configured masks; never network/session data."""
    directory = Path(__file__).parent
    policy = json.loads((directory / "policy.json").read_text())
    if criterion_id not in policy["criteria"] or not isinstance(label, str) or not label.strip() or len(label) > 300:
        raise ValueError("Use an admitted criterion and a short synthetic description")
    masks = ['input[type="password"]', '[data-frog-private]', '[data-sensitive]', *policy["mask_selectors"]]
    if len(list(directory.glob("*.png"))) >= 30:
        raise ValueError("Capture budget exhausted")
    name = uuid.uuid4().hex
    content = page.screenshot(mask=[page.locator(selector) for selector in masks], animations="disabled", full_page=False)
    if len(content) > 512 * 1024:
        raise ValueError("Capture exceeds 512 KiB: reduce the viewport")
    (directory / (name + ".png")).write_bytes(content)
    (directory / (name + ".json")).write_text(json.dumps({"criterion_id": criterion_id, "label": label}), encoding="utf8")
    return name
