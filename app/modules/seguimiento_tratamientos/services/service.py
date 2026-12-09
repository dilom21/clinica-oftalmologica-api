"""Casos de uso de seguimiento de tratamientos y adherencia.

Los instantes se persisten en UTC; la fecha/hora visible y los vencimientos se
calculan con la zona IANA guardada en cada seguimiento. La receta original no
se copia ni se modifica.
"""
from __future__ import annotations

from collections import Counter
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, object_session

from app.core.dependencies import nombre_rol_actual
from app.modules.gestion_agenda_citas.models.models import Oftalmologo
from app.modules.gestion_historial_clinico.models.models import (
    ConsultaClinica, DetalleReceta, HistorialClinico, Receta,
)
from app.modules.gestion_pacientes.models.models import Paciente
from app.modules.gestion_usuarios_seguridad.repositories.repository import registrar_bitacora
from app.modules.seguimiento_tratamientos import config
from app.modules.seguimiento_tratamientos.models.models import (
    AplicacionProgramada, SeguimientoHorario, SeguimientoTratamiento,
)
from app.modules.seguimiento_tratamientos.repositories import repository as repo
from app.modules.seguimiento_tratamientos.schemas.schemas import (
    AdherenciaRespuesta, AplicacionesPagina, AplicacionRespuesta,
    DetalleRecetaResumen, HorarioRespuesta, PacienteResumen,
    PuntoSerieAdherencia, RecetaResumen, SeguimientoElegibleRespuesta,
    SeguimientoElegiblesPagina, SeguimientoPagina, SeguimientoRespuesta,
    TotalesAdherencia,
)


def _error(codigo: int, mensaje: str):
    raise HTTPException(status_code=codigo, detail=mensaje)


def _utc(valor: datetime) -> datetime:
    return valor.replace(tzinfo=timezone.utc) if valor.tzinfo is None else valor.astimezone(timezone.utc)


def _reloj_utc(reloj=None) -> datetime:
    return _utc((reloj or (lambda: datetime.now(timezone.utc)))())


def _zona(nombre: str) -> ZoneInfo:
    try:
        return ZoneInfo(nombre)
    except (ZoneInfoNotFoundError, ValueError):
        _error(422, "La zona horaria no es válida")


def _instante_local(dia: date, hora: time, zona: ZoneInfo) -> datetime:
    naive = datetime.combine(dia, hora)
    primero = naive.replace(tzinfo=zona, fold=0)
    segundo = naive.replace(tzinfo=zona, fold=1)
    # Rechaza huecos y horas repetidas por cambios DST, que no tienen una
    # interpretación única para una dosis.
    ida = primero.astimezone(timezone.utc).astimezone(zona).replace(tzinfo=None)
    vuelta = segundo.astimezone(timezone.utc).astimezone(zona).replace(tzinfo=None)
    if ida != naive or vuelta != naive or primero.utcoffset() != segundo.utcoffset():
        _error(422, "El horario local es inexistente o ambiguo en esa fecha")
    return primero.astimezone(timezone.utc)


def _contexto_roles(usuario, consulta: ConsultaClinica, *, permitir_admin: bool = True):
    rol = nombre_rol_actual(usuario)
    if permitir_admin and rol in {"admin", "administrador"}:
        return
    if rol != "oftalmologo":
        _error(403, "Operación no autorizada")
    # El caller ya obtiene el registro de consulta; compara con el perfil real.
    db = object_session(consulta)
    if db is not None:
        perfil = db.scalar(select(Oftalmologo).where(
            Oftalmologo.usuario_id == usuario.id,
            Oftalmologo.estado.is_(True),
        ))
    if db is None or perfil is None or perfil.id != consulta.oftalmologo_id:
        _error(404, "El recurso no existe")


