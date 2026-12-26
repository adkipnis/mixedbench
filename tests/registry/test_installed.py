"""The registry accessor (#3): the only way the package and metabeta read the registry files,
in the editable install and in the wheel alike."""

from __future__ import annotations

import tomllib
import typing
from pathlib import Path

import pandas as pd
import pytest
import yaml
from mixedbench import registry
from mixedbench.registry.installed import Preparations
from mixedbench.registry.row import COLUMNS, Row, join_id, read_csv, split_list

from .conftest import installed_row

FILES = typing.get_args(registry.RegistryFile)
# the files of registry/ that the pipeline reads but no release ships (pipeline/README.md)
UNRELEASED = (
    'candidates.csv', 'deposit_files.csv', 'duplicates.csv', 'dropped.csv', 'flat_screen.csv',
    'flat_verdicts.csv', 'flat_responses.csv', 'flat_agreement.csv',
    'flat_response_agreement.csv', 'flat_response_recheck_agreement.csv',
    'practice_quantiles.yaml',
)  # fmt: skip
# the top-level keys metabeta's contract test asserts (packages/glmm/tests/surveys/)
QUANTILES_KEYS = {
    'n_rows',
    'n_objects',
    'n_factor_rows',
    'axes',
    'imbalance',
    'shares',
    'k_distribution',
    'implied_columns',
}


def registry_rows() -> pd.DataFrame:
    return read_csv(registry.path('registry.csv'))


def test_the_directory_holds_exactly_the_registry_files() -> None:
    """cache/ and help/ beside the files in the repository never reach the package."""
    entries = list(registry.path().iterdir())
    assert sorted(p.name for p in entries) == sorted(FILES)
    assert all(p.is_file() for p in entries)


def test_the_literal_names_every_file_of_the_repositorys_registry_folder() -> None:
    """A file a step writes into registry/ reaches the package only through the literal, so a new
    one (the flat sample's, #115) is named there or as unreleased, never left out; cache/ and help/
    are folders."""
    written = [p.name for p in Path('registry').iterdir() if p.is_file()]
    assert sorted(written) == sorted(FILES + UNRELEASED)


def test_pyproject_ships_exactly_the_registry_files() -> None:
    """The wheel's force-include and the sdist's only-include name the registry files one by
    one; a file added to the literal without them would be missing from the package."""
    pyproject = tomllib.loads(Path('pyproject.toml').read_text())
    build = pyproject['tool']['hatch']['build']['targets']
    wheel = [Path(src).name for src in build['wheel']['force-include'] if src.startswith('registry/')]  # fmt: skip
    sdist = [Path(src).name for src in build['sdist']['only-include'] if src.startswith('registry/')]  # fmt: skip
    assert wheel == sdist == list(FILES)


def test_quantiles_parse_with_the_keys_metabeta_asserts() -> None:
    quantiles = yaml.safe_load(registry.path('quantiles.yaml').read_text())
    assert set(quantiles) == QUANTILES_KEYS


def test_the_installed_registry_has_the_columns_of_row_in_their_order() -> None:
    """`Row` owns the column order; the file the merge wrote must agree with it, or
    `registry.rows()` could not type a single row."""
    rows = registry_rows()
    assert tuple(rows.columns) == COLUMNS


def test_the_manifest_names_the_file_of_every_registry_object() -> None:
    """A user's loader fetches an object only through its manifest row (#4), so a registry
    object without one, or under a source label sources.yaml lacks, could never load."""
    rows = registry_rows()
    sources = registry.sources()
    manifest = registry.manifest()
    keys = {(sources[label], name) for label, name in zip(rows['source'], rows['object'])}
    assert keys <= set(manifest)


def test_a_declared_column_lists_the_missing_codes_its_registry_rows_list() -> None:
    """types.csv and a registry row's `missing` read the same documentation, so a column the row
    gives codes carries the same ones in its declaration."""
    declared = read_csv(registry.path('types.csv'))
    codes = {(r.source, r.object, r.column): set(split_list(r.missing)) for r in declared.itertuples()}  # fmt: skip
    disagreeing = []
    for cells in registry_rows().to_dict('records'):
        row = Row.parse(cells)
        for column, listed in row.missing.items():
            key = (row.source, row.object, column)
            if key in codes and set(listed) != codes[key]:
                disagreeing += [key]
    assert disagreeing == []


