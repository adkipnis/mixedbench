"""The Measurer: the rows a registry row measures, its composite grouping factors and the codes
of a column's present levels, each through the measured file that shows it. The measurement: a run per
registry row, collected into the measured files."""

import subprocess
import sys

import pandas as pd
import pytest
from mixedbench.registry.row import read_csv, write_csv
from pipeline import columns, dimensions
from pipeline.measure import Measurement, Measurer

from .conftest import (
    FIXTURES,
    ROOT,
    WRITTEN,
    as_ordered,
    measured_column_factors,
    parsed,
    read_rows,
    run_measure,
)


def test_rows_without_a_measured_response_are_not_observations(herds, rows):
    """A pharmacokinetic table carries dosing rows with no concentration (the pilot's Phenobarb:
    744 rows, 155 measured); only rows with a response count, here 13 of 14 once the first
    weight is missing, so north holds 4 and h1 2."""
    unmeasured = herds.copy()
    unmeasured.loc[0, 'weight'] = float('nan')
    region, herd = dimensions.measure(Measurer(unmeasured, parsed(rows[0])))
    assert (region['n_obs'], herd['n_obs']) == (13, 13)
    assert (region['group_size_min'], herd['group_size_min']) == (4, 1)
    assert herd['group_size_p50'] == 2


def test_a_composite_grouping_factor_is_built_from_its_parts(herds, rows):
    """`region:breed` names no column: the measurer combines the two, a group per pair of
    levels present. Twelve pairs, north:angus and south:jersey hold two rows, the ten others
    one; the composite lies in region, so the relation is nested. breed and herd, no longer
    a factor, are covariate columns; the composite does not appear in columns.csv."""
    row = rows[0] | {'grouping_factors': 'region;region:breed'}
    measurer = Measurer(herds, parsed(row))
    region, pairs = dimensions.measure(measurer)
    assert pairs['factor'] == 'region:breed'
    assert (pairs['n_groups'], pairs['group_size_min'], pairs['group_size_max']) == (12, 1, 2)
    assert pairs['singleton_share'] == pytest.approx(10 / 12, abs=1e-4)
    assert (region['relation'], pairs['relation']) == ('nested', 'nested')
    assert [c['column'] for c in columns.measure(measurer)] == ['herd', 'breed', 'feed', 'parity', 'sick']  # fmt: skip


def test_a_level_no_measured_row_holds_leaves_no_gap_in_the_codes(herds, rows):
    """Parity's third level is held only by rows without a weight, so the measured rows code
    their three levels 0, 1 and 2 in loaded order, as if the unused level were removed. Codes
    0, 1 and 3 would move every numeric statistic of parity against herd."""
    numbered = herds.assign(parity=as_ordered(herds['parity'], [1, 2, 3, 4]))
    unmeasured = numbered.assign(weight=numbered['weight'].where(numbered['parity'] != 3))
    measured = unmeasured[unmeasured['weight'].notna()]
    compact = measured.assign(parity=measured['parity'].cat.remove_unused_categories())
    gapped = measured_column_factors(unmeasured, rows[0]).loc['parity']
    pd.testing.assert_frame_equal(gapped, measured_column_factors(compact, rows[0]).loc['parity'])


def test_the_measurement_writes_a_dimension_row_per_factor_and_a_column_row_per_column(merger):
    """No measured number is typed: the measurement loads every registry row's table and
    writes one dimension row per grouping factor and one column row per covariate column
    (#18)."""
    merger.merge(FIXTURES / 'registry_herds.csv')
    run_measure(merger)
    dimension_rows = read_rows(merger.registry / 'dimensions.csv')
    assert [
        (r['model_index'], r['factor'], r['n_groups'], r['relation']) for r in dimension_rows
    ] == [
        ('1', 'region', '3', 'nested'),
        ('1', 'herd', '5', 'nested'),
        ('2', 'herd', '5', 'single'),
    ]
    assert dimension_rows[0]['tier'] == 'D' and dimension_rows[0]['alpha'] == '65.0'
    column_rows = read_rows(merger.registry / 'columns.csv')
    assert [(r['model_index'], r['column'], r['type']) for r in column_rows][:5] == [
        ('1', 'breed', 'categorical'),
        ('1', 'feed', 'categorical'),
        ('1', 'parity', 'ordered'),  # declared in the shard: pyreadr drops R's ordering
        ('1', 'sick', 'binary'),
        ('2', 'region', 'categorical'),
    ]
    assert len(column_rows) == 10


def test_the_measurement_types_a_column_types_csv_declares(merger):
    """Model 2 loads parity as the numbers it stores, which measure continuous, and its
    declaration in types.csv measures them as the ordered scale they are."""
    merger.merge(FIXTURES / 'registry_herds.csv')
    parity = {'source': 'herds', 'object': 'herds.csv', 'column': 'parity', 'type': 'ordered', 'missing': '', 'zero': '', 'evidence': "the codebook: 'parity, the cow's calvings, 1 to 4 or more'"}  # fmt: skip
    write_csv(pd.DataFrame([parity]), merger.registry / 'shards' / 'declared_1.csv')
    merger.merge(merger.registry / 'shards' / 'declared_1.csv')
    run_measure(merger)
    column_rows = read_rows(merger.registry / 'columns.csv')
    model_2 = [(r['type'], r['K']) for r in column_rows if (r['model_index'], r['column']) == ('2', 'parity')]  # fmt: skip
    assert model_2 == [('ordered', '4')]


