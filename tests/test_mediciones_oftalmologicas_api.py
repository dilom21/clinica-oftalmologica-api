import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import Request
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.dependencies import get_db
from app.core.security import crear_access_token, crear_saas_access_token, decodificar_access_token
from app.main import app
from app.modules.gestion_historial_clinico.models.models import ConsultaClinica, Oftalmologo
from app.modules.gestion_historial_clinico.services import mediciones as servicio
from app.modules.gestion_pacientes.models.models import Paciente
from app.modules.gestion_usuarios_seguridad.models.models import Funcion, Accion, RolFuncion, Usuario
from tests.test_lista_espera_api import headers
from tests.test_mediciones_oftalmologicas import CUALITATIVA, PIO, REFRACCION, SNELLEN, lote
from tests.test_mediciones_oftalmologicas_postgres import bases_limpias, bases_mediciones  # noqa: F401

BASE = "/historial-clinico"
MEDICO = (2, 2)
PACIENTE = (10, 3)


@pytest.fixture
def api_mediciones(bases_limpias):
    def local_db(request: Request):
        token = request.headers.get("Authorization", "").removeprefix("Bearer ")
        claims = decodificar_access_token(token)
        tenant = claims["tenant_id"]
        with Session(bases_limpias[tenant], autoflush=False) as db:
            db.info["tenant_context"] = SimpleNamespace(tenant_database_id=tenant)
            yield db

    anteriores = app.dependency_overrides.copy()
    app.dependency_overrides[get_db] = local_db
    try:
        with TestClient(app) as client:
            yield client, bases_limpias
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(anteriores)


def llamada(client, method, ruta, *, actor=MEDICO, tenant=1, clave=None, **kwargs):
    auth = headers(*actor, tenant=tenant)
    if clave:
        auth["Idempotency-Key"] = clave
    return client.request(method, BASE + ruta, headers=auth, **kwargs)


class Ejemplos:
    def __init__(self, client):
        self.client = client
        self.registros = {}

    def verificar(self, titulo, method, ruta, esperado, **kwargs):
        response = llamada(self.client, method, ruta, **kwargs)
        assert response.status_code == esperado, response.text
        assert response.headers["Cache-Control"] == "private, no-store"
        self.registros[titulo] = {
            "method": method, "path": BASE + ruta,
            "request": kwargs.get("json"), "query": kwargs.get("params", {}),
            "request_headers": {"Idempotency-Key": kwargs["clave"]} if "clave" in kwargs else {},
            "status": response.status_code, "response": response.json(),
        }
        return response.json()

    def guardar_si_habilitado(self):
        if os.getenv("MEDICIONES_EXPORTAR_CONTRATOS") == "1":
            destino = Path(__file__).resolve().parents[1]/"docs/mediciones_oftalmologicas_contratos.json"
            destino.write_text(json.dumps({
                "fuente": "FastAPI TestClient y PostgreSQL temporal. JWT firmados sintéticos; resolución tenant de prueba.",
                "ejemplos": self.registros,
            }, ensure_ascii=False, indent=2) + "\n", encoding="utf8")


def visibilidad(revision, publicar=True):
    return {"visible_paciente": publicar, "revision_esperada": revision, "motivo": "Revisión de prueba"}


