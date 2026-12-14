"""Checks run.py's plan: the fits of a batch, and the fits a rerun skips. Run by hand from the
repo root:

    uv run pytest experiments/reveal/test_run.py
"""

import sys
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).parent))  # run.py is a script, not a package module

from mixedbench.contract import digest_id
from mixedbench.references import Fit
from run import Study, list_fits, list_levels


def batches(own: dict[int, list[int]]) -> pd.DataFrame:
    """A table of the reveal's columns: per batch, the own rows of each of its groups as counts.
    Each group also holds one test row, and a row of the pool lies in no batch."""
    reveal = [-1]
    ranks = [-1]
    for batch, counts in own.items():
        for count in counts:
            reveal += [batch] * (count + 1)
            ranks += [-1, *range(count)]  # the test row first, then the own rows in order
    return pd.DataFrame({'reveal': reveal, 'rank_0': ranks})


@pytest.mark.parametrize(
    ('counts', 'levels'),
    [
        pytest.param([3, 1], (0, 1, 2, 4), id='to the first level past the largest group'),
        pytest.param([4, 2], (0, 1, 2, 4), id='to the level that equals it'),
        pytest.param([1], (0, 1), id='one own row'),
        pytest.param(
            [600, 5], (0, 1, 2, 4, 8, 16, 32, 64, 128, 256, 512), id='up to the top level'
        ),
        pytest.param([0, 0], (0,), id='an empty batch at level 0 alone'),
    ],
)
def test_a_batch_climbs_to_the_first_level_that_shows_its_largest_groups_own_rows(counts, levels):
    """A level above the largest group's own rows shows no new row (#293's cut).
    A batch whose groups keep no own row has only level 0, where it predicts every held row."""
    table = batches({0: [2, 2], 1: counts})

    assert list_levels(table, 1) == levels


def test_a_batch_is_fitted_once_at_level_0_and_once_per_replication_above_it():
    """Level 0 sees no own row, so the order of the own rows cannot change it."""
    table = batches({0: [2, 1]})

    fits = list_fits(table, 'reveal', 0)

    level_0 = [Fit('reveal', 0, 0, 0)]
    level_1 = [Fit('reveal', 0, 1, replication) for replication in range(5)]
    level_2 = [Fit('reveal', 0, 2, replication) for replication in range(5)]
    assert fits == level_0 + level_1 + level_2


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
