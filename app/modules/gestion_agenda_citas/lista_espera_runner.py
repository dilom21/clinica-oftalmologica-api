"""Procesador durable sin Firebase: --empresa CODIGO --once o --todas."""
import argparse
import logging
import signal
import threading


def main(argv=None):
    parser = argparse.ArgumentParser(description="Expirar y reasignar ofertas sin Firebase")
    grupo = parser.add_mutually_exclusive_group(required=True)
    grupo.add_argument("--empresa")
    grupo.add_argument("--todas", action="store_true")
    parser.add_argument("--once", action="store_true", help="Ejecutar un ciclo y terminar")
    parser.add_argument("--intervalo", type=int, default=60)
    args = parser.parse_args(argv)
    if not 5 <= args.intervalo <= 3600:
        parser.error("--intervalo debe estar entre 5 y 3600 segundos")
    from app.modules.notificaciones_push.orquestador import FuenteSesionesControlPlane
    from app.modules.notificaciones_push.worker_runner import listar_empresas_activas
    from app.modules.gestion_agenda_citas.services.lista_espera import procesar_tenant
    from app.modules.gestion_agenda_citas.repositories.lista_espera import habilitada
    logging.basicConfig(level=logging.INFO)
    log = logging.getLogger(__name__)
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    while not stop.is_set():
        fallos = 0
        try:
            codigos = listar_empresas_activas() if args.todas else [args.empresa]
        except Exception as exc:
            log.error("No se pudo resolver el Control Plane; tipo=%s", type(exc).__name__)
            if args.once:
                return 1
            stop.wait(args.intervalo)
            continue
        for codigo in codigos:
            sesiones = None
            try:
                sesiones = FuenteSesionesControlPlane(codigo).abrir()
                if not habilitada(sesiones.db):
                    log.info("Tenant pendiente de migración; ciclo omitido")
                    continue
                log.info("Ciclo lista de espera: %s", procesar_tenant(sesiones.db))
            except Exception as exc:
                fallos += 1
                log.error("Ciclo lista de espera falló; tipo=%s", type(exc).__name__)
            finally:
                if sesiones is not None:
                    sesiones.cerrar()
        if args.once:
            return int(fallos > 0)
        stop.wait(args.intervalo)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
