"""Concurrencia real opt-in: nunca usa DATABASE_URL ni una base remota.

Requiere LISTA_ESPERA_TEST_ALLOW=1 y LISTA_ESPERA_TEST_DATABASE_URL con host
loopback y base si2_sprint5_test. Cada caso recrea SOLO el esquema public de
esa base desechable. Ejecutar sin pytest-xdist.
"""
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from datetime import time
from types import SimpleNamespace
import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, text, select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session
from app.modules.gestion_agenda_citas.models.lista_espera import OfertaCita,VacanteCita,ListaEspera
from app.modules.gestion_agenda_citas.models.models import Cita
from app.modules.gestion_usuarios_seguridad.models.models import Usuario
from app.modules.gestion_agenda_citas.services import lista_espera as s,citas,configuracion
from tests.lista_espera_support import crear_esquema,sembrar,agendar,escenario,datos


@pytest.fixture
def pg():
    dsn=os.getenv('LISTA_ESPERA_TEST_DATABASE_URL')
    if not dsn or os.getenv('LISTA_ESPERA_TEST_ALLOW')!='1':
        pytest.skip('PostgreSQL aislado no habilitado explícitamente')
    u=make_url(dsn)
    if u.host not in ('127.0.0.1','localhost','::1') or u.database!='si2_sprint5_test':
        pytest.fail('DSN PostgreSQL no autorizado')
    engine=create_engine(u,pool_size=5,connect_args={'options':'-c lock_timeout=8000 -c statement_timeout=15000'})
    with engine.begin() as c:
        assert c.scalar(text('SELECT current_database()'))=='si2_sprint5_test'
        c.exec_driver_sql('DROP SCHEMA public CASCADE; CREATE SCHEMA public')
    crear_esquema(engine,espera=False,push=False)
    with Session(engine) as db:dia=sembrar(db)
    # Ejecutar el SQL real, incluyendo CHECKs PostgreSQL y RBAC.
    root=Path(__file__).parents[1]/'database/tenant_migrations/versions'
    with engine.begin() as c:
        with c.connection.driver_connection.cursor() as cursor:
            for nombre in ('20261121000000_cu3c2_notificaciones_push.sql',
                    '20261122000000_cu3c5_worker_fcm_push.sql',
                    '20261123000000_cu3c52_revocacion_global_push.sql',
                    '20261208000000_lista_espera.sql'):
                cursor.execute((root/nombre).read_text(encoding='utf8'))
                while cursor.nextset():pass
    try:yield engine,dia
    finally:engine.dispose()


def correr(engine,*operaciones):
    barrera=Barrier(len(operaciones))
    def una(fn):
        with Session(engine,autoflush=False) as db:
            barrera.wait(timeout=10)
            try:
                result=fn(db)
                return ('ok',result)
            except HTTPException as exc:
                db.rollback();return ('http',exc.status_code)
    with ThreadPoolExecutor(max_workers=len(operaciones)) as pool:
        futures=[pool.submit(una,fn) for fn in operaciones]
        return [f.result(timeout=25) for f in futures]


def test_dos_reservas_convencionales(pg):
    e,dia=pg
    r=correr(e,lambda d:agendar(d,dia,paciente=101).id,lambda d:agendar(d,dia,paciente=102).id)
    assert sorted(x[0] for x in r)==['http','ok'] and ('http',409) in r
    with Session(e) as d:assert d.query(Cita).filter(Cita.estado!='CANCELADA').count()==1


def test_reserva_convencional_contra_aceptacion(pg):
    e,dia=pg
    with Session(e) as d:_,_,o=escenario(d,dia);ident=o.id
    r=correr(e,lambda d:s.responder_oferta(d,ident,d.get(Usuario,10),aceptar=True)[1].id,
        lambda d:agendar(d,dia,paciente=102).id)
    assert sorted(x[0] for x in r)==['http','ok'] and ('http',409) in r


def test_dos_aceptaciones_solo_una_cita(pg):
    e,dia=pg
    with Session(e) as d:_,_,o=escenario(d,dia);ident=o.id
    r=correr(e,*[lambda d:s.responder_oferta(d,ident,d.get(Usuario,10),aceptar=True)[1].id for _ in range(2)])
    assert r[0]==r[1] and r[0][0]=='ok'
    with Session(e) as d:assert d.query(Cita).filter(Cita.estado!='CANCELADA').count()==1


def test_aceptacion_contra_expiracion_exacta(pg,monkeypatch):
    e,dia=pg
    with Session(e) as d:_,_,o=escenario(d,dia);ident=o.id;reloj=o.fecha_expiracion
    monkeypatch.setattr(s,'ahora',lambda:reloj)
    r=correr(e,lambda d:s.responder_oferta(d,ident,d.get(Usuario,10),aceptar=True),lambda d:s.procesar_tenant(d))
    assert ('http',409) in r
    with Session(e) as d:
        assert d.get(OfertaCita,ident).estado=='EXPIRADA'
        assert d.query(Cita).filter(Cita.estado!='CANCELADA').count()==0
        assert d.query(OfertaCita).filter_by(estado='PENDIENTE').count()==1


