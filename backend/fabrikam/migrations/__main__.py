import asyncio
from importlib import import_module
from importlib.resources import files

from fabrikam.database import connect, database_url, fetch, write_lock


async def migrate(url: str) -> None:
    async with connect(url) as connection, connection.transaction():
        await write_lock(connection)
        await connection.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations (version text PRIMARY KEY)"
        )
        for migration in sorted(
            files(__package__).iterdir(), key=lambda item: item.name
        ):
            if not migration.name[:3].isdigit() or not migration.name.endswith(
                (".sql", ".py")
            ):
                continue
            if await fetch(
                connection,
                "SELECT version FROM schema_migrations WHERE version = %s",
                (migration.name,),
            ):
                continue
            if migration.name.endswith(".sql"):
                await connection.execute(migration.read_text(encoding="utf-8"))
            else:
                await import_module(f"{__package__}.{migration.name[:-3]}").apply(
                    connection
                )
            await connection.execute(
                "INSERT INTO schema_migrations (version) VALUES (%s)", (migration.name,)
            )


if __name__ == "__main__":
    asyncio.run(migrate(database_url()))
