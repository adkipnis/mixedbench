"""A suite's problems by id (#55): `suite.load` builds a problem from its pinned source on first
use, materializes it into the cache and checks its contract hash against the suite's list;
later calls load it from the cache. Every test that loads a problem but the first fetches a
source, so it is marked network.
`suite.select` (#193) picks candidates by their axes from the installed files alone, and a
seeded subset of the committed candidate list rebuilds from the pins."""

from __future__ import annotations

from collections.abc import Callable
from itertools import islice
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from mixedbench import registry, suite
from mixedbench.contract import Problem, contract_hash, materialize, stored_hash
from mixedbench.registry.row import read_csv, write_csv
from mixedbench.suite import members

SLEEPSTUDY = 'lme4/sleepstudy/1'
# suite 1.1's list, copied by hand
SLEEPSTUDY_HASH = '777efb72f535f1a6ee25a820f4ae6fb7772a8d771a767862f70903b957b9ccb7'
FIRST_TWO = {
    'lme4/Arabidopsis/1': '1a57c3f7f5e24ec7bd74ffb1f675d80b7719380f1daa5777b05ecbec714d9e7e',
    'lme4/Dyestuff/1': '7722471a340cedf5349996c1af94eaa1c7b31f7fea0f25cab2cf2b0fe3c5157d',
}


def test_an_id_outside_the_suite_raises_naming_it(tmp_path: Path) -> None:
    with pytest.raises(KeyError, match='lme4/sleepstudy/9'):
        suite.load('lme4/sleepstudy/9', tmp_path)


@pytest.mark.network
def test_a_problem_builds_to_its_listed_hash_then_loads_offline(
    tmp_path: Path, cut_network: Callable[[], None]
) -> None:
    """The first call fetches lme4 and builds; the second needs the cache alone."""
    built = suite.load(SLEEPSTUDY, tmp_path)
    cut_network()
    cached = suite.load(SLEEPSTUDY, tmp_path)
    assert contract_hash(built) == contract_hash(cached) == SLEEPSTUDY_HASH


@pytest.mark.network
def test_files_written_with_another_hash_are_rebuilt(tmp_path: Path) -> None:
    """Files an older contract wrote under the same id, here from a table one row short,
    are rebuilt from the pin rather than refused."""
    [row] = [row for row in registry.rows() if row.id == SLEEPSTUDY]
    table = registry.Tables(tmp_path).load(row)
    materialize(Problem.build(row, table.iloc[:-1]), tmp_path)
    assert stored_hash(SLEEPSTUDY, tmp_path) != SLEEPSTUDY_HASH
    problem = suite.load(SLEEPSTUDY, tmp_path)
    assert contract_hash(problem) == SLEEPSTUDY_HASH


@pytest.mark.network
def test_a_suites_problems_come_one_at_a_time_in_list_order(tmp_path: Path) -> None:
    """Lazily: taking the first two fetches lme4 alone, not the suite's few GB."""
    problems = suite.problems('1.1', tmp_path)
    first = {id: contract_hash(problem) for id, problem in islice(problems, 2)}
    assert list(first.items()) == list(FIRST_TWO.items())


