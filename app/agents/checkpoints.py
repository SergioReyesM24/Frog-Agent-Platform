"""Bounded compression of opaque provider state; no transcript domain model."""

import base64
import hashlib
import zlib
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

DEFAULT_CHECKPOINT_LIMIT = 16 * 1024 * 1024
DEFAULT_CHECKPOINT_RETENTION = 2  # Previous checkpoints, in addition to current.


class ProviderCheckpoint(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)

    version: Literal[1] = 1
    provider: Literal["codex_cli"] = "codex_cli"
    provider_session_id: str
    provider_version: str | None = Field(
        default=None, pattern=r"^\d+\.\d+\.\d+(?:[-+][A-Za-z0-9.-]+)?$", max_length=100
    )
    format: Literal["codex-rollout-v1"] = "codex-rollout-v1"
    compression: Literal["gzip"] = "gzip"
    size: int = Field(gt=0)
    compressed_size: int = Field(gt=0)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    data: str = Field(repr=False)

    @classmethod
    def pack(
        cls,
        session_id: str,
        raw: bytes,
        limit: int,
        *,
        provider_version: str | None = None,
    ) -> "ProviderCheckpoint":
        import gzip

        if not raw or len(raw) > limit:
            raise ValueError("Provider checkpoint exceeds the configured size limit")
        compressed = gzip.compress(raw, mtime=0)
        checkpoint = cls(
            provider_session_id=session_id,
            provider_version=provider_version,
            size=len(raw),
            compressed_size=len(compressed),
            sha256=hashlib.sha256(compressed).hexdigest(),
            data=base64.b64encode(compressed).decode("ascii"),
        )
        checkpoint.unpack(limit)
        return checkpoint

    def unpack(self, limit: int) -> bytes:
        if (
            not 0 < self.size <= limit
            or self.compressed_size > limit
            or len(self.data) > ((limit + 2) // 3) * 4
        ):
            raise ValueError("Provider checkpoint exceeds the configured size limit")
        compressed = base64.b64decode(self.data, validate=True)
        if (
            len(compressed) != self.compressed_size
            or hashlib.sha256(compressed).hexdigest() != self.sha256
        ):
            raise ValueError("Provider checkpoint checksum or size mismatch")
        decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
        try:
            raw = decoder.decompress(compressed, self.size + 1)
        except zlib.error:
            raise ValueError(
                "Provider checkpoint has an invalid compressed stream"
            ) from None
        if (
            len(raw) != self.size
            or not decoder.eof
            or decoder.unused_data
            or decoder.unconsumed_tail
        ):
            raise ValueError(
                "Provider checkpoint is invalid or exceeds its declared size"
            )
        return raw
