from datetime import date, datetime, time

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
    Index,
    Integer,
    SmallInteger,
    String,
    Time,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base
from app.modules.gestion_historial_clinico.models.models import DetalleReceta
from app.modules.gestion_usuarios_seguridad.models.models import Usuario


ESTADOS_SEGUIMIENTO = ("ACTIVO", "SUSPENDIDO", "FINALIZADO")
ESTADOS_APLICACION = ("PENDIENTE", "REALIZADA", "OMITIDA", "ANULADA")
ID_SEGUIMIENTO = BigInteger().with_variant(Integer, "sqlite")


def _in_list(columna: str, valores: tuple[str, ...]) -> str:
    return f"{columna} IN ({', '.join(repr(valor) for valor in valores)})"


class SeguimientoTratamiento(Base):
    __tablename__ = "seguimiento_tratamiento"

    id: Mapped[int] = mapped_column(ID_SEGUIMIENTO, Identity(always=True), primary_key=True)
    detalle_receta_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("detalle_receta.id", ondelete="RESTRICT"),
        nullable=False,
    )
    estado: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default=text("'ACTIVO'"),
    )
    fecha_inicio: Mapped[date] = mapped_column(Date, nullable=False)
    fecha_fin: Mapped[date] = mapped_column(Date, nullable=False)
    zona_horaria: Mapped[str] = mapped_column(String(64), nullable=False)
    creado_por_usuario_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("usuario.id", ondelete="RESTRICT"),
        nullable=False,
    )
    creado_en: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP"),
    )
    actualizado_en: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP"),
    )
    version: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("1"),
    )

    __table_args__ = (
        UniqueConstraint("detalle_receta_id", name="uq_seguimiento_detalle_receta"),
        CheckConstraint(_in_list("estado", ESTADOS_SEGUIMIENTO), name="ck_seguimiento_estado"),
        CheckConstraint(
            "fecha_fin >= fecha_inicio AND fecha_fin - fecha_inicio <= 89",
            name="ck_seguimiento_rango_90_dias",
        ),
        CheckConstraint("length(trim(zona_horaria)) > 0", name="ck_seguimiento_zona_no_vacia"),
        CheckConstraint("version >= 1", name="ck_seguimiento_version_positiva"),
        Index("ix_seguimiento_estado_fin", "estado", "fecha_fin"),
    )


class SeguimientoHorario(Base):
    __tablename__ = "seguimiento_horario"

    id: Mapped[int] = mapped_column(ID_SEGUIMIENTO, Identity(always=True), primary_key=True)
    seguimiento_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("seguimiento_tratamiento.id", ondelete="RESTRICT"),
        nullable=False,
    )
    dia_semana: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    hora_local: Mapped[time] = mapped_column(Time(timezone=False), nullable=False)
    vigencia_desde: Mapped[date] = mapped_column(Date, nullable=False)
    vigencia_hasta: Mapped[date] = mapped_column(Date, nullable=False)
    anulada_en: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    creado_en: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP"),
    )
    actualizado_en: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP"),
    )

    __table_args__ = (
        UniqueConstraint(
            "seguimiento_id", "dia_semana", "hora_local", "vigencia_desde",
            name="uq_seguimiento_horario_version",
        ),
        UniqueConstraint("id", "seguimiento_id", name="uq_horario_id_seguimiento"),
        CheckConstraint("dia_semana BETWEEN 1 AND 7", name="ck_horario_dia_semana"),
        CheckConstraint("vigencia_hasta >= vigencia_desde", name="ck_horario_vigencia"),
        Index(
            "ix_horario_vigente_seguimiento",
            "seguimiento_id", "vigencia_desde", "vigencia_hasta",
            postgresql_where=text("anulada_en IS NULL"),
            sqlite_where=text("anulada_en IS NULL"),
        ),
    )


class AplicacionProgramada(Base):
    __tablename__ = "aplicacion_programada"

    id: Mapped[int] = mapped_column(ID_SEGUIMIENTO, Identity(always=True), primary_key=True)
    seguimiento_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    horario_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    fecha_local: Mapped[date] = mapped_column(Date, nullable=False)
    hora_local: Mapped[time] = mapped_column(Time(timezone=False), nullable=False)
    instante_programado: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    estado: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default=text("'PENDIENTE'"),
    )
    registrado_por_usuario_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("usuario.id", ondelete="SET NULL"),
    )
    registrado_en: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    actualizado_en: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP"),
    )
    version: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("1"),
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["seguimiento_id"],
            ["seguimiento_tratamiento.id"],
            ondelete="RESTRICT",
            name="fk_aplicacion_seguimiento",
        ),
        ForeignKeyConstraint(
            ["horario_id", "seguimiento_id"],
            ["seguimiento_horario.id", "seguimiento_horario.seguimiento_id"],
            ondelete="RESTRICT",
            name="fk_aplicacion_horario_mismo_seguimiento",
        ),
        CheckConstraint(_in_list("estado", ESTADOS_APLICACION), name="ck_aplicacion_estado"),
        CheckConstraint("version >= 1", name="ck_aplicacion_version_positiva"),
        CheckConstraint(
            "(estado IN ('REALIZADA', 'OMITIDA') AND registrado_en IS NOT NULL) "
            "OR (estado IN ('PENDIENTE', 'ANULADA') AND registrado_en IS NULL)",
            name="ck_aplicacion_registro_coherente",
        ),
        Index(
            "uq_aplicacion_programada_no_anulada",
            "seguimiento_id", "fecha_local", "hora_local",
            unique=True,
            postgresql_where=text("estado <> 'ANULADA'"),
            sqlite_where=text("estado <> 'ANULADA'"),
        ),
        Index("ix_aplicacion_seguimiento_fecha_estado", "seguimiento_id", "fecha_local", "estado"),
        Index("ix_aplicacion_estado_instante", "estado", "instante_programado"),
    )
