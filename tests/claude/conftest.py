"""Made-up sessions for the tests of the judged run."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from judged_bench import Bench


@pytest.fixture
def bench(tmp_path: Path) -> Any:
    made: list[Bench] = []

    def make(name: str) -> Bench:
        folder = tmp_path / str(len(made))
        folder.mkdir()
        made.append(Bench(name, folder))
        return made[-1]

    yield make
    for one in made:
        one.stand.close()
