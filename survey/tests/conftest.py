"""A scratch survey root: `sources.yaml` pins two url sources served from memory by an injected
fetch, `herds` (Tier D) and `cattle` (Tier R), the same hand-made grouped table under two
column namings, so that duplicate flagging has a real pair to find, and a CRAN package `pens`
(Tier R) holding the herds table as `herds.rds`, whose DESCRIPTION states its license. The
table: region > herd nested, herd `h4` a singleton, `breed` a four-level categorical, `feed`
herd-level, `weight` continuous, `sick` binary, `cases` out of `trials` binomial, `id` a column
to ignore. Also the one recipe that merges a shard, the one reader of a written CSV, a url
source `plots` serving hand-made tables, one source per kind a handoff links, and what the
measured files' tests share: the herds
table and rows, a registry row parsed as the merge parses it, the measured rows of one registry
row by key, and the generated tables.
"""

import hashlib
import io
import sys
import tarfile
import tempfile
import zipfile
from collections.abc import Callable
from functools import partial
from pathlib import Path

import numpy as np
import pandas as pd
import pyreadr
import pytest
import yaml
from hypothesis import strategies as st

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))  # survey scripts are research code outside the package
sys.path.insert(0, str(HERE))  # the tests import merge_shard and read_rows from here

import columns
import groups
from columns import COLUMN_COLUMNS
from fits import FIT_COLUMNS
from flat import (
    CHECKS,
    FLAT_COLUMN_COLUMNS,
    FLAT_COLUMNS,
    FLAT_RESPONSE_STATISTIC_COLUMNS,
    SCREEN_COLUMNS,
)
from groups import COLUMN_FACTOR_COLUMNS
from measure import Measurement, Measurer
from merge import Merger
from mixedbench.datasets import Loader
from mixedbench.registry.row import Row, read_csv, write_csv
from schema import EXCLUDED, FLAT_RESPONSES, FLAT_VERDICTS, REGISTRY
from summarize import Summarizer

FIXTURES = HERE / 'fixtures'
SURVEY = HERE.parent  # the scripts
HERDS_URL = 'https://example.org/herds.zip'
CATTLE_URL = 'https://example.org/cattle.zip'
PENS_URL = 'https://cloud.r-project.org/src/contrib/pens_1.0.tar.gz'
PENS_LICENSE = 'GPL (>= 2)'
PLOTS_URL = 'https://example.org/plots.zip'
RENAMED = 'row,area,farm,type,diet,calving,kg,ill,positives,tested'


def zipped_files(folder: str, files: dict[str, str]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as archive:
        for filename, text in files.items():
            archive.writestr(f'{folder}/{filename}', text)
    return buffer.getvalue()


def cran_tarball(package: str, license: str, table: pd.DataFrame, name: str) -> bytes:
    """A CRAN source tarball: a DESCRIPTION and the table as `data/<name>.rds`."""
    description = f'Package: {package}\nVersion: 1.0\nLicense: {license}\n'
    with tempfile.TemporaryDirectory() as dir:
        root = Path(dir) / package
        (root / 'data').mkdir(parents=True)
        (root / 'DESCRIPTION').write_text(description)
        pyreadr.write_rds(root / 'data' / f'{name}.rds', table)
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode='w:gz') as archive:
            archive.add(root, arcname=package)
    return buffer.getvalue()


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def serve_plots(files: dict[str, str]) -> tuple[dict, Callable[[str], bytes | None]]:
    """A url source `plots` serving `files` from memory: its `sources.yaml` entry and the
    loader's fetch."""
    archive = zipped_files('plots', files)
    entry = {'kind': 'url', 'name': PLOTS_URL, 'pin': sha(archive), 'license': 'CC0 1.0 Universal'}  # fmt: skip
    return entry, {PLOTS_URL: archive}.get


ZEROS = '0' * 64  # the pin of a url source no test downloads


