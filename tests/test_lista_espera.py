from datetime import time, timedelta
from unittest.mock import patch
import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool
from app.modules.gestion_agenda_citas.models.lista_espera import ListaEspera,VacanteCita,OfertaCita
from app.modules.gestion_agenda_citas.models.models import Cita
from app.modules.gestion_usuarios_seguridad.models.models import Usuario
from app.modules.notificaciones_push.models.models import Notificacion
from app.modules.gestion_agenda_citas.services import lista_espera as s,citas,service,configuracion
from tests.lista_espera_support import crear_esquema,sembrar,datos,agendar,escenario


@pytest.fixture
def entorno():
    engine=create_engine("sqlite+pysqlite:///:memory:",poolclass=StaticPool,connect_args={"check_same_thread":False})
    crear_esquema(engine)
    with Session(engine,autoflush=False) as db:
        yield db,sembrar(db)
    engine.dispose()


def test_registro_duplicada_disponible_y_propiedad(entorno):
    db,dia=entorno
    user=db.get(Usuario,10)
    with pytest.raises(HTTPException,match="409"):
        s.registrar_solicitud(db,datos(dia),user)
    agendar(db,dia)
    row=s.registrar_solicitud(db,datos(dia),user)
    assert row.estado=="ACTIVA" and row.paciente_id==101
    with pytest.raises(HTTPException) as e:
        s.registrar_solicitud(db,datos(dia),user)
    assert e.value.status_code==409


@pytest.mark.parametrize("inicio,fin",[(time(10),time(9)),(time(9),time(9,15)),(time(9,0,1),time(10))])
def test_preferencias_invalidas(inicio,fin):
    with pytest.raises(ValidationError):
        datos(s.ahora().date(),inicio=inicio,fin=fin)


def test_no_acepta_identidad_cliente():
    with pytest.raises(ValidationError):
        d=datos(s.ahora().date()).model_dump();d['paciente_id']=999
        type(datos(s.ahora().date()))(**d)


@pytest.mark.parametrize("dias",[-1,91])
def test_fecha_fuera_horizonte(entorno,dias):
    db,_=entorno
    with pytest.raises(HTTPException) as e:
        s.registrar_solicitud(db,datos(s.ahora().astimezone(s.ZoneInfo(s.config.APP_TIMEZONE)).date()+timedelta(days=dias)),db.get(Usuario,10))
    assert e.value.status_code==400


def test_hora_pasada_hoy(entorno):
    db,_=entorno
    hoy=s.ahora().astimezone(s.ZoneInfo(s.config.APP_TIMEZONE)).date()
    with patch.object(s,'ahora',return_value=s.instante(hoy,time(12))):
        with pytest.raises(HTTPException) as e:s.registrar_solicitud(db,datos(hoy),db.get(Usuario,10))
    assert e.value.status_code==400


def test_fifo_oferta_reserva_notificacion_y_aceptacion_repetida(entorno):
    db,dia=entorno
    origen,sols,oferta=escenario(db,dia)
    assert oferta.lista_espera_id==sols[0].id
    assert not any(i.hora_inicio==time(9) for i in service.consultar_disponibilidad(db,1,dia).intervalos_disponibles)
    n=db.scalar(select(Notificacion).where(Notificacion.evento_clave==f'oferta:{oferta.id}:generada'))
    assert n.cita_id is None and n.datos['oferta_id']==oferta.id
    user=db.get(Usuario,10)
    oferta,cita=s.responder_oferta(db,oferta.id,user,aceptar=True)
    assert cita.paciente_id==101 and oferta.estado=='ACEPTADA'
    _,repetida=s.responder_oferta(db,oferta.id,user,aceptar=True)
    assert repetida.id==cita.id and db.get(ListaEspera,sols[0].id).estado=='CUMPLIDA'