def test_contratos_integrales_y_revocacion(api_mediciones):
    client, _ = api_mediciones
    x = Ejemplos(client)
    body = lote({**SNELLEN, "observaciones_profesionales":"Nota privada sintética",
                "observaciones_paciente":"Observación compartida sintética"}, CUALITATIVA, PIO, REFRACCION)
    creado = x.verificar("registro_lote", "POST", "/consultas/1/mediciones", 201, clave="registro-1", json=body)
    agudeza, cualitativa, pio, refraccion = creado["mediciones"]
    assert agudeza["valor_numerico"] == "0.30103" and all(not m["visible_paciente"] for m in creado["mediciones"])
    identidad = agudeza["id"]
    examen_id = creado["examen_id"]
    profesional = x.verificar("consulta_profesional", "GET", "/consultas/1/mediciones", 200,
                              params={"page":1,"page_size":2})
    assert profesional["total"] == 4 and len(profesional["items"]) == 2
    assert x.verificar("historial_profesional", "GET", "/pacientes/101/mediciones", 200)["total"] == 4
    vacio = x.verificar("paciente_no_publicado", "GET", "/mis-mediciones", 200, actor=PACIENTE)
    assert vacio["total"] == 0
    privada = x.verificar("paciente_evolucion_privada", "GET", "/mi-evolucion-visual", 200,
                           actor=PACIENTE, params={"tipo": "AGUDEZA_VISUAL"})
    assert not privada["series"] and not privada["registros_no_graficables"]
    x.verificar("publicar", "PATCH", f"/mediciones/{identidad}/visibilidad", 200, json=visibilidad(1))
    x.verificar("publicar_cualitativo", "PATCH", f"/mediciones/{cualitativa['id']}/visibilidad", 200, json=visibilidad(1))
    autorizado = x.verificar("paciente_lista", "GET", "/mis-mediciones", 200, actor=PACIENTE)
    assert autorizado["total"] == 2
    assert "observaciones_profesionales" not in autorizado["items"][0]
    assert next(m for m in autorizado["items"] if m["id"] == identidad)["observaciones_paciente"] == "Observación compartida sintética"
    assert x.verificar("paciente_consulta", "GET", "/mi-informacion/consultas/1/mediciones", 200, actor=PACIENTE)["total"] == 2
    siguiente = x.verificar("segunda_consulta", "POST", "/consultas/2/mediciones", 201, clave="registro-2",
                             json=lote({**SNELLEN, "valor_original":{"snellen":"20/20"}}, fecha="2026-12-10T10:00:00-04:00"))
    otro_id = siguiente["mediciones"][0]["id"]
    x.verificar("publicar_segundo", "PATCH", f"/mediciones/{otro_id}/visibilidad", 200, json=visibilidad(1))
    evolucion = {"tipo":"AGUDEZA_VISUAL"}
    grafica = x.verificar("paciente_evolucion_con_cualitativo", "GET", "/mi-evolucion-visual", 200, actor=PACIENTE, params=evolucion)
    assert grafica["series"][0]["ultimo_id"] == otro_id and grafica["series"][0]["anterior_id"] == identidad
    assert grafica["registros_no_graficables"][0]["motivo"] == "CUALITATIVO"
    assert grafica["registros_no_graficables"][0]["medicion"]["valor_numerico"] is None
    x.verificar("eje_tabular", "GET", "/pacientes/101/evolucion-visual", 200, params={"tipo":"EJE"})
    x.verificar("revocar", "PATCH", f"/mediciones/{identidad}/visibilidad", 200, json=visibilidad(2, False))
    posterior = x.verificar("paciente_evolucion_revocada", "GET", "/mi-evolucion-visual", 200,
                           actor=PACIENTE, params=evolucion)
    assert posterior["series"][0]["anterior_id"] is None
    assert [p["medicion_id"] for s in posterior["series"] for p in s["puntos"]] == [otro_id]
    assert x.verificar("paciente_consulta_revocada", "GET", "/mi-informacion/consultas/1/mediciones", 200, actor=PACIENTE)["total"] == 1
    repetido = x.verificar("reenvio_tras_revocacion", "POST", "/consultas/1/mediciones", 200, json=body, clave="registro-1")
    assert repetido["operacion_id"] == creado["operacion_id"] and not repetido["mediciones"][0]["visible_paciente"]
    correccion = {"nueva_medicion":{**SNELLEN,"valor_original":{"snellen":"20/25"}},
                  "revision_esperada":3,"motivo":"Corrección sintética"}
    nueva = x.verificar("correccion", "POST", f"/mediciones/{identidad}/correcciones", 201, json=correccion, clave="correccion-1")
    assert nueva["mediciones"][0]["corrige_a_id"] == identidad
    assert not nueva["mediciones"][0]["visible_paciente"]
    cadena = x.verificar("versiones", "GET", f"/mediciones/{identidad}/versiones", 200)
    assert [m["numero_version"] for m in cadena["items"]] == [2,1]
    assert cadena["items"][1]["valor_original"]["snellen"] == "20/40"
    x.verificar("revision_obsoleta", "PATCH", f"/mediciones/{identidad}/visibilidad", 409, json=visibilidad(1))
    x.verificar("clave_conflictiva", "POST", "/consultas/1/mediciones", 409, json=lote(PIO), clave="registro-1")
    x.verificar("valor_invalido", "POST", "/consultas/1/mediciones", 422,
                json=lote({**PIO,"valor_numerico":"NaN"}), clave="invalido")
    x.verificar("consulta_ajena", "GET", "/mi-informacion/consultas/4/mediciones", 404, actor=PACIENTE)
    assert x.verificar("otro_tenant", "GET", "/mis-mediciones", 200, actor=PACIENTE, tenant=2)["total"] == 0
    assert llamada(client,"GET", f"/examenes/{examen_id}").status_code == 404
    assert llamada(client,"GET", f"/examenes/{examen_id}/resultados").status_code == 404
    assert llamada(client,"POST", f"/examenes/{examen_id}/resultados",
                   json={"resultado":"Prueba"}).status_code == 404
    cu25 = llamada(client,"GET", "/mi-informacion",actor=PACIENTE)
    assert cu25.status_code == 200, cu25.text
    assert "Nota privada sintética" not in cu25.text
    assert [i["nombre_examen"] for consulta in cu25.json()["consultas"] for i in consulta["examenes"]] == ["Examen histórico"]
    x.guardar_si_habilitado()


