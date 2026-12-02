from __future__ import annotations

import pytest

from lc_service.kb import ExtractionKnowledge
from tests.unit.amend.fixtures import repo_knowledge


@pytest.fixture(scope="session")
def knowledge() -> ExtractionKnowledge:
    return repo_knowledge()
