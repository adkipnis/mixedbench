"""responses.py measures responses.csv: a row per registry row, the marginal of its response.
The response is measured as the kind its type gives, by the statistics columns.csv defines for
that kind.

pipeline:
---------
a measurer
-> the response as the contract codes it                code_response
-> the response's kind, by its type                     KINDS
-> its missing share and the quirk statistics it takes  columns.measure_shape
-> its largest rank correlation with a covariate        columns.measure_max_abs_rho
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pandas as pd
from pipeline import columns
from pipeline.columns import COLUMN_STATISTICS
from pipeline.schema import IDENTITY

if TYPE_CHECKING:  # only a type: measure.py imports this module
    from pipeline.measure import Measurer

# =====================================================================================
# globals
# =====================================================================================
# a response's marginal, as measure_response returns it
MARGINAL_COLUMNS = ('response', 'response_type', 'K', 'missing_share', *COLUMN_STATISTICS)
RESPONSE_COLUMNS = (*IDENTITY, *MARGINAL_COLUMNS)
# the column kind a response type is measured as
KINDS = {
    'continuous': 'continuous',
    'count': 'continuous',
    'binomial': 'continuous',
    'binary': 'binary',
    'ordinal': 'ordered',
    'categorical': 'categorical',
}


# =====================================================================================
# responses.csv: kind -> missing share and quirk statistics -> rank correlation
# =====================================================================================
def measure(measurer: Measurer) -> list[dict]:
    row = measurer.row
    values = code_response(measurer.loaded, row.response, row.response_type, row.trials)
    measured = measure_response(values, row.response_type, measurer.table, measurer.column_types)
    return [measurer.identity | measured]


def code_response(table: pd.DataFrame, response: str, response_type: str, trials: str) -> pd.Series:
    """The response as measured, under its column's name: a binomial one as its successes' share
    of the trials, an ordinal one as ordered levels, in the order the contract codes them."""
    values = table[response]
    if response_type == 'binomial':
        return (values / table[trials]).rename(response)
    if response_type == 'ordinal':  # a plain column orders as the loader orders a declared one
        return values.astype('category').cat.as_ordered()
    return values


def measure_response(
    values: pd.Series, response_type: str, table: pd.DataFrame, column_types: dict[str, tuple]
) -> dict:
    """A coded response's marginal: its levels, missing share and quirk statistics by the kind
    its type gives, and its largest rank correlation with a column of `column_types` over the
    table's rows."""
    response = values.name
    kind = KINDS[response_type]
    levels = '' if kind == 'continuous' else values.nunique()
    ranked = column_types | {response: (kind, levels)}
    table = table.assign(**{response: values})  # aligned to the table's rows
    rho = columns.measure_max_abs_rho(table, ranked)[response]
    measured = {'response': response, 'response_type': response_type, 'K': levels}
    return measured | columns.measure_shape(values, kind) | {'max_abs_rho': rho}
