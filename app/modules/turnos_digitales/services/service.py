import hashlib
import secrets
from datetime import date, datetime, timedelta, timezone

from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core import config
from app.core.dependencies import nombre_rol_actual
from app.core.time import fecha_hora_utc, fecha_local_aplicacion
from app.modules.gestion_agenda_citas.models.models import Cita
from app.modules.gestion_usuarios_seguridad.repositories.repository import (
    registrar_bitacora,
)
from app.modules.gestion_pacientes.models.models import Paciente
from app.modules.turnos_digitales.models.models import (
    TurnoDigital,
    TurnoEstado,
)
from app.modules.turnos_digitales.repositories import repository as repo


ESTADOS_CITA_ELEGIBLES = {"PROGRAMADA", "CONFIRMADA"}
PREFIJO_QR = "tqr:v1:"
MINUTOS_ANTES_CITA = 30
MINUTOS_DESPUES_INICIO = 60
VIGENCIA_QR = timedelta(minutes=5)


def _zona_clinica():
    return config.ZoneInfo(config.APP_TIMEZONE)


def _ahora_local(ahora: datetime | None = None) -> datetime:
    zona = _zona_clinica()
    if ahora is None:
        return datetime.now(zona)
    if ahora.tzinfo is None:
        return ahora.replace(tzinfo=zona)
    return ahora.astimezone(zona)


def _a_utc(fecha: datetime | None) -> datetime | None:
    if fecha is None:
        return None
    if fecha.tzinfo is None:
        # SQLite no conserva el tzinfo de TIMESTAMP; los valores escritos por
        # este módulo siempre se guardan como UTC.
        fecha = fecha.replace(tzinfo=timezone.utc)
    return fecha.astimezone(timezone.utc)


def _ventana_checkin(cita: Cita) -> tuple[datetime, datetime, datetime]:
    zona = _zona_clinica()
    inicio = datetime.combine(cita.fecha, cita.hora_inicio, tzinfo=zona)
    apertura = inicio - timedelta(minutes=MINUTOS_ANTES_CITA)
    cierre = inicio + timedelta(minutes=MINUTOS_DESPUES_INICIO)
    return inicio, apertura, cierre


def _validar_ventana(cita: Cita, ahora: datetime) -> datetime:
    _, apertura, cierre = _ventana_checkin(cita)
    if ahora < apertura or ahora >= cierre:
        raise HTTPException(
            status_code=409,
            detail="La cita está fuera de la ventana de check-in",
        )
    return cierre


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _extraer_token(qr_payload: str) -> str:
    if not isinstance(qr_payload, str) or not qr_payload.startswith(PREFIJO_QR):
        raise HTTPException(status_code=404, detail="Código QR no válido")
    token = qr_payload[len(PREFIJO_QR):]
    if len(token) < 32 or len(token) > 128:
        raise HTTPException(status_code=404, detail="Código QR no válido")
    return token


def _exigir_rol(usuario, roles: set[str]) -> None:
    if nombre_rol_actual(usuario) not in roles:
        raise HTTPException(status_code=403, detail="Operación no autorizada")


def _registrar_bitacora(
    db: Session,
    usuario,
    accion: str,
    turno: TurnoDigital,
    descripcion: str,
) -> None:
    # No registrar el payload ni el hash del QR en la bitácora.
    registrar_bitacora(
        db=db,
        usuario_id=getattr(usuario, "id", None),
        accion=accion,
        entidad_afectada="turno_digital",
        id_registro_afectado=turno.id,
        descripcion=descripcion,
    )


def _obtener_paciente_propio(db: Session, usuario) -> Paciente:
    if nombre_rol_actual(usuario) != "paciente":
        raise HTTPException(status_code=403, detail="Operación no autorizada")
    paciente = repo.obtener_paciente_por_usuario(db, usuario.id)
    if paciente is None:
        raise HTTPException(status_code=403, detail="Perfil de paciente no disponible")
    return paciente


