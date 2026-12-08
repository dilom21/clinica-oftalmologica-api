"""Lista de espera: tablas privadas de cada base tenant, sin borrado histórico."""
from datetime import date, datetime, time

from sqlalchemy import BigInteger, CheckConstraint, Date, DateTime, ForeignKey, Identity, Index, Integer, String, Time, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base

ID = BigInteger().with_variant(Integer, "sqlite")
ESTADOS_SOLICITUD = ("ACTIVA", "CUMPLIDA", "CANCELADA", "EXPIRADA")
ESTADOS_VACANTE = ("ABIERTA", "ASIGNADA", "LIBERADA", "INVALIDADA")
ESTADOS_OFERTA = ("PENDIENTE", "ACEPTADA", "RECHAZADA", "EXPIRADA", "CANCELADA", "INVALIDADA")


class ListaEspera(Base):
    __tablename__ = "lista_espera"
    id: Mapped[int] = mapped_column(ID, Identity(always=True), primary_key=True)
    paciente_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("paciente.id", ondelete="RESTRICT"), nullable=False)
    oftalmologo_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("oftalmologo.id", ondelete="RESTRICT"), nullable=False)
    fecha_preferida: Mapped[date] = mapped_column(Date, nullable=False)
    hora_inicio_preferida: Mapped[time] = mapped_column(Time, nullable=False)
    hora_fin_preferida: Mapped[time] = mapped_column(Time, nullable=False)
    motivo: Mapped[str | None] = mapped_column(String(255))
    fecha_solicitud: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    fecha_expiracion: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    fecha_actualizacion: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    estado: Mapped[str] = mapped_column(String(20), nullable=False, default="ACTIVA")
    __table_args__ = (
        CheckConstraint("estado IN ('ACTIVA','CUMPLIDA','CANCELADA','EXPIRADA')", name="ck_lista_espera_estado"),
        CheckConstraint("hora_inicio_preferida < hora_fin_preferida", name="ck_lista_espera_horas"),
        CheckConstraint("hora_fin_preferida - hora_inicio_preferida >= interval '30 minutes'", name="ck_lista_espera_duracion").ddl_if(dialect="postgresql"),
        CheckConstraint("extract(second from hora_inicio_preferida) = 0 AND extract(second from hora_fin_preferida) = 0", name="ck_lista_espera_precision").ddl_if(dialect="postgresql"),
        CheckConstraint("fecha_expiracion > fecha_solicitud", name="ck_lista_espera_expiracion"),
        Index("uq_lista_espera_activa", "paciente_id", "oftalmologo_id", "fecha_preferida", unique=True,
              postgresql_where=text("estado = 'ACTIVA'"), sqlite_where=text("estado = 'ACTIVA'")),
        Index("ix_lista_espera_fifo", "oftalmologo_id", "fecha_preferida", "fecha_solicitud", "id", postgresql_where=text("estado = 'ACTIVA'"), sqlite_where=text("estado = 'ACTIVA'")),
        Index("ix_lista_espera_paciente", "paciente_id", "fecha_solicitud", "id"),
    )


class VacanteCita(Base):
    __tablename__ = "vacante_cita"
    id: Mapped[int] = mapped_column(ID, Identity(always=True), primary_key=True)
    cita_evento_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("cita_evento.id", ondelete="RESTRICT"), nullable=False, unique=True)
    oftalmologo_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("oftalmologo.id", ondelete="RESTRICT"), nullable=False)
    fecha: Mapped[date] = mapped_column(Date, nullable=False)
    hora_inicio: Mapped[time] = mapped_column(Time, nullable=False)
    hora_fin: Mapped[time] = mapped_column(Time, nullable=False)
    fecha_creacion: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    fecha_cierre: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    estado: Mapped[str] = mapped_column(String(20), nullable=False, default="ABIERTA")
    __table_args__ = (
        CheckConstraint("estado IN ('ABIERTA','ASIGNADA','LIBERADA','INVALIDADA')", name="ck_vacante_cita_estado"),
        CheckConstraint("hora_inicio < hora_fin", name="ck_vacante_cita_horas"),
        CheckConstraint("hora_fin - hora_inicio = interval '30 minutes'", name="ck_vacante_cita_duracion").ddl_if(dialect="postgresql"),
        CheckConstraint("extract(second from hora_inicio) = 0 AND extract(second from hora_fin) = 0", name="ck_vacante_cita_precision").ddl_if(dialect="postgresql"),
        CheckConstraint("(estado = 'ABIERTA' AND fecha_cierre IS NULL) OR (estado <> 'ABIERTA' AND fecha_cierre IS NOT NULL)", name="ck_vacante_cita_cierre"),
        Index("uq_vacante_cita_abierta", "oftalmologo_id", "fecha", "hora_inicio", unique=True,
              postgresql_where=text("estado = 'ABIERTA'"), sqlite_where=text("estado = 'ABIERTA'")),
        Index("ix_vacante_cita_agenda", "oftalmologo_id", "fecha", "estado"),
    )


class OfertaCita(Base):
    __tablename__ = "oferta_cita"
    id: Mapped[int] = mapped_column(ID, Identity(always=True), primary_key=True)
    lista_espera_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("lista_espera.id", ondelete="RESTRICT"), nullable=False)
    vacante_cita_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("vacante_cita.id", ondelete="RESTRICT"), nullable=False)
    fecha_generacion: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    fecha_expiracion: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    fecha_respuesta: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    fecha_cierre: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    estado: Mapped[str] = mapped_column(String(20), nullable=False, default="PENDIENTE")
    cita_generada_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("cita.id", ondelete="RESTRICT"), unique=True)
    __table_args__ = (
        CheckConstraint("estado IN ('PENDIENTE','ACEPTADA','RECHAZADA','EXPIRADA','CANCELADA','INVALIDADA')", name="ck_oferta_cita_estado"),
        CheckConstraint("fecha_expiracion > fecha_generacion", name="ck_oferta_cita_expiracion"),
        CheckConstraint("(estado = 'PENDIENTE' AND fecha_cierre IS NULL) OR (estado <> 'PENDIENTE' AND fecha_cierre IS NOT NULL)", name="ck_oferta_cita_cierre"),
        CheckConstraint("(estado = 'ACEPTADA' AND cita_generada_id IS NOT NULL AND fecha_respuesta IS NOT NULL) OR (estado <> 'ACEPTADA' AND cita_generada_id IS NULL)", name="ck_oferta_cita_aceptacion"),
        CheckConstraint("estado <> 'RECHAZADA' OR fecha_respuesta IS NOT NULL", name="ck_oferta_cita_respuesta"),
        UniqueConstraint("vacante_cita_id", "lista_espera_id", name="uq_oferta_cita_intento"),
        Index("uq_oferta_cita_vacante_pendiente", "vacante_cita_id", unique=True, postgresql_where=text("estado = 'PENDIENTE'"), sqlite_where=text("estado = 'PENDIENTE'")),
        Index("uq_oferta_cita_solicitud_pendiente", "lista_espera_id", unique=True, postgresql_where=text("estado = 'PENDIENTE'"), sqlite_where=text("estado = 'PENDIENTE'")),
        Index("ix_oferta_cita_expiracion", "fecha_expiracion", "id", postgresql_where=text("estado = 'PENDIENTE'"), sqlite_where=text("estado = 'PENDIENTE'")),
        Index("ix_oferta_cita_solicitud", "lista_espera_id", "fecha_generacion", "id"),
    )
