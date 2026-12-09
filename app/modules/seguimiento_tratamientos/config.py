"""Límites técnicos centralizados del seguimiento de tratamientos."""

from __future__ import annotations

import os

from app.core.config import APP_TIMEZONE


def _entero_config(nombre: str, defecto: int, minimo: int, maximo: int) -> int:
    valor = os.getenv(nombre)
    if valor is None or not valor.strip():
        return defecto
    try:
        resultado = int(valor)
    except ValueError as exc:
        raise RuntimeError(f"{nombre} debe ser un entero") from exc
    if not minimo <= resultado <= maximo:
        raise RuntimeError(f"{nombre} fuera del rango permitido")
    return resultado


MAX_DURACION_DIAS = _entero_config(
    "SEGUIMIENTO_MAX_DURACION_DIAS", 90, 1, 90,
)
GRACIA_VENCIMIENTO_MINUTOS = _entero_config(
    "SEGUIMIENTO_GRACIA_VENCIMIENTO_MINUTOS", 60, 0, 1440,
)
PLAZO_REGISTRO_HORAS = _entero_config(
    "SEGUIMIENTO_PLAZO_REGISTRO_HORAS", 48, 1, 168,
)
MAX_RETRASO_RECORDATORIO_MINUTOS = _entero_config(
    "SEGUIMIENTO_MAX_RETRASO_RECORDATORIO_MINUTOS", 5, 1, 60,
)
MAX_RANGO_CONSULTA_DIAS = _entero_config(
    "SEGUIMIENTO_MAX_RANGO_CONSULTA_DIAS", 366, 1, 366,
)
MAX_HORARIOS = 168  # máximo técnico: 24 horarios en cada uno de 7 días
MAX_PAGINA = 100
ZONA_HORARIA_PREDETERMINADA = APP_TIMEZONE or "America/La_Paz"
