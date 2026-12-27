"""The formats at their two seams: `read` turns a file into tables and names its reader,
`is_data` says which files of a tree hold data. The fixtures are the extracted archives
`make_fixture.R` and `make_fixtures.py` build: a CRAN-shaped package and a GitHub archive of
the awkward files met in the pull, plus single R files as deposits serve them."""

from __future__ import annotations

import bz2
import gzip
import lzma
import shutil
import tarfile
from collections.abc import Sequence
from functools import partial
from pathlib import Path

import pandas as pd
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import example as hypothesis_example  # `example` is the fixture of the git archive
from hypothesis import strategies as st
from mixedbench.datasets import readers

FIXTURES = Path(__file__).parent / 'fixtures'


def extracted(tmp_path_factory: pytest.TempPathFactory, archive: str) -> Path:
    dir = tmp_path_factory.mktemp(archive.split('.')[0])
    with tarfile.open(FIXTURES / archive) as tar:
        tar.extractall(dir, filter='data')
    return dir


@pytest.fixture(scope='module')
def package(tmp_path_factory) -> Path:
    """The CRAN-shaped fixture package, extracted."""
    return extracted(tmp_path_factory, 'fixture_1.0.tar.gz') / 'fixture'


@pytest.fixture(scope='module')
def example(tmp_path_factory) -> Path:
    """The GitHub-archive fixture at revision c0ffee1, extracted."""
    return extracted(tmp_path_factory, 'example-c0ffee1.tar.gz') / 'example-c0ffee1'


def read_cran(package: Path, file: str) -> tuple[dict[str, pd.DataFrame | None], readers.Reader]:
    return readers.read(package / file, file, cran=True)


def read_fixture(name: str) -> tuple[dict[str, pd.DataFrame | None], readers.Reader]:
    return readers.read(FIXTURES / name, name)


def read_example(example: Path, file: str, layout: tuple[str, ...] | None = None) -> pd.DataFrame:
    """The one table of a file that is not a workbook of several sheets."""
    tables, _ = readers.read(example / file, file, layout=layout)
    return tables[file]


# ==============================================================================================
# R files
# ==============================================================================================


def test_r_factor_levels_keep_r_order(package):
    """pyreadr's own `read_r` sorts factor levels and drops unused ones; the reader restores
    R's order from parser internals, which this test pins (`bird` is an unused level)."""
    tables, reader = read_cran(package, 'data/pets.rda')
    pets = tables['pets']
    assert reader == 'pyreadr'
    assert list(pets['species'].cat.categories) == ['dog', 'cat', 'fish', 'bird']
    assert list(pets['species']) == ['dog', 'cat', 'fish', 'dog', 'cat', 'dog']
    assert pets['age'].dtype.kind == 'i' and pets['weight'].dtype.kind == 'f'
    scores = read_cran(package, 'data/scores.rds')[0]['scores']
    assert list(scores['grade'].cat.categories) == ['low', 'mid', 'high']
    assert not scores['grade'].dtype.ordered


def test_an_integer_column_with_na_reads_as_float_not_object():
    """pyreadr renders an R integer vector with NA as an object column of ints and NaN, which
    no numeric check accepts (mlmRev's `star`); the reader makes it a float column."""
    # R wrote a data frame with an integer column holding one NA and a plain string column
    tables, _ = read_fixture('counts.rds')
    counts = tables['counts']
    assert counts['score'].dtype.kind == 'f'
    assert counts['score'].isna().sum() == 1
    assert pd.api.types.is_string_dtype(counts['note'])


def test_an_object_pyreadr_cannot_make_a_table_has_none(package):
    """gamlss.data's aep holds a matrix column; the object stays in its source's list without
    a table rather than failing the whole source."""
    tables, reader = read_cran(package, 'data/wide.rda')
    assert (tables, reader) == ({'wide': None}, 'pyreadr')


