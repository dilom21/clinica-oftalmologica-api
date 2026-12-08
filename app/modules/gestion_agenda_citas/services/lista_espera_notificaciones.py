"""Bandeja/outbox de ofertas; sin transporte externo ni commit."""
from sqlalchemy import select, update
from app.modules.notificaciones_push.models.models import Notificacion, NotificacionEntrega
from app.modules.notificaciones_push.repositories import notificaciones as repo
from app.modules.notificaciones_push.schemas.schemas import NotificacionPersistencia
from app.modules.notificaciones_push.services.entregas import encolar_entregas


def clave(oferta_id):
    return f"oferta:{oferta_id}:generada"


def notificar(db, oferta, usuario_id):
    existente = repo.obtener_por_evento_clave(db, clave(oferta.id))
    if existente is None:
        existente = repo.crear(db, NotificacionPersistencia(
            usuario_id=usuario_id, tipo="ACTUALIZACION_OPERATIVA", evento_clave=clave(oferta.id),
            titulo="Tienes una oferta de cita", cuerpo="Consulta tu oferta y responde antes de su vencimiento.",
            cita_id=None, datos={"pantalla": "oferta_cita", "oferta_id": oferta.id, "seccion": "lista_espera", "accion": "ver"}))
    encolar_entregas(db, existente)


def cancelar_entregas(db, oferta, ahora):
    notificacion = repo.obtener_por_evento_clave(db, clave(oferta.id))
    if notificacion is None:
        return
    notificacion.cancelada_en = ahora
    notificacion.fecha_actualizacion = ahora
    db.execute(update(NotificacionEntrega).where(NotificacionEntrega.notificacion_id == notificacion.id,
        NotificacionEntrega.estado.in_(("PENDIENTE", "PROCESANDO"))).values(
        estado="OMITIDO", codigo_ultimo_error="OFERTA_FINALIZADA", lease_token=None,
        bloqueado_hasta=None, proximo_intento=None, fecha_actualizacion=ahora))
