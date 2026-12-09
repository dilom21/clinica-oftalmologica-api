from datetime import date, datetime
from enum import Enum

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.time import fecha_hora_utc
from app.database.base import Base
from app.modules.gestion_agenda_citas.models.models import Cita, Oftalmologo


class TurnoEstado(str, Enum):
    PENDIENTE_CHECKIN = "PENDIENTE_CHECKIN"
    EN_ESPERA = "EN_ESPERA"
    LLAMADO = "LLAMADO"
    EN_ATENCION = "EN_ATENCION"
    ATENDIDO = "ATENDIDO"
    CANCELADO = "CANCELADO"


_ID_TYPE = BigInteger().with_variant(Integer, "sqlite")


class TurnoContador(Base):
    __tablename__ = "turno_contador"

    id: Mapped[int] = mapped_column(_ID_TYPE, primary_key=True)
    fecha: Mapped[date] = mapped_column(Date, nullable=False)
    oftalmologo_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("oftalmologo.id", ondelete="RESTRICT"),
        nullable=False,
    )
    ultimo_numero: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0",
    )

    oftalmologo: Mapped[Oftalmologo] = relationship()

    __table_args__ = (
        UniqueConstraint(
            "fecha", "oftalmologo_id", name="uq_turno_contador_fecha_oftalmologo",
        ),
        CheckConstraint("ultimo_numero >= 0", name="ck_turno_contador_no_negativo"),
    )


class TurnoDigital(Base):
    __tablename__ = "turno_digital"

    id: Mapped[int] = mapped_column(_ID_TYPE, primary_key=True)
    cita_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("cita.id", ondelete="RESTRICT"),
        nullable=False,
    )
    oftalmologo_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("oftalmologo.id", ondelete="RESTRICT"),
        nullable=False,
    )
    fecha: Mapped[date] = mapped_column(Date, nullable=False)
    numero: Mapped[int | None] = mapped_column(Integer)
    estado: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default=TurnoEstado.PENDIENTE_CHECKIN.value,
        server_default=TurnoEstado.PENDIENTE_CHECKIN.value,
    )
    codigo_qr_hash: Mapped[str | None] = mapped_column(String(64))
    codigo_qr_expira_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
    )
    codigo_qr_usado_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
    )
    llegada_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    llamado_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    inicio_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finalizacion_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancelacion_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    fecha_registro: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=fecha_hora_utc,
        server_default=func.now(),
    )
    fecha_actualizacion: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=fecha_hora_utc,
        onupdate=fecha_hora_utc,
        server_default=func.now(),
    )

    cita: Mapped[Cita] = relationship()
    oftalmologo: Mapped[Oftalmologo] = relationship()

    __table_args__ = (
        UniqueConstraint("cita_id", name="uq_turno_digital_cita_id"),
        UniqueConstraint(
            "fecha", "oftalmologo_id", "numero",
            name="uq_turno_digital_fecha_oftalmologo_numero",
        ),
        UniqueConstraint("codigo_qr_hash", name="uq_turno_digital_codigo_qr_hash"),
        CheckConstraint(
            "estado IN ('PENDIENTE_CHECKIN','EN_ESPERA','LLAMADO',"
            "'EN_ATENCION','ATENDIDO','CANCELADO')",
            name="ck_turno_digital_estado",
        ),
        CheckConstraint(
            "codigo_qr_hash IS NULL OR length(codigo_qr_hash) = 64",
            name="ck_turno_digital_codigo_qr_hash",
        ),
        CheckConstraint("numero IS NULL OR numero > 0", name="ck_turno_digital_numero"),
        Index(
            "ix_turno_digital_fila",
            "fecha", "oftalmologo_id", "estado", "numero",
        ),
    )
