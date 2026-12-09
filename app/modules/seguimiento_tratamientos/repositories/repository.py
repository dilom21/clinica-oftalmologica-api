from datetime import date, datetime, time

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.modules.gestion_historial_clinico.models.models import (
    ConsultaClinica,
    DetalleReceta,
    HistorialClinico,
    Receta,
)
from app.modules.gestion_pacientes.models.models import Paciente
from app.modules.seguimiento_tratamientos.models.models import (
    AplicacionProgramada,
    SeguimientoHorario,
    SeguimientoTratamiento,
)


def obtener_detalle_receta_contexto(
    db: Session, detalle_receta_id: int, *, bloquear: bool = False,
):
    sentencia = (
        select(DetalleReceta, Receta, ConsultaClinica, HistorialClinico, Paciente)
        .join(Receta, Receta.id == DetalleReceta.receta_id)
        .join(ConsultaClinica, ConsultaClinica.id == Receta.consulta_clinica_id)
        .join(HistorialClinico, HistorialClinico.id == ConsultaClinica.historial_clinico_id)
        .join(Paciente, Paciente.id == HistorialClinico.paciente_id)
        .where(DetalleReceta.id == detalle_receta_id)
    )
    if bloquear:
        sentencia = sentencia.with_for_update(of=DetalleReceta)
    return db.execute(sentencia).one_or_none()


def existe_seguimiento_por_detalle(db: Session, detalle_receta_id: int) -> bool:
    return db.scalar(
        select(SeguimientoTratamiento.id)
        .where(SeguimientoTratamiento.detalle_receta_id == detalle_receta_id)
        .limit(1)
    ) is not None


def crear_seguimiento(db: Session, **valores) -> SeguimientoTratamiento:
    item = SeguimientoTratamiento(**valores)
    db.add(item)
    db.flush()
    return item


def crear_horario(db: Session, **valores) -> SeguimientoHorario:
    item = SeguimientoHorario(**valores)
    db.add(item)
    db.flush()
    return item


def crear_aplicacion(db: Session, **valores) -> AplicacionProgramada:
    item = AplicacionProgramada(**valores)
    db.add(item)
    db.flush()
    return item


def obtener_seguimiento(db: Session, seguimiento_id: int, *, bloquear: bool = False):
    sentencia = select(SeguimientoTratamiento).where(
        SeguimientoTratamiento.id == seguimiento_id,
    )
    if bloquear:
        sentencia = sentencia.with_for_update().execution_options(populate_existing=True)
    return db.scalar(sentencia)


def obtener_seguimiento_contexto(db: Session, seguimiento_id: int):
    return db.execute(
        select(
            SeguimientoTratamiento,
            DetalleReceta,
            Receta,
            ConsultaClinica,
            HistorialClinico,
            Paciente,
        )
        .join(DetalleReceta, DetalleReceta.id == SeguimientoTratamiento.detalle_receta_id)
        .join(Receta, Receta.id == DetalleReceta.receta_id)
        .join(ConsultaClinica, ConsultaClinica.id == Receta.consulta_clinica_id)
        .join(HistorialClinico, HistorialClinico.id == ConsultaClinica.historial_clinico_id)
        .join(Paciente, Paciente.id == HistorialClinico.paciente_id)
        .where(SeguimientoTratamiento.id == seguimiento_id)
    ).one_or_none()


def listar_horarios(db: Session, seguimiento_id: int, *, incluir_anulados: bool = False):
    sentencia = select(SeguimientoHorario).where(
        SeguimientoHorario.seguimiento_id == seguimiento_id,
    )
    if not incluir_anulados:
        sentencia = sentencia.where(SeguimientoHorario.anulada_en.is_(None))
    return list(db.scalars(
        sentencia.order_by(
            SeguimientoHorario.vigencia_desde,
            SeguimientoHorario.dia_semana,
            SeguimientoHorario.hora_local,
            SeguimientoHorario.id,
        )
    ))


def listar_seguimientos(
    db: Session,
    *,
    usuario_paciente_id: int | None = None,
    oftalmologo_id: int | None = None,
    paciente_id: int | None = None,
    estado: str | None = None,
    offset: int,
    limit: int,
):
    filtros = []
    if usuario_paciente_id is not None:
        filtros.append(Paciente.usuario_id == usuario_paciente_id)
        filtros.append(Paciente.estado.is_(True))
    if paciente_id is not None:
        filtros.append(Paciente.id == paciente_id)
    if oftalmologo_id is not None:
        filtros.append(ConsultaClinica.oftalmologo_id == oftalmologo_id)
    if estado is not None:
        filtros.append(SeguimientoTratamiento.estado == estado)
    joins = (
        select(SeguimientoTratamiento, DetalleReceta, Receta, ConsultaClinica, Paciente)
        .join(DetalleReceta, DetalleReceta.id == SeguimientoTratamiento.detalle_receta_id)
        .join(Receta, Receta.id == DetalleReceta.receta_id)
        .join(ConsultaClinica, ConsultaClinica.id == Receta.consulta_clinica_id)
        .join(HistorialClinico, HistorialClinico.id == ConsultaClinica.historial_clinico_id)
        .join(Paciente, Paciente.id == HistorialClinico.paciente_id)
        .where(*filtros)
    )
    total = db.scalar(
        select(func.count(SeguimientoTratamiento.id))
        .select_from(SeguimientoTratamiento)
        .join(DetalleReceta, DetalleReceta.id == SeguimientoTratamiento.detalle_receta_id)
        .join(Receta, Receta.id == DetalleReceta.receta_id)
        .join(ConsultaClinica, ConsultaClinica.id == Receta.consulta_clinica_id)
        .join(HistorialClinico, HistorialClinico.id == ConsultaClinica.historial_clinico_id)
        .join(Paciente, Paciente.id == HistorialClinico.paciente_id)
        .where(*filtros)
    ) or 0
    rows = db.execute(
        joins.order_by(
            SeguimientoTratamiento.fecha_inicio.desc(),
            SeguimientoTratamiento.id.desc(),
        ).offset(offset).limit(limit)
    ).all()
    return rows, total


