"""Codex 0.162.1 cold resume needs only its session's rollout JSONL.

The CLI rebuilds its indexes from that file. Never archive CODEX_HOME itself:
it also contains authentication, user configuration, skills and caches.
"""

import json
import os
import re
import shutil
import subprocess
from functools import lru_cache
from pathlib import Path
from uuid import UUID

from app.agents.checkpoints import ProviderCheckpoint
from app.runtime.redaction import SECRET_ENV_SUFFIXES, redactions


def _session_id(value: str) -> str:
    return str(UUID(value))


@lru_cache(maxsize=1)
def codex_runtime_version() -> str:
    """Read the installed CLI, never infer compatibility from an image tag."""
    try:
        result = subprocess.run(
            [shutil.which("codex") or "codex", "--version"],
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise ValueError("Cannot determine Codex runtime version") from error
    match = re.fullmatch(
        r"codex-cli (\d+\.\d+\.\d+(?:[-+][A-Za-z0-9.-]+)?)", result.stdout.strip()
    )
    if not match:
        raise ValueError("Cannot determine Codex runtime version")
    return match[1]


def validate_codex_compatibility(
    checkpoint: ProviderCheckpoint, runtime_version: str | None
) -> None:
    # Same-version only until another combination has been experimentally proven.
    if (
        checkpoint.provider != "codex_cli"
        or checkpoint.format != "codex-rollout-v1"
        or not checkpoint.provider_version
        or runtime_version is not None
        and checkpoint.provider_version != runtime_version
    ):
        raise ValueError("provider_version_incompatible")


def capture_codex_session(session_id: str, limit: int) -> ProviderCheckpoint:
    sid = _session_id(session_id)
    root = Path(os.environ.get("CODEX_HOME", str(Path.home() / ".codex")))
    files = list((root / "sessions").glob(f"*/*/*/rollout-*-{sid}.jsonl"))
    if not files:
        raise FileNotFoundError("Codex rollout is missing")
    if len(files) != 1 or files[0].is_symlink() or files[0].stat().st_size > limit:
        raise ValueError("Codex rollout is missing, ambiguous or too large")
    with files[0].open("rb") as transcript:
        raw = transcript.read(limit + 1)
    _validate_rollout(raw, sid)
    credential_names = redactions.authentication_environment_names() | {
        name
        for name in os.environ
        if name.endswith(SECRET_ENV_SUFFIXES) or name == "GIT_PASSWORD"
    }
    if any(
        os.environ.get(name) and os.environ[name].encode("utf-8") in raw
        for name in credential_names
    ):
        raise ValueError(
            "Codex rollout contains a registered credential; checkpoint rejected"
        )
    return ProviderCheckpoint.pack(
        sid, raw, limit, provider_version=codex_runtime_version()
    )


def validate_codex_checkpoint(
    checkpoint: ProviderCheckpoint,
    limit: int,
    *,
    expected_session_id: str | None = None,
    expected_provider_version: str | None = None,
) -> bytes:
    sid = _session_id(checkpoint.provider_session_id)
    if expected_session_id is not None and sid != _session_id(expected_session_id):
        raise ValueError("Codex checkpoint belongs to another provider session")
    raw = checkpoint.unpack(limit)
    _validate_rollout(raw, sid)
    validate_codex_compatibility(checkpoint, expected_provider_version)
    return raw


def restore_codex_session(
    checkpoint: ProviderCheckpoint,
    limit: int,
    *,
    expected_session_id: str,
) -> None:
    runtime_version = codex_runtime_version()
    raw = validate_codex_checkpoint(
        checkpoint,
        limit,
        expected_session_id=expected_session_id,
        expected_provider_version=runtime_version,
    )
    sid = _session_id(checkpoint.provider_session_id)
    root = Path(os.environ.get("CODEX_HOME", str(Path.home() / ".codex")))
    # A provider-owned relative layout, independent of a previous worker's paths.
    target = (
        root
        / "sessions"
        / "2000"
        / "01"
        / "01"
        / f"rollout-2000-01-01T00-00-00-{sid}.jsonl"
    )
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if target.is_symlink():
        raise ValueError("Codex rollout target is a symbolic link")
    target.write_bytes(raw)
    target.chmod(0o600)


def _validate_rollout(raw: bytes, sid: str) -> None:
    # Check identity only. The rest remains opaque and is interpreted by Codex.
    try:
        header = json.loads(raw.split(b"\n", 1)[0])
    except (ValueError, UnicodeError):
        raise ValueError("Invalid Codex rollout identity header") from None
    if (
        not isinstance(header, dict)
        or header.get("type") != "session_meta"
        or not isinstance(header.get("payload"), dict)
        or header["payload"].get("id") != sid
    ):
        raise ValueError("Codex rollout belongs to another provider session")
