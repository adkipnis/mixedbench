"""pairs.py measures factor_pairs.csv: a row per pair of grouping factors of a registry row.

pipeline:
---------
a measurer
-> a row per pair of its grouping factors                  measure
-> the pair's holders                                      find_holders
-> a nested pair's superior, a crossed pair's empty cells  _measure_pair
"""

from __future__ import annotations

from itertools import combinations
from typing import TYPE_CHECKING

from mixedbench.contract import find_holders
from pipeline.schema import IDENTITY
from pipeline.utils import measure_empty_cells

if TYPE_CHECKING:  # only a type: measure.py imports this module
    from pipeline.measure import Measurer

# =====================================================================================
# globals
# =====================================================================================
FACTOR_PAIR_STATISTICS = ('empty_cell_share',)
FACTOR_PAIR_COLUMNS = (
    *IDENTITY, 'factor_a', 'factor_b', 'relation', 'superior', *FACTOR_PAIR_STATISTICS,
)  # fmt: skip


# =====================================================================================
# factor_pairs.csv: holders -> superior or empty cells
# =====================================================================================
def measure(measurer: Measurer) -> list[dict]:
    pairs = []
    for a, b in combinations(measurer.grouping_factors, 2):
        key = {'factor_a': a, 'factor_b': b}
        pairs.append(measurer.identity | key | _measure_pair(measurer, a, b))
    return pairs


def _measure_pair(measurer: Measurer, a: str, b: str) -> dict:
    """A nested pair's superior, blank when each holds the other; a crossed pair's empty cells."""
    holders = find_holders(measurer.table, a, b)
    if not holders:
        empty = measure_empty_cells(measurer.table[[a, b]])
        return {'relation': 'crossed', 'empty_cell_share': empty}
    if len(holders) == 2:
        return {'relation': 'nested'}
    return {'relation': 'nested', 'superior': holders[0]}
