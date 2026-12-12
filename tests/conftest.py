"""The fixtures that tests of several packages share."""

from __future__ import annotations

import socket
from collections.abc import Callable

import pytest
from mixedbench.frequentist import Fit, Term


@pytest.fixture
def cut_network(monkeypatch: pytest.MonkeyPatch) -> Callable[[], None]:
    """Returns a call that refuses every socket from then on, so a test proves what loads
    offline."""

    def refuse_network(*args: object, **kwargs: object) -> socket.socket:
        raise AssertionError('load opened a socket')

    def cut() -> None:
        monkeypatch.setattr(socket, 'socket', refuse_network)

    return cut


def intercepts(variances: dict[str, float]) -> tuple[Term, ...]:
    """A random intercept per factor, as lme4 reads them back."""
    return tuple(Term(f, ('(Intercept)',), (v,), ((1.0,),)) for f, v in variances.items())


def nested(**fields) -> Fit:
    """A fit of `(1 | region/herd)` by hand, as lme4 reads it back with the inner factor named
    `herd:region`: the fixed part carries a variance of 1, region 1 and herd 0.5, the residual 1."""
    variances = {'herd:region': 0.5, 'region': 1.0}
    fitted = {
        'status': 'ok', 'seconds': 0.51234, 'n_obs': 14, 'fixed': {'(Intercept)': (500.0, 10.0)},
        'terms': intercepts(variances), 'variances': variances, 'sigma2_fixed': 1.0,
        'sd_eta': 1.5, 'max_abs_eta': 3.25, 'sigma': 1.0, 'sigma2_distribution': 0.0,
    }  # fmt: skip
    return Fit(**(fitted | fields))