def test_seguridad_clinica_y_permisos(api_mediciones):
    client, engines = api_mediciones
    request = {"json": lote(PIO), "clave":"registro"}
    for actor in ((1,1),(50,4),PACIENTE):
        assert llamada(client,"POST","/consultas/1/mediciones",actor=actor,**request).status_code == 403
    for token in ("invalid", crear_access_token(2,2), crear_saas_access_token(1)):
        response = client.get(BASE+"/mis-mediciones",headers={"Authorization":"Bearer "+token})
        assert response.status_code == 401
    assert llamada(client,"POST","/consultas/3/mediciones",**request).status_code == 404
    assert llamada(client,"GET","/pacientes/102/mediciones").status_code == 404
    assert llamada(client,"GET","/mis-mediciones?paciente_id=102",actor=PACIENTE).status_code == 422
    creado = llamada(client,"POST","/consultas/1/mediciones",**request)
    assert creado.status_code == 201, creado.text
    ident = creado.json()["mediciones"][0]["id"]
    assert llamada(client,"GET","/consultas/1/mediciones",actor=(40,2)).json()["total"] == 1
    assert llamada(client,"PATCH",f"/mediciones/{ident}/visibilidad",actor=(40,2),json=visibilidad(1)).status_code == 404
    with Session(engines[1]) as db:
        funcion = db.scalar(select(Funcion).where(Funcion.nombre == "Gestionar mediciones oftalmológicas"))
        permiso = db.scalar(select(RolFuncion).where(RolFuncion.rol_id==2, RolFuncion.funcion_id==funcion.id))
        accion = permiso.accion_id
        permiso.accion_id = db.scalar(select(Accion.id).where(Accion.nombre=="LECTURA"))
        db.commit()
        try:
            assert llamada(client,"GET","/consultas/1/mediciones").status_code == 200
            assert llamada(client,"POST","/consultas/2/mediciones",**request).status_code == 403
        finally:
            permiso.accion_id = accion
            db.commit()

    for model, ident_modelo, actor, ruta in (
        (Usuario,2,MEDICO,"/consultas/1/mediciones"),
        (Oftalmologo,1,MEDICO,"/consultas/1/mediciones"),
        (Paciente,101,PACIENTE,"/mis-mediciones"),
        (ConsultaClinica,1,MEDICO,"/consultas/1/mediciones"),
    ):
        with Session(engines[1]) as db:
            row = db.get(model, ident_modelo)
            row.estado = False
            db.commit()
            try:
                assert llamada(client,"GET",ruta,actor=actor).status_code in {401,403,404}
            finally:
                row.estado = True
                db.commit()


def test_series_separadas_y_limite(api_mediciones, monkeypatch):
    client, _ = api_mediciones
    def post(consulta, clave, *datos):
        respuesta = llamada(client,"POST",f"/consultas/{consulta}/mediciones",clave=clave,json=lote(*datos))
        assert respuesta.status_code == 201, respuesta.text
    post(1,"uno",SNELLEN,{**SNELLEN,"ojo":"OI"},PIO,REFRACCION)
    post(2,"dos",{**SNELLEN,"condicion_medicion":"CON_CORRECCION"},
         {**SNELLEN,"valor_original":{"snellen":"6/12"},"distancia_cm":"450"},
         {**PIO,"metodo":"AIRE"}, {**PIO,"metodo":"DESCONOCIDO"},
         {**REFRACCION,"cilindro":"0.50","convencion_cilindro":"POSITIVO",
          "valor_original":{**REFRACCION["valor_original"],"cilindro":"0.50"}})
    def evolucion(tipo):
        r=llamada(client,"GET","/pacientes/101/evolucion-visual",params={"tipo":tipo})
        assert r.status_code==200,r.text
        return r.json()
    assert len(evolucion("AGUDEZA_VISUAL")["series"])==4
    pio=evolucion("PRESION_INTRAOCULAR")
    assert len(pio["series"])==2 and pio["registros_no_graficables"][0]["motivo"]=="METODO_DESCONOCIDO"
    assert len(evolucion("CILINDRO")["series"])==2
    assert all(p["valor_grafica"]=="0.000" for s in evolucion("ESFERA")["series"] for p in s["puntos"])
    eje=evolucion("EJE")
    assert not eje["series"] and all(i["motivo"]=="EJE_TABULAR" for i in eje["registros_no_graficables"])
    monkeypatch.setattr(servicio,"LIMITE_EVOLUCION",2)
    limitada=evolucion("AGUDEZA_VISUAL")
    assert limitada["truncado"] and sum(len(serie["puntos"]) for serie in limitada["series"])==2
    assert llamada(client,"GET","/pacientes/101/mediciones?page=3&page_size=20").json()["total"]==9


def test_openapi_diez_operaciones():
    paths = app.openapi()["paths"]
    rutas = [p for p in paths if p.startswith(BASE) and (
        p.endswith(("/mediciones","/mis-mediciones","evolucion-visual")) or "/mediciones/{id}/" in p)]
    assert sum(len(paths[r]) for r in rutas) == 10