def test_the_measurement_writes_the_released_headers_and_a_left_out_statistic_as_blank(merger):
    """column_factors.csv and factor_pairs.csv carry their released headers, and dimensions.csv
    the two condition numbers after d_all. The nested region and herd pair has no empty-cell
    share, written as a blank cell (#99, #100)."""
    merger.merge(FIXTURES / 'registry_herds.csv')
    run_measure(merger)
    column_factors = read_rows(merger.registry / 'column_factors.csv')
    assert list(column_factors[0]) == [
        'source', 'object', 'model_index', 'tier', 'column', 'factor', 'between_group_share',
        'group_level_r2', 'absent_level_share', 'size_rho', 'within_sd_cv',
    ]  # fmt: skip
    pairs = read_rows(merger.registry / 'factor_pairs.csv')
    assert list(pairs[0]) == [
        'source', 'object', 'model_index', 'tier', 'factor_a', 'factor_b', 'relation', 'superior',
        'empty_cell_share',
    ]  # fmt: skip
    assert pairs[0]['empty_cell_share'] == ''
    header = list(read_rows(merger.registry / 'dimensions.csv')[0])
    after = header.index('d_all') + 1
    assert header[after : after + 2] == ['condition_doc', 'condition_all']


def merged_herds(merger) -> Measurement:
    """The measurement over the scratch registry of the two herds rows."""
    merger.merge(FIXTURES / 'registry_herds.csv')
    return Measurement(merger.registry, merger.loader, merger.registry / 'measure')


def test_the_collect_writes_every_rows_measurements_in_registry_order(merger):
    """Array tasks end in any order: the collect follows the registry. responses.csv is keyed
    like dimensions.csv, one row per registry row and its response."""
    measurement = merged_herds(merger)

    measurement.run(1)
    measurement.run(0)
    measurement.collect()

    responses = read_rows(merger.registry / 'responses.csv')
    keys = [
        (r['source'], r['object'], r['model_index'], r['tier'], r['response']) for r in responses
    ]
    assert keys == [
        ('herds', 'herds.csv', '1', 'D', 'weight'),
        ('herds', 'herds.csv', '2', 'D', 'cases'),
    ]


def test_the_collect_refuses_a_row_never_run(merger):
    """A task that crashed or was preempted is no row to leave out of the measured files."""
    measurement = merged_herds(merger)

    measurement.run(0)

    with pytest.raises(FileNotFoundError):
        measurement.collect()


def test_a_failed_run_leaves_no_record_of_an_earlier_one(merger, monkeypatch):
    """A task killed for memory writes nothing, so a record of the row's last run would pass
    for this one in the collect."""
    measurement = merged_herds(merger)
    measurement.run(0)
    measurement.run(1)

    monkeypatch.setattr(measurement.loader, 'load', raise_memory_error)
    with pytest.raises(MemoryError):
        measurement.run(0)

    with pytest.raises(FileNotFoundError):
        measurement.collect()


def raise_memory_error(*args) -> None:
    raise MemoryError


def test_the_collect_refuses_a_record_of_other_registry_cells(merger):
    """A shard merged after a row's run changes what the row measures, here a column it ignores,
    so its record no longer measures the registry's row."""
    measurement = merged_herds(merger)
    measurement.run(0)
    measurement.run(1)
    cells = read_csv(merger.registry / 'registry.csv')
    cells.loc[0, 'ignore'] = 'sick'
    write_csv(cells, merger.registry / 'registry.csv')

    edited = Measurement(merger.registry, merger.loader, merger.registry / 'measure')

    with pytest.raises(ValueError, match='herds/herds.csv/1.*ignore'):
        edited.collect()


@pytest.mark.slow
def test_the_measure_script_writes_the_measured_files_and_the_summary(merger):
    """`measure.py run` measures one registry row, as a cluster array task, and `collect` writes
    the measured files and the summary (#98, #172, #182). It loads from the cache the merge
    filled, so the run is offline."""
    merger.merge(FIXTURES / 'registry_herds.csv')
    run_measure(merger)
    measured = {name: (merger.registry / name).read_bytes() for name in WRITTEN}
    for name in WRITTEN:
        (merger.registry / name).unlink()
    folders = ['--registry', merger.registry, '--dir', merger.registry / 'measure']
    for command in (['run', '0'], ['run', '1'], ['collect']):
        subprocess.run(
            [sys.executable, '-m', 'pipeline.measure', *command, *folders], cwd=ROOT, check=True
        )
    assert {name: (merger.registry / name).read_bytes() for name in WRITTEN} == measured
