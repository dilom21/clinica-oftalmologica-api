import hashlib
import json
from contextlib import contextmanager
from datetime import datetime, timezone
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.core.dependencies import nombre_rol_actual
from app.modules.gestion_agenda_citas.repositories.repository import obtener_oftalmologo_activo_por_usuario_id
from app.modules.gestion_historial_clinico.models.mediciones import (
    ESTRUCTURADO, MedicionOperacion, MedicionOperacionRegistro,
)
from app.modules.gestion_historial_clinico.repositories import mediciones as repo
from app.modules.gestion_historial_clinico.schemas import mediciones as dto
from app.modules.gestion_historial_clinico.services.informacion_autorizada import resolver_paciente_autorizado
from app.modules.gestion_usuarios_seguridad.models.models import Usuario
from app.modules.gestion_usuarios_seguridad.repositories.repository import registrar_bitacora

M, E, C, H = repo.M, repo.E, repo.C, repo.H
LIMITE_EVOLUCION = 500


def _no_encontrado():
    return HTTPException(404, "Recurso clínico no encontrado")


def _profesional(db, usuario):
    if (not usuario.estado or usuario.rol is None or not usuario.rol.estado
            or nombre_rol_actual(usuario) != "oftalmologo"):
        raise HTTPException(403, "Se requiere un oftalmólogo activo")
    profesional = obtener_oftalmologo_activo_por_usuario_id(db, usuario.id)
    if profesional is None:
        raise HTTPException(403, "Se requiere un perfil de oftalmólogo activo")
    return profesional.id


def _consulta(db, consulta_id, *, paciente_id=None, propietario=None, bloqueo=False):
    stmt = repo.consultas_activas().where(C.id == consulta_id)
    if paciente_id is not None:
        stmt = stmt.where(H.paciente_id == paciente_id)
    if propietario is not None:
        stmt = stmt.where(C.oftalmologo_id == propietario)
    if bloqueo:
        stmt = stmt.with_for_update(of=C).execution_options(populate_existing=True)
    consulta = db.scalar(stmt)
    if consulta is None:
        raise _no_encontrado()
    return consulta


def _ambito(db, usuario, paciente_id):
    profesional = _profesional(db, usuario)
    acceso = db.scalar(repo.consultas_activas().with_only_columns(C.id)
                       .where(H.paciente_id == paciente_id, C.oftalmologo_id == profesional).limit(1))
    if acceso is None:
        raise _no_encontrado()


def _paciente_consulta(db, consulta):
    return db.scalar(select(H.paciente_id).where(H.id == consulta.historial_clinico_id))


def _origen(db, medicion_id):
    origen = db.execute(select(E.consulta_clinica_id, E.id).join(M, M.examen_id == E.id)
                       .where(M.id == medicion_id, E.tipo_registro == ESTRUCTURADO)).first()
    if origen is None:
        raise _no_encontrado()
    return origen


@contextmanager
def _escritura(db):
    try:
        yield
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        nombre = getattr(getattr(exc.orig, "diag", None), "constraint_name", None)
        if nombre in {"uq_medicion_contexto_vigente", "uq_medicion_serie_vigente",
                      "uq_medicion_sucesor", "uq_medicion_operacion_clave",
                      "uq_examen_mediciones_consulta"}:
            raise HTTPException(409, "Ya existe una medición u operación para ese contexto") from exc
        raise
    except Exception:
        db.rollback()
        raise


def _bloquear_actor(db, usuario):
    # Orden: usuario (espacio de claves), consulta, examen y medición.
    db.scalar(select(Usuario.id).where(Usuario.id == usuario.id).with_for_update())
    db.refresh(usuario, attribute_names=["estado", "rol_id", "rol"])
    return _profesional(db, usuario)


def _examen(db, consulta_id, *, crear=False):
    examen = repo.agrupador(db, consulta_id)
    if examen is None and crear:
        examen = E(consulta_clinica_id=consulta_id, nombre_examen="Mediciones oftalmológicas",
                   fecha_solicitud=datetime.now(timezone.utc), estado=True, tipo_registro=ESTRUCTURADO)
        db.add(examen)
        db.flush()
    if examen is None or not examen.estado:
        raise _no_encontrado()
    return examen