def test_rechazo_avanza_sin_repetir_y_libera(entorno):
    db,dia=entorno;_,sols,o=escenario(db,dia)
    s.responder_oferta(db,o.id,db.get(Usuario,10),aceptar=False)
    siguiente=db.scalar(select(OfertaCita).where(OfertaCita.estado=='PENDIENTE'))
    assert siguiente.lista_espera_id==sols[1].id
    s.responder_oferta(db,siguiente.id,db.get(Usuario,20),aceptar=False)
    assert db.get(VacanteCita,o.vacante_cita_id).estado=='LIBERADA'
    assert db.get(ListaEspera,sols[0].id).estado=='ACTIVA'


def test_aceptacion_vencida_persiste_avance_antes_409(entorno):
    db,dia=entorno;_,sols,o=escenario(db,dia)
    reloj=s.utc(o.fecha_expiracion)
    with patch.object(s,'ahora',return_value=reloj):
        with pytest.raises(HTTPException) as e:s.responder_oferta(db,o.id,db.get(Usuario,10),aceptar=True)
    assert e.value.status_code==409
    db.expire_all()
    assert db.get(OfertaCita,o.id).estado=='EXPIRADA'
    assert db.scalar(select(OfertaCita).where(OfertaCita.estado=='PENDIENTE')).lista_espera_id==sols[1].id


def test_cancelar_solicitud_avanza_y_es_idempotente(entorno):
    db,dia=entorno;_,sols,o=escenario(db,dia)
    user=db.get(Usuario,10)
    s.cancelar_solicitud(db,sols[0].id,user)
    s.cancelar_solicitud(db,sols[0].id,user)
    assert db.get(OfertaCita,o.id).estado=='CANCELADA'
    assert db.scalar(select(OfertaCita).where(OfertaCita.estado=='PENDIENTE')).lista_espera_id==sols[1].id


def test_oferta_ajena_404(entorno):
    db,dia=entorno;_,_,o=escenario(db,dia)
    with pytest.raises(HTTPException) as e:s.responder_oferta(db,o.id,db.get(Usuario,20),aceptar=True)
    assert e.value.status_code==404


def test_reserva_convencional_y_bloqueo_rechazados(entorno):
    db,dia=entorno;escenario(db,dia)
    with pytest.raises(HTTPException) as e:agendar(db,dia)
    assert e.value.status_code==409
    with pytest.raises(HTTPException) as e:
        configuracion.crear_bloqueo(db,1,type('D',(),dict(fecha=dia,hora_inicio=time(9),hora_fin=time(10),motivo=None))(),db.get(Usuario,1))
    assert e.value.status_code==409


def test_cancelacion_estado_repetida_no_duplica(entorno):
    db,dia=entorno;c=agendar(db,dia)
    for _ in range(2):citas.cambiar_estado_cita(db,c.id,'CANCELADA',db.get(Usuario,1))
    assert db.query(VacanteCita).count()==1


@pytest.mark.parametrize('inicio,esperadas',[(time(10),1),(time(9,15),0)])
def test_reprogramacion_liberacion_y_solapamiento(entorno,inicio,esperadas):
    db,dia=entorno;c=agendar(db,dia)
    d=type('D',(),dict(fecha=dia,hora_inicio=inicio,motivo=None,observaciones=None))()
    # CU09 no permite mover parcialmente sobre sí misma: 409 y ninguna vacante.
    try:citas.reprogramar_cita(db,c.id,d,db.get(Usuario,1))
    except HTTPException as e:assert e.status_code==409 and esperadas==0
    assert db.query(VacanteCita).count()==esperadas


def test_worker_recupera_sin_firebase_y_expira_solicitudes(entorno):
    db,dia=entorno;_,sols,o=escenario(db,dia)
    with patch.object(s,'ahora',return_value=s.utc(o.fecha_expiracion)):
        s.procesar_tenant(db)
    assert db.get(OfertaCita,o.id).estado=='EXPIRADA'
    with patch.object(s,'ahora',return_value=s.instante(dia,time(10))):s.procesar_tenant(db)
    assert all(db.get(ListaEspera,r.id).estado=='EXPIRADA' for r in sols)