@pytest.mark.network
def test_a_problem_that_builds_off_its_listed_hash_raises_and_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Where the source or the code moved: here the list moves instead, to a hash no build gives."""
    listed = tmp_path / 'list'
    listed.mkdir()
    moved = pd.DataFrame({'id': [SLEEPSTUDY], 'contract_hash': ['0' * 64]})
    write_csv(moved, listed / 'candidates.csv')

    def moved_list(version: suite.Version) -> Path:
        return listed

    monkeypatch.setattr(members, 'path', moved_list)
    with pytest.raises(ValueError, match=f'{SLEEPSTUDY} builds to contract hash'):
        suite.load(SLEEPSTUDY, tmp_path)
    assert stored_hash(SLEEPSTUDY, tmp_path) is None


# ==============================================================================================
# select
# ==============================================================================================
# each row's axes from its source's documentation (lme4's and ordinal's help pages): the rows,
# the design columns with `Intercept` and per factor the groups and their sizes
DYESTUFF = 'lme4/Dyestuff/1'
ARABIDOPSIS = 'lme4/Arabidopsis/1'
PASTES = 'lme4/Pastes/1'
WINE = 'ordinal/wine/1'
KNOWN = (DYESTUFF, SLEEPSTUDY, ARABIDOPSIS, PASTES, WINE)


@pytest.mark.parametrize(
    'id, axes',
    [
        pytest.param(
            DYESTUFF,
            {'tier': 'R', 'family': 'gaussian', 'grouping': 'single', 'n': 30, 'd': 1, 'factors': ('Batch',), 'm': (6,), 'q': (1,), 'n_i_min': (5,), 'n_i_max': (5,), 'fit': ('lme4',)},
            id='Dyestuff: six batches of five yields, intercepts only',
        ),
        pytest.param(
            SLEEPSTUDY,
            {'tier': 'R', 'family': 'gaussian', 'grouping': 'single', 'n': 180, 'd': 2, 'factors': ('Subject',), 'm': (18,), 'q': (2,), 'n_i_min': (10,), 'n_i_max': (10,), 'fit': ('lme4',)},
            id='sleepstudy: ten days of 18 subjects, a slope on Days',
        ),
        pytest.param(
            ARABIDOPSIS,
            {'tier': 'R', 'family': 'poisson', 'grouping': 'single', 'n': 625, 'd': 7, 'factors': ('gen',), 'm': (24,), 'q': (3,), 'n_i_min': (11,), 'n_i_max': (47,), 'fit': ()},
            id='Arabidopsis: 24 genotypes, slopes on nutrient and clipping lme4 does not converge on',
        ),
        pytest.param(
            PASTES,
            {'tier': 'R', 'family': 'gaussian', 'grouping': 'nested', 'n': 60, 'd': 1, 'factors': ('batch', 'batch:cask'), 'm': (10, 30), 'q': (1, 1), 'n_i_min': (6, 2), 'n_i_max': (6, 2), 'fit': ('lme4',)},
            id='Pastes: 30 casks within 10 batches',
        ),
        pytest.param(
            WINE,
            {'tier': 'R', 'family': 'cumulative', 'grouping': 'single', 'n': 72, 'd': 3, 'factors': ('judge',), 'm': (9,), 'q': (1,), 'n_i_min': (8,), 'n_i_max': (8,), 'fit': ()},
            id='wine: nine judges, an ordinal rating lme4 does not fit',
        ),
    ],
)  # fmt: skip
def test_select_without_axes_lists_each_candidate_with_its_axes(id: str, axes: dict) -> None:
    selected = suite.select()
    [row] = selected[selected['id'] == id].to_dict('records')
    assert row == {'id': id} | axes


@pytest.mark.parametrize(
    'axes, kept',
    [
        pytest.param({'q': 1}, {DYESTUFF, PASTES, WINE}, id='an int matches exactly'),
        pytest.param({'n': np.int64(30)}, {DYESTUFF}, id='a numpy int matches as an int'),
        pytest.param({'n': (100, None)}, {SLEEPSTUDY, ARABIDOPSIS}, id='a range with an open end'),
        pytest.param({'d': (2, 3)}, {SLEEPSTUDY, WINE}, id='a range includes both ends'),
        pytest.param({'family': ['gaussian', 'cumulative']}, {DYESTUFF, SLEEPSTUDY, PASTES, WINE}, id='a list of values'),
        pytest.param({'m': (11, None)}, {SLEEPSTUDY, ARABIDOPSIS}, id='every factor: Pastes has 10 batches, 30 casks'),
        pytest.param({'n_i': (None, 8)}, {DYESTUFF, PASTES, WINE}, id='every group: none of sleepstudy has fewer than 10'),
        pytest.param({'grouping': 'nested', 'tier': 'R'}, {PASTES}, id='two axes together'),
        pytest.param({'fit': 'lme4'}, {DYESTUFF, SLEEPSTUDY, PASTES}, id='lme4 fits no ordinal model and misses Arabidopsis'),
    ],
)  # fmt: skip
def test_select_keeps_the_known_rows_whose_axes_match(axes: dict, kept: set[str]) -> None:
    selected = suite.select(**axes)
    assert set(selected['id']) & set(KNOWN) == kept


@pytest.mark.parametrize(
    'axes, message',
    [
        pytest.param({'grouping': 'simple'}, "grouping 'simple' is none of single, nested, crossed, mixed", id='a misspelled value, named with the values'),
        pytest.param({'n': (100, 10)}, r'n \(100, 10\) is a reversed range', id='a reversed range'),
    ],
)  # fmt: skip
def test_select_raises_where_it_would_select_nothing_without_a_word(
    axes: dict, message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        suite.select(**axes)


def test_select_takes_its_axes_by_name_only() -> None:
    """By position, `select('R', 'gaussian', 'single', 1)` would set `n` to 1, not `q`."""
    with pytest.raises(TypeError):
        suite.select('R')


# ==============================================================================================
# the candidate list
# ==============================================================================================
# a seeded subset of the committed list, fetched afresh on every pull request
CANDIDATES = Path(__file__).parents[2] / 'suite' / '1.1' / 'candidates.csv'
SEED = 0
SUBSET = 20


@pytest.mark.network
def test_a_seeded_subset_of_the_candidates_rebuilds_to_its_hashes(tmp_path: Path) -> None:
    """The committed candidate list rebuilds from the pins (ADR 0003): each problem of the subset
    materializes to the hash the list records, in the three operating systems' matrix."""
    rows = {row.id: row for row in registry.rows()}
    subset = read_csv(CANDIDATES).sample(SUBSET, random_state=SEED)
    tables = registry.Tables(tmp_path)
    rebuilt = {}
    for id in subset['id']:
        row = rows[id]
        rebuilt[id] = materialize(Problem.build(row, tables.load(row)), tmp_path)
    committed = dict(zip(subset['id'], subset['contract_hash']))
    assert rebuilt == committed
