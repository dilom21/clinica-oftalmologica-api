"""Lista de espera durable. Cada operación pública confirma una sola vez."""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from functools import wraps
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.core import config
from app.core.dependencies import nombre_rol_actual
from app.modules.gestion_agenda_citas.models.lista_espera import ListaEspera, VacanteCita, OfertaCita
from app.modules.gestion_agenda_citas.models.models import Cita, Oftalmologo
from app.modules.gestion_agenda_citas.repositories import lista_espera as repo
from app.modules.gestion_agenda_citas.repositories import repository as agenda_repo
from app.modules.gestion_agenda_citas.schemas.lista_espera import OfertaRespuesta
from app.modules.gestion_agenda_citas.services import reservas
from app.modules.gestion_agenda_citas.services import lista_espera_notificaciones as notificaciones
from app.modules.gestion_pacientes.models.models import Paciente
from app.modules.gestion_usuarios_seguridad.models.models import Usuario
from app.modules.gestion_usuarios_seguridad.repositories.repository import registrar_bitacora


def ahora():
    return datetime.now(timezone.utc)


def utc(value):
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def instante(fecha, hora):
    return datetime.combine(fecha, hora, ZoneInfo(config.APP_TIMEZONE)).astimezone(timezone.utc)


@dataclass
class ConflictoPersistido:
    mensaje: str


def atomica(fn):
    @wraps(fn)
    def ejecutar(db, *args, **kwargs):
        try:
            resultado = fn(db, *args, **kwargs)
            db.commit()
        except IntegrityError as exc:
            db.rollback()
            raise HTTPException(409, "La operación coincide con otra solicitud concurrente; consulte el estado actual") from exc
        except Exception:
            db.rollback()
            raise
        # El vencimiento y el avance son cambios válidos aunque el cliente
        # reciba 409. Esta excepción se emite DESPUÉS del commit.
        if isinstance(resultado, ConflictoPersistido):
            raise HTTPException(409, resultado.mensaje)
        return resultado
    return ejecutar


def auditar(db, accion, entidad, ident, usuario=None):
    registrar_bitacora(db=db, usuario_id=getattr(usuario, "id", None), accion=accion,
        entidad_afectada=entidad, id_registro_afectado=ident, descripcion=accion.replace("_", " "))


def paciente_actual(db, usuario):
    paciente = db.scalar(select(Paciente).where(Paciente.usuario_id == usuario.id))
    if paciente is None or not paciente.estado:
        raise HTTPException(403, "Se requiere un perfil de paciente activo")
    return paciente


def validar_medico(db, ident):
    medico = db.get(Oftalmologo, ident)
    if medico is None or not medico.estado:
        raise HTTPException(404, "Oftalmólogo no encontrado o inactivo")
    return medico


def intervalo_libre(db, vacante, *, excluir_propia=True):
    if not agenda_repo.verificar_disponibilidad_horario(db, oftalmologo_id=vacante.oftalmologo_id,
            fecha=vacante.fecha, hora_inicio=vacante.hora_inicio, hora_fin=vacante.hora_fin):
        return False
    return not any(reservas.solapan(v.hora_inicio, v.hora_fin, vacante.hora_inicio, vacante.hora_fin)
        for v in repo.vacantes_abiertas(db, vacante.oftalmologo_id, vacante.fecha,
            excluir=vacante.id if excluir_propia else None))


def cerrar_oferta(db, oferta, estado, reloj, *, respuesta=False):
    oferta.estado = estado
    oferta.fecha_cierre = reloj
    if respuesta:
        oferta.fecha_respuesta = reloj
    notificaciones.cancelar_entregas(db, oferta, reloj)
    db.flush()
    auditar(db, "OFERTA_" + estado, "oferta_cita", oferta.id)


def cerrar_vacante(db, vacante, estado, reloj):
    vacante.estado, vacante.fecha_cierre = estado, reloj
    db.flush()
    auditar(db, "VACANTE_" + estado, "vacante_cita", vacante.id)


def expirar_solicitudes(db, medico, reloj):
    rows = db.scalars(select(ListaEspera).where(ListaEspera.oftalmologo_id == medico,
        ListaEspera.estado == "ACTIVA", ListaEspera.fecha_expiracion <= reloj))
    for solicitud in rows:
        solicitud.estado, solicitud.fecha_actualizacion = "EXPIRADA", reloj
        for oferta in db.scalars(select(OfertaCita).where(OfertaCita.lista_espera_id == solicitud.id, OfertaCita.estado == "PENDIENTE")):
            cerrar_oferta(db, oferta, "EXPIRADA", reloj)
        auditar(db, "EXPIRAR_SOLICITUD_ESPERA", "lista_espera", solicitud.id)
    db.flush()


