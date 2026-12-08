r"""Pruebas locales: ignora .env, bloquea PostgreSQL salvo DSN de test explícito.

Uso: venv\Scripts\python.exe -B scripts/run_backend_tests.py -q tests/...
No abre conexiones por sí mismo. PostgreSQL opt-in exige host loopback y nombre
si2_sprint5_test; el fixture real crea/limpia solamente su esquema de pruebas.
"""
import os
import socket
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.update(DATABASE_URL="sqlite+pysqlite:///:memory:", JWT_SECRET_KEY="sprint5-isolated-tests-only-key-32bytes",
    JWT_ALGORITHM="HS256", PASSWORD_RESET_URL_BASE="http://localhost/reset", GMAIL_CLIENT_ID="test",
    GMAIL_CLIENT_SECRET="test", GMAIL_REFRESH_TOKEN="test", GMAIL_SENDER_EMAIL="test@example.test",
    APP_ENV="test", ENVIRONMENT="test", ENV="test", RENDER="false", RESEND_DEMO_MODE="false", EMAIL_TEST="")
import dotenv
dotenv.load_dotenv = lambda *a, **k: False
original_connect = socket.socket.connect


def local_connect(sock, address):
    if isinstance(address, tuple) and address[0] in ("127.0.0.1", "localhost", "::1"):
        return original_connect(sock, address)
    raise RuntimeError("La prueba intentó una conexión externa")


socket.socket.connect = local_connect
from sqlalchemy import event
from sqlalchemy.engine import Engine, make_url


@event.listens_for(Engine, "do_connect")
def local_database(dialect, conn_rec, args, kwargs):
    if dialect.name == "sqlite":
        return
    allowed = os.getenv("LISTA_ESPERA_TEST_DATABASE_URL")
    if dialect.name == "postgresql" and allowed:
        url = make_url(allowed)
        if url.host in ("127.0.0.1", "localhost", "::1") and url.database == "si2_sprint5_test":
            if kwargs.get("host") == url.host and str(kwargs.get("port", 5432)) == str(url.port or 5432) and kwargs.get("dbname") == url.database:
                return
    raise RuntimeError("PostgreSQL no autorizado para las pruebas")


if __name__ == "__main__":
    import pytest
    raise SystemExit(pytest.main(["-p", "no:cacheprovider", *sys.argv[1:]]))
