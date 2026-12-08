from types import SimpleNamespace
from datetime import time
import pytest
from fastapi import Request
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool
from app.main import app
from app.core.dependencies import get_db
from app.core.security import crear_tenant_access_token, crear_access_token, crear_saas_access_token, decodificar_access_token
from app.modules.gestion_usuarios_seguridad.models.models import Usuario
from app.modules.gestion_agenda_citas.services import lista_espera as s
from tests.lista_espera_support import crear_esquema, sembrar, permisos, agendar, datos, escenario

PREFIX='/agenda-citas/lista-espera'


def headers(user=10,rol=3,tenant=1):
    return {'Authorization':'Bearer '+crear_tenant_access_token(user,rol,tenant,tenant,f'TEST-{tenant}')}


@pytest.fixture
def api():
    engines={}
    dias={}
    for tenant in (1,2):
        e=create_engine('sqlite+pysqlite:///:memory:',poolclass=StaticPool,connect_args={'check_same_thread':False})
        crear_esquema(e)
        with Session(e) as db:
            dias[tenant]=sembrar(db);permisos(db);agendar(db,dias[tenant])
        engines[tenant]=e
    def local_db(request:Request):
        bearer=request.headers.get('Authorization','').removeprefix('Bearer ')
        try:claims=decodificar_access_token(bearer)
        except Exception:claims={}
        tenant=claims.get('tenant_id',1)
        with Session(engines.get(tenant,engines[1]),autoflush=False) as db:
            db.info['tenant_context']=SimpleNamespace(tenant_database_id=tenant)
            yield db
    anteriores=app.dependency_overrides.copy()
    app.dependency_overrides[get_db]=local_db
    try:
        with TestClient(app) as client:yield client,engines,dias
    finally:
        app.dependency_overrides.clear();app.dependency_overrides.update(anteriores)
        for e in engines.values():e.dispose()


def test_contrato_registro_listado_filtros_cancelacion(api):
    c,_,dias=api
    body=datos(dias[1]).model_dump(mode='json')
    r=c.post(PREFIX+'/solicitudes',json=body,headers=headers())
    assert r.status_code==201,r.text
    ident=r.json()['solicitud']['id']
    assert 'paciente_id' not in r.json()['solicitud'] and 'servidor_ahora' in r.json()
    assert c.post(PREFIX+'/solicitudes',json={**body,'paciente_id':102},headers=headers()).status_code==422
    assert c.post(PREFIX+'/solicitudes',json=body,headers=headers()).status_code==409
    assert c.get(PREFIX+'/mis-solicitudes',headers=headers()).json()['total']==1
    assert c.get(PREFIX+'/mis-solicitudes?page_size=101',headers=headers()).status_code==422
    admin=headers(1,1)
    r=c.get(PREFIX+f'/solicitudes?fecha={dias[1]}&oftalmologo_id=1&estado=ACTIVA',headers=admin)
    assert r.status_code==200 and r.json()['items'][0]['paciente_id']==101
    assert c.patch(PREFIX+f'/solicitudes/{ident}/cancelar',headers=headers(20)).status_code==404
    assert c.patch(PREFIX+f'/solicitudes/{ident}/cancelar',headers=admin).status_code==200


def test_jwt_tenant_roles_y_lectura_sin_escritura(api):
    c,_,dias=api
    for token in (crear_access_token(10,3),crear_saas_access_token(1),'invalid'):
        r=c.get(PREFIX+'/mis-ofertas',headers={'Authorization':'Bearer '+token})
        assert r.status_code==401,r.text
    assert c.get(PREFIX+'/mis-ofertas',headers=headers(1,1)).status_code==403
    assert c.get(PREFIX+'/solicitudes',headers=headers()).status_code==403
    r=c.post(PREFIX+'/solicitudes',json=datos(dias[1]).model_dump(mode='json'),headers=headers())
    ident=r.json()['solicitud']['id']
    assert c.get(PREFIX+'/solicitudes',headers=headers(60,5)).status_code==200
    assert c.patch(PREFIX+f'/solicitudes/{ident}/cancelar',headers=headers(60,5)).status_code==403


def test_aislamiento_bases_y_ofertas_aceptacion_admin_prohibida(api):
    c,engines,dias=api
    c.post(PREFIX+'/solicitudes',json=datos(dias[1]).model_dump(mode='json'),headers=headers())
    assert c.get(PREFIX+'/mis-solicitudes',headers=headers(tenant=2)).json()['total']==0
    from app.modules.gestion_agenda_citas.services import citas
    with Session(engines[1]) as db:
        citas.cancelar_cita(db,1,db.get(Usuario,1))
    r=c.get(PREFIX+'/mis-ofertas',headers=headers())
    assert r.status_code==200,r.text
    ident=r.json()['items'][0]['id']
    assert c.get(PREFIX+f'/ofertas/{ident}',headers=headers(20)).status_code==404
    assert c.get(PREFIX+f'/ofertas/{ident}',headers=headers(tenant=2)).status_code==404
    assert c.post(PREFIX+f'/ofertas/{ident}/aceptar',headers=headers(1,1)).status_code==403
    r=c.post(PREFIX+f'/ofertas/{ident}/aceptar',headers=headers())
    assert r.status_code==200,r.text
    assert r.json()['oferta']['estado']=='ACEPTADA' and r.json()['cita']['paciente_id']==101
    assert c.post(PREFIX+f'/ofertas/{ident}/aceptar',headers=headers()).json()['cita']['id']==r.json()['cita']['id']
    admin=headers(1,1)
    assert c.get(PREFIX+'/reasignaciones',headers=admin).json()['total']==1
    assert c.get(PREFIX+'/ofertas?estado=ACEPTADA',headers=admin).json()['total']==1
    assert c.get(PREFIX+'/indicadores',headers=admin).json()['ofertas_aceptadas']==1


def test_openapi_contiene_once_operaciones():
    paths={p:ops for p,ops in app.openapi()['paths'].items() if p.startswith(PREFIX)}
    assert sum(len(ops) for ops in paths.values())==11