def avanzar(db, vacante, reloj=None):
    """Requiere coordinar() previo; no adquiere pacientes nuevos ni hace commit."""
    reloj = reloj or ahora()
    if vacante.estado != "ABIERTA":
        return
    pendiente = repo.pendientes(db, vacante.id)
    medico = db.get(Oftalmologo, vacante.oftalmologo_id)
    valido = bool(medico and medico.estado and instante(vacante.fecha, vacante.hora_inicio) > reloj and intervalo_libre(db, vacante))
    if not valido:
        if pendiente:
            cerrar_oferta(db, pendiente, "INVALIDADA", reloj)
        cerrar_vacante(db, vacante, "INVALIDADA", reloj)
        return
    if pendiente:
        solicitud = db.get(ListaEspera, pendiente.lista_espera_id)
        paciente = db.get(Paciente, solicitud.paciente_id)
        usuario = db.get(Usuario, paciente.usuario_id) if paciente and paciente.usuario_id else None
        if utc(pendiente.fecha_expiracion) <= reloj:
            cerrar_oferta(db, pendiente, "EXPIRADA", reloj)
        elif solicitud.estado != "ACTIVA" or utc(solicitud.fecha_expiracion) <= reloj:
            cerrar_oferta(db, pendiente, "CANCELADA" if solicitud.estado == "CANCELADA" else "EXPIRADA", reloj)
        elif not paciente or not paciente.estado or not usuario or not usuario.estado or reservas.paciente_ocupado(
                db, paciente.id, vacante.fecha, vacante.hora_inicio, vacante.hora_fin, excluir_oferta=pendiente.id):
            cerrar_oferta(db, pendiente, "INVALIDADA", reloj)
        else:
            return
    intentadas = select(OfertaCita.lista_espera_id).where(OfertaCita.vacante_cita_id == vacante.id)
    candidatos = db.scalars(select(ListaEspera).where(
        ListaEspera.oftalmologo_id == vacante.oftalmologo_id, ListaEspera.fecha_preferida == vacante.fecha,
        ListaEspera.estado == "ACTIVA", ListaEspera.fecha_expiracion > reloj,
        ListaEspera.hora_inicio_preferida <= vacante.hora_inicio, ListaEspera.hora_fin_preferida >= vacante.hora_fin,
        ListaEspera.id.not_in(intentadas)).order_by(ListaEspera.fecha_solicitud, ListaEspera.id))
    for solicitud in candidatos:
        paciente = db.get(Paciente, solicitud.paciente_id)
        usuario = db.get(Usuario, paciente.usuario_id) if paciente and paciente.usuario_id else None
        if not paciente or not paciente.estado or not usuario or not usuario.estado:
            continue
        if db.scalar(select(OfertaCita.id).where(OfertaCita.lista_espera_id == solicitud.id, OfertaCita.estado == "PENDIENTE")):
            continue
        if reservas.paciente_ocupado(db, paciente.id, vacante.fecha, vacante.hora_inicio, vacante.hora_fin):
            continue
        vence = min(reloj + timedelta(minutes=config.LISTA_ESPERA_OFERTA_MINUTOS), instante(vacante.fecha, vacante.hora_inicio))
        if vence - reloj < timedelta(minutes=1):
            break
        oferta = OfertaCita(lista_espera_id=solicitud.id, vacante_cita_id=vacante.id,
            fecha_generacion=reloj, fecha_expiracion=vence, estado="PENDIENTE")
        db.add(oferta)
        db.flush()
        notificaciones.notificar(db, oferta, usuario.id)
        auditar(db, "GENERAR_OFERTA_CITA", "oferta_cita", oferta.id)
        return oferta
    cerrar_vacante(db, vacante, "LIBERADA", reloj)


