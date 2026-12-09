import re
from datetime import datetime
from decimal import Decimal, InvalidOperation, localcontext
from typing import Annotated, Generic, Literal, TypeVar
from uuid import UUID

from pydantic import (AwareDatetime, BaseModel, BeforeValidator, ConfigDict, Field,
                      StrictBool, StrictInt, model_validator)

Ojo = Literal["OD", "OI"]
Tipo = Literal["AGUDEZA_VISUAL", "PRESION_INTRAOCULAR", "REFRACCION"]
TipoEvolucion = Literal["AGUDEZA_VISUAL", "PRESION_INTRAOCULAR", "ESFERA", "CILINDRO", "EJE"]
Convencion = Literal["POSITIVO", "NEGATIVO"]
Condicion = Literal["SIN_CORRECCION", "CON_CORRECCION", "NO_APLICA"]
Formato = Literal["SNELLEN", "CUALITATIVO", "DECIMAL"]
Metodo = Literal["CARTILLA_SNELLEN", "CARTILLA_LOGMAR", "CUALITATIVO", "GOLDMANN",
                 "AIRE", "REBOTE", "APLANACION_OTRA", "SUBJETIVA", "AUTOREFRACCION",
                 "RETINOSCOPIA", "DESCONOCIDO"]
METODOS = {
    "AGUDEZA_VISUAL": {"CARTILLA_SNELLEN", "CARTILLA_LOGMAR", "CUALITATIVO", "DESCONOCIDO"},
    "PRESION_INTRAOCULAR": {"GOLDMANN", "AIRE", "REBOTE", "APLANACION_OTRA", "DESCONOCIDO"},
    "REFRACCION": {"SUBJETIVA", "AUTOREFRACCION", "RETINOSCOPIA", "DESCONOCIDO"},
}
Cualitativo = Literal["CONTAR_DEDOS", "MOVIMIENTO_MANOS", "PERCEPCION_LUMINOSA",
                      "SIN_PERCEPCION_LUMINOSA"]


def fecha_explicita(value):
    if isinstance(value, datetime):
        return value
    if not isinstance(value, str) or not re.search(r"(?:Z|[+-][0-9]{2}:[0-9]{2})$", value):
        raise ValueError("Indique una fecha ISO 8601 con zona horaria")
    return value


FechaClinica = Annotated[AwareDatetime, BeforeValidator(fecha_explicita)]


def decimal_exacto(value):
    if isinstance(value, bool) or not isinstance(value, (str, int, Decimal, float)):
        raise ValueError("Se requiere un decimal finito")
    try:
        parsed = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError("Decimal inválido") from exc
    if not parsed.is_finite():
        raise ValueError("Se requiere un decimal finito")
    return parsed


DecimalClinico = Annotated[Decimal, BeforeValidator(decimal_exacto), Field(max_digits=8, decimal_places=3)]
Distancia = Annotated[Decimal, BeforeValidator(decimal_exacto), Field(gt=0, max_digits=8, decimal_places=2)]
Motivo = Annotated[str, Field(min_length=1, max_length=1000)]
Nota = Annotated[str, Field(max_length=4000)]


