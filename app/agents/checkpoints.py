"""Bounded compression of opaque provider state; no transcript domain model."""

import base64
import hashlib
import zlib
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

DEFAULT_CHECKPOINT_LIMIT = 16 * 1024 * 1024


class ProviderCheckpoint(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    version: Literal[1] = 1
    provider: Literal["codex_cli"] = "codex_cli"
    provider_session_id: str
    format: Literal["codex-rollout-v1"] = "codex-rollout-v1"
    compression: Literal["gzip"] = "gzip"
    size: int = Field(gt=0)
    compressed_size: int = Field(gt=0)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    data: str

    @classmethod
    def pack(cls, session_id: str, raw: bytes, limit: int) -> "ProviderCheckpoint":
        import gzip

        if not raw or len(raw) > limit:
            raise ValueError("Provider checkpoint exceeds the configured size limit")
        compressed = gzip.compress(raw, mtime=0)
        checkpoint = cls(
            provider_session_id=session_id,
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
        raw = decoder.decompress(compressed, self.size + 1)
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