def _contexto_respuesta(
    row, *, paciente: bool = True, horarios=None, ahora: datetime | None = None,
) -> SeguimientoRespuesta:
    seguimiento, detalle, receta, consulta = row[:4]
    persona = row[-1]
    if horarios is None:
        horarios = repo.listar_horarios(
            # rows are returned by session-bound entities.
            object_session(seguimiento), seguimiento.id,
        )
    zona = _zona(seguimiento.zona_horaria)
    estado = seguimiento.estado
    fecha_actual = _utc(ahora or datetime.now(timezone.utc)).astimezone(zona).date()
    if estado == "ACTIVO" and fecha_actual > seguimiento.fecha_fin:
        estado = "FINALIZADO"
    return SeguimientoRespuesta(
        id=seguimiento.id, detalle_receta_id=detalle.id, estado=estado,
        fecha_inicio=seguimiento.fecha_inicio, fecha_fin=seguimiento.fecha_fin,
        zona_horaria=seguimiento.zona_horaria, version=seguimiento.version,
        receta=RecetaResumen(
            id=receta.id, consulta_clinica_id=consulta.id,
            fecha_emision=receta.fecha_emision, observaciones=receta.observaciones,
            detalle=DetalleRecetaResumen.model_validate(detalle),
        ),
        horarios=[HorarioRespuesta.model_validate(h) for h in horarios],
        paciente=(PacienteResumen(id=persona.id, nombres=persona.nombres,
                                  apellidos=persona.apellidos) if paciente else None),
    )


def _autorizado_contexto(row, usuario):
    seguimiento, detalle, receta, consulta, historial, persona = row
    rol = nombre_rol_actual(usuario)
    if rol == "paciente":
        if persona.usuario_id != usuario.id or not persona.estado:
            _error(404, "El recurso no existe")
        return "paciente"
    if rol == "oftalmologo":
        db = object_session(seguimiento)
        oftalmologo = db.scalar(select(Oftalmologo).where(
            Oftalmologo.usuario_id == usuario.id, Oftalmologo.estado.is_(True),
        )) if db is not None else None
        if oftalmologo is None or oftalmologo.id != consulta.oftalmologo_id:
            _error(404, "El recurso no existe")
        return "profesional"
    if rol in {"admin", "administrador"}:
        return "profesional"
    _error(403, "Operación no autorizada")


def _bitacora(db, usuario, accion: str, entidad: str, entidad_id: int, detalle: str):
    registrar_bitacora(
        db, usuario_id=usuario.id, accion=accion,
        entidad_afectada=entidad, id_registro_afectado=entidad_id,
        descripcion=detalle,
    )


def _crear_aplicaciones(db, seguimiento, horarios, desde: date, hasta: date,
                        ahora: datetime) -> int:
    zona = _zona(seguimiento.zona_horaria)
    creadas = 0
    dia = desde
    while dia <= hasta:
        for horario in horarios:
            if dia.isoweekday() != horario.dia_semana:
                continue
            if not (horario.vigencia_desde <= dia <= horario.vigencia_hasta):
                continue
            instante = _instante_local(dia, horario.hora_local, zona)
            if instante <= ahora:
                continue
            db.add(AplicacionProgramada(
                seguimiento_id=seguimiento.id, horario_id=horario.id,
                fecha_local=dia, hora_local=horario.hora_local,
                instante_programado=instante, estado="PENDIENTE", version=1,
            ))
            creadas += 1
        dia += timedelta(days=1)
    return creadas