def _hash(tipo, consulta_id, destino, datos):
    payload = datos.model_dump(mode="json")
    if "fecha_medicion" in payload:
        payload["fecha_medicion"] = datos.fecha_medicion.astimezone(timezone.utc).isoformat()
    canonico = json.dumps([tipo, consulta_id, destino, payload], sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonico.encode()).hexdigest()


def _operacion(db, usuario, consulta_id, tipo, clave, huella):
    previa = db.scalar(select(MedicionOperacion).where(
        MedicionOperacion.usuario_id == usuario.id, MedicionOperacion.clave == clave))
    if previa is not None:
        if previa.solicitud_hash != huella:
            raise HTTPException(409, "Idempotency-Key ya usada con otra solicitud")
        return previa, True
    return MedicionOperacion(id=uuid4(), usuario_id=usuario.id, consulta_id=consulta_id,
                            tipo=tipo, clave=clave, solicitud_hash=huella,
                            fecha_creacion=datetime.now(timezone.utc)), False


def _proyectar(medicion, consulta_id, *, paciente=False):
    schema = dto.MedicionPaciente if paciente else dto.MedicionProfesional
    return schema.model_validate({
        **{campo: getattr(medicion, campo) for campo in schema.model_fields if campo != "consulta_clinica_id"},
        "consulta_clinica_id": consulta_id,
    })


def _respuesta(db, operacion, examen_id):
    filas = db.scalars(select(M).join(MedicionOperacionRegistro,
        MedicionOperacionRegistro.medicion_id == M.id).where(
        MedicionOperacionRegistro.operacion_id == operacion.id, M.examen_id == examen_id)
        .order_by(M.id)).all()
    return dto.OperacionRespuesta(operacion_id=operacion.id, consulta_clinica_id=operacion.consulta_id,
                                 examen_id=examen_id,
                                 mediciones=[_proyectar(m, operacion.consulta_id) for m in filas])


def _guardar_operacion(db, operacion, mediciones):
    db.add(operacion)
    db.flush()
    db.add_all(MedicionOperacionRegistro(operacion_id=operacion.id, medicion_id=m.id) for m in mediciones)
    db.flush()


def _nueva(examen, usuario, fecha, entrada, **version):
    now = datetime.now(timezone.utc)
    return M(examen_id=examen.id, registrado_por=usuario.id, fecha_medicion=fecha,
             fecha_creacion=now, fecha_actualizacion=now, **entrada.valores(), **version)


def _auditar(db, usuario, accion, id_registro, descripcion):
    registrar_bitacora(db=db, usuario_id=usuario.id, accion=accion,
                       entidad_afectada="medicion_oftalmologica",
                       id_registro_afectado=id_registro, descripcion=descripcion)


def registrar_lote(db, usuario, consulta_id, datos, clave):
    with _escritura(db):
        profesional = _bloquear_actor(db, usuario)
        _consulta(db, consulta_id, propietario=profesional, bloqueo=True)
        huella = _hash("REGISTRO", consulta_id, None, datos)
        operacion, repetida = _operacion(db, usuario, consulta_id, "REGISTRO", clave, huella)
        examen = _examen(db, consulta_id, crear=not repetida)
        if not repetida:
            nuevas = [_nueva(examen, usuario, datos.fecha_medicion, entrada, serie_version_id=uuid4())
                      for entrada in datos.mediciones]
            db.add_all(nuevas)
            db.flush()
            _guardar_operacion(db, operacion, nuevas)
            for nueva in nuevas:
                _auditar(db, usuario, "REGISTRAR_MEDICION", nueva.id, "Medición registrada")
        return _respuesta(db, operacion, examen.id), repetida


def _bloquear_medicion(db, examen, medicion_id, revision):
    m = db.scalar(select(M).where(M.id == medicion_id, M.examen_id == examen.id)
                  .with_for_update().execution_options(populate_existing=True))
    if m is None:
        raise _no_encontrado()
    if m.estado != "VIGENTE" or m.revision != revision:
        raise HTTPException(409, "La medición cambió. Recargue antes de continuar")
    return m