def write_linked_sources(registry: Path, survey: Path) -> None:
    """One source per kind a handoff links: a CRAN package, a git tree, a url archive and a url
    download paged by label prefix, three url downloads whose host names the page, and two Tier D
    deposits, one linked by a DOI."""
    (registry / 'sources.yaml').write_text(
        'seed: 0\n'
        'tiers:\n'
        '  R:\n'
        "    pens: {kind: cran, pin: '1.0'}\n"
        '  T:\n'
        '    ros: {kind: git, name: https://github.com/avehtari/ROS-Examples, pin: abc123}\n'
        f'    rabe_hesketh: {{kind: url, name: https://www.stata-press.com/data/mlmus4/mlmus4.zip, pin: {ZEROS}}}\n'
        '  O:\n'
        f'    kaggle_wine_reviews: {{kind: url, name: https://www.kaggle.com/api/v1/datasets/download/zynicide/wine-reviews, pin: {ZEROS}, file: wine-reviews.zip}}\n'
        f'    beyondarena_musk: {{kind: url, name: https://huggingface.co/datasets/TabArena/BeyondArena/resolve/2ecfe88/musk/019d/dataset.parquet, pin: {ZEROS}, file: musk.pq}}\n'
        f'    github_ladal: {{kind: url, name: https://raw.githubusercontent.com/SLCLADAL/SLCLADAL.github.io/cf795bc/data/mblrdata.txt, pin: {ZEROS}}}\n'
        f'    osf_blp: {{kind: url, name: https://osf.io/download/84efq/, pin: {ZEROS}, file: blp-trials.txt.zip}}\n'
        '  D:\n'
        f'    arriero_2017_dryad: {{kind: url, name: https://datadryad.org/api/v2/files/51526/download, pin: {ZEROS}}}\n'
        f'    leder_2020_osf: {{kind: url, name: https://osf.io/download/znb6c/, pin: {ZEROS}}}\n'
    )
    (survey / 'deposit_files.csv').write_text(
        'label,link\n,osf.io/unlabelled\narriero_2017_dryad,10.5061/dryad.110pk\n'
        'leder_2020_osf,osf.io/txb9c\n'
    )


def merge_shard(merger: Merger, shard: Path) -> Merger:
    """The steps of `merge.py`'s `__main__`, in its order."""
    merger.load(shard)
    merger.validate()
    merger.upsert()
    merger.supersede()
    merger.reconcile()
    merger.write_manifest()
    merger.report()
    return merger


# the files `measure.py` writes: the five measured files and the summary
MEASURED = (
    'dimensions.csv', 'columns.csv', 'column_factors.csv', 'factor_pairs.csv', 'responses.csv',
    'SUMMARY.md', 'quantiles.yaml',
)  # fmt: skip


def run_measure(merger: Merger) -> None:
    """The steps of `measure.py`'s `__main__`, a run per row and the collect, over the merger's
    registry."""
    measurement = Measurement(merger.registry, merger.loader, merger.survey / 'measure')
    for index in range(len(measurement.rows)):
        measurement.run(index)
    measurement.collect()
    Summarizer(merger.registry, merger.survey).flush()


def read_rows(path: Path) -> list[dict]:
    return read_csv(path).to_dict('records')


def empty_census(registry: Path) -> None:
    """The repository's registry/ always holds both census files, fits.csv and the two flat
    files, which no merge writes; a scratch one starts with them empty."""
    for table in (REGISTRY, EXCLUDED):
        write_csv(pd.DataFrame(columns=table.columns), registry / f'{table.name}.csv')
    write_csv(pd.DataFrame(columns=FIT_COLUMNS), registry / 'fits.csv')
    write_csv(pd.DataFrame(columns=FLAT_COLUMNS), registry / 'flat.csv')
    write_csv(pd.DataFrame(columns=FLAT_COLUMN_COLUMNS), registry / 'flat_columns.csv')
    write_csv(pd.DataFrame(columns=FLAT_RESPONSE_STATISTIC_COLUMNS), registry / 'flat_response_statistics.csv')  # fmt: skip


def empty_flat_pass(survey: Path) -> None:
    """The repository's survey/ always holds the flat pass's screen, verdicts, responses and
    agreement files; a scratch one starts with them empty, each hand check with no table drawn."""
    write_csv(pd.DataFrame(columns=SCREEN_COLUMNS), survey / 'flat_screen.csv')
    for table in (FLAT_VERDICTS, FLAT_RESPONSES):
        write_csv(pd.DataFrame(columns=table.columns), survey / f'{table.name}.csv')
    undrawn = pd.DataFrame([{'stratum': 'all', 'tables': 0, 'stood': ''}])
    for check in CHECKS.values():
        write_csv(undrawn, survey / check.AGREEMENT)


