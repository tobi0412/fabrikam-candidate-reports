import argparse
import asyncio
import getpass
from os import environ

from argon2 import PasswordHasher

from fabrikam.database import Connection, connect, database_url, new_id, write_lock

password_hasher = PasswordHasher()


async def store_account(
    connection: Connection, username: str, password: str, role: str
) -> None:
    await connection.execute(
        """
        INSERT INTO accounts (id, username, password_hash, role) VALUES (%s, %s, %s, %s)
        ON CONFLICT (username) DO UPDATE SET password_hash = EXCLUDED.password_hash,
                                              role = EXCLUDED.role
        """,
        (new_id(), username, password_hasher.hash(password), role),
    )


async def seed_account(url: str, username: str, password: str, role: str) -> None:
    async with connect(url) as connection, connection.transaction():
        await write_lock(connection)
        await store_account(connection, username, password, role)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Provision or reset a named portal account."
    )
    parser.add_argument("username")
    parser.add_argument("role", choices=["Consultant", "Manager"])
    parser.add_argument("--password-env", metavar="VARIABLE")
    args = parser.parse_args()
    url = database_url()
    password = environ[args.password_env] if args.password_env else getpass.getpass()
    if not args.username.strip() or not password:
        parser.error("A username and password are required.")
    asyncio.run(seed_account(url, args.username.strip(), password, args.role))


if __name__ == "__main__":
    main()