def corregir_medicion(db, usuario, medicion_id, datos, clave):
    with _escritura(db):
        profesional = _bloquear_actor(db, usuario)
        consulta_id, _ = _origen(db, medicion_id)
        _consulta(db, consulta_id, propietario=profesional, bloqueo=True)
        examen = _examen(db, consulta_id)
        huella = _hash("CORRECCION", consulta_id, medicion_id, datos)
        operacion, repetida = _operacion(db, usuario, consulta_id, "CORRECCION", clave, huella)
        if not repetida:
            anterior = _bloquear_medicion(db, examen, medicion_id, datos.revision_esperada)
            anterior.estado = "REEMPLAZADA"
            anterior.visible_paciente = False
            anterior.autorizado_por = anterior.fecha_autorizacion = None
            anterior.revision += 1
            anterior.fecha_actualizacion = datetime.now(timezone.utc)
            db.flush()
            nueva = _nueva(examen, usuario, anterior.fecha_medicion, datos.nueva_medicion,
                          serie_version_id=anterior.serie_version_id, numero_version=anterior.numero_version + 1,
                          corrige_a_id=anterior.id, motivo_correccion=datos.motivo)
            db.add(nueva)
            db.flush()
            _guardar_operacion(db, operacion, [nueva])
            _auditar(db, usuario, "CORREGIR_MEDICION", nueva.id, f"Anterior {anterior.id}. Motivo: {datos.motivo}")
        return _respuesta(db, operacion, examen.id), repetida


def cambiar_visibilidad(db, usuario, medicion_id, datos):
    with _escritura(db):
        profesional = _bloquear_actor(db, usuario)
        consulta_id, _ = _origen(db, medicion_id)
        _consulta(db, consulta_id, propietario=profesional, bloqueo=True)
        examen = _examen(db, consulta_id)
        m = _bloquear_medicion(db, examen, medicion_id, datos.revision_esperada)
        if m.visible_paciente != datos.visible_paciente:
            now = datetime.now(timezone.utc)
            m.visible_paciente = datos.visible_paciente
            m.autorizado_por = usuario.id if m.visible_paciente else None
            m.fecha_autorizacion = now if m.visible_paciente else None
            m.revision += 1
            m.fecha_actualizacion = now
            accion = "PUBLICAR_MEDICION" if m.visible_paciente else "REVOCAR_MEDICION"
            _auditar(db, usuario, accion, m.id, datos.motivo)
        return dto.VisibilidadRespuesta.model_validate(m)


def _listado(db, stmt, datos, *, paciente=False):
    if datos.tipo:
        stmt = stmt.where(M.tipo_medicion == datos.tipo)
    filas, total = repo.pagina(db, repo.filtros(stmt, datos), datos)
    return {"items": [_proyectar(m, cid, paciente=paciente) for m, cid in filas],
            "total": total, "page": datos.page, "page_size": datos.page_size}


def listar_consulta(db, usuario, consulta_id, datos):
    consulta = _consulta(db, consulta_id)
    paciente_id = _paciente_consulta(db, consulta)
    _ambito(db, usuario, paciente_id)
    stmt = repo.mediciones(paciente_id, versiones=datos.incluir_versiones).where(C.id == consulta_id)
    return _listado(db, stmt, datos)


def listar_historial(db, usuario, paciente_id, datos):
    _ambito(db, usuario, paciente_id)
    return _listado(db, repo.mediciones(paciente_id), datos)


def listar_versiones(db, usuario, medicion_id, datos):
    consulta_id, _ = _origen(db, medicion_id)
    paciente_id = _paciente_consulta(db, _consulta(db, consulta_id))
    _ambito(db, usuario, paciente_id)
    serie = select(M.serie_version_id).where(M.id == medicion_id).scalar_subquery()
    stmt = repo.mediciones(paciente_id, versiones=True).where(C.id == consulta_id, M.serie_version_id == serie)
    return _listado(db, stmt, datos)


