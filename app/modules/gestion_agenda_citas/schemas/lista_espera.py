"""Contratos HTTP de lista de espera; nunca aceptan identidades del cliente."""
from datetime import date, datetime, time, timezone
from typing import Generic, Literal, TypeVar
from pydantic import BaseModel, ConfigDict, Field, model_validator, field_validator
from app.modules.gestion_agenda_citas.schemas.schemas import CitaResponse

EstadoSolicitud = Literal["ACTIVA", "CUMPLIDA", "CANCELADA", "EXPIRADA"]
EstadoOferta = Literal["PENDIENTE", "ACEPTADA", "RECHAZADA", "EXPIRADA", "CANCELADA", "INVALIDADA"]


class SolicitudCrear(BaseModel):
    model_config = ConfigDict(extra="forbid")
    oftalmologo_id: int = Field(gt=0)
    fecha_preferida: date
    hora_inicio_preferida: time
    hora_fin_preferida: time
    motivo: str | None = Field(default=None, max_length=255)

    @model_validator(mode="after")
    def validar_franja(self):
        inicio, fin = self.hora_inicio_preferida, self.hora_fin_preferida
        if any(h.tzinfo is not None or h.second or h.microsecond for h in (inicio, fin)):
            raise ValueError("Use horas locales con precisión de minutos")
        minutos = (fin.hour * 60 + fin.minute) - (inicio.hour * 60 + inicio.minute)
        if minutos < 30:
            raise ValueError("La franja debe ser ordenada y durar al menos 30 minutos")
        return self


class SolicitudRespuesta(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    oftalmologo_id: int
    fecha_preferida: date
    hora_inicio_preferida: time
    hora_fin_preferida: time
    motivo: str | None
    fecha_solicitud: datetime
    fecha_expiracion: datetime
    fecha_actualizacion: datetime
    estado: EstadoSolicitud

    @field_validator("fecha_solicitud", "fecha_expiracion", "fecha_actualizacion")
    @classmethod
    def instantes_utc(cls, value):
        return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


class SolicitudAdministrativa(SolicitudRespuesta):
    paciente_id: int


class OfertaRespuesta(BaseModel):
    id: int
    lista_espera_id: int
    oftalmologo_id: int
    fecha: date
    hora_inicio: time
    hora_fin: time
    fecha_generacion: datetime
    fecha_expiracion: datetime
    fecha_respuesta: datetime | None
    fecha_cierre: datetime | None
    estado: EstadoOferta
    cita_generada_id: int | None


class OfertaAdministrativa(OfertaRespuesta):
    paciente_id: int
    vacante_cita_id: int


T = TypeVar("T")


class Pagina(BaseModel, Generic[T]):
    items: list[T]
    total: int
    page: int
    page_size: int
    total_pages: int
    servidor_ahora: datetime


class SolicitudOperacion(BaseModel):
    solicitud: SolicitudRespuesta
    servidor_ahora: datetime


class OfertaOperacion(BaseModel):
    oferta: OfertaRespuesta
    servidor_ahora: datetime


class AceptacionRespuesta(OfertaOperacion):
    cita: CitaResponse


class IndicadoresRespuesta(BaseModel):
    solicitudes_activas: int
    ofertas_pendientes: int
    ofertas_aceptadas: int
    ofertas_rechazadas: int
    ofertas_expiradas: int
    vacantes_liberadas: int
    servidor_ahora: datetime