def test_an_r_file_librdata_rejects_is_read_by_rdata(package):
    """geepack's muscatine is a plain data frame librdata calls an unrecognized object; the
    pure-Python rdata reads it, so no object needs R (ADR 0003, #9)."""
    tables, reader = read_cran(package, 'data/visits.rda')
    visits = tables['visits']
    assert reader == 'rdata'
    assert list(visits['clinic'].cat.categories) == ['north', 'south']
    assert list(visits.index) == [0, 1, 2]
    assert visits['count'].dtype == 'int32'  # an R integer, as pyreadr reads one


def test_a_rejected_r_file_keeps_its_tables_and_its_lists_without_one():
    """A Tier D `.RData` keeps model fits and lists beside its tables; rdata reads the table,
    the list has no table, as pyreadr's unframable objects have none."""
    tables, reader = read_fixture('fits.rda')
    assert reader == 'rdata'
    assert tables['fit'] is None
    roster = tables['roster']
    assert roster.shape == (3, 2)
    assert list(roster['ward'].cat.categories) == ['a', 'b']
    assert roster['beds'].isna().sum() == 1  # an integer column with NA is float, as pyreadr's


def test_pyreadr_and_rdata_read_the_same_table_alike():
    """R saved one data frame twice, binary for pyreadr and ASCII for rdata.
    Whichever reader takes a file, its table is the same: factor order, integers with and
    without NA, strings and logicals with and without NA included."""
    binary, pyreadr = read_fixture('twins.rda')
    ascii, rdata = read_fixture('twins_ascii.rda')
    assert (pyreadr, rdata) == ('pyreadr', 'rdata')
    pd.testing.assert_frame_equal(binary['twins'], ascii['twins'])


def test_a_rejected_rds_is_named_by_its_file_and_one_rdata_cannot_parse_has_no_table():
    """An .rds holds one unnamed object, named by its file as pyreadr names it; a model fit's
    bytecode, which rdata cannot parse, leaves the file one object without a table rather
    than failing the source."""
    tables, reader = read_fixture('roster.rds')
    assert reader == 'rdata'
    assert tables['roster'].shape == (3, 2)
    assert read_fixture('fit.rds') == ({'fit': None}, 'rdata')


def test_an_r_file_whose_strings_neither_reader_decodes_has_no_table():
    """bayesrules' book_banning holds a Windows-1252 apostrophe without an encoding mark:
    pyreadr refuses it and rdata cannot decode it either, so the object stays without a table
    rather than failing the source (#164)."""
    assert read_fixture('banned.rda') == ({'banned': None}, 'rdata')


# ==============================================================================================
# utils::data() files read without R (#8)
# ==============================================================================================


def test_a_data_txt_reads_as_r_reads_it_in_the_c_locale():
    """utils::data() reads agridat's `data/*.txt` with read.table(header = TRUE, as.is = FALSE),
    in the C locale as R CMD INSTALL does: `typed.rda` is R's own reading of `typed.txt`.
    It pins a quoted field with a space, `T`/`F` as logicals and levels by code point
    (`BT06` before `Ba04`, as in agridat's lillemo.wheat) and integers as R's int32 (#54)."""
    tables, reader = readers.read(FIXTURES / 'typed.txt', 'data/typed.txt', cran=True)
    twin, _ = read_fixture('typed.rda')
    assert reader == 'pandas'
    pd.testing.assert_frame_equal(tables['typed'], twin['typed'])