def emitir_qr(db: Session, cita_id: int, usuario, ahora: datetime | None = None):
    paciente = _obtener_paciente_propio(db, usuario)
    momento = _ahora_local(ahora)
    try:
        cita = repo.obtener_cita(db, cita_id, bloquear=True)
        if cita is None or cita.paciente_id != paciente.id:
            raise HTTPException(status_code=404, detail="Cita no encontrada")
        if cita.estado not in ESTADOS_CITA_ELEGIBLES:
            raise HTTPException(status_code=409, detail="La cita no admite check-in")

        cierre = _validar_ventana(cita, momento)
        turno = repo.obtener_turno_por_cita(db, cita.id, bloquear=True)
        if turno is not None:
            if turno.estado in {TurnoEstado.CANCELADO.value, TurnoEstado.ATENDIDO.value}:
                raise HTTPException(status_code=409, detail="El turno ya es terminal")
            if turno.estado != TurnoEstado.PENDIENTE_CHECKIN.value:
                raise HTTPException(status_code=409, detail="La llegada ya fue registrada")
            if (
                turno.fecha != cita.fecha
                or turno.oftalmologo_id != cita.oftalmologo_id
            ):
                raise HTTPException(
                    status_code=409,
                    detail="La cita cambió; el turno requiere sincronización",
                )
        else:
            turno = TurnoDigital(
                cita_id=cita.id,
                oftalmologo_id=cita.oftalmologo_id,
                fecha=cita.fecha,
                numero=None,
                estado=TurnoEstado.PENDIENTE_CHECKIN.value,
            )
            db.add(turno)
            db.flush()

        token = secrets.token_urlsafe(32)
        expira_en = min(momento + VIGENCIA_QR, cierre).astimezone(timezone.utc)
        turno.codigo_qr_hash = _hash_token(token)
        turno.codigo_qr_expira_at = expira_en
        turno.codigo_qr_usado_at = None
        turno.fecha_actualizacion = fecha_hora_utc()
        db.flush()
        _registrar_bitacora(
            db,
            usuario,
            "GENERAR_QR_TURNO",
            turno,
            "Código QR de turno generado o renovado",
        )
        db.commit()
        return {
            "cita_id": cita.id,
            "qr_payload": f"{PREFIJO_QR}{token}",
            "expira_en": expira_en,
            "estado": turno.estado,
        }
    except HTTPException:
        db.rollback()
        raise
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail="No se pudo generar un turno único para esta cita",
        ) from exc
    except Exception:
        db.rollback()
        raise


def _respuesta_checkin(db: Session, turno: TurnoDigital) -> dict:
    cita = repo.obtener_cita(db, turno.cita_id)
    if cita is None:
        raise HTTPException(status_code=404, detail="Cita no encontrada")
    paciente = db.get(Paciente, cita.paciente_id)
    if paciente is None:
        raise HTTPException(status_code=404, detail="Paciente no encontrado")
    return {
        "id": turno.id,
        "cita_id": turno.cita_id,
        "oftalmologo_id": turno.oftalmologo_id,
        "numero": turno.numero,
        "estado": turno.estado,
        "fecha": turno.fecha,
        "llegada_at": _a_utc(turno.llegada_at),
        "pacientes_delante": repo.contar_pacientes_delante(db, turno),
        "paciente_nombre": f"{paciente.nombres} {paciente.apellidos}".strip(),
    }