def listar_elegibles(
    db: Session,
    *,
    oftalmologo_id: int | None,
    paciente_id: int | None,
    offset: int,
    limit: int,
):
    filtros = [
        Receta.estado.is_(True),
        ConsultaClinica.estado.is_(True),
        Paciente.estado.is_(True),
        ~select(SeguimientoTratamiento.id).where(
            SeguimientoTratamiento.detalle_receta_id == DetalleReceta.id,
        ).exists(),
    ]
    if oftalmologo_id is not None:
        filtros.append(ConsultaClinica.oftalmologo_id == oftalmologo_id)
    if paciente_id is not None:
        filtros.append(Paciente.id == paciente_id)
    from app.modules.gestion_agenda_citas.models.models import Oftalmologo

    sentencia = (
        select(DetalleReceta, Receta, ConsultaClinica, Paciente, Oftalmologo)
        .join(Receta, Receta.id == DetalleReceta.receta_id)
        .join(ConsultaClinica, ConsultaClinica.id == Receta.consulta_clinica_id)
        .join(HistorialClinico, HistorialClinico.id == ConsultaClinica.historial_clinico_id)
        .join(Paciente, Paciente.id == HistorialClinico.paciente_id)
        .join(Oftalmologo, Oftalmologo.id == ConsultaClinica.oftalmologo_id)
        .where(*filtros)
    )
    count = db.scalar(
        select(func.count(DetalleReceta.id))
        .select_from(DetalleReceta)
        .join(Receta, Receta.id == DetalleReceta.receta_id)
        .join(ConsultaClinica, ConsultaClinica.id == Receta.consulta_clinica_id)
        .join(HistorialClinico, HistorialClinico.id == ConsultaClinica.historial_clinico_id)
        .join(Paciente, Paciente.id == HistorialClinico.paciente_id)
        .where(*filtros)
    ) or 0
    rows = db.execute(
        sentencia.order_by(Receta.fecha_emision.desc(), DetalleReceta.id.desc())
        .offset(offset).limit(limit)
    ).all()
    return rows, count


def listar_aplicaciones(
    db: Session,
    seguimiento_id: int,
    *,
    fecha_desde: date,
    fecha_hasta: date,
    offset: int,
    limit: int,
):
    filtros = (
        AplicacionProgramada.seguimiento_id == seguimiento_id,
        AplicacionProgramada.fecha_local.between(fecha_desde, fecha_hasta),
    )
    total = db.scalar(
        select(func.count(AplicacionProgramada.id)).where(*filtros)
    ) or 0
    items = list(db.scalars(
        select(AplicacionProgramada)
        .where(*filtros)
        .order_by(AplicacionProgramada.instante_programado, AplicacionProgramada.id)
        .offset(offset)
        .limit(limit)
    ))
    return items, total


def obtener_aplicacion(db: Session, aplicacion_id: int, *, bloquear: bool = False):
    sentencia = select(AplicacionProgramada).where(AplicacionProgramada.id == aplicacion_id)
    if bloquear:
        sentencia = sentencia.with_for_update().execution_options(populate_existing=True)
    return db.scalar(sentencia)


def aplicaciones_para_periodo(
    db: Session,
    seguimiento_id: int,
    *,
    fecha_desde: date,
    fecha_hasta: date,
):
    return list(db.scalars(
        select(AplicacionProgramada)
        .where(
            AplicacionProgramada.seguimiento_id == seguimiento_id,
            AplicacionProgramada.fecha_local.between(fecha_desde, fecha_hasta),
        )
        .order_by(AplicacionProgramada.fecha_local, AplicacionProgramada.hora_local, AplicacionProgramada.id)
    ))


def horarios_con_vigencia_superpuesta(
    db: Session,
    *,
    seguimiento_id: int,
    dia_semana: int,
    hora_local: time,
    desde: date,
    hasta: date,
):
    return db.scalar(
        select(SeguimientoHorario.id).where(
            SeguimientoHorario.seguimiento_id == seguimiento_id,
            SeguimientoHorario.dia_semana == dia_semana,
            SeguimientoHorario.hora_local == hora_local,
            SeguimientoHorario.anulada_en.is_(None),
            SeguimientoHorario.vigencia_desde <= hasta,
            SeguimientoHorario.vigencia_hasta >= desde,
        ).limit(1)
    ) is not None