@pytest.mark.parametrize(
    'compress, wrapper',
    [
        pytest.param(gzip.compress, '.gz', id='MCMCglmm BTdata.tab.gz (#166)'),
        pytest.param(bz2.compress, '.bz2', id='FAwR herbdata.txt.bz2 (#180)'),
        pytest.param(lzma.compress, '.xz', id='gamlss.data abdom.tab.xz (#180)'),
    ],
)
def test_a_compressed_data_file_is_found_named_and_read_as_data_reads_it(
    tmp_path, compress, wrapper
):
    """utils::data() reads a text file in `data/` compressed by gzip, bzip2 or xz as the file it
    wraps, and names it by the name before both suffixes: `BTdata.tab.gz` as `BTdata`."""
    file = tmp_path / f'typed.txt{wrapper}'
    file.write_bytes(compress((FIXTURES / 'typed.txt').read_bytes()))
    tables, _ = readers.read(file, f'data/typed.txt{wrapper}', cran=True)
    twin, _ = read_fixture('typed.rda')
    assert readers.is_data(file, cran=True)
    pd.testing.assert_frame_equal(tables['typed'], twin['typed'])


@pytest.mark.parametrize('wrapper', ['.bz2', '.xz'])
def test_a_cran_r_file_compressed_by_bzip2_or_xz_is_no_data(tmp_path, wrapper):
    """utils::data() reads a `.bz2` or `.xz` file only around a `.tab`, `.txt` or `.csv`,
    so `growth.R.xz` would otherwise be read as a text table."""
    file = tmp_path / f'growth.R{wrapper}'
    file.write_bytes(b'')
    assert not readers.is_data(file, cran=True)


def test_a_data_csv_is_read_with_semicolons(package):
    """utils::data() reads a `.csv` in `data/` with `sep = ';'`, strings as factors."""
    trials = read_cran(package, 'data/trials.csv')[0]['trials']
    assert list(trials['arm'].cat.categories) == ['control', 'treated']
    assert list(trials['outcome']) == [0, 1, 1, 1, 0]


def test_a_data_r_file_reads_to_the_table_r_makes_of_it(package):
    """Base R's `data/*.R` files are deparsed tables; the deparse reader evaluates them to the
    table R makes (`growth.rda`, saved by make_fixture.R): labels in level order, numeric
    levels sorted as numbers, R's integers, `ordered` dropped as pyreadr drops it."""
    tables, reader = read_cran(package, 'data/growth.R')
    twin, _ = read_fixture('growth.rda')
    assert reader == 'deparse'
    pd.testing.assert_frame_equal(tables['growth'], twin['growth'])


def test_a_data_r_file_outside_the_deparse_subset_has_no_table(tmp_path):
    """Most of base R's data/*.R files are time series or matrices; enumerating the source
    must not fail on them, as it does not on an R object pyreadr cannot make a table of."""
    file = tmp_path / 'lynx.R'
    file.write_text('lynx <- stats::ts(c(269, 321))\n')
    assert readers.read(file, 'data/lynx.R', cran=True) == ({'lynx': None}, 'deparse')


# ==============================================================================================
# pandas files (m3#16)
# ==============================================================================================


def test_excel_json_and_stata_files_read(example):
    """The reader follows the extension: Excel, JSON records and Stata, whose value labels
    arrive as a categorical in label order."""
    trials = read_example(example, 'formats/trials.xlsx')
    assert list(trials['arm']) == ['control', 'treated', 'control']
    visits = read_example(example, 'formats/visits.json')
    assert list(visits['visits']) == [3, 1, 4, 2]
    births, reader = readers.read(example / 'formats/births.dta', 'formats/births.dta')
    assert reader == 'pandas'
    assert list(births['formats/births.dta']['hospital'].cat.categories) == ['north', 'south']
    assert list(births['formats/births.dta']['weight']) == [3.2, 2.9, 3.5, 3.1]


def test_a_stan_data_dict_is_the_table_of_its_observation_length_arrays(example):
    """posteriordb and the Stan examples keep data as a dict of arrays: the arrays of the modal
    length are the observations and become the columns, an N-row matrix (a design matrix X)
    its numbered columns; scalars (N, J), group-level arrays (u, of length J) and an array of
    three dimensions (Z) are not part of the table. A `.json.zip` holds the same dict zipped.
    A dict without arrays (a descriptor) is no table."""
    radon = read_example(example, 'stan/data/radon.json')
    zipped = read_example(example, 'stan/data/radon.json.zip')
    pd.testing.assert_frame_equal(radon, zipped)
    assert list(radon.columns) == ['county', 'log_radon', 'floor', 'X_1', 'X_2']
    assert list(radon['county']) == [1, 1, 2, 2, 2]
    assert list(radon['X_2']) == [0, 1, 0, 0, 1]
    assert read_example(example, 'stan/data/meta.json') is None


