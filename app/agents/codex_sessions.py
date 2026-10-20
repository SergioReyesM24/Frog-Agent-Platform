"""Codex 0.162.1 cold resume needs only its session's rollout JSONL.

The CLI rebuilds its indexes from that file. Never archive CODEX_HOME itself:
it also contains authentication, user configuration, skills and caches.
"""

import json
import os
from pathlib import Path
from uuid import UUID

from app.agents.checkpoints import ProviderCheckpoint
from app.runtime.redaction import SECRET_ENV_SUFFIXES, redactions


def _session_id(value: str) -> str:
    return str(UUID(value))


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
    return ProviderCheckpoint.pack(sid, raw, limit)


def restore_codex_session(checkpoint: ProviderCheckpoint, limit: int) -> None:
    sid = _session_id(checkpoint.provider_session_id)
    raw = checkpoint.unpack(limit)
    _validate_rollout(raw, sid)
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
    header = json.loads(raw.split(b"\n", 1)[0])
    if (
        header.get("type") != "session_meta"
        or header.get("payload", {}).get("id") != sid
    ):
        raise ValueError("Codex rollout belongs to another provider session")
