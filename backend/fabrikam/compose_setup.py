import asyncio
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from os import environ
from typing import Annotated

import psycopg
from argon2.exceptions import VerifyMismatchError
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    StringConstraints,
    TypeAdapter,
    ValidationError,
)

from fabrikam.accounts import password_hasher, store_account
from fabrikam.database import connect, database_url, fetch, write_lock
from fabrikam.migrations.__main__ import migrate


class AccountCredentials(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)

    username: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
    password: SecretStr = Field(min_length=1)


ACCOUNT_LIST = TypeAdapter(list[AccountCredentials])


@dataclass(frozen=True)
class LocalAccount:
    username: str
    password: str = field(repr=False)
    role: str


def configured_accounts(settings: Mapping[str, str]) -> list[LocalAccount]:
    accounts: list[LocalAccount] = []
    for role in ("Manager", "Consultant"):
        prefix = f"LOCAL_{role.upper()}"
        list_var = f"{prefix}_ACCOUNTS"
        username_var = f"{prefix}_USERNAME"
        password_var = f"{prefix}_PASSWORD"
        account_list = settings.get(list_var, "").strip()
        if account_list:
            try:
                credentials = ACCOUNT_LIST.validate_json(account_list)
            except ValidationError:
                raise ValueError(
                    f"{list_var} must be a JSON array of username and password objects."
                ) from None
            accounts.extend(
                LocalAccount(user.username, user.password.get_secret_value(), role)
                for user in credentials
            )

        username = settings.get(username_var, "").strip()
        password = settings.get(password_var, "")
        if username and password:
            accounts.append(LocalAccount(username, password, role))
        elif username or password:
            raise ValueError(f"Set both {username_var} and {password_var}.")
    if len({account.username for account in accounts}) != len(accounts):
        raise ValueError("Use a unique username for each configured portal account.")
    return accounts


async def setup(url: str, accounts: Sequence[LocalAccount]) -> None:
    await migrate(url)
    if not accounts:
        return
    async with connect(url) as connection, connection.transaction():
        await write_lock(connection)
        for account in accounts:
            existing = await fetch(
                connection,
                "SELECT role, password_hash FROM accounts WHERE username = %s",
                (account.username,),
            )
            if existing is not None:
                if existing["role"] != account.role:
                    raise ValueError(
                        f"The configured {account.role} username has a different role."
                    )
                try:
                    password_hasher.verify(existing["password_hash"], account.password)
                except VerifyMismatchError:
                    pass
                else:
                    continue
            await store_account(
                connection, account.username, account.password, account.role
            )


def main() -> None:
    try:
        url = database_url()
        asyncio.run(setup(url, configured_accounts(environ)))
    except ValueError as error:
        raise SystemExit(str(error)) from None
    except psycopg.Error as error:
        detail = f" (SQLSTATE {error.sqlstate})" if error.sqlstate else ""
        raise SystemExit(f"Compose database setup failed{detail}.") from None
    print("Compose database setup complete.")


if __name__ == "__main__":
    main()