def test_dos_workers_misma_vacante(pg,monkeypatch):
    e,dia=pg
    with Session(e) as d:_,_,o=escenario(d,dia);ident=o.id;reloj=o.fecha_expiracion
    monkeypatch.setattr(s,'ahora',lambda:reloj)
    r=correr(e,lambda d:s.procesar_tenant(d),lambda d:s.procesar_tenant(d))
    assert all(x[0]=='ok' for x in r)
    with Session(e) as d:
        assert d.query(OfertaCita).count()==2
        assert d.query(OfertaCita).filter_by(estado='PENDIENTE').count()==1


def test_bloqueo_agenda_contra_oferta(pg):
    e,dia=pg
    with Session(e) as d:escenario(d,dia)
    r=correr(e,lambda d:configuracion.crear_bloqueo(d,1,SimpleNamespace(fecha=dia,hora_inicio=time(9),hora_fin=time(10),motivo=None),d.get(Usuario,1)),
        lambda d:s.procesar_tenant(d))
    assert ('http',409) in r


def test_paciente_mismo_horario_agendas_distintas(pg):
    e,dia=pg
    r=correr(e,lambda d:agendar(d,dia,paciente=101,medico=1).id,lambda d:agendar(d,dia,paciente=101,medico=2).id)
    assert sorted(x[0] for x in r)==['http','ok'] and ('http',409) in r


def test_reactivar_cancelada_no_pisa_oferta(pg):
    e,dia=pg
    with Session(e) as d:origen,_,_=escenario(d,dia);ident=origen.id
    r=correr(e,lambda d:citas.cambiar_estado_cita(d,ident,'PROGRAMADA',d.get(Usuario,1)),lambda d:s.procesar_tenant(d))
    assert ('http',409) in r


def test_migracion_restricciones_reales(pg):
    e,dia=pg
    with e.connect() as c:
        names=c.execute(text("SELECT indexname FROM pg_indexes WHERE schemaname='public' AND indexname LIKE 'uq_%'")).scalars().all()
        assert 'uq_oferta_cita_vacante_pendiente' in names
        assert c.scalar(text("SELECT count(*) FROM funcion WHERE nombre='Gestionar lista de espera'"))==1
        assert c.scalar(text("SELECT count(*) FROM pg_constraint WHERE conname='ck_vacante_cita_duracion'"))==1


def test_solicitudes_paciente_en_dos_agendas_solo_una_oferta_incompatible(pg):
    e,dia=pg
    with Session(e) as d:
        a=agendar(d,dia,paciente=103,medico=1);aid=a.id
        b=agendar(d,dia,paciente=102,medico=2);bid=b.id
    r=correr(e,lambda d:s.registrar_solicitud(d,datos(dia,medico=1),d.get(Usuario,10)).id,
        lambda d:s.registrar_solicitud(d,datos(dia,medico=2),d.get(Usuario,10)).id)
    assert all(x[0]=='ok' for x in r)
    r=correr(e,lambda d:citas.cancelar_cita(d,aid,d.get(Usuario,1)).id,lambda d:citas.cancelar_cita(d,bid,d.get(Usuario,1)).id)
    assert all(x[0]=='ok' for x in r)
    with Session(e) as d:assert d.query(OfertaCita).filter_by(estado='PENDIENTE').count()==1


def test_check_duracion_y_unicidad_son_de_base_de_datos(pg):
    from sqlalchemy.exc import IntegrityError
    e,dia=pg
    with Session(e) as d:
        agendar(d,dia)
        row=s.registrar_solicitud(d,datos(dia),d.get(Usuario,10))
        valores={k:getattr(row,k) for k in ('paciente_id','oftalmologo_id','fecha_preferida','hora_inicio_preferida',
            'hora_fin_preferida','fecha_solicitud','fecha_expiracion','fecha_actualizacion','estado')}
        d.add(ListaEspera(**valores))
        with pytest.raises(IntegrityError):d.commit()
        d.rollback()
        valores.update(paciente_id=102,hora_fin_preferida=time(9,10))
        d.add(ListaEspera(**valores))
        with pytest.raises(IntegrityError):d.commit()
        d.rollback()


def test_preflight_y_verificacion_completos_en_postgres(pg):
    e,_=pg
    root=Path(__file__).parents[1]/'database/tenant_migrations'
    connection=e.raw_connection()
    try:
        connection.driver_connection.autocommit=True
        with connection.cursor() as cursor:
            for nombre in ('000_preflight_lista_espera.sql','999_verify_lista_espera.sql'):
                cursor.execute((root/nombre).read_text(encoding='utf8'))
                while cursor.nextset():pass
    finally:
        connection.close()