def crear_seguimiento(db: Session, *, datos, usuario, reloj=None) -> SeguimientoRespuesta:
    ahora = _reloj_utc(reloj)
    try:
        zona = _zona(datos.zona_horaria)
        hoy = ahora.astimezone(zona).date()
        if datos.fecha_inicio < hoy:
            _error(422, "No se permiten seguimientos retroactivos")
        if datos.fecha_fin > datos.fecha_inicio + timedelta(days=config.MAX_DURACION_DIAS - 1):
            _error(422, "El seguimiento supera la duración máxima permitida")
        contexto = repo.obtener_detalle_receta_contexto(db, datos.detalle_receta_id, bloquear=True)
        if contexto is None:
            _error(404, "El detalle de receta no existe")
        detalle, receta, consulta, historial, paciente = contexto
        _contexto_roles(usuario, consulta)
        if not receta.estado or not consulta.estado or not historial.estado or not paciente.estado:
            _error(409, "La receta o el recurso clínico ya no está vigente")
        if repo.existe_seguimiento_por_detalle(db, detalle.id):
            _error(409, "El detalle de receta ya tiene un seguimiento")
        seguimiento = repo.crear_seguimiento(
            db, detalle_receta_id=detalle.id, estado="ACTIVO",
            fecha_inicio=datos.fecha_inicio, fecha_fin=datos.fecha_fin,
            zona_horaria=datos.zona_horaria,
            creado_por_usuario_id=usuario.id, version=1,
        )
        horarios = []
        for item in datos.horarios:
            horario = repo.crear_horario(
                db, seguimiento_id=seguimiento.id,
                dia_semana=item.dia_semana, hora_local=item.hora_local,
                vigencia_desde=datos.fecha_inicio, vigencia_hasta=datos.fecha_fin,
            )
            horarios.append(horario)
        _crear_aplicaciones(db, seguimiento, horarios, datos.fecha_inicio, datos.fecha_fin, ahora)
        _bitacora(db, usuario, "SEGUIMIENTO_TRATAMIENTO_CREADO", "seguimiento_tratamiento", seguimiento.id,
                  "Activación de seguimiento y programación inicial")
        db.commit()
        row = repo.obtener_seguimiento_contexto(db, seguimiento.id)
        return _contexto_respuesta(row, ahora=ahora)
    except IntegrityError:
        db.rollback()
        _error(409, "El seguimiento ya existe o una restricción impidió registrarlo")
    except HTTPException:
        db.rollback()
        raise
    except Exception:
        db.rollback()
        raise


def _pagina_seguimientos(db, filas, total, pagina, tamano, *, ahora, include_patient=True):
    ids = [fila[0].id for fila in filas]
    horarios_por_id = {identificador: [] for identificador in ids}
    if ids:
        items_horario = db.scalars(
            select(SeguimientoHorario).where(
                SeguimientoHorario.seguimiento_id.in_(ids),
                SeguimientoHorario.anulada_en.is_(None),
            ).order_by(
                SeguimientoHorario.seguimiento_id, SeguimientoHorario.vigencia_desde,
                SeguimientoHorario.dia_semana, SeguimientoHorario.hora_local,
            )
        )
        for horario in items_horario:
            horarios_por_id[horario.seguimiento_id].append(horario)
    return SeguimientoPagina(
        items=[_contexto_respuesta(
            fila, paciente=include_patient, horarios=horarios_por_id[fila[0].id],
            ahora=ahora,
        ) for fila in filas],
        pagina=pagina, tamano_pagina=tamano, total=total,
    )


def listar_seguimientos_profesional(
    db: Session, *, usuario, paciente_id=None, estado=None, pagina=1, tamano=20, reloj=None,
):
    rol = nombre_rol_actual(usuario)
    if rol in {"admin", "administrador"}:
        oftalmologo_id = None
    elif rol == "oftalmologo":
        perfil = db.scalar(select(Oftalmologo).where(
            Oftalmologo.usuario_id == usuario.id, Oftalmologo.estado.is_(True),
        ))
        if perfil is None:
            _error(403, "Perfil de oftalmólogo no disponible")
        oftalmologo_id = perfil.id
    else:
        _error(403, "Operación no autorizada")
    filas, total = repo.listar_seguimientos(
        db, oftalmologo_id=oftalmologo_id, paciente_id=paciente_id,
        estado=estado, offset=(pagina - 1) * tamano, limit=tamano,
    )
    return _pagina_seguimientos(
        db, filas, total, pagina, tamano, ahora=_reloj_utc(reloj),
    )


