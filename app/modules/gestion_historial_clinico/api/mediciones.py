from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Path, Query, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from sqlalchemy.orm import Session

from app.core.dependencies import (ACCION_ESCRITURA, ACCION_LECTURA, get_db,
                                   get_tenant_claims, obtener_usuario_actual, requerir_permiso)
from app.modules.gestion_historial_clinico.schemas import mediciones as dto
from app.modules.gestion_historial_clinico.services import mediciones as servicio
from app.modules.gestion_usuarios_seguridad.models.models import Usuario

CACHE_HEADERS = {"Cache-Control": "private, no-store"}


class RutaClinica(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def sin_cache(request):
            try:
                response = await handler(request)
            except RequestValidationError as exc:
                detail = [{key: err[key] for key in ("loc", "msg", "type")} for err in exc.errors()]
                return JSONResponse({"detail": detail}, status_code=422, headers=CACHE_HEADERS)
            except HTTPException as exc:
                exc.headers = {**(exc.headers or {}), **CACHE_HEADERS}
                raise
            response.headers.update(CACHE_HEADERS)
            return response

        return sin_cache


router = APIRouter(route_class=RutaClinica, dependencies=[Depends(get_tenant_claims)])
DB = Annotated[Session, Depends(get_db)]
Id = Annotated[int, Path(gt=0, le=2**63 - 1)]
Clave = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128,
                              pattern=r"^[A-Za-z0-9._:-]+$")]
Lectura = Annotated[Usuario, Depends(requerir_permiso("Gestionar mediciones oftalmológicas", ACCION_LECTURA))]
Escritura = Annotated[Usuario, Depends(requerir_permiso("Gestionar mediciones oftalmológicas", ACCION_ESCRITURA))]
Evolucion = Annotated[Usuario, Depends(requerir_permiso("Consultar evolución oftalmológica", ACCION_LECTURA))]
Paciente = Annotated[Usuario, Depends(obtener_usuario_actual)]
ListaProfesional = dto.Listado[dto.MedicionProfesional]
ListaPaciente = dto.Listado[dto.MedicionPaciente]


@router.post("/consultas/{id}/mediciones", status_code=201, response_model=dto.OperacionRespuesta,
             responses={200: {"model": dto.OperacionRespuesta}})
def registrar_lote(id: Id, datos: dto.Lote, clave: Clave, db: DB, usuario: Escritura, response: Response):
    resultado, repetida = servicio.registrar_lote(db, usuario, id, datos, clave)
    if repetida:
        response.status_code = 200
    return resultado


@router.get("/consultas/{id}/mediciones", response_model=ListaProfesional)
def listar_consulta(id: Id, datos: Annotated[dto.PaginaConsulta, Query()], db: DB, usuario: Lectura):
    return servicio.listar_consulta(db, usuario, id, datos)


@router.get("/pacientes/{id}/mediciones", response_model=ListaProfesional)
def listar_historial(id: Id, datos: Annotated[dto.Pagina, Query()], db: DB, usuario: Lectura):
    return servicio.listar_historial(db, usuario, id, datos)


@router.get("/pacientes/{id}/evolucion-visual", response_model=dto.Evolucion)
def evolucion(id: Id, datos: Annotated[dto.EvolucionFiltro, Query()], db: DB, usuario: Evolucion):
    return servicio.consultar_evolucion(db, usuario, id, datos)


@router.post("/mediciones/{id}/correcciones", status_code=201, response_model=dto.OperacionRespuesta,
             responses={200: {"model": dto.OperacionRespuesta}})
def corregir(id: Id, datos: dto.Correccion, clave: Clave, db: DB, usuario: Escritura, response: Response):
    resultado, repetida = servicio.corregir_medicion(db, usuario, id, datos, clave)
    if repetida:
        response.status_code = 200
    return resultado


@router.get("/mediciones/{id}/versiones", response_model=ListaProfesional)
def versiones(id: Id, datos: Annotated[dto.Pagina, Query()], db: DB, usuario: Lectura):
    return servicio.listar_versiones(db, usuario, id, datos)


@router.patch("/mediciones/{id}/visibilidad", response_model=dto.VisibilidadRespuesta)
def visibilidad(id: Id, datos: dto.Visibilidad, db: DB, usuario: Escritura):
    return servicio.cambiar_visibilidad(db, usuario, id, datos)


@router.get("/mis-mediciones", response_model=ListaPaciente)
def mis_mediciones(datos: Annotated[dto.Pagina, Query()], db: DB, usuario: Paciente):
    return servicio.listar_mis_mediciones(db, usuario, datos)


@router.get("/mi-informacion/consultas/{id}/mediciones", response_model=ListaPaciente)
def mis_mediciones_consulta(id: Id, datos: Annotated[dto.Pagina, Query()], db: DB, usuario: Paciente):
    return servicio.listar_mis_mediciones(db, usuario, datos, consulta_id=id)


@router.get("/mi-evolucion-visual", response_model=dto.Evolucion)
def mi_evolucion(datos: Annotated[dto.EvolucionFiltro, Query()], db: DB, usuario: Paciente):
    return servicio.consultar_mi_evolucion(db, usuario, datos)
