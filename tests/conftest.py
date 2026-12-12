"""The fixtures that tests of several packages share."""

from __future__ import annotations

import socket
from collections.abc import Callable

import pytest


@pytest.fixture
def cut_network(monkeypatch: pytest.MonkeyPatch) -> Callable[[], None]:
    """Returns a call that refuses every socket from then on, so a test proves what loads
    offline."""

    def refuse_network(*args: object, **kwargs: object) -> socket.socket:
        raise AssertionError('load opened a socket')

    def cut() -> None:
        monkeypatch.setattr(socket, 'socket', refuse_network)

    return cut
