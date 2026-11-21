from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from os import environ
from uuid import uuid4

import psycopg
from dotenv import load_dotenv
from psycopg.rows import DictRow, dict_row

type Connection = psycopg.AsyncConnection[DictRow]

# The application lock orders mutations that share the template and job state.
WRITE_LOCK = 5817793378200570201
WORKER_LOCK = 5817793378200570202


def database_url() -> str:
    load_dotenv()
    return environ["DATABASE_URL"]


def now_utc() -> datetime:
    return datetime.now(UTC)


def new_id() -> str:
    return uuid4().hex


async def fetch(
    connection: Connection, sql: str, params: tuple[object, ...] = ()
) -> DictRow | None:
    cursor = await connection.execute(sql, params)
    return await cursor.fetchone()


async def rows(
    connection: Connection, sql: str, params: tuple[object, ...] = ()
) -> list[DictRow]:
    cursor = await connection.execute(sql, params)
    return await cursor.fetchall()


@asynccontextmanager
async def connect(url: str) -> AsyncIterator[Connection]:
    async with await psycopg.AsyncConnection.connect(
        url, autocommit=True, row_factory=dict_row
    ) as connection:
        yield connection


async def write_lock(connection: Connection) -> None:
    await connection.execute("SELECT pg_advisory_xact_lock(%s)", (WRITE_LOCK,))
