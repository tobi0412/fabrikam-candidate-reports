from unittest.mock import Mock

import psycopg
import pytest
from fabrikam import local_db


@pytest.mark.parametrize(
    "url",
    [
        "not a connection string",
        "postgresql://fabrikam:secret@db.example.test/demo",
        "postgresql://fabrikam:secret@localhost/demo?hostaddr=192.0.2.1",
        "postgresql://fabrikam:secret@localhost/demo?service=external",
        "postgresql://fabrikam:replace-me@localhost/demo",
        "postgresql://fabrikam:secret@localhost/postgres",
    ],
)
def test_setup_refuses_unsafe_or_incomplete_database_urls(url: str) -> None:
    with pytest.raises(ValueError):
        local_db.local_connection_parameters(url)


def test_setup_reads_the_configured_database_and_password(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("PGHOSTADDR", raising=False)
    monkeypatch.delenv("PGSERVICE", raising=False)
    parameters = local_db.local_connection_parameters(
        "postgresql://fabrikam:example%40password@[::1]:5433/custom_database"
    )
    assert parameters["dbname"] == "custom_database"
    assert parameters["user"] == "fabrikam"
    assert parameters["password"] == "example@password"
    assert parameters["port"] == "5433"


def test_admin_connection_waits_for_postgres(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PGHOST", "/tmp")
    connection = Mock()
    connect = Mock(side_effect=[psycopg.OperationalError(), connection])
    monkeypatch.setattr(local_db.psycopg, "connect", connect)
    pause = Mock()
    monkeypatch.setattr(local_db, "sleep", pause)

    assert local_db.connect_admin("5433") is connection
    assert connect.call_count == 2
    assert connect.call_args.kwargs["port"] == "5433"
    pause.assert_called_once()