def test_a_stan_data_dict_with_tied_lengths_takes_the_longer_as_observations(tmp_path):
    """A third of the Stan examples' data dicts tie on their most common array length (kidney:
    five arrays of 58, five of 18); observations outnumber groups, so the longer length wins
    rather than whichever the set happens to list first."""
    file = tmp_path / 'tied.json'
    file.write_text(
        '{"N": 4, "J": 2, "y": [1, 2, 3, 4], "x": [0, 1, 0, 1], "u": [5, 6], "v": [7, 8]}'
    )
    tied = readers.read(file, 'tied.json')[0]['tied.json']
    assert list(tied.columns) == ['y', 'x']


def test_a_gzipped_tsv_is_read_as_the_tsv_it_wraps():
    """PMLB serves every table as `.tsv.gz`; the wrapper names no format of its own."""
    tables, _ = read_fixture('apnea.tsv.gz')
    apnea = tables['apnea.tsv.gz']
    assert list(apnea.columns) == ['Scorer', 'Subject', 'target']
    assert list(apnea['Subject']) == [1, 1, 2, 2]


@pytest.mark.parametrize('suffix', ['.pq', '.parquet'], ids=['openml', 'zip member'])
def test_a_parquet_file_is_data_and_reads(tmp_path, suffix):
    """OpenML serves every dataset as `dataset_<id>.pq`. Kaggle's CTU-13 copy ships
    `.parquet` files inside a zip, where `file` cannot rename them (#163)."""
    file = tmp_path / f'dataset_42{suffix}'
    shutil.copy(FIXTURES / 'dataset_42.pq', file)
    tables, _ = readers.read(file, file.name)
    assert readers.is_data(file)
    assert list(tables[file.name]['school']) == ['GP', 'GP', 'MS']


def test_whitespace_aligned_text_and_latin1_text_read(example):
    """The ARM `.dat` files align their columns with runs of spaces, which the separator
    sniffer miscounts; such a file is read whitespace-separated. A csv in latin-1 (a degree
    sign) is read with the undecodable bytes replaced rather than refused."""
    schools = read_example(example, 'formats/schools.dat')
    assert list(schools.columns) == ['school', 'estimate', 'sd']
    assert list(schools['estimate']) == [28, 8, -3]
    degrees = read_example(example, 'formats/degrees.csv')
    assert list(degrees['site']) == ['A', 'B']
    assert read_example(example, 'formats/notes.csv') is None  # a banner it cannot parse past


def test_padded_delimited_text_reads_with_clean_names_and_missing_values(example):
    """The ARM `.dat` files separate the header with comma and space and pad every field, so
    a naive read gives ` recovered` as a name and `NA       ` as a string: names and fields
    are stripped, `NA` and empty fields are missing, a column of numbers is numeric. A
    byte-order mark (one pingouin csv) is not part of the first column's name."""
    padded = read_example(example, 'formats/padded.csv')
    assert list(padded.columns) == ['group', 'recovered', 'scenario']
    assert list(padded['group']) == ['NN', 'NN', 'PP']
    assert padded['recovered'].dtype.kind == 'f'
    assert padded['recovered'].isna().tolist() == [False, True, False]


def test_a_column_of_logicals_with_missing_values_keeps_them(tmp_path):
    """ManyBabies 1's trial table marks a second session TRUE, FALSE or NA; pandas reads the
    column as Python booleans beside NaN, which the field stripping leaves alone (#165)."""
    file = tmp_path / 'trials.csv'
    file.write_text('lab,second_session\na,TRUE\nb,FALSE\nc,NA\n')
    tables, _ = readers.read(file, 'trials.csv')
    sessions = tables['trials.csv']['second_session']
    assert sessions[:2].tolist() == [True, False]
    assert sessions.isna().tolist() == [False, False, True]


