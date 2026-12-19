from pathlib import Path

import pytest

from chaosagent.data import generate


@pytest.fixture(scope="session")
def healthy(tmp_path_factory) -> Path:
    return generate(tmp_path_factory.mktemp("lake") / "healthy")