def registrar_liberacion(db, cita, evento, fecha, inicio, fin, *, ocupaba=True):
    """Puerto de CU10, en la misma transacción. Eventos repetidos no duplican."""
    if not repo.habilitada(db) or not ocupaba or instante(fecha, inicio) <= ahora():
        return None
    if (datetime.combine(fecha, fin) - datetime.combine(fecha, inicio)) != timedelta(minutes=30):
        return None
    anterior = db.scalar(select(VacanteCita).where(VacanteCita.cita_evento_id == evento.id))
    if anterior:
        return anterior
    vacante = VacanteCita(cita_evento_id=evento.id, oftalmologo_id=cita.oftalmologo_id, fecha=fecha,
        hora_inicio=inicio, hora_fin=fin, fecha_creacion=ahora(), estado="ABIERTA")
    # No crear una vacante si el intervalo anterior sigue parcialmente ocupado.
    if not intervalo_libre(db, vacante):
        return None
    db.add(vacante)
    db.flush()
    auditar(db, "CREAR_VACANTE_CITA", "vacante_cita", vacante.id)
    expirar_solicitudes(db, vacante.oftalmologo_id, ahora())
    avanzar(db, vacante)
    return vacante


@atomica
def registrar_solicitud(db, datos, usuario):
    repo.habilitada(db, exigir=True)
    paciente = paciente_actual(db, usuario)
    reservas.coordinar(db, datos.oftalmologo_id, [paciente.id])
    paciente = reservas.refrescar(db, paciente)
    if not paciente.estado:
        raise HTTPException(403, "Paciente inactivo")
    validar_medico(db, datos.oftalmologo_id)
    reloj = ahora()
    local = reloj.astimezone(ZoneInfo(config.APP_TIMEZONE))
    if not local.date() <= datos.fecha_preferida <= local.date() + timedelta(days=config.LISTA_ESPERA_HORIZONTE_DIAS):
        raise HTTPException(400, "Fecha fuera del horizonte permitido")
    if instante(datos.fecha_preferida, datos.hora_inicio_preferida) <= reloj:
        raise HTTPException(400, "La franja debe comenzar en el futuro")
    expirar_solicitudes(db, datos.oftalmologo_id, reloj)
    duplicada = db.scalar(select(ListaEspera).where(ListaEspera.paciente_id == paciente.id,
        ListaEspera.oftalmologo_id == datos.oftalmologo_id, ListaEspera.fecha_preferida == datos.fecha_preferida,
        ListaEspera.estado == "ACTIVA"))
    if duplicada:
        return ConflictoPersistido(f"Ya existe la solicitud activa {duplicada.id} para ese médico y fecha")
    from app.modules.gestion_agenda_citas.services.service import consultar_disponibilidad
    disponibilidad = consultar_disponibilidad(db, datos.oftalmologo_id, datos.fecha_preferida)
    if any(datos.hora_inicio_preferida <= i.hora_inicio and i.hora_fin <= datos.hora_fin_preferida for i in disponibilidad.intervalos_disponibles):
        return ConflictoPersistido("Hay un horario compatible disponible; utilice el agendamiento convencional")
    solicitud = ListaEspera(**datos.model_dump(), paciente_id=paciente.id, estado="ACTIVA", fecha_solicitud=reloj,
        fecha_actualizacion=reloj, fecha_expiracion=instante(datos.fecha_preferida, datos.hora_fin_preferida))
    db.add(solicitud)
    db.flush()
    auditar(db, "CREAR_SOLICITUD_ESPERA", "lista_espera", solicitud.id, usuario)
    return solicitud


def solicitud_autorizada(db, ident, usuario, *, administrar=False):
    repo.habilitada(db, exigir=True)
    row = db.get(ListaEspera, ident)
    if row is None or (not administrar and row.paciente_id != paciente_actual(db, usuario).id):
        raise HTTPException(404, "Solicitud no encontrada")
    return row


def oferta_propia(db, ident, usuario):
    repo.habilitada(db, exigir=True)
    row = db.get(OfertaCita, ident)
    if row is None:
        raise HTTPException(404, "Oferta no encontrada")
    solicitud_autorizada(db, row.lista_espera_id, usuario)
    return row


@atomica
def cancelar_solicitud(db, ident, usuario, *, administrar=False):
    row = solicitud_autorizada(db, ident, usuario, administrar=administrar)
    reservas.coordinar(db, row.oftalmologo_id, [row.paciente_id])
    reservas.refrescar(db, row)
    if row.estado == "CANCELADA":
        return row
    if row.estado != "ACTIVA":
        raise HTTPException(409, "La solicitud ya finalizó")
    reloj = ahora()
    row.estado, row.fecha_actualizacion = "CANCELADA", reloj
    ofertas = list(db.scalars(select(OfertaCita).where(OfertaCita.lista_espera_id == row.id, OfertaCita.estado == "PENDIENTE")))
    for oferta in ofertas:
        cerrar_oferta(db, oferta, "CANCELADA", reloj)
        avanzar(db, db.get(VacanteCita, oferta.vacante_cita_id), reloj)
    auditar(db, "CANCELAR_SOLICITUD_ESPERA", "lista_espera", row.id, usuario)
    return row


