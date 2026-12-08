"""Esquema y datos sintéticos exclusivos de bases locales de prueba."""
from datetime import date, datetime, time, timedelta, timezone
from types import SimpleNamespace
from sqlalchemy import Integer, MetaData, text, CheckConstraint
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.dialects.postgresql import INET
from sqlalchemy.orm import Session
from app.database.base import Base
from app.modules.gestion_agenda_citas.models.models import Cita, Oftalmologo, HorarioOftalmologo
from app.modules.gestion_agenda_citas.models.lista_espera import ListaEspera, VacanteCita, OfertaCita
from app.modules.gestion_pacientes.models.models import Paciente
from app.modules.gestion_usuarios_seguridad.models.models import Usuario, Rol, Modulo, Funcion, Accion, RolFuncion
from app.modules.notificaciones_push.models.models import Notificacion, CitaEvento
from app.modules.gestion_agenda_citas.schemas.lista_espera import SolicitudCrear
from app.modules.gestion_agenda_citas.services import citas, lista_espera as servicio

TABLES = ("rol", "usuario", "modulo", "funcion", "accion", "rol_funcion", "paciente", "oftalmologo",
    "horario_oftalmologo", "bloqueo_horario", "cita", "bitacora", "dispositivo_push", "notificacion",
    "notificacion_entrega", "preferencia_notificacion", "cita_evento", "dispositivo_push_revocacion",
    "lista_espera", "vacante_cita", "oferta_cita")


@compiles(INET, "sqlite")
def sqlite_inet(*args, **kwargs):
    return "TEXT"


def crear_esquema(engine, *, espera=True, push=True):
    metadata = MetaData()
    names = TABLES if espera else TABLES[:-3]
    if not push:
        names = tuple(name for name in names if name not in TABLES[12:18])
    for name in names:
        table = Base.metadata.tables[name].to_metadata(metadata)
        if engine.dialect.name == "sqlite":
            for column in table.columns:
                if column.primary_key:
                    column.type = Integer()
            # Translate PostgreSQL interval/EXTRACT checks to SQLite equivalents.
            # Actual PostgreSQL tests execute the original migration unchanged.
            seen = set()
            for constraint in list(table.constraints):
                if constraint.name and constraint.name in seen:
                    table.constraints.remove(constraint)
                    continue
                seen.add(constraint.name)
                if isinstance(constraint, CheckConstraint) and constraint.name and constraint.name.endswith(("_duracion", "_precision")):
                    table.constraints.remove(constraint)
                    preferred = name == "lista_espera"
                    start = "hora_inicio_preferida" if preferred else "hora_inicio"
                    end = "hora_fin_preferida" if preferred else "hora_fin"
                    if constraint.name.endswith("_precision"):
                        expression = f"strftime('%S', {start}) = '00' AND strftime('%S', {end}) = '00'"
                    else:
                        op = ">=" if preferred else "="
                        expression = f"strftime('%s', '2000-01-01 ' || {end}) - strftime('%s', '2000-01-01 ' || {start}) {op} 1800"
                    table.append_constraint(CheckConstraint(expression, name=constraint.name))
    metadata.create_all(engine)


def sembrar(db):
    now = servicio.ahora()
    dia = now.astimezone(servicio.ZoneInfo(servicio.config.APP_TIMEZONE)).date() + timedelta(days=2)
    for ident, nombre in [(1,"Administrador"),(2,"Oftalmólogo"),(3,"Paciente"),(4,"Recepcionista"),(5,"Lectura")]:
        db.add(Rol(id=ident,nombre=nombre,estado=True,protegido=False,fecha_creacion=now))
    db.flush()
    for ident, rol in [(1,1),(2,2),(10,3),(20,3),(30,3),(40,2),(50,4),(60,5)]:
        db.add(Usuario(id=ident,rol_id=rol,correo=f"test{ident}@example.test",password_hash="synthetic",estado=True,fecha_creacion=now))
    db.flush()
    for ident, user in [(101,10),(102,20),(103,30)]:
        db.add(Paciente(id=ident,usuario_id=user,nombres="Prueba",apellidos=str(ident),estado=True,fecha_registro=now))
    for ident, user in [(1,2),(2,40)]:
        db.add(Oftalmologo(id=ident,usuario_id=user,matricula=f"T{ident}",nombres="Medico",apellidos=str(ident),estado=True,fecha_registro=now))
    db.add(Modulo(id=1,nombre="Agenda y Citas",estado=True))
    for ident, nombre in [(1,"LECTURA"),(2,"ESCRITURA"),(3,"AMBAS")]:
        db.add(Accion(id=ident,nombre=nombre,estado=True))
    db.flush()
    for ident in (1,2):
        db.add(HorarioOftalmologo(id=ident,oftalmologo_id=ident,dia_semana=dia.isoweekday(),hora_inicio=time(8),hora_fin=time(13),estado=True))
    db.commit()
    return dia


def permisos(db):
    f=Funcion(modulo_id=1,nombre="Gestionar lista de espera",estado=True)
    db.add(f);db.flush()
    for rol, accion in [(1,3),(4,3),(5,1)]:
        db.add(RolFuncion(rol_id=rol,funcion_id=f.id,accion_id=accion))
    db.commit()


def datos(dia, *, medico=1, inicio=time(9), fin=time(9,30)):
    return SolicitudCrear(oftalmologo_id=medico,fecha_preferida=dia,hora_inicio_preferida=inicio,hora_fin_preferida=fin,motivo="Consulta")


def agendar(db,dia,*,paciente=103,medico=1,inicio=time(9)):
    return citas.registrar_cita(db,SimpleNamespace(paciente_id=paciente,oftalmologo_id=medico,fecha=dia,
        hora_inicio=inicio,motivo=None,observaciones=None),db.get(Usuario,1))


def escenario(db,dia, *, dos=True):
    origen=agendar(db,dia)
    solicitudes=[servicio.registrar_solicitud(db,datos(dia),db.get(Usuario,10))]
    if dos:
        solicitudes.append(servicio.registrar_solicitud(db,datos(dia),db.get(Usuario,20)))
    citas.cancelar_cita(db,origen.id,db.get(Usuario,1))
    return origen,solicitudes,db.query(OfertaCita).filter_by(estado="PENDIENTE").one()
