from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import (BigInteger, Boolean, Computed, DateTime, ForeignKey, ForeignKeyConstraint,
                        Integer, JSON, Numeric, SmallInteger, String, Text, UniqueConstraint, Uuid)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base

GENERAL = "GENERAL"
ESTRUCTURADO = "MEDICIONES_ESTRUCTURADAS"
JSON_CLINICO = JSON().with_variant(JSONB(), "postgresql")


class MedicionOftalmologica(Base):
    __tablename__ = "medicion_oftalmologica"
    __table_args__ = (
        UniqueConstraint("examen_id", "serie_version_id", "id", "numero_version", name="uq_medicion_origen"),
        ForeignKeyConstraint(
            ["examen_id", "serie_version_id", "corrige_a_id", "version_anterior"],
            ["medicion_oftalmologica.examen_id", "medicion_oftalmologica.serie_version_id",
             "medicion_oftalmologica.id", "medicion_oftalmologica.numero_version"], ondelete="RESTRICT",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    examen_id: Mapped[int] = mapped_column(ForeignKey("examen_oftalmologico.id", ondelete="RESTRICT"))
    tipo_medicion: Mapped[str] = mapped_column(String(32))
    ojo: Mapped[str] = mapped_column(String(2))
    valor_numerico: Mapped[Decimal | None] = mapped_column(Numeric(12, 5))
    valor_original: Mapped[dict] = mapped_column(JSON_CLINICO)
    unidad: Mapped[str] = mapped_column(String(12))
    formato: Mapped[str] = mapped_column(String(24))
    metodo: Mapped[str] = mapped_column(String(32))
    condicion_medicion: Mapped[str] = mapped_column(String(24))
    distancia_cm: Mapped[Decimal | None] = mapped_column(Numeric(8, 2))
    esfera: Mapped[Decimal | None] = mapped_column(Numeric(8, 3))
    cilindro: Mapped[Decimal | None] = mapped_column(Numeric(8, 3))
    eje: Mapped[int | None] = mapped_column(SmallInteger)
    convencion_cilindro: Mapped[str | None] = mapped_column(String(8))
    fecha_medicion: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    observaciones_profesionales: Mapped[str | None] = mapped_column(Text)
    observaciones_paciente: Mapped[str | None] = mapped_column(Text)
    registrado_por: Mapped[int] = mapped_column(ForeignKey("usuario.id", ondelete="RESTRICT"))
    visible_paciente: Mapped[bool] = mapped_column(Boolean, default=False)
    autorizado_por: Mapped[int | None] = mapped_column(ForeignKey("usuario.id", ondelete="RESTRICT"))
    fecha_autorizacion: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    estado: Mapped[str] = mapped_column(String(12), default="VIGENTE")
    serie_version_id: Mapped[UUID] = mapped_column(Uuid)
    numero_version: Mapped[int] = mapped_column(Integer, default=1)
    version_anterior: Mapped[int] = mapped_column(Integer, Computed("numero_version - 1", persisted=True))
    corrige_a_id: Mapped[int | None] = mapped_column(BigInteger)
    motivo_correccion: Mapped[str | None] = mapped_column(Text)
    revision: Mapped[int] = mapped_column(Integer, default=1)
    fecha_creacion: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    fecha_actualizacion: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class MedicionOperacion(Base):
    __tablename__ = "medicion_operacion"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    usuario_id: Mapped[int] = mapped_column(ForeignKey("usuario.id", ondelete="RESTRICT"))
    consulta_id: Mapped[int] = mapped_column(ForeignKey("consulta_clinica.id", ondelete="RESTRICT"))
    tipo: Mapped[str] = mapped_column(String(12))
    clave: Mapped[str] = mapped_column(String(128))
    solicitud_hash: Mapped[str] = mapped_column(String(64))
    fecha_creacion: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class MedicionOperacionRegistro(Base):
    __tablename__ = "medicion_operacion_registro"

    operacion_id: Mapped[UUID] = mapped_column(
        ForeignKey("medicion_operacion.id", ondelete="RESTRICT"), primary_key=True,
    )
    medicion_id: Mapped[int] = mapped_column(
        ForeignKey("medicion_oftalmologica.id", ondelete="RESTRICT"), primary_key=True,
    )