def test_a_column_of_numbers_that_turns_to_words_keeps_every_value(tmp_path):
    """ManyLabs 3's ML3AllSites.csv and a trade table's commodity codes read as numbers for many
    rows before one reads as a word. pandas' C reader types a wide file chunk by chunk, about
    2**20 cells each, unless told to type each column whole; the mixed column then lost its
    numbers to the field stripping (#171)."""
    file = tmp_path / 'trade.csv'
    filler = ',0' * 511
    rows = ['010119' + filler] * 2100 + ['TOTAL' + filler]
    file.write_text('code' + ''.join(f',x{k}' for k in range(511)) + '\n' + '\n'.join(rows) + '\n')
    codes = readers.read(file, 'trade.csv')[0]['trade.csv']['code']
    assert codes.tolist() == ['010119'] * 2100 + ['TOTAL']


def test_a_banner_of_hash_lines_above_the_table_is_skipped(example):
    """Diggle's course files open with `#` comment lines above a whitespace-aligned table."""
    cd4 = read_example(example, 'formats/cd4.txt')
    assert list(cd4.columns) == ['time', 'cd4', 'id']
    assert list(cd4['id']) == [1, 1, 2]


def test_a_file_whose_lines_end_in_carriage_returns_keeps_its_quoted_commas_as_text(tmp_path):
    """lagisz_2020_osf's MA_dataset_2019_updated.csv ends its lines in `\\r` alone and holds a
    `;` in a quoted field. Its header is its first line, so that `;` makes no decimal comma."""
    file = tmp_path / 'plots.csv'
    file.write_bytes(b'plot,items,note\r1,"1,2",dry\r2,"3",dry; windy\r3,"2,4",wet\r')
    plots = readers.read(file, 'plots.csv')[0]['plots.csv']
    assert list(plots['items']) == ['1,2', '3', '2,4']


def test_r_write_table_output_reads_with_its_quotes_and_row_names(example):
    """ARM's ideo2.dat is R's write.table output: quoted strings, one holding a space, and row
    names under a header one field short. Quotes delimit a field, as read.table reads them, and
    the row names are no column."""
    ideology = read_example(example, 'formats/ideology.dat')
    assert list(ideology.columns) == ['state', 'score']
    assert list(ideology['state']) == ['NEW HAM', 'NEW HAM', 'NEVADA']


@pytest.mark.parametrize(
    ('text', 'columns'),
    [
        pytest.param(
            'year\tpop/1000 births\n1990\t250\t4000\n1991\t252\t4100\n',
            ['year', 'pop/1000', 'births'],
            id='a space parts the last two names, as in ROS births.txt (#307)',
        ),
        pytest.param(
            'deaths\tbirths\nA\t3\t40\nB\t5\t41\n',
            ['deaths', 'births'],
            id='row names under a header one short at every split, as in UCBadmit.csv',
        ),
    ],
)
def test_a_header_one_field_short_reads_as_read_table_reads_it(tmp_path, text, columns):
    """read.table splits a header on whitespace, so a tab-separated file whose header parts its
    last two names by a space has as many names as fields. A header short of its rows at every
    split heads row names, which are no column."""
    file = tmp_path / 'births.txt'
    file.write_text(text)
    table = readers.read(file, 'births.txt')[0]['births.txt']
    assert list(table.columns) == columns