def registrar_llegada(db: Session, qr_payload: str, usuario, ahora: datetime | None = None):
    _exigir_rol(usuario, {"recepcionista", "administrador", "admin"})
    token = _extraer_token(qr_payload)
    token_hash = _hash_token(token)
    momento_utc = _ahora_local(ahora).astimezone(timezone.utc)

    try:
        # La primera lectura solo localiza la cita. No bloquea el turno: las
        # operaciones con contador toman siempre contador -> cita -> turno.
        turno_visto = repo.obtener_turno_por_hash(db, token_hash)
        if turno_visto is None:
            raise HTTPException(status_code=404, detail="Código QR no encontrado o revocado")

        contador_bloqueado = None
        if turno_visto.codigo_qr_usado_at is None:
            contador_bloqueado = repo.bloquear_o_crear_contador(
                db,
                turno_visto.fecha,
                turno_visto.oftalmologo_id,
            )

        # Serializa check-in frente a cancelación, reprogramación y CU15.
        cita = repo.obtener_cita(db, turno_visto.cita_id, bloquear=True)
        if cita is None:
            raise HTTPException(status_code=404, detail="Cita no encontrada")
        turno = repo.obtener_turno_por_cita(db, cita.id, bloquear=True)
        if turno is None or turno.codigo_qr_hash != token_hash:
            raise HTTPException(status_code=404, detail="Código QR no encontrado o revocado")

        # Los reescaneos autorizados son idempotentes incluso si ya expiró el
        # TTL: el código consumido solo devuelve el ticket original.
        if turno.codigo_qr_usado_at is not None:
            if turno.llegada_at is None or turno.numero is None:
                raise HTTPException(status_code=409, detail="El código QR no tiene check-in válido")
            cita_actual = repo.obtener_cita(db, turno.cita_id)
            if cita_actual is None or cita_actual.estado in {"CANCELADA", "NO_ASISTIO"}:
                raise HTTPException(status_code=409, detail="La cita ya no admite este turno")
            respuesta = _respuesta_checkin(db, turno)
            # Libera el bloqueo del contador; una repetición no lo modifica.
            db.rollback()
            return respuesta

        expira_en = _a_utc(turno.codigo_qr_expira_at)
        if expira_en is None or momento_utc >= expira_en:
            raise HTTPException(status_code=410, detail="Código QR expirado")
        if turno.estado != TurnoEstado.PENDIENTE_CHECKIN.value:
            raise HTTPException(status_code=409, detail="El turno no admite check-in")

        if cita.estado not in ESTADOS_CITA_ELEGIBLES:
            raise HTTPException(status_code=409, detail="La cita no admite check-in")
        if (
            cita.fecha != turno.fecha
            or cita.oftalmologo_id != turno.oftalmologo_id
        ):
            raise HTTPException(status_code=409, detail="La cita cambió y el turno está desactualizado")
        _validar_ventana(cita, momento_utc.astimezone(_zona_clinica()))

        if contador_bloqueado is None:
            raise RuntimeError("No se bloqueó el contador antes del check-in")
        numero = contador_bloqueado.ultimo_numero + 1
        contador_bloqueado.ultimo_numero = numero
        turno.numero = numero
        turno.estado = TurnoEstado.EN_ESPERA.value
        turno.llegada_at = momento_utc
        turno.codigo_qr_usado_at = momento_utc
        turno.fecha_actualizacion = momento_utc
        cita.estado = "EN_ESPERA"
        cita.fecha_actualizacion = momento_utc
        db.flush()
        _registrar_bitacora(
            db,
            usuario,
            "REGISTRAR_LLEGADA_TURNO",
            turno,
            "Llegada de paciente registrada en la fila de atención",
        )
        db.commit()
        return _respuesta_checkin(db, turno)
    except HTTPException:
        db.rollback()
        raise
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail="La llegada ya fue registrada para esta cita",
        ) from exc
    except Exception:
        db.rollback()
        raise


def consultar_mis_turnos(
    db: Session,
    usuario,
    fecha: date | None = None,
):
    paciente = _obtener_paciente_propio(db, usuario)
    dia = fecha or fecha_local_aplicacion()
    resultados = []
    for turno, oftalmologo in repo.listar_turnos_paciente(db, paciente.id, dia):
        resultados.append({
            "id": turno.id,
            "cita_id": turno.cita_id,
            "oftalmologo_id": turno.oftalmologo_id,
            "oftalmologo_nombre": f"{oftalmologo.nombres} {oftalmologo.apellidos}".strip(),
            "numero": turno.numero,
            "estado": turno.estado,
            "fecha": turno.fecha,
            "llegada_at": _a_utc(turno.llegada_at),
            "pacientes_delante": repo.contar_pacientes_delante(db, turno),
        })
    return resultados


