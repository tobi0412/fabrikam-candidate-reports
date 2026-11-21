import asyncio
import os
from time import sleep

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import TupleRow

from fabrikam.database import database_url
from fabrikam.migrations.__main__ import migrate


def local_connection_parameters(url: str) -> dict[str, str]:
    try:
        parameters = conninfo_to_dict(url)
    except psycopg.ProgrammingError:
        raise ValueError("Check the DATABASE_URL connection string in .env.") from None
    hostaddr = parameters.get("hostaddr", os.environ.get("PGHOSTADDR", ""))
    if (
        parameters.get("host") not in {"localhost", "127.0.0.1", "::1"}
        or hostaddr not in {"", "127.0.0.1", "::1"}
        or "service" in parameters
        or "PGSERVICE" in os.environ
    ):
        raise ValueError("Set DATABASE_URL to a local PostgreSQL server.")
    if (
        not parameters.get("user")
        or parameters.get("password") in {None, "", "replace-me"}
        or parameters.get("dbname") in {None, "", "postgres", "template0", "template1"}
    ):
        raise ValueError(
            "Set a development database, role, and password in DATABASE_URL."
        )
    return parameters


def connect_admin(port: str) -> psycopg.Connection[TupleRow]:
    socket = os.environ.get("PGHOST", "/tmp")
    if not socket.startswith("/") or "," in socket:
        raise ValueError("Set PGHOST to the local PostgreSQL socket directory.")

    for attempt in range(10):
        try:
            return psycopg.connect(
                host=socket,
                hostaddr="",
                port=port,
                dbname="postgres",
                connect_timeout=2,
                autocommit=True,
            )
        except psycopg.OperationalError:
            if attempt == 9:
                break
            sleep(1)
    raise ValueError(
        "Could not connect to local PostgreSQL. Start it and check PGHOST and PGUSER."
    )


def provision(admin: psycopg.Connection[TupleRow], parameters: dict[str, str]) -> None:
    role = parameters["user"]
    database = parameters["dbname"]
    admin.execute(
        "SELECT pg_advisory_lock(hashtextextended('fabrikam local setup', 0))"
    )
    if (
        admin.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone()
        is None
    ):
        admin.execute(
            sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                sql.Identifier(role), sql.Literal(parameters["password"])
            )
        )
    if (
        admin.execute(
            "SELECT 1 FROM pg_database WHERE datname = %s", (database,)
        ).fetchone()
        is None
    ):
        admin.execute(
            sql.SQL("CREATE DATABASE {} OWNER {}").format(
                sql.Identifier(database), sql.Identifier(role)
            )
        )


def main() -> None:
    try:
        url = database_url()
        parameters = local_connection_parameters(url)
        port = parameters.get("port") or os.environ.get("PGPORT") or "5432"
        with connect_admin(port) as admin:
            provision(admin, parameters)
        asyncio.run(migrate(url))
    except KeyError:
        raise SystemExit("Set DATABASE_URL in .env. See .env.example.") from None
    except ValueError as error:
        raise SystemExit(str(error)) from None
    except psycopg.OperationalError:
        raise SystemExit(
            "Could not connect as the app role. Check the credentials in DATABASE_URL."
        ) from None
    except psycopg.Error as error:
        raise SystemExit(
            f"Local database setup failed. Check database ownership and privileges (SQLSTATE {error.sqlstate})."
        ) from None
    print("Local PostgreSQL database is ready.")


if __name__ == "__main__":
    main()