def scratch_merger(registry: Path, survey: Path) -> Merger:
    """A merger over a scratch registry whose loader fetches the two zips from memory."""
    herds_text = (FIXTURES / 'herds.csv').read_text()
    cattle_text = RENAMED + herds_text[herds_text.index('\n') :]
    archives = {
        HERDS_URL: zipped_files('herds', {'herds.csv': herds_text}),
        CATTLE_URL: zipped_files('cattle', {'cattle.csv': cattle_text}),
        PENS_URL: cran_tarball('pens', PENS_LICENSE, pd.read_csv(FIXTURES / 'herds.csv'), 'herds'),
    }
    sources = {
        'seed': 0,
        'tiers': {
            'D': {
                'herds': {
                    'kind': 'url',
                    'name': HERDS_URL,
                    'pin': sha(archives[HERDS_URL]),
                    'license': 'CC0 1.0 Universal',
                }
            },
            'R': {
                'cattle': {
                    'kind': 'url',
                    'name': CATTLE_URL,
                    'pin': sha(archives[CATTLE_URL]),
                    'license': 'not stated',
                },
                'pens': {'kind': 'cran', 'pin': '1.0'},
            },
        },
    }
    registry.mkdir(exist_ok=True)
    (registry / 'sources.yaml').write_text(yaml.safe_dump(sources, sort_keys=False))
    empty_census(registry)
    (survey / 'shards').mkdir(parents=True)
    empty_flat_pass(survey)

    def serve(url: str) -> bytes | None:
        return archives.get(url)

    return Merger(registry, survey, loader=Loader(registry / 'cache', fetch=serve))


@pytest.fixture
def merger(tmp_path: Path) -> Merger:
    """One scratch folder serving as both the registry and the survey."""
    return scratch_merger(tmp_path, tmp_path)


@pytest.fixture
def split_merger(tmp_path: Path) -> Merger:
    """The repository's layout: the registry and the survey in two folders."""
    return scratch_merger(tmp_path / 'registry', tmp_path / 'survey')


CATEGORICAL = ('region', 'herd', 'breed', 'feed')


@pytest.fixture
def herds() -> pd.DataFrame:
    """The table as the loader returns it: the declared columns as pandas categoricals."""
    table = pd.read_csv(FIXTURES / 'herds.csv')
    return table.astype({c: 'category' for c in CATEGORICAL})


@pytest.fixture
def rows() -> list[dict]:
    rows = read_rows(FIXTURES / 'registry_herds.csv')
    for row in rows:
        row['tier'] = 'D'
    return rows


def parsed(cells: dict) -> Row:
    """A shard row as the merge reads it: the script columns blank, but the tier."""
    blank = {c: '' for c in REGISTRY.script_columns}
    return Row.parse(blank | cells)


def as_ordered(values: pd.Series, levels: list) -> pd.Series:
    return values.astype(pd.CategoricalDtype(levels, ordered=True))


GENERATED = read_rows(FIXTURES / 'registry_herds.csv')[0] | {
    'response': 'y', 'grouping_factors': 'g', 'covariates': '', 'ignore': '', 'types': '',
}  # fmt: skip


def rounded_floats() -> st.SearchStrategy[float]:
    """Floats as a real column holds them, four decimals: a tiny value would underflow when
    squared and leave a nearly constant column with no mean squares to share."""
    return st.floats(-100, 100).map(partial(round, ndigits=4))


@st.composite
def tables(draw: st.DrawFn) -> pd.DataFrame:
    """A table of one to thirty rows whose covariate columns take any kind the typing rule
    gives them: ties, gaps, a single value or two."""
    n = draw(st.integers(1, 30))
    number = st.one_of(rounded_floats(), st.sampled_from([0.0, 1.0]), st.none())
    word = st.sampled_from(['lo', 'mid', 'hi', None])
    words = draw(st.lists(word, min_size=n, max_size=n))
    return pd.DataFrame({
        'y': np.arange(n, dtype=float),
        'g': draw(st.lists(st.sampled_from('ab'), min_size=n, max_size=n)),
        'x': draw(st.lists(number, min_size=n, max_size=n)),
        'k': draw(st.lists(st.integers(0, 4), min_size=n, max_size=n)),
        's': words,
        'o': pd.Categorical(words, categories=['lo', 'mid', 'hi'], ordered=True),
    })  # fmt: skip


def measured_columns(table: pd.DataFrame, cells: dict) -> pd.DataFrame:
    """The columns.csv rows of one registry row, by column; a statistic left out is blank."""
    measured = columns.measure(Measurer(table, parsed(cells)))
    return pd.DataFrame(measured, columns=COLUMN_COLUMNS).set_index('column')


def measured_column_factors(table: pd.DataFrame, cells: dict) -> pd.DataFrame:
    """The column_factors.csv rows of one registry row, by column and factor; a statistic left
    out is blank."""
    pairs = groups.measure(Measurer(table, parsed(cells)))
    return pd.DataFrame(pairs, columns=COLUMN_FACTOR_COLUMNS).set_index(['column', 'factor'])