def _fila_desde_tuplas(turno, cita, oftalmologo, paciente) -> dict:
    return {
        "id": turno.id,
        "cita_id": turno.cita_id,
        "numero": turno.numero,
        "estado": turno.estado,
        "fecha": turno.fecha,
        "hora_cita": cita.hora_inicio.isoformat(timespec="minutes"),
        "oftalmologo_id": turno.oftalmologo_id,
        "oftalmologo_nombre": f"{oftalmologo.nombres} {oftalmologo.apellidos}".strip(),
        "paciente_nombre": f"{paciente.nombres} {paciente.apellidos}".strip(),
        "llegada_at": _a_utc(turno.llegada_at),
        "llamado_at": _a_utc(turno.llamado_at),
        "inicio_at": _a_utc(turno.inicio_at),
    }


def _fila_por_turno(db: Session, turno: TurnoDigital) -> dict:
    cita = repo.obtener_cita(db, turno.cita_id)
    if cita is None:
        raise HTTPException(status_code=404, detail="Cita no encontrada")
    paciente = db.get(Paciente, cita.paciente_id)
    if paciente is None:
        raise HTTPException(status_code=404, detail="Paciente no encontrado")
    return _fila_desde_tuplas(turno, cita, turno.oftalmologo, paciente)


def _exigir_fila_propia_oftalmologo(
    db: Session,
    oftalmologo_id: int,
    usuario,
) -> None:
    """Limita las consultas por oftalmólogo a su perfil en el tenant actual."""
    if nombre_rol_actual(usuario) != "oftalmologo":
        return

    oftalmologo = repo.obtener_oftalmologo_por_usuario(
        db,
        getattr(usuario, "id", None),
    )
    if oftalmologo is None or oftalmologo.id != oftalmologo_id:
        raise HTTPException(
            status_code=403,
            detail="Un oftalmólogo solo puede consultar su propia fila",
        )


def consultar_fila(db: Session, fecha: date, oftalmologo_id: int, usuario):
    _exigir_rol(usuario, {"recepcionista", "administrador", "admin", "oftalmologo"})
    _exigir_fila_propia_oftalmologo(db, oftalmologo_id, usuario)
    return [
        _fila_desde_tuplas(turno, cita, oftalmologo, paciente)
        for turno, cita, oftalmologo, paciente in repo.listar_turnos_fila(
            db, fecha, oftalmologo_id,
        )
    ]


def llamar_siguiente(db: Session, fecha: date, oftalmologo_id: int, usuario):
    _exigir_rol(usuario, {"recepcionista", "administrador", "admin"})
    contador = repo.obtener_contador(db, fecha, oftalmologo_id, bloquear=True)
    if contador is None:
        return {"turno": None}
    try:
        omitidos: set[int] = set()
        while True:
            candidato = repo.obtener_siguiente_en_espera(
                db,
                fecha,
                oftalmologo_id,
                excluir_ids=omitidos,
            )
            if candidato is None:
                db.commit()
                return {"turno": None}

            turno_id, cita_id = candidato
            # La llamada toma contador -> cita -> turno. El contador serializa
            # llamadas simultáneas; luego se revalidan ambos registros ya
            # bloqueados antes de cambiar el estado.
            cita = repo.obtener_cita(db, cita_id, bloquear=True)
            if cita is None:
                omitidos.add(turno_id)
                continue
            turno = repo.obtener_turno_por_id(db, turno_id, bloquear=True)
            if (
                turno is None
                or turno.cita_id != cita.id
                or turno.fecha != fecha
                or turno.oftalmologo_id != oftalmologo_id
                or turno.numero is None
                or turno.estado != TurnoEstado.EN_ESPERA.value
                or cita.estado != "EN_ESPERA"
            ):
                omitidos.add(turno_id)
                continue

            ahora = fecha_hora_utc()
            turno.estado = TurnoEstado.LLAMADO.value
            turno.llamado_at = ahora
            turno.fecha_actualizacion = ahora
            db.flush()
            _registrar_bitacora(
                db,
                usuario,
                "LLAMAR_TURNO",
                turno,
                "Turno llamado por recepción",
            )
            respuesta = _fila_por_turno(db, turno)
            db.commit()
            return {"turno": respuesta}
    except HTTPException:
        db.rollback()
        raise
    except Exception:
        db.rollback()
        raise


