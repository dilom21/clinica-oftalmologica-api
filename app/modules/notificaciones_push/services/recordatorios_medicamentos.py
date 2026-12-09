"""Productor idempotente de recordatorios seguros de aplicaciones.

Solo crea un evento para una aplicación real vencida dentro de una ventana
breve. No interpreta texto médico, no genera trabajo atrasado y respeta el
consentimiento separado del canal de citas.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import inspect, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.modules.gestion_historial_clinico.models.models import (
    ConsultaClinica, DetalleReceta, HistorialClinico, Receta,
)
from app.modules.gestion_pacientes.models.models import Paciente
from app.modules.gestion_usuarios_seguridad.models.models import Usuario
from app.modules.notificaciones_push.models.models import (
    Notificacion, PreferenciaNotificacion,
)
from app.modules.notificaciones_push.repositories import notificaciones as repo_notificaciones
from app.modules.notificaciones_push.services import entregas as entregas_push
from app.modules.notificaciones_push.schemas.schemas import NotificacionPersistencia
from app.modules.seguimiento_tratamientos import config
from app.modules.seguimiento_tratamientos.models.models import (
    AplicacionProgramada, SeguimientoTratamiento,
)

TITULO = "Recordatorio de tratamiento"
CUERPO = "Tienes una aplicación programada. Consulta tus tratamientos."
VENTANA_MINUTOS = config.MAX_RETRASO_RECORDATORIO_MINUTOS


@dataclass
class ResultadoRecordatoriosMedicamentos:
    estado: str = "SIN_TRABAJO"
    examinadas: int = 0
    creadas: int = 0
    existentes: int = 0
    deshabilitadas: int = 0
    esquema_no_instalado: bool = False


def generar_recordatorios_medicamentos(
    db: Session, *, reloj=None,
) -> ResultadoRecordatoriosMedicamentos:
    resultado = ResultadoRecordatoriosMedicamentos()
    try:
        tablas = inspect(db.get_bind())
        if not all(tablas.has_table(n) for n in (
            "seguimiento_tratamiento", "seguimiento_horario", "aplicacion_programada",
        )):
            resultado.esquema_no_instalado = True
            resultado.estado = "SCHEMA_NOT_INSTALLED"
            return resultado
    except Exception:
        resultado.esquema_no_instalado = True
        resultado.estado = "SCHEMA_NOT_INSTALLED"
        return resultado

    ahora = (reloj or (lambda: datetime.now(timezone.utc)))()
    if ahora.tzinfo is None:
        ahora = ahora.replace(tzinfo=timezone.utc)
    ahora = ahora.astimezone(timezone.utc)
    desde = ahora - timedelta(minutes=VENTANA_MINUTOS)
    filas = db.execute(
        select(AplicacionProgramada, SeguimientoTratamiento, Paciente)
        .join(SeguimientoTratamiento, SeguimientoTratamiento.id == AplicacionProgramada.seguimiento_id)
        .join(DetalleReceta, DetalleReceta.id == SeguimientoTratamiento.detalle_receta_id)
        .join(Receta, Receta.id == DetalleReceta.receta_id)
        .join(ConsultaClinica, ConsultaClinica.id == Receta.consulta_clinica_id)
        .join(HistorialClinico, HistorialClinico.id == ConsultaClinica.historial_clinico_id)
        .join(Paciente, Paciente.id == HistorialClinico.paciente_id)
        .join(Usuario, Usuario.id == Paciente.usuario_id)
        .join(PreferenciaNotificacion, PreferenciaNotificacion.usuario_id == Usuario.id)
        .where(
            AplicacionProgramada.estado == "PENDIENTE",
            AplicacionProgramada.instante_programado >= desde,
            AplicacionProgramada.instante_programado <= ahora,
            SeguimientoTratamiento.estado == "ACTIVO",
            Receta.estado.is_(True), ConsultaClinica.estado.is_(True),
            HistorialClinico.estado.is_(True), Paciente.estado.is_(True), Usuario.estado.is_(True),
            PreferenciaNotificacion.push_habilitado.is_(True),
            PreferenciaNotificacion.recordatorios_medicamentos.is_(True),
        ).order_by(AplicacionProgramada.instante_programado, AplicacionProgramada.id)
        .limit(500)
    ).all()
    resultado.examinadas = len(filas)
    try:
        for aplicacion, seguimiento, paciente in filas:
            try:
                from zoneinfo import ZoneInfo
                hoy_local = ahora.astimezone(ZoneInfo(seguimiento.zona_horaria)).date()
            except Exception:
                resultado.deshabilitadas += 1
                continue
            if hoy_local > seguimiento.fecha_fin:
                resultado.deshabilitadas += 1
                continue
            usuario_id = paciente.usuario_id
            if not usuario_id:
                resultado.deshabilitadas += 1
                continue
            clave = f"recordatorio-medicamento:{aplicacion.id}"
            existente = repo_notificaciones.obtener_por_evento_clave(db, clave)
            if existente is not None:
                resultado.existentes += 1
                continue
            notificacion = NotificacionPersistencia(
                usuario_id=usuario_id, tipo="RECORDATORIO_MEDICAMENTO",
                evento_clave=clave, titulo=TITULO, cuerpo=CUERPO,
                datos={"ruta": "/seguimiento-tratamientos/mios", "pantalla": "tratamientos"},
                cita_id=None,
            )
            try:
                with db.begin_nested():
                    creada = repo_notificaciones.crear(db, notificacion)
                entregas_push.encolar_entregas(db, creada)
                resultado.creadas += 1
            except IntegrityError:
                resultado.existentes += 1
        db.commit()
    except Exception:
        db.rollback()
        raise
    if resultado.creadas or resultado.existentes:
        resultado.estado = "COMPLETADO"
    return resultado