@atomica
def responder_oferta(db, ident, usuario, *, aceptar):
    oferta = oferta_propia(db, ident, usuario)
    solicitud = db.get(ListaEspera, oferta.lista_espera_id)
    reservas.coordinar(db, solicitud.oftalmologo_id, [solicitud.paciente_id])
    reservas.refrescar(db, oferta)
    reservas.refrescar(db, solicitud)
    if oferta.estado == "ACEPTADA" and aceptar:
        return oferta, db.get(Cita, oferta.cita_generada_id)
    if oferta.estado == "RECHAZADA" and not aceptar:
        return oferta, None
    if oferta.estado != "PENDIENTE":
        raise HTTPException(409, "La oferta ya no está pendiente")
    vacante = db.get(VacanteCita, oferta.vacante_cita_id)
    reloj = ahora()  # siempre después de esperar los bloqueos
    expirar_solicitudes(db, solicitud.oftalmologo_id, reloj)
    avanzar(db, vacante, reloj)
    if oferta.estado != "PENDIENTE":
        return ConflictoPersistido("La oferta venció o dejó de estar disponible")
    if not aceptar:
        cerrar_oferta(db, oferta, "RECHAZADA", reloj, respuesta=True)
        auditar(db, "RECHAZAR_OFERTA_CITA", "oferta_cita", oferta.id, usuario)
        avanzar(db, vacante, reloj)
        return oferta, None
    validar_medico(db, vacante.oftalmologo_id)
    paciente_actual(db, usuario)
    reservas.validar_paciente_libre(db, solicitud.paciente_id, vacante.fecha, vacante.hora_inicio, vacante.hora_fin, excluir_oferta=oferta.id)
    from app.modules.gestion_agenda_citas.services.citas import registrar_cita_interna
    datos = SimpleNamespace(paciente_id=solicitud.paciente_id, oftalmologo_id=vacante.oftalmologo_id,
        fecha=vacante.fecha, hora_inicio=vacante.hora_inicio, motivo=solicitud.motivo, observaciones=None)
    cita = registrar_cita_interna(db, datos, usuario, reserva_propia=vacante.id, oferta_propia=oferta.id)
    oferta.cita_generada_id = cita.id
    cerrar_oferta(db, oferta, "ACEPTADA", ahora(), respuesta=True)
    solicitud.estado, solicitud.fecha_actualizacion = "CUMPLIDA", ahora()
    cerrar_vacante(db, vacante, "ASIGNADA", ahora())
    auditar(db, "ACEPTAR_OFERTA_CITA", "oferta_cita", oferta.id, usuario)
    return oferta, cita


def vista_oferta(db, row, *, administrativa=False):
    v = db.get(VacanteCita, row.vacante_cita_id)
    data = {k: getattr(row, k) for k in ("id", "lista_espera_id", "fecha_generacion", "fecha_expiracion", "fecha_respuesta", "fecha_cierre", "estado", "cita_generada_id")}
    data.update({k: getattr(v, k) for k in ("oftalmologo_id", "fecha", "hora_inicio", "hora_fin")})
    for k in ("fecha_generacion", "fecha_expiracion", "fecha_respuesta", "fecha_cierre"):
        if data[k] is not None:
            data[k] = utc(data[k])
    if administrativa:
        data.update(paciente_id=db.get(ListaEspera, row.lista_espera_id).paciente_id, vacante_cita_id=v.id)
    return data


def procesar_tenant(db, *, limite=100):
    """Ciclo acotado, una transacción por médico; independiente de Firebase."""
    repo.habilitada(db, exigir=True)
    medicos = set(db.scalars(select(VacanteCita.oftalmologo_id).where(VacanteCita.estado == "ABIERTA")))
    medicos.update(db.scalars(select(ListaEspera.oftalmologo_id).where(ListaEspera.estado == "ACTIVA", ListaEspera.fecha_expiracion <= ahora())))
    procesados = 0
    for medico in sorted(medicos)[:limite]:
        try:
            reservas.coordinar(db, medico)
            reloj = ahora()
            expirar_solicitudes(db, medico, reloj)
            for vacante in repo.vacantes_abiertas(db, medico):
                avanzar(db, vacante, ahora())
                procesados += 1
            db.commit()
        except Exception:
            db.rollback()
            raise
    return {"vacantes_revisadas": procesados, "medicos_revisados": min(len(medicos), limite)}
