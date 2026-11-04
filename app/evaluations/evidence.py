"""Bounded PNG evidence, independent of browser providers and runtime filesystems."""
import base64
import hashlib
import struct
import zlib
from datetime import UTC, datetime, timedelta

from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import Column, Integer, LargeBinary, MetaData, String, Table, create_engine, insert, select, update, func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.pool import NullPool

from app.runtime.redaction import redact_output

MAX_IMAGE_BYTES = 512 * 1024
MAX_IMAGES = 30
MAX_TOTAL_BYTES = 8 * 1024 * 1024
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


class EvidencePolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    enabled: bool = False
    retention_days: int = Field(default=7, ge=1, le=30)
    mask_selectors: list[str] = Field(default_factory=list, max_length=20)

    @field_validator("mask_selectors")
    @classmethod
    def bounded_selectors(cls, values):
        if any(not value.strip() or len(value) > 500 for value in values):
            raise ValueError("Los selectores de máscara deben tener entre 1 y 500 caracteres")
        return values


class Screenshot(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    criterion_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,50}$")
    label: str = Field(min_length=1, max_length=300)
    png: str = Field(max_length=((MAX_IMAGE_BYTES + 2) // 3) * 4)


def checked_png(content):
    """Accept browser RGB/RGBA PNGs, bound inflation, strip ancillary metadata."""
    if len(content) > MAX_IMAGE_BYTES or not content.startswith(PNG_SIGNATURE):
        raise ValueError("La captura debe ser un PNG de hasta 512 KiB")
    offset, chunks, compressed = 8, [], bytearray()
    width = height = channels = 0
    ended = False
    while offset + 12 <= len(content):
        length = struct.unpack(">I", content[offset:offset+4])[0]
        end = offset + 12 + length
        if end > len(content):
            raise ValueError("PNG truncado")
        kind, data = content[offset+4:offset+8], content[offset+8:end-4]
        if zlib.crc32(kind + data) != struct.unpack(">I", content[end-4:end])[0]:
            raise ValueError("PNG con CRC inválido")
        if not chunks:
            if kind != b"IHDR" or length != 13:
                raise ValueError("PNG sin cabecera válida")
            width, height, depth, colour, compression, filtering, interlace = struct.unpack(">IIBBBBB", data)
            if (not 0 < width <= 4096 or not 0 < height <= 4096 or width * height > 8_000_000
                    or depth != 8 or colour not in (2, 6) or compression or filtering or interlace):
                raise ValueError("PNG excede las dimensiones o formato admitidos")
            channels = 3 if colour == 2 else 4
        elif kind == b"IHDR" or kind in (b"acTL", b"fcTL", b"fdAT"):
            raise ValueError("PNG animado o cabecera duplicada")
        elif kind == b"IDAT":
            compressed.extend(data)
        elif kind == b"IEND":
            if length or end != len(content):
                raise ValueError("PNG con final inválido")
            ended = True
        elif not kind[0] & 32:
            raise ValueError("PNG con bloque no admitido")
        if kind in (b"IHDR", b"IDAT", b"IEND"):
            chunks.append(content[offset:end])
        offset = end
        if ended:
            break
    expected = height * (width * channels + 1)
    inflater = zlib.decompressobj()
    try:
        pixels = inflater.decompress(compressed, expected + 1)
    except zlib.error as error:
        raise ValueError("PNG comprimido inválido") from error
    if (not ended or not inflater.eof or inflater.unused_data or inflater.unconsumed_tail
            or len(pixels) != expected or any(pixels[i] > 4 for i in range(0, expected, width * channels + 1))):
        raise ValueError("PNG con datos de imagen inválidos")
    return PNG_SIGNATURE + b"".join(chunks), width, height


_metadata = MetaData()
_screenshots = Table("evaluation_screenshots", _metadata,
    Column("id", String, primary_key=True),
    Column("evaluation_id", String, nullable=False, index=True),
    Column("execution_id", String, nullable=False),
    Column("criterion_id", String, nullable=False),
    Column("label", String, nullable=False),
    Column("sha256", String, nullable=False),
    Column("width", Integer, nullable=False), Column("height", Integer, nullable=False),
    Column("size", Integer, nullable=False),
    Column("created_at", String, nullable=False), Column("expires_at", String, nullable=False, index=True),
    Column("content", LargeBinary),
)


class ScreenshotStore:
    def __init__(self, database_url):
        self._engine = create_engine(database_url, poolclass=NullPool)
        _metadata.create_all(self._engine)

    def close(self):
        self._engine.dispose()

    def save(self, evaluation_id, execution_id, spec, payload):
        screenshot = Screenshot.model_validate(payload)
        policy = spec.environment.evidence
        if not policy.enabled or screenshot.criterion_id not in {c.id for c in spec.criteria}:
            raise ValueError("La captura no pertenece a un criterio autorizado")
        try:
            raw = base64.b64decode(screenshot.png, validate=True)
        except ValueError as error:
            raise ValueError("Captura base64 inválida") from error
        content, width, height = checked_png(raw)
        digest = hashlib.sha256(content).hexdigest()
        label = redact_output(screenshot.label).strip()
        if not label:
            raise ValueError("La captura necesita una descripción")
        identity = hashlib.sha256((execution_id + "\0" + screenshot.criterion_id + "\0" + label + "\0" + digest).encode()).hexdigest()
        now = datetime.now(UTC)
        row = dict(id=identity, evaluation_id=evaluation_id, execution_id=execution_id,
            criterion_id=screenshot.criterion_id, label=label, sha256=digest, width=width, height=height,
            size=len(content), created_at=now.isoformat(), expires_at=(now + timedelta(days=policy.retention_days)).isoformat(), content=content)
        try:
            with self._engine.begin() as connection:
                existing = connection.execute(select(_screenshots).where(_screenshots.c.id == identity)).mappings().first()
                if existing:
                    return self._present(existing)
                count, size = connection.execute(select(func.count(), func.coalesce(func.sum(_screenshots.c.size), 0)).where(
                    _screenshots.c.evaluation_id == evaluation_id)).one()
                if count >= MAX_IMAGES or size + len(content) > MAX_TOTAL_BYTES:
                    raise ValueError("La evaluación agotó el presupuesto de capturas")
                connection.execute(insert(_screenshots).values(**row))
        except IntegrityError:
            existing = self.get(evaluation_id, identity)
            if existing is None:
                raise
            return self._present(existing)
        return self._present(row)

    @staticmethod
    def _present(row):
        value = {key: item for key, item in row.items() if key != "content"}
        value["expired"] = row["expires_at"] <= datetime.now(UTC).isoformat() or row["content"] is None
        return value

    def list(self, evaluation_id):
        with self._engine.connect() as connection:
            # Do not load image bytes to list thumbnails/metadata.
            rows = connection.execute(select(*[c for c in _screenshots.c if c.name != "content"],
                _screenshots.c.content.is_not(None).label("has_content")).where(
                _screenshots.c.evaluation_id == evaluation_id).order_by(_screenshots.c.created_at, _screenshots.c.id)).mappings()
            return [{**{k:v for k,v in row.items() if k != "has_content"},
                "expired": not row["has_content"] or row["expires_at"] <= datetime.now(UTC).isoformat()} for row in rows]

    def get(self, evaluation_id, identifier):
        with self._engine.connect() as connection:
            row = connection.execute(select(_screenshots).where(_screenshots.c.evaluation_id == evaluation_id,
                _screenshots.c.id == identifier)).mappings().first()
            return dict(row) if row else None

    def require_criteria(self, evaluation_id, required):
        actual = {row["criterion_id"] for row in self.list(evaluation_id) if not row["expired"]}
        if not required <= actual:
            raise ValueError("Faltan capturas para los criterios de la evaluación")

    def expire(self):
        with self._engine.begin() as connection:
            connection.execute(update(_screenshots).where(_screenshots.c.expires_at <= datetime.now(UTC).isoformat(),
                _screenshots.c.content.is_not(None)).values(content=None))
