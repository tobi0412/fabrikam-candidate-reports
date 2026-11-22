import pytest
from fabrikam.docx import reflection


@pytest.fixture
def stub_template_reflection(monkeypatch: pytest.MonkeyPatch) -> None:
    """Isolate tests whose scripted responses exercise only the initial mapping or repair."""

    async def approve(*_args: object) -> tuple[reflection.Omission, ...]:
        return ()

    monkeypatch.setattr(reflection, "_reflect_batch", approve)