def iniciar_atencion(db: Session, turno_id: int, usuario):
    _exigir_rol(usuario, {"oftalmologo"})
    try:
        turno_visto = repo.obtener_turno_por_id(db, turno_id)
        if turno_visto is None:
            raise HTTPException(status_code=404, detail="Turno no encontrado")
        cita = repo.obtener_cita(db, turno_visto.cita_id, bloquear=True)
        if cita is None:
            raise HTTPException(status_code=404, detail="Cita no encontrada")
        turno = repo.obtener_turno_por_id(db, turno_id, bloquear=True)
        if turno is None or turno.cita_id != cita.id:
            raise HTTPException(status_code=404, detail="Turno no encontrado")
        oftalmologo = repo.obtener_oftalmologo_por_usuario(db, usuario.id)
        if oftalmologo is None or oftalmologo.id != turno.oftalmologo_id:
            raise HTTPException(status_code=403, detail="El turno no pertenece al oftalmólogo")
        if (
            turno.estado != TurnoEstado.LLAMADO.value
            or cita.estado != "EN_ESPERA"
        ):
            raise HTTPException(status_code=409, detail="Solo se puede iniciar un turno llamado")

        ahora = fecha_hora_utc()
        turno.estado = TurnoEstado.EN_ATENCION.value
        turno.inicio_at = ahora
        turno.fecha_actualizacion = ahora
        db.flush()
        _registrar_bitacora(
            db,
            usuario,
            "INICIAR_ATENCION_TURNO",
            turno,
            "Atención del turno iniciada",
        )
        db.commit()
        return _fila_por_turno(db, turno)
    except HTTPException:
        db.rollback()
        raise
    except Exception:
        db.rollback()
        raise


def cancelar_turno(db: Session, turno_id: int, usuario):
    _exigir_rol(usuario, {"recepcionista", "administrador", "admin"})
    try:
        turno_visto = repo.obtener_turno_por_id(db, turno_id)
        if turno_visto is None:
            raise HTTPException(status_code=404, detail="Turno no encontrado")
        cita = repo.obtener_cita(db, turno_visto.cita_id, bloquear=True)
        if cita is None:
            raise HTTPException(status_code=404, detail="Cita no encontrada")
        turno = repo.obtener_turno_por_id(db, turno_id, bloquear=True)
        if turno is None or turno.cita_id != cita.id:
            raise HTTPException(status_code=404, detail="Turno no encontrado")
        if turno.estado == TurnoEstado.CANCELADO.value:
            return _fila_por_turno(db, turno)
        if turno.estado in {TurnoEstado.EN_ATENCION.value, TurnoEstado.ATENDIDO.value}:
            raise HTTPException(status_code=409, detail="No se puede cancelar un turno iniciado")

        ahora = fecha_hora_utc()
        turno.estado = TurnoEstado.CANCELADO.value
        turno.codigo_qr_hash = None
        turno.codigo_qr_expira_at = None
        turno.cancelacion_at = ahora
        turno.fecha_actualizacion = ahora
        db.flush()
        _registrar_bitacora(
            db,
            usuario,
            "CANCELAR_TURNO_DIGITAL",
            turno,
            "Turno digital cancelado sin modificar el estado de la cita",
        )
        db.commit()
        return _fila_por_turno(db, turno)
    except HTTPException:
        db.rollback()
        raise
    except Exception:
        db.rollback()
        raise


def consultar_pantalla(db: Session, fecha: date, oftalmologo_id: int, usuario):
    _exigir_rol(usuario, {"recepcionista", "administrador", "admin", "oftalmologo"})
    _exigir_fila_propia_oftalmologo(db, oftalmologo_id, usuario)
    return [
        {
            "fecha": turno.fecha,
            "oftalmologo_id": turno.oftalmologo_id,
            "oftalmologo_nombre": f"{oftalmologo.nombres} {oftalmologo.apellidos}".strip(),
            "numero": turno.numero,
            "estado": turno.estado,
            "llamado_at": _a_utc(turno.llamado_at),
        }
        for turno, oftalmologo in repo.listar_turnos_pantalla(
            db, fecha, oftalmologo_id,
        )
        if turno.numero is not None and turno.llamado_at is not None
    ]