def listar_mis_mediciones(db, usuario, datos, consulta_id=None):
    paciente = resolver_paciente_autorizado(db, usuario)
    stmt = repo.mediciones(paciente.id, publicadas=True)
    if consulta_id is not None:
        _consulta(db, consulta_id, paciente_id=paciente.id)
        stmt = stmt.where(C.id == consulta_id)
    return _listado(db, stmt, datos, paciente=True)


def _punto(m, consulta_id, tipo):
    if tipo == "EJE":
        return None, "EJE_TABULAR" if m.eje is not None else "COMPONENTE_AUSENTE"
    if m.formato == "CUALITATIVO":
        return None, "CUALITATIVO"
    if m.metodo == "DESCONOCIDO":
        return None, "METODO_DESCONOCIDO"
    if tipo == "AGUDEZA_VISUAL" and m.distancia_cm is None:
        return None, "DISTANCIA_DESCONOCIDA"
    if tipo in {"ESFERA", "CILINDRO"} and m.convencion_cilindro is None and m.cilindro != 0:
        return None, "CONVENCION_DESCONOCIDA"
    valor = getattr(m, {"ESFERA": "esfera", "CILINDRO": "cilindro"}.get(tipo, "valor_numerico"))
    if valor is None:
        return None, "COMPONENTE_AUSENTE"
    return dto.Punto(medicion_id=m.id, consulta_clinica_id=consulta_id, fecha=m.fecha_medicion,
                     valor_original=m.valor_original, valor_grafica=valor), None


def _evolucion(db, paciente_id, datos, *, paciente=False):
    tipo = datos.tipo
    refraccion = tipo in {"ESFERA", "CILINDRO", "EJE"}
    stmt = repo.filtros(repo.mediciones(paciente_id, publicadas=paciente), datos)
    stmt = stmt.where(M.tipo_medicion == ("REFRACCION" if refraccion else tipo))
    filas = db.execute(stmt.order_by(M.fecha_medicion.desc(), M.id.desc()).limit(LIMITE_EVOLUCION + 1)).all()
    agrupadas = {}
    no_graficables = []
    for m, cid in reversed(filas[:LIMITE_EVOLUCION]):
        punto, motivo = _punto(m, cid, tipo)
        if motivo:
            no_graficables.append(dto.NoGraficable(medicion=_proyectar(m, cid, paciente=True), motivo=motivo))
            continue
        escala = int(m.valor_original["snellen"].split("/")[0]) if tipo == "AGUDEZA_VISUAL" else None
        clave = (m.ojo, m.metodo, m.condicion_medicion, m.formato, m.distancia_cm,
                 m.convencion_cilindro, escala)
        agrupadas.setdefault(clave, []).append(punto)
    series = []
    for (ojo, metodo, condicion, formato, distancia, convencion, escala), puntos in agrupadas.items():
        series.append(dto.Serie(ojo=ojo, tipo=tipo, unidad_grafica="logMAR" if tipo == "AGUDEZA_VISUAL"
                              else "D" if refraccion else "mmHg",
                              contexto=dto.ContextoSerie(metodo=metodo, condicion=condicion, formato=formato,
                                  distancia_cm=distancia, convencion=convencion, escala_snellen=escala),
                              puntos=puntos, ultimo_id=puntos[-1].medicion_id,
                              anterior_id=puntos[-2].medicion_id if len(puntos) > 1 else None,
                              ultimo=puntos[-1], anterior=puntos[-2] if len(puntos) > 1 else None))
    return dto.Evolucion(tipo=tipo, series=series, registros_no_graficables=no_graficables,
                         truncado=len(filas) > LIMITE_EVOLUCION, limite=LIMITE_EVOLUCION)


def consultar_evolucion(db, usuario, paciente_id, datos):
    _ambito(db, usuario, paciente_id)
    return _evolucion(db, paciente_id, datos)


def consultar_mi_evolucion(db, usuario, datos):
    paciente = resolver_paciente_autorizado(db, usuario)
    return _evolucion(db, paciente.id, datos, paciente=True)