def test_a_declared_layout_reads_a_headerless_file(example):
    """The Bristol CMM `.DAT` files are fixed-width with their columns in a prose `.ASC`, and
    Goldstein's partnership file whitespace-separated with a codes list; sources.yaml declares
    the columns as `name:start-end` (positions from 1) or as bare names."""
    fixed = ('school:2-3', 'class:4', 'pupil:5', 'score:6-7')
    pupils = read_example(example, 'formats/pupils.dat', layout=fixed)
    assert list(pupils.columns) == ['school', 'class', 'pupil', 'score']
    assert list(pupils['school']) == [11, 11, 22]
    assert list(pupils['score']) == [7, 9, 8]
    partners = read_example(example, 'formats/partners.txt', layout=('id', 'age', 'status'))
    assert list(partners['id']) == [1, 1, 2]
    assert list(partners['status']) == [0, 1, 0]


def test_a_workbook_of_several_sheets_is_one_object_per_data_sheet(example):
    """Snijders & Bosker's companion is one workbook, a sheet per chapter dataset and a
    `Contents` sheet describing them: each data sheet is an object `<file>!<sheet>`, the
    contents sheet none; a single-sheet workbook is the file."""
    tables, _ = readers.read(example / 'formats/chapters.xlsx', 'formats/chapters.xlsx')
    assert set(tables) == {'formats/chapters.xlsx!03A', 'formats/chapters.xlsx!03B'}
    assert list(tables['formats/chapters.xlsx!03B']['score']) == [10, 12, 8]
    schools = tables['formats/chapters.xlsx!03A']
    assert list(schools.columns) == ['school', 'size']  # padded names stripped, as in text files
    single, _ = readers.read(example / 'formats/trials.xlsx', 'formats/trials.xlsx')
    assert set(single) == {'formats/trials.xlsx'}


def test_an_spss_file_reads_with_its_value_labels(example):
    """Hox's companion is 23 `.sav` files and nothing else: value labels that cover every
    value arrive as a categorical, labels on a scale's extremes alone (`lowest`, `highest`)
    leave the column numeric."""
    popular = read_example(example, 'formats/popular.sav')
    assert list(popular['sex'].cat.categories) == ['boy', 'girl']
    assert list(popular['popular']) == [5.0, 6.5, 4.0]
    assert list(popular['ses']) == [1, 3, 5]  # labels on the extremes only: no categorical


# ==============================================================================================
# which files hold data
# ==============================================================================================


def test_a_data_txt_is_data_and_a_documentation_txt_is_not(example):
    """Textbook companions ship their tables as `.txt` (Zuur, Singer & Willett), so a `.txt`
    is data unless it is named like documentation or after a data file of another format
    beside it (Fitzmaurice's `lead.txt` beside `lead.dta`), which describes that file."""
    assert readers.is_data(example / 'formats/Guber1999data.txt')
    assert not readers.is_data(example / 'formats/schools.txt')
    assert not readers.is_data(example / 'data/README.md')
    assert not readers.is_data(example / '.gitattributes')


def test_stan_initial_values_and_resource_forks_are_no_data(example, tmp_path):
    """Stan initial values sit beside the data dict as `<name>.init.json`; a zip made on macOS
    carries a `__MACOSX` copy of every file."""
    assert readers.is_data(example / 'stan/data/radon.json')
    assert not readers.is_data(example / 'stan/data/radon.init.json')
    fork = tmp_path / '__MACOSX' / 'radon.csv'
    fork.parent.mkdir()
    fork.write_text('county\n')
    assert not readers.is_data(fork)


def test_a_cran_data_folder_holds_what_utils_data_reads(package, tmp_path):
    """utils::data() reads R files, `.R`, `.tab`, `.txt` and `.csv` in `data/` and ignores the
    rest (`datalist`); a text file there is never documentation."""
    assert readers.is_data(package / 'data/growth.R', cran=True)
    assert readers.is_data(package / 'data/plots.txt', cran=True)
    datalist = tmp_path / 'datalist'
    datalist.write_text('pets\n')
    readme = tmp_path / 'codebook.txt'
    readme.write_text('x y\n1 2\n')
    assert not readers.is_data(datalist, cran=True)
    assert readers.is_data(readme, cran=True)


