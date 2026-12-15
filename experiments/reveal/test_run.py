"""Checks run.py's plan: the fits of a batch, and the fits a rerun skips. Run by hand from the
repo root:

    uv run pytest experiments/reveal/test_run.py
"""

import sys
from collections import Counter
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).parent))  # run.py is a script, not a package module

from mixedbench.contract import digest_id
from mixedbench.contract.problem import RANKS
from mixedbench.references import Fit
from run import Study, count_own_rows, list_fits, list_levels


def batches(own: dict[int, list[int]]) -> pd.DataFrame:
    """A table of the reveal's columns: per batch, the own rows of each of its groups as counts.
    Each group also holds one test row, and a row of the pool lies in no batch."""
    reveal = [-1]
    ranks = [-1]
    for batch, counts in own.items():
        for count in counts:
            reveal += [batch] * (count + 1)
            ranks += [-1, *range(count)]  # the test row first, then the own rows in order
    return pd.DataFrame({'reveal': reveal, RANKS[0]: ranks})


@pytest.mark.parametrize(
    ('largest', 'levels'),
    [
        pytest.param(3, (0, 1, 2, 4), id='to the first level past the largest group'),
        pytest.param(4, (0, 1, 2, 4), id='to the level that equals it'),
        pytest.param(1, (0, 1), id='one own row'),
        pytest.param(600, (0, 1, 2, 4, 8, 16, 32, 64, 128, 256, 512), id='up to the top level'),
        pytest.param(0, (0,), id='an empty batch at level 0 alone'),
    ],
)
def test_a_batch_climbs_to_the_first_level_that_shows_its_largest_groups_own_rows(largest, levels):
    """A level above the largest group's own rows shows no new row (#293's cut).
    A batch whose groups keep no own row has only level 0, where it predicts every held row."""
    assert list_levels(largest) == levels


def test_the_own_rows_of_a_batchs_largest_group_are_counted_in_that_batch():
    table = batches({0: [5, 2], 1: [3, 1], 2: [0, 0]})

    assert [count_own_rows(table, batch) for batch in range(3)] == [5, 3, 0]


@pytest.mark.parametrize(
    ('counts', 'replications'),
    [
        pytest.param([3, 1], {0: 1, 1: 5, 2: 5, 4: 1}, id='once past the largest group'),
        pytest.param([2, 1], {0: 1, 1: 5, 2: 1}, id='once at the level that equals it'),
        pytest.param([600], {0: 1, 1: 5, 2: 5, 4: 5, 8: 5, 16: 5, 32: 5, 64: 5, 128: 5, 256: 5, 512: 5}, id='five at a top level that leaves own rows unshown'),
    ],
)  # fmt: skip
def test_a_batch_is_fitted_once_where_the_order_of_its_own_rows_cannot_change_the_fit(
    counts, replications
):
    """Level 0 shows no own row, and a level at or past the largest group's own rows shows all of
    them, so their order cannot change either fit. Each level between is fitted per replication."""
    table = batches({0: counts})

    fits = list_fits(table, 'reveal', 0)

    assert Counter(fit.level for fit in fits) == replications
    assert len(set(fits)) == len(fits)


def test_a_fold_of_the_groups_regime_is_one_fit():
    assert list_fits(batches({0: [2, 1]}), 'groups', 3) == [Fit('groups', 3)]


def test_a_rerun_skips_the_fits_with_a_record(tmp_path):
    """A preempted array task leaves the fits it finished with their run.json, and the one it
    stopped in without."""
    element = {
        'id': 'fixture/trial/1',
        'regime': 'reveal',
        'fold': 2,
        'fits': [[0, 0], [1, 0], [1, 1]],
    }
    task = tmp_path / digest_id('fixture/trial/1')
    (task / 'reveal-2' / '1-0').mkdir(parents=True)
    (task / 'reveal-2' / '1-0' / 'run.json').write_text('{}')
    (task / 'reveal-2' / '1-1').mkdir()

    pending = Study(tmp_path).list_pending(element)

    assert pending == [Fit('reveal', 2, 0, 0), Fit('reveal', 2, 1, 1)]


@pytest.mark.parametrize(
    ('counts', 'top', 'replications', 'expected'),
    [
        pytest.param([600], 64, 3, {0: 1, 1: 3, 2: 3, 4: 3, 8: 3, 16: 3, 32: 3, 64: 3}, id='stops at the top level'),
        pytest.param([3, 1], 64, 3, {0: 1, 1: 3, 2: 3, 4: 1}, id='a batch below the top keeps its last level once'),
        pytest.param([600], 3, 2, {0: 1, 1: 2, 2: 2}, id='a top between levels'),
    ],
)  # fmt: skip
def test_a_subset_stops_at_its_top_level_and_keeps_the_first_replications(
    counts, top, replications, expected
):
    fits = list_fits(batches({0: counts}), 'reveal', 0, top, replications)

    assert Counter(fit.level for fit in fits) == expected
    assert {fit.replication for fit in fits} == set(range(replications))