def listar_seguimientos_paciente(db: Session, *, usuario, pagina=1, tamano=20, reloj=None):
    if nombre_rol_actual(usuario) != "paciente":
        _error(403, "Operación no autorizada")
    filas, total = repo.listar_seguimientos(
        db, usuario_paciente_id=usuario.id,
        offset=(pagina - 1) * tamano, limit=tamano,
    )
    return _pagina_seguimientos(
        db, filas, total, pagina, tamano, ahora=_reloj_utc(reloj), include_patient=False,
    )


def obtener_seguimiento(db: Session, seguimiento_id: int, *, usuario, paciente_solo=False, reloj=None):
    fila = repo.obtener_seguimiento_contexto(db, seguimiento_id)
    if fila is None:
        _error(404, "El seguimiento no existe")
    rol = _autorizado_contexto(fila, usuario)
    if paciente_solo and rol != "paciente":
        _error(403, "Operación no autorizada")
    return _contexto_respuesta(
        fila, paciente=(rol == "profesional"), ahora=_reloj_utc(reloj),
    )


def listar_elegibles(db: Session, *, usuario, paciente_id=None, pagina=1, tamano=20):
    rol = nombre_rol_actual(usuario)
    if rol == "oftalmologo":
        perfil = db.scalar(select(Oftalmologo).where(
            Oftalmologo.usuario_id == usuario.id, Oftalmologo.estado.is_(True),
        ))
        if perfil is None:
            _error(403, "Perfil de oftalmólogo no disponible")
        oftalmologo_id = perfil.id
    elif rol in {"admin", "administrador"}:
        oftalmologo_id = None
    else:
        _error(403, "Operación no autorizada")
    filas, total = repo.listar_elegibles(
        db, oftalmologo_id=oftalmologo_id, paciente_id=paciente_id,
        offset=(pagina - 1) * tamano, limit=tamano,
    )
    items = []
    for detalle, receta, consulta, paciente, _oftalmologo in filas:
        items.append(SeguimientoElegibleRespuesta(
            detalle=DetalleRecetaResumen.model_validate(detalle),
            receta=RecetaResumen(
                id=receta.id, consulta_clinica_id=consulta.id,
                fecha_emision=receta.fecha_emision, observaciones=receta.observaciones,
                detalle=DetalleRecetaResumen.model_validate(detalle),
            ), consulta_clinica_id=consulta.id,
            paciente=PacienteResumen(id=paciente.id, nombres=paciente.nombres, apellidos=paciente.apellidos),
        ))
    return SeguimientoElegiblesPagina(items=items, pagina=pagina, tamano_pagina=tamano, total=total)


def _estado_calculado(app, ahora: datetime) -> str:
    if app.estado != "PENDIENTE":
        return app.estado
    programado = _utc(app.instante_programado)
    if programado > ahora:
        return "FUTURA"
    if ahora < programado + timedelta(minutes=config.GRACIA_VENCIMIENTO_MINUTOS):
        return "PENDIENTE"
    return "VENCIDA_SIN_CONFIRMACION"


def _aplicacion_respuesta(app, ahora: datetime):
    return AplicacionRespuesta(
        id=app.id, seguimiento_id=app.seguimiento_id, horario_id=app.horario_id,
        fecha_local=app.fecha_local, hora_local=app.hora_local,
        instante_programado=_utc(app.instante_programado), estado=_estado_calculado(app, ahora),
        registrado_por_usuario_id=app.registrado_por_usuario_id,
        registrado_en=app.registrado_en, actualizado_en=app.actualizado_en, version=app.version,
    )


