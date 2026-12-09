from decimal import Decimal

import pytest
from pydantic import ValidationError

from app.modules.gestion_historial_clinico.schemas.mediciones import Lote, MedicionEntrada

SNELLEN = {
    "tipo_medicion": "AGUDEZA_VISUAL", "ojo": "OD", "unidad": "SNELLEN",
    "metodo": "CARTILLA_SNELLEN", "condicion_medicion": "SIN_CORRECCION",
    "valor_original": {"snellen": "20/40"}, "distancia_cm": "600",
}
PIO = {
    "tipo_medicion": "PRESION_INTRAOCULAR", "ojo": "OI", "unidad": "mmHg",
    "metodo": "GOLDMANN", "condicion_medicion": "NO_APLICA",
    "valor_original": {"valor": "15.50"}, "valor_numerico": "15.50",
}
REFRACCION = {
    "tipo_medicion": "REFRACCION", "ojo": "OD", "unidad": "D",
    "metodo": "SUBJETIVA", "condicion_medicion": "NO_APLICA",
    "valor_original": {"esfera": "0", "cilindro": "-0.50", "eje": "90"},
    "esfera": "0", "cilindro": "-0.50", "eje": 90, "convencion_cilindro": "NEGATIVO",
}
CUALITATIVA = {
    **SNELLEN, "ojo": "OI", "unidad": "CUALITATIVO", "metodo": "CUALITATIVO",
    "valor_original": {"cualitativo": "CONTAR_DEDOS", "descripcion": "A la distancia registrada"},
    "distancia_cm": "100",
}


def lote(*mediciones, fecha="2026-12-09T10:00:00-04:00"):
    return {"fecha_medicion": fecha, "mediciones": list(mediciones)}


@pytest.mark.parametrize("fraccion,esperada", [("20/20", "0.00000"), ("20/40", "0.30103"), ("6/12", "0.30103")])
def test_logmar(fraccion, esperada):
    m = MedicionEntrada.model_validate({**SNELLEN, "valor_original": {"snellen": fraccion}})
    assert str(m.valores()["valor_numerico"]) == esperada
    assert m.valores()["valor_original"] == {"snellen": fraccion}


@pytest.mark.parametrize("fraccion", ["20/0", "0/20", "20/40+2", "a/b", "-20/40", "20 / 40"])
def test_snellen_mal_formada(fraccion):
    with pytest.raises(ValidationError):
        MedicionEntrada.model_validate({**SNELLEN, "valor_original": {"snellen": fraccion}})


@pytest.mark.parametrize("valor", ["0", "-1", "NaN", "Infinity", "-Infinity", "1.0001", True, {}, None])
def test_pio_invalida(valor):
    with pytest.raises(ValidationError):
        MedicionEntrada.model_validate({**PIO, "valor_numerico": valor, "valor_original": {"valor": str(valor)}})


@pytest.mark.parametrize("modificaciones", [
    {"unidad": "D"}, {"metodo": "RETINOSCOPIA"}, {"condicion_medicion": "CON_CORRECCION"},
    {"ojo": "AO"}, {"paciente_id": 1}, {"visible_paciente": True}, {"formato": "SNELLEN"},
    {"distancia_cm": 10}, {"valor_original": {"valor": "16"}},
])
def test_propiedades_incompatibles(modificaciones):
    with pytest.raises(ValidationError):
        MedicionEntrada.model_validate({**PIO, **modificaciones})


@pytest.mark.parametrize("modificaciones", [
    {"eje": 0}, {"eje": 181}, {"eje": True}, {"convencion_cilindro": "POSITIVO"},
    {"cilindro": "0"}, {"cilindro": None}, {"eje": None},
])
def test_refraccion_invalida(modificaciones):
    with pytest.raises(ValidationError):
        MedicionEntrada.model_validate({**REFRACCION, **modificaciones})


def test_cualitativa_cero_y_ausencia():
    modelo = MedicionEntrada.model_validate(CUALITATIVA)
    assert modelo.valores()["valor_numerico"] is None
    datos = {**REFRACCION, "valor_original": {"esfera": "0"}, "cilindro": None,
             "eje": None, "convencion_cilindro": None}
    refraccion = MedicionEntrada.model_validate(datos)
    assert refraccion.esfera == Decimal(0)
    assert refraccion.cilindro is None
    assert Lote.model_validate(lote(PIO)).mediciones[0].ojo == "OI"


@pytest.mark.parametrize("datos", [lote(), lote(PIO, fecha="2026-12-09T10:00:00"),
                                    lote({**SNELLEN, "valor_numerico": "0"})])
def test_lote_invalido(datos):
    with pytest.raises(ValidationError):
        Lote.model_validate(datos)
