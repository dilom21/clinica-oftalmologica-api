from sqlalchemy import func, select, true
from sqlalchemy.orm import Session, aliased

from app.modules.gestion_historial_clinico.models.mediciones import ESTRUCTURADO, MedicionOftalmologica
from app.modules.gestion_historial_clinico.models.models import ConsultaClinica, ExamenOftalmologico, HistorialClinico
from app.modules.gestion_pacientes.models.models import Paciente

M = MedicionOftalmologica
E = ExamenOftalmologico
C = ConsultaClinica
H = HistorialClinico
P = Paciente


def consultas_activas():
    return (select(C).join(H, H.id == C.historial_clinico_id)
            .join(P, P.id == H.paciente_id)
            .where(C.estado.is_(True), H.estado.is_(True), P.estado.is_(True)))


def agrupador(db: Session, consulta_id: int):
    return db.scalar(select(E).where(E.consulta_clinica_id == consulta_id, E.tipo_registro == ESTRUCTURADO)
                     .with_for_update().execution_options(populate_existing=True))


def mediciones(paciente_id: int, *, publicadas=False, versiones=False):
    stmt = (select(M, C.id.label("consulta_id")).join(E, E.id == M.examen_id)
            .join(C, C.id == E.consulta_clinica_id).join(H, H.id == C.historial_clinico_id)
            .join(P, P.id == H.paciente_id)
            .where(H.paciente_id == paciente_id, P.estado.is_(True), H.estado.is_(True),
                   C.estado.is_(True), E.estado.is_(True), E.tipo_registro == ESTRUCTURADO))
    if publicadas:
        return stmt.where(M.estado == "VIGENTE", M.visible_paciente.is_(True),
                          M.autorizado_por.is_not(None), M.fecha_autorizacion.is_not(None))
    return stmt if versiones else stmt.where(M.estado == "VIGENTE")


def filtros(stmt, datos):
    for campo, columna in (
        ("ojo", M.ojo), ("metodo", M.metodo), ("condicion", M.condicion_medicion),
        ("formato", M.formato), ("distancia_cm", M.distancia_cm), ("convencion", M.convencion_cilindro),
    ):
        valor = getattr(datos, campo, None)
        if valor is not None:
            stmt = stmt.where(columna == valor)
    if datos.desde:
        stmt = stmt.where(M.fecha_medicion >= datos.desde)
    if datos.hasta:
        stmt = stmt.where(M.fecha_medicion <= datos.hasta)
    return stmt


def pagina(db, stmt, datos):
    # One statement gives rows and an exact total from the same snapshot, even
    # if the requested page is empty or a publication changes concurrently.
    base = stmt.subquery()
    total = select(func.count()).select_from(base).scalar_subquery()
    subpagina = (stmt.order_by(M.fecha_medicion.desc(), M.id.desc())
                 .offset((datos.page - 1) * datos.page_size).limit(datos.page_size).subquery())
    fila = aliased(M, subpagina)
    resumen = select(total.label("total")).subquery()
    consulta_id = subpagina.c.consulta_id
    consulta = (select(fila, consulta_id, resumen.c.total)
                .select_from(resumen.outerjoin(subpagina, true()))
                .order_by(fila.fecha_medicion.desc(), fila.id.desc()))
    rows = db.execute(consulta).all()
    return [(medicion, cid) for medicion, cid, _ in rows if medicion is not None], rows[0][2]

