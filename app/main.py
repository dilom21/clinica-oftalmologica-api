from fastapi import FastAPI
from starlette.middleware.cors import CORSMiddleware

from app.modules.gestion_usuarios_seguridad.api.router import (
    router as seguridad_router,
)

from app.modules.gestion_pacientes.api.router import (
    router as pacientes_router,
)
from app.modules.gestion_historial_clinico.api.router import (
    router as historial_clinico_router,
)

from app.modules.gestion_agenda_citas.api.router import (
    router as agenda_router,
)
from app.modules.gestion_pagos.api.router import router as pagos_router
from app.modules.gestion_reportes.api.router import (
    router as reportes_router,
)
from app.modules.integracion_ia.api.router import router as ia_router
from app.modules.notificaciones_interaccion_chatbot.api.router import router as chatbot_router
from app.modules.administracion_saas.api.router import router as saas_router
from app.modules.gestion_servicios.api.router import router as servicios_router
from app.modules.gestion_inventario_proveedores.api.router import router as inventario_router
from app.modules.ia_predictiva.api.router import router as ia_predictiva_router
from app.modules.notificaciones_push.api.router import (
    router as notificaciones_push_router,
)
from app.modules.turnos_digitales.api.router import router as turnos_digitales_router
from app.modules.seguimiento_tratamientos.api.router import router as seguimiento_tratamientos_router

app = FastAPI(
    title="API Clínica Oftalmológica",
    version="1.0.0",
)

allowed_origins = [
    "http://localhost:4201",
    "http://127.0.0.1:4201",
    "http://localhost:4200",
    "http://127.0.0.1:4200",
    "https://clinica-oftalmologica-web.vercel.app",
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "Idempotency-Key"],
)


app.include_router(seguridad_router)
app.include_router(pacientes_router)
app.include_router(agenda_router)
app.include_router(historial_clinico_router)
app.include_router(pagos_router)
app.include_router(reportes_router)
app.include_router(ia_router)
app.include_router(chatbot_router)
app.include_router(saas_router)
app.include_router(servicios_router)
app.include_router(inventario_router)
app.include_router(ia_predictiva_router)
app.include_router(notificaciones_push_router)
app.include_router(turnos_digitales_router)
app.include_router(seguimiento_tratamientos_router)

@app.get("/")
def root():
    return {
        "mensaje": "API Clínica Oftalmológica funcionando correctamente"
    }
