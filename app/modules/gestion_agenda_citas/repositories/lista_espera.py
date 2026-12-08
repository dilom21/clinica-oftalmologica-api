"""Lecturas compartidas. No confirma transacciones ni crea tablas al ejecutar."""
from sqlalchemy import select, text
from sqlalchemy.orm import Session
from fastapi import HTTPException
from app.modules.gestion_agenda_citas.models.lista_espera import ListaEspera, VacanteCita, OfertaCita


def sesion_sql(db):
    return issubclass(type(db), Session)


def habilitada(db, *, exigir=False):
    # Durante rollout un tenant antiguo puede seguir agendando: no tiene reservas.
    # Una instalación parcial falla cerrada. Nunca se atrapan errores de conexión.
    if not sesion_sql(db):
        return False
    key = "lista_espera_schema"
    if key not in db.info:
        if db.get_bind().dialect.name == "sqlite":
            cantidad = db.scalar(text("SELECT count(*) FROM sqlite_master WHERE type='table' AND name IN ('lista_espera','vacante_cita','oferta_cita')"))
        else:
            cantidad = sum(db.execute(text("SELECT to_regclass('lista_espera') IS NOT NULL, to_regclass('vacante_cita') IS NOT NULL, to_regclass('oferta_cita') IS NOT NULL")).one())
        if cantidad not in (0, 3):
            raise HTTPException(503, "Instalación incompleta de lista de espera")
        db.info[key] = cantidad == 3
    if exigir and not db.info[key]:
        raise HTTPException(503, "La clínica requiere la migración de lista de espera")
    return db.info[key]


def vacantes_abiertas(db, medico, fecha=None, excluir=None):
    if not habilitada(db):
        return []
    stmt = select(VacanteCita).where(VacanteCita.oftalmologo_id == medico, VacanteCita.estado == "ABIERTA")
    if fecha is not None:
        stmt = stmt.where(VacanteCita.fecha == fecha)
    if excluir is not None:
        stmt = stmt.where(VacanteCita.id != excluir)
    return list(db.scalars(stmt.order_by(VacanteCita.id).execution_options(populate_existing=True)))


def pendientes(db, vacante):
    return db.scalar(select(OfertaCita).where(OfertaCita.vacante_cita_id == vacante, OfertaCita.estado == "PENDIENTE"))