def listar_aplicaciones(db: Session, seguimiento_id: int, *, usuario, fecha_desde: date,
                        fecha_hasta: date, pagina=1, tamano=100, reloj=None):
    ahora = _reloj_utc(reloj)
    obtener_seguimiento(db, seguimiento_id, usuario=usuario, reloj=lambda: ahora)
    if fecha_hasta < fecha_desde or (fecha_hasta - fecha_desde).days + 1 > config.MAX_RANGO_CONSULTA_DIAS:
        _error(422, "El rango de fechas no es válido o supera el máximo permitido")
    items, total = repo.listar_aplicaciones(
        db, seguimiento_id, fecha_desde=fecha_desde, fecha_hasta=fecha_hasta,
        offset=(pagina - 1) * tamano, limit=tamano,
    )
    return AplicacionesPagina(items=[_aplicacion_respuesta(x, ahora) for x in items],
                              fecha_desde=fecha_desde, fecha_hasta=fecha_hasta, total=total,
                              pagina=pagina, tamano_pagina=tamano)


def _totales(aplicaciones, ahora: datetime) -> TotalesAdherencia:
    conteo = Counter(_estado_calculado(x, ahora) for x in aplicaciones)
    evaluable = conteo["REALIZADA"] + conteo["OMITIDA"] + conteo["VENCIDA_SIN_CONFIRMACION"]
    porcentaje = round(conteo["REALIZADA"] * 100.0 / evaluable, 2) if evaluable else None
    return TotalesAdherencia(
        total_aplicaciones=len(aplicaciones), realizadas=conteo["REALIZADA"],
        omitidas=conteo["OMITIDA"], pendientes=conteo["PENDIENTE"],
        vencidas_sin_confirmacion=conteo["VENCIDA_SIN_CONFIRMACION"],
        anuladas=conteo["ANULADA"], futuras=conteo["FUTURA"],
        total_evaluable=evaluable, porcentaje=porcentaje,
    )


def calcular_adherencia(aplicaciones, *, seguimiento_id: int, fecha_desde: date,
                         fecha_hasta: date, zona_horaria: str, agrupacion: str,
                         ahora: datetime):
    por_fecha: dict[date, list] = {}
    for aplicacion in aplicaciones:
        por_fecha.setdefault(aplicacion.fecha_local, []).append(aplicacion)
    if agrupacion == "DIA":
        fechas = []
        cursor = fecha_desde
        while cursor <= fecha_hasta:
            fechas.append((cursor, cursor))
            cursor += timedelta(days=1)
    else:
        fechas = []
        cursor = fecha_desde - timedelta(days=fecha_desde.weekday())
        while cursor <= fecha_hasta:
            fin = cursor + timedelta(days=6)
            fechas.append((max(cursor, fecha_desde), min(fin, fecha_hasta)))
            cursor += timedelta(days=7)
    serie = []
    for inicio, fin in fechas:
        grupo = [x for dia, items in por_fecha.items() if inicio <= dia <= fin for x in items]
        serie.append(PuntoSerieAdherencia(
            periodo_desde=inicio, periodo_hasta=fin, totales=_totales(grupo, ahora),
        ))
    return AdherenciaRespuesta(
        seguimiento_id=seguimiento_id, fecha_desde=fecha_desde, fecha_hasta=fecha_hasta,
        zona_horaria=zona_horaria, agrupacion=agrupacion,
        totales=_totales(aplicaciones, ahora), serie=serie,
    )


def obtener_adherencia(db: Session, seguimiento_id: int, *, usuario, fecha_desde: date,
                       fecha_hasta: date, agrupacion="DIA", reloj=None):
    ahora = _reloj_utc(reloj)
    seguimiento = obtener_seguimiento(db, seguimiento_id, usuario=usuario, reloj=lambda: ahora)
    if fecha_hasta < fecha_desde or (fecha_hasta - fecha_desde).days + 1 > config.MAX_RANGO_CONSULTA_DIAS:
        _error(422, "El rango de fechas no es válido o supera el máximo permitido")
    if agrupacion not in {"DIA", "SEMANA"}:
        _error(422, "La agrupación debe ser DIA o SEMANA")
    aplicaciones = repo.aplicaciones_para_periodo(
        db, seguimiento_id, fecha_desde=fecha_desde, fecha_hasta=fecha_hasta,
    )
    return calcular_adherencia(
        aplicaciones, seguimiento_id=seguimiento_id, fecha_desde=fecha_desde,
        fecha_hasta=fecha_hasta, zona_horaria=seguimiento.zona_horaria,
        agrupacion=agrupacion, ahora=ahora,
    )