# ==============================================================================================
# text floats, correctly rounded (#57)
# ==============================================================================================
# pandas' own text-to-float conversion is not correctly rounded, and differs by platform:
# these Scores cells of pingouin's mixed_anova_unbalanced.csv (rows 35, 37, 45) are an ulp off
# on x86, and moved a contract hash between Linux and macOS.
SCORES = ('5.7182891913492195', '6.5410087949313915', '6.2657383060625955')


def test_numbers_from_text_round_as_python_float():
    """Python's float() rounds correctly on every platform; the loader's declared continuous
    columns go through numbers too."""
    numbers = readers.numbers(pd.Series([*SCORES, None]))
    assert list(numbers[:3]) == [float(text) for text in SCORES]
    assert numbers.isna().iloc[3]


def lines(
    scores: Sequence[str], separator: str = ' ', header: bool = True, width: int = 0, tail: str = ''
) -> str:
    rows = [f'{score.ljust(width)}{separator}Therapy' for score in scores]
    if header:
        rows.insert(0, f'Scores{separator}Group')
    return '\n'.join(rows) + '\n' + tail


def comma_lines(scores: Sequence[str]) -> str:
    """A `;`-separated file with decimal commas, as R's write.csv2 writes it."""
    return lines([score.replace('.', ',') for score in scores], separator=';')


TEXT_ROUTES = {  # route: file name, the text it holds, read's options
    'sniffed separator': ('scores.csv', partial(lines, separator=','), {}),
    'decimal commas': ('scores.csv', comma_lines, {}),  # pymc-examples' marketing.csv
    'semicolons, decimal points': ('scores.csv', partial(lines, separator=';'), {}),  # rethinking
    'tabs': ('scores.tsv', partial(lines, separator='\t'), {}),  # OSF's dlp-trials.txt
    'whitespace': ('scores.txt', partial(lines, separator='  '), {}),
    'cran data folder': ('scores.txt', lines, {'cran': True}),
    'layout of spans': (  # 24 characters hold the longest repr of a double
        'scores.dat',
        partial(lines, header=False, width=24),
        {'layout': ('Scores:1-24', 'Group:26-32')},
    ),
    'layout of names': (
        'scores.dat',
        partial(lines, header=False),
        {'layout': ('Scores', 'Group')},
    ),
    'padded fields': (  # read as text first
        'scores.csv',
        partial(lines, separator=',', tail='NA     ,Therapy\n'),
        {},
    ),
}


def read_scores(route: str, scores: Sequence[str], dir: Path) -> list[float]:
    name, text, options = TEXT_ROUTES[route]
    file = dir / name
    file.write_text(text(scores))
    tables, _ = readers.read(file, name, **options)
    [table] = tables.values()
    return list(table['Scores'][: len(scores)])


DOUBLES = st.floats(allow_nan=False, allow_infinity=False, allow_subnormal=False)


@pytest.mark.parametrize('route', TEXT_ROUTES)
@given(values=st.lists(DOUBLES, min_size=1, max_size=20))
@hypothesis_example(values=[float(text) for text in SCORES])
@settings(deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
def test_any_double_reads_back_unchanged_on_every_text_path(route, values, tmp_path):
    """repr() writes the shortest text that float() reads back as the same double;
    a reader that rounds correctly reads it back too.
    Each pandas text reader converts on its own: the C engine, the python engine that sniffs
    the separator, and read_fwf."""
    scores = [repr(value) for value in values]
    assert read_scores(route, scores, tmp_path) == values


def test_json_records_read_as_python_float(tmp_path):
    """pandas' JSON parser is an ulp off on ARM as well, unless asked to be precise."""
    file = tmp_path / 'scores.json'
    file.write_text('[' + ','.join(f'{{"Scores": {score}}}' for score in SCORES) + ']')
    tables, _ = readers.read(file, 'scores.json')
    assert list(tables['scores.json']['Scores']) == [float(text) for text in SCORES]