def test_rollback_atomico_si_evento_falla(entorno):
    db,dia=entorno;_,sols,o=escenario(db,dia)
    with patch.object(citas.eventos_cita_notificaciones,'registrar_evento_cita_creada',side_effect=RuntimeError('fallo')):
        with pytest.raises(RuntimeError):s.responder_oferta(db,o.id,db.get(Usuario,10),aceptar=True)
    assert db.get(OfertaCita,o.id).estado=='PENDIENTE'
    assert db.get(ListaEspera,sols[0].id).estado=='ACTIVA'
    assert db.query(Cita).filter(Cita.estado!='CANCELADA').count()==0


def test_desempate_fifo_por_identificador(entorno):
    db,dia=entorno
    origen=agendar(db,dia)
    reloj=s.ahora()
    with patch.object(s,'ahora',return_value=reloj):
        a=s.registrar_solicitud(db,datos(dia),db.get(Usuario,20))
        b=s.registrar_solicitud(db,datos(dia),db.get(Usuario,10))
    citas.cancelar_cita(db,origen.id,db.get(Usuario,1))
    assert db.scalar(select(OfertaCita)).lista_espera_id==min(a.id,b.id)


def test_incompatible_e_inactivo_son_excluidos(entorno):
    db,dia=entorno
    origen=agendar(db,dia)
    # Primera solicitud no contiene el tramo completo liberado.
    a=s.registrar_solicitud(db,datos(dia,inicio=time(9,15),fin=time(9,45)),db.get(Usuario,10))
    b=s.registrar_solicitud(db,datos(dia),db.get(Usuario,20))
    db.get(Usuario,20).estado=False;db.commit()
    citas.cancelar_cita(db,origen.id,db.get(Usuario,1))
    assert db.query(OfertaCita).count()==0
    assert db.scalar(select(VacanteCita)).estado=='LIBERADA'


def test_paciente_con_cita_otro_medico_no_recibe_oferta(entorno):
    db,dia=entorno;origen=agendar(db,dia)
    s.registrar_solicitud(db,datos(dia),db.get(Usuario,10))
    agendar(db,dia,paciente=101,medico=2)
    citas.cancelar_cita(db,origen.id,db.get(Usuario,1))
    assert db.query(OfertaCita).count()==0


def test_cambio_horario_no_deja_oferta_sin_cobertura(entorno):
    db,dia=entorno;escenario(db,dia)
    with pytest.raises(HTTPException) as e:
        configuracion.cambiar_estado_horario(db,1,1,False,db.get(Usuario,1))
    assert e.value.status_code==409


def test_cancelada_reprogramada_no_genera_vacante_nueva(entorno):
    db,dia=entorno;c=agendar(db,dia)
    citas.cancelar_cita(db,c.id,db.get(Usuario,1))
    antes=db.query(VacanteCita).count()
    d=type('D',(),dict(fecha=dia,hora_inicio=time(10),motivo=None,observaciones=None))()
    citas.reprogramar_cita(db,c.id,d,db.get(Usuario,1))
    assert db.query(VacanteCita).count()==antes


def test_fallo_notificacion_revierte_cancelacion_y_vacante(entorno):
    db,dia=entorno;c=agendar(db,dia)
    s.registrar_solicitud(db,datos(dia),db.get(Usuario,10))
    with patch.object(s.notificaciones,'notificar',side_effect=RuntimeError('persistencia fallida')):
        with pytest.raises(RuntimeError):citas.cancelar_cita(db,c.id,db.get(Usuario,1))
    assert db.get(Cita,c.id).estado=='PROGRAMADA'
    assert db.query(VacanteCita).count()==0 and db.query(OfertaCita).count()==0


def test_push_desactivado_conserva_bandeja_y_expiracion(entorno):
    from app.modules.notificaciones_push.models.models import PreferenciaNotificacion,NotificacionEntrega
    db,dia=entorno
    db.add(PreferenciaNotificacion(usuario_id=10,push_habilitado=False));db.commit()
    _,_,o=escenario(db,dia)
    assert db.scalar(select(Notificacion).where(Notificacion.evento_clave==f'oferta:{o.id}:generada'))
    assert db.query(NotificacionEntrega).count()==0
    with patch.object(s,'ahora',return_value=s.utc(o.fecha_expiracion)):s.procesar_tenant(db)
    assert db.get(OfertaCita,o.id).estado=='EXPIRADA'


