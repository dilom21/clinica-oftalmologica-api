from datetime import date, datetime, time
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.modules.seguimiento_tratamientos import config

EstadoSeguimiento = Literal["ACTIVO", "SUSPENDIDO", "FINALIZADO"]
EstadoDeclaradoAplicacion = Literal["REALIZADA", "OMITIDA"]
EstadoCierreSeguimiento = Literal["SUSPENDIDO", "FINALIZADO"]
AgrupacionAdherencia = Literal["DIA", "SEMANA"]


class HorarioEntrada(BaseModel):
    dia_semana: int = Field(ge=1, le=7, description="ISO: lunes=1, domingo=7")
    hora_local: time

    model_config = ConfigDict(extra="forbid")

    @field_validator("hora_local")
    @classmethod
    def hora_sin_zona(cls, valor: time) -> time:
        if valor.tzinfo is not None and valor.utcoffset() is not None:
            raise ValueError("hora_local debe ser una hora de pared sin zona horaria")
        if valor.second or valor.microsecond:
            raise ValueError("hora_local solo admite precisión de minutos")
        return valor


def _validar_horarios_unicos(horarios: list[HorarioEntrada]) -> list[HorarioEntrada]:
    if not horarios:
        raise ValueError("Debe definirse al menos un horario")
    if len(horarios) > config.MAX_HORARIOS:
        raise ValueError(f"No se permiten más de {config.MAX_HORARIOS} horarios")
    claves = [(item.dia_semana, item.hora_local) for item in horarios]
    if len(claves) != len(set(claves)):
        raise ValueError("No se permiten horarios duplicados para un mismo día")
    return horarios


class SeguimientoCrear(BaseModel):
    detalle_receta_id: int = Field(gt=0)
    fecha_inicio: date
    fecha_fin: date
    zona_horaria: str = Field(
        default=config.ZONA_HORARIA_PREDETERMINADA, min_length=1, max_length=64,
    )
    horarios: list[HorarioEntrada] = Field(min_length=1, max_length=config.MAX_HORARIOS)

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    @model_validator(mode="after")
    def validar_rango_y_horarios(self):
        if self.fecha_fin < self.fecha_inicio:
            raise ValueError("fecha_fin no puede ser anterior a fecha_inicio")
        if (self.fecha_fin - self.fecha_inicio).days + 1 > config.MAX_DURACION_DIAS:
            raise ValueError(
                f"El seguimiento no puede superar {config.MAX_DURACION_DIAS} días calendario"
            )
        _validar_horarios_unicos(self.horarios)
        return self


class HorariosActualizar(BaseModel):
    vigencia_desde: date
    version: int = Field(ge=1)
    horarios: list[HorarioEntrada] = Field(min_length=1, max_length=config.MAX_HORARIOS)

    model_config = ConfigDict(extra="forbid")

    @model_validator(mode="after")
    def validar_horarios(self):
        _validar_horarios_unicos(self.horarios)
        return self


class SeguimientoEstadoActualizar(BaseModel):
    estado: EstadoCierreSeguimiento
    version: int = Field(ge=1)

    model_config = ConfigDict(extra="forbid")


class AplicacionActualizar(BaseModel):
    estado: EstadoDeclaradoAplicacion
    version: int = Field(ge=1)

    model_config = ConfigDict(extra="forbid")


class DetalleRecetaResumen(BaseModel):
    id: int
    receta_id: int
    medicamento: str
    presentacion: str | None
    dosis: str | None
    frecuencia: str | None
    duracion: str | None
    indicaciones: str | None

    model_config = ConfigDict(from_attributes=True)


class RecetaResumen(BaseModel):
    id: int
    consulta_clinica_id: int
    fecha_emision: datetime
    observaciones: str | None
    detalle: DetalleRecetaResumen


class HorarioRespuesta(BaseModel):
    id: int
    dia_semana: int
    hora_local: time
    vigencia_desde: date
    vigencia_hasta: date

    model_config = ConfigDict(from_attributes=True)


class PacienteResumen(BaseModel):
    id: int
    nombres: str
    apellidos: str


class SeguimientoRespuesta(BaseModel):
    id: int
    detalle_receta_id: int
    estado: EstadoSeguimiento
    fecha_inicio: date
    fecha_fin: date
    zona_horaria: str
    version: int
    receta: RecetaResumen
    horarios: list[HorarioRespuesta]
    paciente: PacienteResumen | None = None


class SeguimientoPagina(BaseModel):
    items: list[SeguimientoRespuesta]
    pagina: int
    tamano_pagina: int
    total: int


class SeguimientoElegibleRespuesta(BaseModel):
    detalle: DetalleRecetaResumen
    receta: RecetaResumen
    consulta_clinica_id: int
    paciente: PacienteResumen


class SeguimientoElegiblesPagina(BaseModel):
    items: list[SeguimientoElegibleRespuesta]
    pagina: int
    tamano_pagina: int
    total: int


class AplicacionRespuesta(BaseModel):
    id: int
    seguimiento_id: int
    horario_id: int
    fecha_local: date
    hora_local: time
    instante_programado: datetime
    estado: Literal[
        "PENDIENTE", "REALIZADA", "OMITIDA", "ANULADA", "FUTURA",
        "VENCIDA_SIN_CONFIRMACION",
    ]
    registrado_por_usuario_id: int | None
    registrado_en: datetime | None
    actualizado_en: datetime
    version: int

    model_config = ConfigDict(from_attributes=True)


class AplicacionesPagina(BaseModel):
    items: list[AplicacionRespuesta]
    fecha_desde: date
    fecha_hasta: date
    total: int
    pagina: int = 1
    tamano_pagina: int = 100


class TotalesAdherencia(BaseModel):
    total_aplicaciones: int
    realizadas: int
    omitidas: int
    pendientes: int
    vencidas_sin_confirmacion: int
    anuladas: int
    futuras: int
    total_evaluable: int
    porcentaje: float | None


class PuntoSerieAdherencia(BaseModel):
    periodo_desde: date
    periodo_hasta: date
    totales: TotalesAdherencia


class AdherenciaRespuesta(BaseModel):
    seguimiento_id: int
    fecha_desde: date
    fecha_hasta: date
    zona_horaria: str
    agrupacion: AgrupacionAdherencia
    totales: TotalesAdherencia
    serie: list[PuntoSerieAdherencia]
