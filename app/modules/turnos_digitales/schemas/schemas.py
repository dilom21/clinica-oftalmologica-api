from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


EstadoTurno = Literal[
    "PENDIENTE_CHECKIN",
    "EN_ESPERA",
    "LLAMADO",
    "EN_ATENCION",
    "ATENDIDO",
    "CANCELADO",
]


class CheckInRequest(BaseModel):
    qr_payload: str = Field(min_length=20, max_length=256, repr=False)


class TurnoQrRespuesta(BaseModel):
    cita_id: int
    qr_payload: str = Field(repr=False)
    expira_en: datetime
    estado: EstadoTurno


class CheckInResponse(BaseModel):
    id: int
    cita_id: int
    oftalmologo_id: int
    numero: int
    estado: EstadoTurno
    fecha: date
    llegada_at: datetime
    pacientes_delante: int
    paciente_nombre: str


class TurnoMioRespuesta(BaseModel):
    id: int
    cita_id: int
    oftalmologo_id: int
    oftalmologo_nombre: str
    numero: int | None
    estado: EstadoTurno
    fecha: date
    llegada_at: datetime | None
    pacientes_delante: int


class TurnoFilaRespuesta(BaseModel):
    id: int
    cita_id: int
    numero: int | None
    estado: EstadoTurno
    fecha: date
    hora_cita: str
    oftalmologo_id: int
    oftalmologo_nombre: str
    paciente_nombre: str
    llegada_at: datetime | None
    llamado_at: datetime | None
    inicio_at: datetime | None

    model_config = ConfigDict(from_attributes=True)


class LlamarSiguienteRequest(BaseModel):
    fecha: date
    oftalmologo_id: int = Field(gt=0)


class LlamarSiguienteResponse(BaseModel):
    turno: TurnoFilaRespuesta | None


class PantallaTurnoRespuesta(BaseModel):
    fecha: date
    oftalmologo_id: int
    oftalmologo_nombre: str
    numero: int
    estado: Literal["LLAMADO", "EN_ATENCION"]
    llamado_at: datetime