def registrar_aplicacion(db: Session, aplicacion_id: int, *, estado: str, version: int,
                         usuario, reloj=None):
    # Orden común de bloqueo: seguimiento y luego aplicación. Suspender usa el
    # mismo orden y no puede dejar una declaración tras anular el turno.
    previa = repo.obtener_aplicacion(db, aplicacion_id)
    if previa is None:
        _error(404, "La aplicación no existe")
    seguimiento = repo.obtener_seguimiento(db, previa.seguimiento_id, bloquear=True)
    if seguimiento is None:
        _error(404, "La aplicación no existe")
    aplicacion = repo.obtener_aplicacion(db, aplicacion_id, bloquear=True)
    contexto = repo.obtener_seguimiento_contexto(db, seguimiento.id)
    if contexto is None or contexto[-1].usuario_id != usuario.id or nombre_rol_actual(usuario) != "paciente":
        _error(404, "La aplicación no existe")
    ahora = _reloj_utc(reloj)
    instante = _utc(aplicacion.instante_programado)
    if estado == aplicacion.estado and estado in {"REALIZADA", "OMITIDA"}:
        return _aplicacion_respuesta(aplicacion, ahora)
    if aplicacion.estado == "ANULADA":
        _error(409, "La aplicación fue anulada")
    if instante > ahora:
        _error(409, "No se pueden registrar aplicaciones futuras")
    if ahora > instante + timedelta(hours=config.PLAZO_REGISTRO_HORAS):
        _error(409, "El plazo de registro o corrección expiró")
    if aplicacion.version != version:
        _error(409, "La aplicación cambió; actualiza la información")
    anterior = aplicacion.estado
    aplicacion.estado = estado
    aplicacion.registrado_por_usuario_id = usuario.id
    aplicacion.registrado_en = ahora
    aplicacion.actualizado_en = ahora
    aplicacion.version += 1
    _bitacora(db, usuario, "APLICACION_TRATAMIENTO_ACTUALIZADA", "aplicacion_programada", aplicacion.id,
              f"Estado {anterior} -> {estado}; versión {version} -> {aplicacion.version}")
    db.commit()
    db.refresh(aplicacion)
    return _aplicacion_respuesta(aplicacion, ahora)