def test_every_dryad_source_of_the_registry_has_a_mirror() -> None:
    """Dryad refuses scripted downloads, so a registry object from Dryad loads only from the
    package's mirror of its CC0 file (ADR 0003)."""
    rows = registry_rows()
    sources = registry.sources()
    dryad = {label for label in rows['source'] if 'datadryad.org' in sources[label].name}
    unmirrored = {label for label in dryad if sources[label].mirror is None}
    assert dryad and not unmirrored


def test_a_url_sources_pin_is_its_checksum() -> None:
    """A URL has no version: the file's sha256 is its pin, so the loader always checks it."""
    entry = {'kind': 'url', 'name': 'https://example.org/deposit.zip', 'pin': 'ab' * 32}
    deposit = registry.source('deposit', entry)
    assert deposit.checksum == deposit.pin == 'ab' * 32


def test_every_line_of_a_fitted_row_carries_the_status_fits_gives_it() -> None:
    """fits.csv has a line per factor of a row and `fits` keys them by the row's id, which holds
    only while each line of one fit carries the fit's status."""
    statuses = registry.fits()
    for line in read_csv(registry.path('fits.csv')).to_dict('records'):
        id = join_id(line['source'], line['object'], line['model_index'])
        assert statuses[id] == line['status'], id


# =====================================================================================
# the rows a registry fit read
# =====================================================================================
SLEEPSTUDY = {'Subject': [308, 308], 'Days': [0, 1], 'Reaction': [249.6, 258.7]}


@pytest.mark.parametrize(
    'id, table, expected',
    [
        pytest.param(
            'rabe_hesketh/police.dta/1',
            {'precinct': [1, 1, 2, 2], 'crime': [1, 2, 1, 4], 'stops': [10, 3, 7, 1]},
            {'precinct': [1, 2], 'crime': [1, 1], 'stops': [10, 7]},
            id='the subset its source fits, the other crimes left out',
        ),
        pytest.param(
            'rabe_hesketh/twin_hay.dta/1',
            {'pair': [1, 1, 2, 2], 'h': [0, 1, 1, 1], 'freq': [3, 3, 2, 2]},
            {
                'pair': ['1:0', '1:1', '1:2', '1:0', '1:1', '1:2', '2:0', '2:1', '2:0', '2:1'],
                'h': [0, 0, 0, 1, 1, 1, 1, 1, 1, 1],
                'freq': [3, 3, 3, 3, 3, 3, 2, 2, 2, 2],
            },
            id='a weight of a group repeating it, each copy a group of its own',
        ),
        pytest.param(
            'lme4/sleepstudy/1', SLEEPSTUDY, SLEEPSTUDY, id='no preparation, the whole table',
        ),
    ],
)  # fmt: skip
def test_a_preparation_gives_the_rows_the_source_fitted(
    id: str, table: dict, expected: dict
) -> None:
    """police.dta's documented glmer fits subset(police, crime == 1). twin_hay weights each twin
    pair's response pattern, its weight on both members: repeated alone, the rows of a pattern's
    pairs would fall into one group of 2 × weight twins."""
    row = installed_row(id)

    prepared = Preparations().prepare(row, pd.DataFrame(table))

    pd.testing.assert_frame_equal(prepared, pd.DataFrame(expected))


@pytest.mark.network
def test_tables_load_the_rows_each_fit_read(tmp_path: Path) -> None:
    """A user reproduces a row of fits.csv from the rows its fit read: police.dta's fit takes the
    225 rows of one crime (its `n_obs`), and sleepstudy's fit its whole table."""
    tables = registry.Tables(tmp_path)
    police = installed_row('rabe_hesketh/police.dta/1')
    sleepstudy = installed_row('lme4/sleepstudy/1')

    assert len(tables.load_fitted(police)) == 225
    pd.testing.assert_frame_equal(tables.load_fitted(sleepstudy), tables.load(sleepstudy))


@pytest.mark.network
def test_a_rows_missing_codes_load_as_missing(tmp_path: Path) -> None:
    """R2MLwiN's reading1 writes -10 where a pupil has no score or age at an occasion (#210):
    its row declares the code on the long form's two measures, so the table a user loads holds
    no -10 and the contract drops those rows as missing."""
    tables = registry.Tables(tmp_path)
    reading1 = installed_row('R2MLwiN/reading1/1')

    table = tables.load(reading1)

    assert not (table[['reading', 'age']] == -10).any(axis=None)
    assert table['reading'].isna().sum() == 684


def test_every_preparation_names_a_registry_row() -> None:
    """A preparation of a row the registry lacks, mistyped or of a row since removed, would go
    unused by `load_fitted`; the fits pass refuses it only when it runs."""
    ids = {row.id for row in registry.rows()}
    assert set(Preparations().listed) <= ids
