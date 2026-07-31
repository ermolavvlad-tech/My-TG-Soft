from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from tg_parser_bot.database import Database


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Database]:
    repository = Database(tmp_path / "test.sqlite3")
    repository.initialize()
    yield repository
    repository.close()
