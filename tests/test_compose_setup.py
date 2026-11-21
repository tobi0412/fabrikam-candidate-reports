import pytest
from fabrikam.accounts import password_hasher, seed_account
from fabrikam.compose_setup import configured_accounts, setup
from fabrikam.database import connect, fetch

from tests.test_portal import database

__all__ = ["database"]


@pytest.mark.parametrize(
    "settings",
    [
        {"LOCAL_MANAGER_USERNAME": "local-manager"},
        {"LOCAL_CONSULTANT_PASSWORD": "local-password"},
        {"LOCAL_MANAGER_ACCOUNTS": '{"username":"manager","password":"invalid-shape"}'},
        {"LOCAL_MANAGER_ACCOUNTS": '[{"username":"manager","password":""}]'},
        {"LOCAL_CONSULTANT_ACCOUNTS": '[{"username":" ","password":"sample"}]'},
        {
            "LOCAL_MANAGER_USERNAME": "same-user",
            "LOCAL_MANAGER_PASSWORD": "manager-password",
            "LOCAL_CONSULTANT_USERNAME": " same-user ",
            "LOCAL_CONSULTANT_PASSWORD": "consultant-password",
        },
        {
            "LOCAL_MANAGER_ACCOUNTS": '[{"username":"same-user","password":"one"},'
            '{"username":" same-user ","password":"two"}]',
        },
        {
            "LOCAL_MANAGER_ACCOUNTS": '[{"username":"same-user","password":"one"}]',
            "LOCAL_CONSULTANT_USERNAME": "same-user",
            "LOCAL_CONSULTANT_PASSWORD": "two",
        },
    ],
)
def test_config_rejects_incomplete_pairs_and_shared_usernames(
    settings: dict[str, str],
) -> None:
    with pytest.raises(ValueError):
        configured_accounts(settings)


def test_blank_config_leaves_accounts_unmanaged() -> None:
    assert configured_accounts({}) == []


def test_malformed_credentials_do_not_appear_in_error() -> None:
    secret = "synthetic-password"
    with pytest.raises(ValueError) as error:
        configured_accounts({"LOCAL_MANAGER_ACCOUNTS": f'[{{"password":"{secret}"}}]'})
    assert "LOCAL_MANAGER_ACCOUNTS" in str(error.value)
    assert secret not in str(error.value)


@pytest.mark.parametrize("database", ["prototype"], indirect=True)
async def test_setup_applies_pending_migrations_and_updates_accounts(
    database: str,
) -> None:
    settings = {
        "LOCAL_MANAGER_USERNAME": "local-manager",
        "LOCAL_MANAGER_PASSWORD": "manager-password",
        "LOCAL_MANAGER_ACCOUNTS": '[{"username":"second-manager","password":"second-password"}]',
        "LOCAL_CONSULTANT_USERNAME": "local-consultant",
        "LOCAL_CONSULTANT_PASSWORD": "consultant-password",
    }
    query = "SELECT id, role, password_hash FROM accounts WHERE username = %s"
    await setup(database, configured_accounts(settings))
    async with connect(database) as connection:
        manager = await fetch(connection, query, ("local-manager",))
        second_manager = await fetch(connection, query, ("second-manager",))
        consultant = await fetch(connection, query, ("local-consultant",))
        assert manager and manager["role"] == "Manager"
        assert second_manager and second_manager["role"] == "Manager"
        assert password_hasher.verify(
            second_manager["password_hash"], "second-password"
        )
        assert consultant and consultant["role"] == "Consultant"
        assert password_hasher.verify(manager["password_hash"], "manager-password")
        assert password_hasher.verify(
            consultant["password_hash"], "consultant-password"
        )
        assert await fetch(
            connection,
            "SELECT version FROM schema_migrations WHERE version = '004_cv_revision_selection.sql'",
        )

    await setup(database, configured_accounts(settings))
    async with connect(database) as connection:
        assert await fetch(connection, query, ("local-manager",)) == manager

    settings["LOCAL_MANAGER_PASSWORD"] = "updated-password"
    await setup(database, configured_accounts(settings))
    async with connect(database) as connection:
        updated = await fetch(connection, query, ("local-manager",))
        assert updated and updated["id"] == manager["id"]
        assert password_hasher.verify(updated["password_hash"], "updated-password")
        assert await fetch(connection, query, ("local-consultant",)) == consultant


async def test_conflicting_role_rolls_back_account_changes(database: str) -> None:
    await seed_account(database, "existing-manager", "existing-password", "Manager")
    settings = {
        "LOCAL_MANAGER_USERNAME": "new-manager",
        "LOCAL_MANAGER_PASSWORD": "manager-password",
        "LOCAL_CONSULTANT_USERNAME": "existing-manager",
        "LOCAL_CONSULTANT_PASSWORD": "consultant-password",
    }
    with pytest.raises(ValueError, match="has a different role"):
        await setup(database, configured_accounts(settings))
    async with connect(database) as connection:
        query = "SELECT role, password_hash FROM accounts WHERE username = %s"
        assert await fetch(connection, query, ("new-manager",)) is None
        manager = await fetch(connection, query, ("existing-manager",))
        assert manager and manager["role"] == "Manager"
        assert password_hasher.verify(manager["password_hash"], "existing-password")
