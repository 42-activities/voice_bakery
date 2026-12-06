from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace

import pytest

from bakery import catalog
from bakery.db import DUBAI_TZ, Database
from bakery.tools import Toolbox
from tests import sample_catalog

NOW = datetime(2026, 12, 6, 10, 0, tzinfo=DUBAI_TZ)  # a Sunday morning


@pytest.fixture(autouse=True)
def _sample_catalog(monkeypatch):
    """Every test runs against the fixed sample catalog, not the live menu."""
    for name in sample_catalog.NAMES:
        monkeypatch.setattr(catalog, name, getattr(sample_catalog, name))


@pytest.fixture
def db(tmp_path):
    return Database(str(tmp_path / "test.db"))


@pytest.fixture
def toolbox(db):
    return Toolbox(db, now_fn=lambda: NOW, language="en")


# ---- a scripted stand-in for client.beta.messages.stream(...)
def text_block(t):
    return SimpleNamespace(type="text", text=t)


def tool_block(name, inp, id_="tu_1"):
    return SimpleNamespace(type="tool_use", name=name, input=inp, id=id_)


def message(*blocks, stop_reason=None):
    if stop_reason is None:
        stop_reason = "tool_use" if any(b.type == "tool_use" for b in blocks) else "end_turn"
    return SimpleNamespace(content=list(blocks), stop_reason=stop_reason)


class _Stream:
    def __init__(self, msg):
        self.msg = msg

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def __iter__(self):
        for b in self.msg.content:
            if b.type == "text":
                yield SimpleNamespace(type="text", text=b.text)

    def get_final_message(self):
        return self.msg


class FakeClient:
    """Each stream() call pops the next scripted item: a message, or an exception to raise."""

    def __init__(self, script):
        self.script = list(script)
        self.requests = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(stream=self._stream))

    def _stream(self, **kwargs):
        self.requests.append({**kwargs, "messages": list(kwargs["messages"])})
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return _Stream(item)