def test_recuperar_vacante_abierta_sin_oferta(entorno):
    db,dia=entorno;_,_,o=escenario(db,dia)
    reloj=s.ahora()
    s.cerrar_oferta(db,o,'RECHAZADA',reloj,respuesta=True)
    db.commit()  # simula recuperación de trabajo durable pendiente de avance
    s.procesar_tenant(db)
    assert db.query(OfertaCita).filter_by(estado='PENDIENTE').count()==1


def test_runner_sin_firebase_ejecuta_negocio(entorno,monkeypatch):
    from app.modules.gestion_agenda_citas import lista_espera_runner
    from app.modules.notificaciones_push import orquestador,providers
    from app.modules.notificaciones_push.orquestacion import SesionesCiclo
    from app.modules.notificaciones_push.providers import fcm
    db,dia=entorno;_,_,o=escenario(db,dia)
    monkeypatch.setattr(s,'ahora',lambda:s.utc(o.fecha_expiracion))
    monkeypatch.setattr(orquestador.FuenteSesionesControlPlane,'abrir',lambda self:SesionesCiclo(db=db,tenant_database_id=1))
    monkeypatch.setattr(fcm,'obtener_proveedor_fcm',lambda:pytest.fail('No debe inicializar Firebase'))
    assert lista_espera_runner.main(['--empresa','TEST','--once'])==0


def test_esquema_parcial_falla_cerrado():
    from app.modules.gestion_agenda_citas.repositories.lista_espera import habilitada
    engine=create_engine('sqlite+pysqlite:///:memory:')
    with engine.begin() as c:c.exec_driver_sql('CREATE TABLE lista_espera (id INTEGER PRIMARY KEY)')
    with Session(engine) as db:
        with pytest.raises(HTTPException) as e:habilitada(db)
    assert e.value.status_code==503
    engine.dispose()


def test_rechazar_cancela_entregas_obsoletas(entorno):
    from app.modules.notificaciones_push.models.models import DispositivoPush,NotificacionEntrega
    db,dia=entorno
    db.add(DispositivoPush(usuario_id=10,token_fcm='synthetic-device-token-for-tests',plataforma='ANDROID',activo=True))
    db.commit()
    _,_,o=escenario(db,dia)
    entrega=db.scalar(select(NotificacionEntrega))
    assert entrega.estado=='PENDIENTE'
    s.responder_oferta(db,o.id,db.get(Usuario,10),aceptar=False)
    assert db.get(NotificacionEntrega,entrega.id).estado=='OMITIDO'


def test_worker_no_envia_oferta_vencida_a_fcm(entorno):
    from app.modules.notificaciones_push.models.models import DispositivoPush,NotificacionEntrega
    from app.modules.notificaciones_push.services.worker_fcm import procesar_entregas
    db,dia=entorno
    db.add(DispositivoPush(usuario_id=10,token_fcm='synthetic-device-token-for-tests',plataforma='ANDROID',activo=True))
    db.commit()
    _,_,o=escenario(db,dia)
    class Proveedor:
        configurado=True
        def enviar(self,**kwargs):pytest.fail('Oferta vencida no debe enviarse')
    resultado=procesar_entregas(db,proveedor=Proveedor(),reloj=lambda:s.utc(o.fecha_expiracion))
    assert resultado.omitidas==1


def test_reprogramacion_no_puede_cruzar_medianoche(entorno):
    db,dia=entorno;c=agendar(db,dia)
    d=type('D',(),dict(fecha=dia,hora_inicio=time(23,45),motivo=None,observaciones=None))()
    with pytest.raises(HTTPException) as e:citas.reprogramar_cita(db,c.id,d,db.get(Usuario,1))
    assert e.value.status_code==409
    db.rollback()
    assert db.get(Cita,c.id).hora_inicio==time(9)
