"""Collect evaluator captures outside Git and deliver them before runtime cleanup."""
import base64
import json
import tempfile
from itertools import islice
from contextlib import contextmanager
from pathlib import Path

from app.evaluations.evidence import MAX_IMAGES, MAX_IMAGE_BYTES, Screenshot


@contextmanager
def capture_session(spec, deliver):
    if spec is None or not spec.environment.evidence.enabled:
        yield ""
        return
    with tempfile.TemporaryDirectory(prefix="frog-evaluation-captures-") as temporary:
        directory = Path(temporary)
        (directory / "frog_capture.py").write_bytes(Path(__file__).with_name("browser_capture.py").read_bytes())
        (directory / "policy.json").write_text(json.dumps({"criteria": [c.id for c in spec.criteria],
            "mask_selectors": spec.environment.evidence.mask_selectors}), encoding="utf8")
        instructions = (
            "\nVisual evidence is required: use synchronous Python Playwright. "
            f"In the browser script: import sys; sys.path.insert(0, {str(directory)!r}); from frog_capture import capture. "
            "Call capture(page, criterion_id, short_description) at the meaningful observed state for each criterion, "
            "also on visible errors/INCONCLUSIVE when the page is available. Capture the current viewport only. "
            "Use synthetic data, never include credentials, tokens or personal data in descriptions or screenshots. "
            "The helper masks password inputs, [data-frog-private], [data-sensitive] and configured selectors. "
            "Masks are a precaution, not proof that all sensitive pixels are absent. "
            "Do not create screenshots through another method or change the helper/policy. "
            "Maximum 30 PNGs, 512 KiB each and 8 MiB total. Do not print image bytes/base64 into logs. "
            "Frog will import the files; do not upload them or include paths in the final JSON."
        )
        try:
            yield instructions
        finally:
            manifests = list(islice((p for p in directory.glob("*.json") if p.name != "policy.json"), MAX_IMAGES + 1))
            if len(manifests) > MAX_IMAGES:
                raise ValueError("La evaluación excede el número de capturas")
            for manifest in manifests:
                image = manifest.with_suffix(".png")
                if (manifest.is_symlink() or image.is_symlink() or image.resolve().parent != directory.resolve()
                        or not image.is_file() or manifest.stat().st_size > 2000):
                    raise ValueError("Archivo de captura no admitido")
                with manifest.open("rb") as handle:
                    description = handle.read(2001)
                if len(description) > 2000:
                    raise ValueError("Descripción de captura demasiado grande")
                metadata = json.loads(description)
                with image.open("rb") as handle:
                    content = handle.read(MAX_IMAGE_BYTES + 1)
                if len(content) > MAX_IMAGE_BYTES:
                    raise ValueError("La captura supera 512 KiB")
                payload = Screenshot.model_validate({**metadata, "png": base64.b64encode(content).decode("ascii")})
                deliver(payload.model_dump())