def actualizar_horarios(db: Session, seguimiento_id: int, *, datos, usuario, reloj=None):
    seguimiento = repo.obtener_seguimiento(db, seguimiento_id, bloquear=True)
    if seguimiento is None:
        _error(404, "El seguimiento no existe")
    contexto = repo.obtener_seguimiento_contexto(db, seguimiento_id)
    _autorizado_contexto(contexto, usuario)
    ahora = _reloj_utc(reloj)
    zona = _zona(seguimiento.zona_horaria)
    hoy = ahora.astimezone(zona).date()
    if seguimiento.estado != "ACTIVO" or hoy > seguimiento.fecha_fin:
        _error(409, "Solo se pueden cambiar horarios de un seguimiento activo")
    if datos.version != seguimiento.version:
        _error(409, "El seguimiento cambió; actualiza la información")
    if datos.vigencia_desde <= hoy or datos.vigencia_desde > seguimiento.fecha_fin:
        _error(422, "La nueva vigencia debe comenzar desde mañana y dentro del período")
    try:
        vigencias = repo.listar_horarios(db, seguimiento_id)
        corte = datos.vigencia_desde - timedelta(days=1)
        for h in vigencias:
            if h.vigencia_desde < datos.vigencia_desde <= h.vigencia_hasta:
                h.vigencia_hasta = corte
            elif h.vigencia_desde >= datos.vigencia_desde:
                h.anulada_en = ahora
        db.flush()
        db.execute(update(AplicacionProgramada).where(
            AplicacionProgramada.seguimiento_id == seguimiento_id,
            AplicacionProgramada.estado == "PENDIENTE",
            AplicacionProgramada.instante_programado > ahora,
            AplicacionProgramada.fecha_local >= datos.vigencia_desde,
        ).values(estado="ANULADA", registrado_por_usuario_id=None,
                 registrado_en=None, actualizado_en=ahora,
                 version=AplicacionProgramada.version + 1))
        nuevos = []
        for item in datos.horarios:
            nuevos.append(repo.crear_horario(
                db, seguimiento_id=seguimiento_id, dia_semana=item.dia_semana,
                hora_local=item.hora_local, vigencia_desde=datos.vigencia_desde,
                vigencia_hasta=seguimiento.fecha_fin,
            ))
        _crear_aplicaciones(db, seguimiento, nuevos, datos.vigencia_desde, seguimiento.fecha_fin, ahora)
        seguimiento.version += 1
        seguimiento.actualizado_en = ahora
        _bitacora(db, usuario, "HORARIOS_SEGUIMIENTO_MODIFICADOS", "seguimiento_tratamiento", seguimiento.id,
                  f"Nueva vigencia desde {datos.vigencia_desde}; versión {seguimiento.version}")
        db.commit()
    except HTTPException:
        db.rollback()
        raise
    except IntegrityError:
        db.rollback()
        _error(409, "Los horarios entran en conflicto con aplicaciones existentes")
    row = repo.obtener_seguimiento_contexto(db, seguimiento_id)
    return _contexto_respuesta(row, ahora=ahora)


def actualizar_estado(db: Session, seguimiento_id: int, *, estado: str, version: int,
                      usuario, reloj=None):
    seguimiento = repo.obtener_seguimiento(db, seguimiento_id, bloquear=True)
    if seguimiento is None:
        _error(404, "El seguimiento no existe")
    contexto = repo.obtener_seguimiento_contexto(db, seguimiento_id)
    _autorizado_contexto(contexto, usuario)
    ahora = _reloj_utc(reloj)
    if seguimiento.estado != "ACTIVO":
        if seguimiento.estado == estado:
            return _contexto_respuesta(contexto, ahora=ahora)
        _error(409, "No se permite reactivar un seguimiento suspendido o finalizado")
    if seguimiento.version != version:
        _error(409, "El seguimiento cambió; actualiza la información")
    seguimiento.estado = estado
    seguimiento.version += 1
    seguimiento.actualizado_en = ahora
    db.execute(update(AplicacionProgramada).where(
        AplicacionProgramada.seguimiento_id == seguimiento_id,
        AplicacionProgramada.estado == "PENDIENTE",
        AplicacionProgramada.instante_programado > ahora,
    ).values(estado="ANULADA", registrado_por_usuario_id=None,
             registrado_en=None, actualizado_en=ahora,
             version=AplicacionProgramada.version + 1))
    _bitacora(db, usuario, "SEGUIMIENTO_ESTADO_ACTUALIZADO", "seguimiento_tratamiento", seguimiento.id,
              f"Estado {contexto[0].estado} -> {estado}; versión {seguimiento.version}")
    db.commit()
    return _contexto_respuesta(
        repo.obtener_seguimiento_contexto(db, seguimiento_id), ahora=ahora,
    )


__all__ = [
    "crear_seguimiento", "listar_seguimientos_profesional", "listar_seguimientos_paciente",
    "obtener_seguimiento", "listar_elegibles", "listar_aplicaciones", "obtener_adherencia",
    "registrar_aplicacion", "actualizar_horarios", "actualizar_estado", "calcular_adherencia",
]
