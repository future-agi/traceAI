import os
import sys
from pathlib import Path

import pytest

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from _attachment_core_helpers import F01, TransportDouble, capability, f01, make_manager  # noqa: E402, F401


@pytest.fixture(autouse=True)
def clean_attachment_env(monkeypatch):
    for key in list(os.environ):
        if key.startswith(("FI_ATTACHMENTS_", "FI_HIDE_")) or key == "FI_PII_REDACTION":
            monkeypatch.delenv(key, raising=False)


@pytest.fixture
def transport():
    return TransportDouble()


@pytest.fixture
def manager(transport):
    manager = make_manager(transport)
    yield manager
    transport.release.set()
    transport.block_forever = False
    manager.shutdown(2)