class Entrada(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Original(Entrada):
    snellen: str | None = Field(None, max_length=24)
    cualitativo: Cualitativo | None = None
    descripcion: str | None = Field(None, min_length=1, max_length=255)
    valor: str | None = Field(None, max_length=32)
    esfera: str | None = Field(None, max_length=32)
    cilindro: str | None = Field(None, max_length=32)
    eje: str | None = Field(None, max_length=4)


class MedicionEntrada(Entrada):
    tipo_medicion: Tipo
    ojo: Ojo
    valor_original: Original
    unidad: Literal["SNELLEN", "CUALITATIVO", "mmHg", "D"]
    formato: Formato | None = None
    metodo: Metodo
    condicion_medicion: Condicion
    distancia_cm: Distancia | None = None
    valor_numerico: DecimalClinico | None = None
    esfera: DecimalClinico | None = None
    cilindro: DecimalClinico | None = None
    eje: Annotated[StrictInt, Field(ge=1, le=180)] | None = None
    convencion_cilindro: Convencion | None = None
    observaciones_profesionales: Nota | None = None
    observaciones_paciente: Nota | None = None

    @model_validator(mode="after")
    def validar_componentes(self):
        tipo = self.tipo_medicion
        original = self.valor_original.model_dump(exclude_none=True)
        if self.metodo not in METODOS[tipo]:
            raise ValueError("Método incompatible con el tipo de medición")
        refraccion = (self.esfera, self.cilindro, self.eje, self.convencion_cilindro)
        if tipo != "REFRACCION" and any(value is not None for value in refraccion):
            raise ValueError("Los campos de refracción requieren tipo REFRACCION")
        if tipo == "AGUDEZA_VISUAL":
            self.validar_agudeza(original)
        else:
            if self.condicion_medicion != "NO_APLICA" or self.distancia_cm is not None:
                raise ValueError("La condición de corrección y distancia solo aplican a agudeza")
            if tipo == "PRESION_INTRAOCULAR":
                if (self.unidad != "mmHg" or self.valor_numerico is None or self.valor_numerico <= 0
                        or set(original) != {"valor"}
                        or decimal_exacto(original["valor"]) != self.valor_numerico):
                    raise ValueError("La presión requiere un decimal positivo en mmHg y su original")
            else:
                self.validar_refraccion(original)
        esperado = self.unidad if tipo == "AGUDEZA_VISUAL" else "DECIMAL"
        if self.formato not in (None, esperado):
            raise ValueError("Formato incompatible")
        self.formato = esperado
        return self

    def validar_agudeza(self, original):
        if self.valor_numerico is not None or self.condicion_medicion == "NO_APLICA":
            raise ValueError("Indique la corrección; el servidor deriva logMAR")
        if self.unidad == "SNELLEN":
            if (set(original) != {"snellen"} or self.metodo == "CUALITATIVO"
                    or not re.fullmatch(r"[1-9][0-9]{0,7}/[1-9][0-9]{0,7}", original["snellen"])):
                raise ValueError("Snellen requiere una fracción positiva, por ejemplo 20/40")
        elif (self.unidad != "CUALITATIVO" or "cualitativo" not in original
              or set(original) - {"cualitativo", "descripcion"} or self.metodo != "CUALITATIVO"):
            raise ValueError("Resultado cualitativo incompatible")

    def validar_refraccion(self, original):
        if self.unidad != "D" or self.valor_numerico is not None or (self.esfera is None and self.cilindro is None):
            raise ValueError("Refracción requiere esfera y/o cilindro en dioptrías")
        componentes = {"esfera": self.esfera, "cilindro": self.cilindro, "eje": self.eje}
        presentes = {name for name, value in componentes.items() if value is not None}
        if set(original) != presentes or any(
            decimal_exacto(original[name]) != componentes[name] for name in presentes
        ):
            raise ValueError("Los componentes originales deben coincidir con los valores")
        if self.cilindro in (None, Decimal(0)):
            if self.eje is not None:
                raise ValueError("El eje exige cilindro distinto de cero")
        elif self.eje is None or self.convencion_cilindro is None:
            raise ValueError("Cilindro distinto de cero exige eje y convención")
        if ((self.cilindro or 0) < 0 and self.convencion_cilindro != "NEGATIVO"
                or (self.cilindro or 0) > 0 and self.convencion_cilindro != "POSITIVO"):
            raise ValueError("Signo de cilindro incompatible con la convención")

    def valores(self):
        datos = self.model_dump(exclude_none=False)
        datos["valor_original"] = self.valor_original.model_dump(exclude_none=True)
        if self.unidad == "SNELLEN":
            n, d = map(Decimal, self.valor_original.snellen.split("/"))
            with localcontext() as ctx:
                ctx.prec = 40
                datos["valor_numerico"] = (d / n).log10().quantize(Decimal("0.00001"))
        return datos


class Lote(Entrada):
    fecha_medicion: FechaClinica
    mediciones: list[MedicionEntrada] = Field(min_length=1, max_length=30)


class Correccion(Entrada):
    revision_esperada: Annotated[StrictInt, Field(gt=0, le=2147483647)]
    motivo: Motivo
    nueva_medicion: MedicionEntrada


class Visibilidad(Entrada):
    revision_esperada: Annotated[StrictInt, Field(gt=0, le=2147483647)]
    motivo: Motivo
    visible_paciente: StrictBool


class Filtros(Entrada):
    ojo: Ojo | None = None
    metodo: Metodo | None = None
    condicion: Condicion | None = None
    formato: Formato | None = None
    distancia_cm: Distancia | None = None
    convencion: Convencion | None = None
    desde: FechaClinica | None = None
    hasta: FechaClinica | None = None

    @model_validator(mode="after")
    def rango(self):
        if self.desde and self.hasta and self.desde > self.hasta:
            raise ValueError("desde debe preceder hasta")
        return self


class Pagina(Filtros):
    tipo: Tipo | None = None
    page: int = Field(1, ge=1, le=100000)
    page_size: int = Field(20, ge=1, le=100)


class PaginaConsulta(Pagina):
    incluir_versiones: bool = False


class EvolucionFiltro(Filtros):
    tipo: TipoEvolucion


class MedicionPaciente(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    consulta_clinica_id: int
    tipo_medicion: Tipo
    ojo: Ojo
    fecha_medicion: datetime
    valor_original: Original
    valor_numerico: Decimal | None
    unidad: str
    formato: Formato
    metodo: Metodo
    condicion_medicion: Condicion
    distancia_cm: Decimal | None
    esfera: Decimal | None
    cilindro: Decimal | None
    eje: int | None
    convencion_cilindro: Convencion | None
    observaciones_paciente: str | None


class MedicionProfesional(MedicionPaciente):
    examen_id: int
    observaciones_profesionales: str | None
    registrado_por: int
    visible_paciente: bool
    autorizado_por: int | None
    fecha_autorizacion: datetime | None
    estado: str
    serie_version_id: UUID
    numero_version: int
    corrige_a_id: int | None
    motivo_correccion: str | None
    revision: int
    fecha_creacion: datetime
    fecha_actualizacion: datetime


T = TypeVar("T")


class Listado(BaseModel, Generic[T]):
    items: list[T]
    total: int
    page: int
    page_size: int


class OperacionRespuesta(BaseModel):
    operacion_id: UUID
    consulta_clinica_id: int
    examen_id: int
    mediciones: list[MedicionProfesional]


class VisibilidadRespuesta(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    visible_paciente: bool
    autorizado_por: int | None
    fecha_autorizacion: datetime | None
    revision: int


class ContextoSerie(BaseModel):
    metodo: Metodo
    condicion: Condicion
    formato: Formato
    distancia_cm: Decimal | None
    convencion: Convencion | None
    escala_snellen: int | None


class Punto(BaseModel):
    medicion_id: int
    consulta_clinica_id: int
    fecha: datetime
    valor_original: Original
    valor_grafica: Decimal


class Serie(BaseModel):
    ojo: Ojo
    tipo: TipoEvolucion
    unidad_grafica: str
    contexto: ContextoSerie
    puntos: list[Punto]
    ultimo_id: int
    anterior_id: int | None
    ultimo: Punto
    anterior: Punto | None


class NoGraficable(BaseModel):
    medicion: MedicionPaciente
    motivo: str


class Evolucion(BaseModel):
    tipo: TipoEvolucion
    series: list[Serie]
    registros_no_graficables: list[NoGraficable]
    truncado: bool
    limite: int
