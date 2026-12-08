"""Coordinación de agenda: advisory transaccional tenant + filas ordenadas.

El advisory local a la base serializa escritores de agenda durante esta primera
versión. Permite determinar el conjunto completo de pacientes antes de bloquear
filas, incluso al avanzar entre candidatos de agendas diferentes. No es un lock
en memoria ni de sesión; PostgreSQL lo libera al commit/rollback. Los bloqueos
de filas siguen médico -> pacientes -> vacantes -> solicitudes -> ofertas.
SQLite solo permite pruebas funcionales: no ofrece esta garantía concurrente.
"""
from sqlalchemy import select, text
from fastapi import HTTPException
from app.modules.gestion_agenda_citas.models.models import Oftalmologo, Cita
from app.modules.gestion_pacientes.models.models import Paciente
from app.modules.gestion_agenda_citas.models.lista_espera import ListaEspera, VacanteCita, OfertaCita
from app.modules.gestion_agenda_citas.repositories.lista_espera import habilitada, sesion_sql, vacantes_abiertas


def coordinar(db, oftalmologo_id, paciente_ids=()):
    if not sesion_sql(db):
        return
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock(736205, 1)"))
    transaction = db.get_transaction()
    held = db.info.get("agenda_locks")
    if held and held[0] is transaction:
        if oftalmologo_id not in held[1] or not set(paciente_ids).issubset(held[2]):
            raise RuntimeError("El conjunto de bloqueos cambió; reintente la operación completa")
        return
    list(db.scalars(select(Oftalmologo).where(Oftalmologo.id == oftalmologo_id).order_by(Oftalmologo.id).with_for_update().execution_options(populate_existing=True)))
    enabled = habilitada(db)
    ids = set(paciente_ids)
    if enabled:
        # También solicitudes terminales con oferta aún pendiente por reparación.
        ids.update(db.scalars(select(ListaEspera.paciente_id).where(ListaEspera.estado == "ACTIVA")))
        ids.update(db.scalars(select(ListaEspera.paciente_id).join(OfertaCita, OfertaCita.lista_espera_id == ListaEspera.id).where(OfertaCita.estado == "PENDIENTE")))
    if ids:
        list(db.scalars(select(Paciente).where(Paciente.id.in_(ids)).order_by(Paciente.id).with_for_update().execution_options(populate_existing=True)))
    if enabled:
        for model in (VacanteCita, ListaEspera, OfertaCita):
            # Advisory común garantiza que no aparecerán filas nuevas de agenda
            # mientras calculamos/bloqueamos este conjunto estable.
            if model is VacanteCita:
                condition = (VacanteCita.oftalmologo_id == oftalmologo_id) & (VacanteCita.estado == "ABIERTA")
            elif model is ListaEspera:
                condition = (ListaEspera.oftalmologo_id == oftalmologo_id) & (ListaEspera.estado == "ACTIVA")
            else:
                condition = (OfertaCita.estado == "PENDIENTE") & OfertaCita.vacante_cita_id.in_(
                    select(VacanteCita.id).where(VacanteCita.oftalmologo_id == oftalmologo_id))
            list(db.scalars(select(model).where(condition).order_by(model.id).with_for_update().execution_options(populate_existing=True)))
    db.info["agenda_locks"] = (transaction, {oftalmologo_id}, ids)


def refrescar(db, row):
    if sesion_sql(db):
        db.refresh(row)
    return row


def solapan(inicio_a, fin_a, inicio_b, fin_b):
    return inicio_a < fin_b and inicio_b < fin_a


def paciente_ocupado(db, paciente_id, fecha, inicio, fin, *, excluir_cita=None, excluir_oferta=None):
    if not sesion_sql(db):
        return False
    stmt = select(Cita).where(Cita.paciente_id == paciente_id, Cita.fecha == fecha,
        Cita.estado != "CANCELADA")
    if excluir_cita is not None:
        stmt = stmt.where(Cita.id != excluir_cita)
    if any(solapan(c.hora_inicio, c.hora_fin, inicio, fin) for c in db.scalars(stmt)):
        return True
    if habilitada(db):
        stmt = select(OfertaCita.id).join(ListaEspera, ListaEspera.id == OfertaCita.lista_espera_id).join(VacanteCita, VacanteCita.id == OfertaCita.vacante_cita_id).where(
            ListaEspera.paciente_id == paciente_id, OfertaCita.estado == "PENDIENTE",
            VacanteCita.fecha == fecha, VacanteCita.hora_inicio < fin, VacanteCita.hora_fin > inicio)
        if excluir_oferta is not None:
            stmt = stmt.where(OfertaCita.id != excluir_oferta)
        return db.scalar(stmt.limit(1)) is not None
    return False


def validar_paciente_libre(db, paciente_id, fecha, inicio, fin, **excluir):
    if paciente_ocupado(db, paciente_id, fecha, inicio, fin, **excluir):
        raise HTTPException(409, "El paciente tiene una cita u oferta incompatible")


def validar_bloqueo(db, medico, fecha, inicio, fin):
    if any(solapan(inicio, fin, v.hora_inicio, v.hora_fin) for v in vacantes_abiertas(db, medico, fecha)):
        raise HTTPException(409, "El bloqueo afecta un horario reservado por lista de espera")


def validar_cobertura(db, medico, horarios):
    for v in vacantes_abiertas(db, medico):
        if not any(h.estado and h.dia_semana == v.fecha.isoweekday() and h.hora_inicio <= v.hora_inicio and v.hora_fin <= h.hora_fin for h in horarios):
            raise HTTPException(409, "La configuración deja una reserva de lista de espera sin cobertura")
