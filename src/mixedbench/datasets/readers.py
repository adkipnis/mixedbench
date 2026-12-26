"""readers.py defines which file formats exist, how each becomes tables and which files hold data.

An R file goes through pyreadr (with R's level order restored)
or through the pure-Python rdata where librdata rejects it (_RFile).
A file in a CRAN package's data/ folder is read by utils::data()'s rules (_DataFolder).
Base R's data/*.R files are read by the deparse reader.
Every other format goes through pandas (_PandasFile, _JsonFile):
one table per file, named by its label, or one per data sheet of a workbook.
The R routes agree on pyreadr's types, so a table is the same whichever reader made it:
an integer int32 (float where it holds NA), a logical bool, a factor in R's level order.
An object that is no table is kept by name as None, so a source still lists it.
A column is set by item assignment, since `DataFrame.assign` takes no column named `self`.

pipeline:
---------
a file in a source's tree
-> data, not documentation                               is_data
-> its format family, by suffix and folder               read
-> every object of the file as a table (by name)         _RFile | _DataFolder | _PandasFile .read
"""

from __future__ import annotations

import csv
import gzip
import io
import json
import struct
import warnings
import zipfile
from collections import Counter
from pathlib import Path
from typing import Literal

import pandas as pd
import pyreadstat
import rdata
from mixedbench.datasets.deparse import Deparse, DeparseError
from pyreadr import LibrdataError, PyreadrError
from pyreadr._pyreadr_parser import PyreadrParser

# =====================================================================================
# file kinds
# =====================================================================================
# the suffixes each reader takes, and the names that point to documentation.
R_FILES = {'.rda', '.rdata', '.rds'}  # meant for pyreadr, or rdata
TEXT_DATA_FILES = {'.tab', '.txt', '.csv'}  # those utils::data() also reads compressed
DATA_FILES = {'.r', *TEXT_DATA_FILES}  # meant for utils::data()
TABLE_FILES = {  # meant for pandas
    '.csv', '.tsv', '.tab', '.txt', '.dat', '.xlsx', '.xls', '.json', '.dta', '.sav',
    '.arrow', '.pq', '.parquet',
}  # fmt: skip
DOC_STEMS = ('readme', 'codebook', 'description', 'notes', 'metadata', 'variables', 'dictionary')
Reader = Literal['pyreadr', 'rdata', 'pandas', 'deparse']


# =====================================================================================
# which files hold data
# =====================================================================================
# what the loader enumerates in a source, and what documents it
def is_data(file: Path, *, cran: bool = False) -> bool:
    """What utils::data() reads in a CRAN package's data/ folder, elsewhere what R or pandas
    read less documentation, and never Stan initial values or a zip's resource forks."""
    readable = R_FILES | TABLE_FILES
    if cran:
        readable = R_FILES | DATA_FILES
    if _bare(file, cran=cran).suffix not in readable:
        return False
    if file.name.endswith('.init.json') or '__MACOSX' in file.parts:
        return False
    if cran:
        return True
    return not _is_doc(file) and not _describes_sibling(file)


def _bare(file: Path, *, cran: bool = False) -> Path:
    """The file's name without its `.zip` or `.gz` wrapper (`radon.json.zip`, `apnea.tsv.gz`),
    in a CRAN package's data/ folder also without the `.bz2` or `.xz` utils::data() reads
    around a text table: the suffix says how to read it, the stem what documents it."""
    name = file.name.lower().removesuffix('.zip').removesuffix('.gz')
    unwrapped = name.removesuffix('.bz2').removesuffix('.xz')
    if cran and Path(unwrapped).suffix in TEXT_DATA_FILES:
        name = unwrapped
    return Path(name)


def _is_doc(file: Path) -> bool:
    """Markdown and reST, a `.txt` named like documentation (`codebook.txt`),
    and a suffix-less file in capitals (`README`, `LICENSE`), but no dotfile."""
    suffix = file.suffix.lower()
    if suffix in ('.md', '.rst'):
        return True
    if suffix == '.txt':
        return any(stem in file.stem.lower() for stem in DOC_STEMS)
    return suffix == '' and file.name.isupper()


def _describes_sibling(file: Path) -> bool:
    """A `.txt` named after a data file of another format beside it
    (`lead.txt` beside `lead.dta`) describes that file."""
    if file.suffix.lower() != '.txt':
        return False
    siblings = [f for f in file.parent.iterdir() if f.is_file() and f != file]
    return any(_bare(f).stem == file.stem.lower() for f in siblings)


# =====================================================================================
# text
# =====================================================================================
# the parsing every text reader shares, and the numbers the loader's declared types use
def numbers(values: pd.Series) -> pd.Series:
    """Text as numbers, typed as pd.to_numeric types them,
    a float by Python's float(), which rounds correctly on every platform."""
    typed = pd.to_numeric(values)
    if typed.dtype != 'float64':
        return typed
    # pandas' own conversion is not correctly rounded, and computes in long double,
    # 80-bit on x86 and 64-bit on ARM: an ulp off, on each platform for other numbers
    return values.astype('float64')


def _read_csv(file: Path, **options) -> pd.DataFrame:
    """pandas' C reader, its floats parsed by Python's float() (`round_trip`), not by pandas'
    own conversion, which numbers() avoids. A column is typed whole, not chunk by chunk,
    where a column of numbers that turns to words would mix types."""
    return pd.read_csv(file, engine='c', float_precision='round_trip', low_memory=False, **options)


def _read_fixed_width(file: Path, **options) -> pd.DataFrame:
    """read_fwf's table, its float columns read again as text and made numbers,
    since read_fwf has no C engine to parse them by float()."""
    table = pd.read_fwf(file, **options)
    floats = table.columns[table.dtypes == 'float64']
    text = pd.read_fwf(file, **options, dtype={column: str for column in floats})
    for column in floats:
        table[column] = numbers(text[column])
    return table


# =====================================================================================
# R files
# =====================================================================================
class _RFile:
    """An .rda, .RData or .rds file, through pyreadr, or through rdata where librdata refuses."""

    R_ERRORS = (PyreadrError, LibrdataError, IndexError, UnicodeDecodeError)
    RDATA_ERRORS = (ValueError, AssertionError)
    FRAME_CLASSES = r'Missing constructor for R class "(data\.table|tbl_df|tbl)"'

    @staticmethod
    def read(path: Path) -> tuple[dict[str, pd.DataFrame | None], Reader]:
        try:
            return _RFile._pyreadr(path), 'pyreadr'
        except _RFile.R_ERRORS:
            return _RFile._rdata(path), 'rdata'

    # ------------------------------------------------------------------------------------------
    # file -> pyreadr | rdata -> tables
    # ------------------------------------------------------------------------------------------

    @staticmethod
    def _pyreadr(path: Path) -> dict[str, pd.DataFrame | None]:
        """Like `pyreadr.read_r`, but factor levels keep R's order
        and an object pyreadr cannot turn into a DataFrame is None."""
        parser = PyreadrParser()
        parser.parse(bytes(path))
        tables = {}
        for parsed in parser.table_data:
            name = parsed.name or path.stem  # an .rds carries no object name
            if parsed.dim_num > 2:  # an array, which pyreadr hands to xarray
                tables[name] = None
                continue
            try:
                table = parsed.convert_to_dataframe()
            except PyreadrError:  # a matrix column
                tables[name] = None
                continue
            for position, labels in parsed.value_labels.items():  # {column: {code: label}}
                column = table.columns[position]
                levels = [labels[code] for code in sorted(labels)]  # R orders levels by code
                # pyreadr used astype('category'), which sorts levels and drops unused ones
                table[column] = table[column].cat.set_categories(levels)
            tables[name] = _RFile._numbers_as_float(table)
        return tables

    @staticmethod
    def _numbers_as_float(table: pd.DataFrame) -> pd.DataFrame:
        """An object column of ints and NaN, pyreadr's R integer vector with NA, becomes float."""
        typed = table.copy(deep=False)  # the columns are replaced, never written into
        for column in table.columns[table.dtypes == object]:
            present = table[column].dropna()
            if present.map(lambda v: isinstance(v, (int, float))).all():
                typed[column] = pd.to_numeric(table[column])
        return typed

    @staticmethod
    def _rdata(path: Path) -> dict[str, pd.DataFrame | None]:
        """Through the pure-Python rdata, where a list or a model fit is no table."""
        try:
            objects = _RFile._rdata_objects(path)
        except _RFile.RDATA_ERRORS:
            return {path.stem: None}
        tables = {}
        for name, value in objects.items():
            if name.startswith('.'):  # R's hidden objects (`.Random.seed`), left out as ls() does
                continue
            tables[name] = None
            if isinstance(value, pd.DataFrame):
                # R's integer row names, 1-based or a subset's, as pyreadr's 0-based range
                tables[name] = _RFile._pyreadr_types(value.reset_index(drop=True))
        return tables

    @staticmethod
    def _rdata_objects(path: Path) -> dict:
        """An .rds holds one object, named by the file as `_pyreadr` names it."""
        with warnings.catch_warnings():
            warnings.filterwarnings('ignore', _RFile.FRAME_CLASSES, UserWarning)
            if path.suffix.lower() == '.rds':
                return {path.stem: rdata.read_rds(path)}
            return rdata.read_rda(path)

    @staticmethod
    def _pyreadr_types(table: pd.DataFrame) -> pd.DataFrame:
        """The nullable dtypes of rdata as pyreadr's: an R integer column int32, a logical bool,
        either float where it holds NA, a string column pandas' default string."""
        types = {}
        for column in table.columns[table.dtypes == 'Int32']:
            types[column] = 'int32'
        for column in table.columns[table.dtypes == 'boolean']:
            types[column] = 'bool'
        for column in list(types):
            if table[column].isna().any():
                types[column] = 'float64'
        for column in table.columns[table.dtypes == 'string']:
            types[column] = 'str'
        return table.astype(types)


# =====================================================================================
# a CRAN package's data/ folder
# =====================================================================================
class _DataFolder:
    """A text or .R file in a CRAN package's data/ folder, read as utils::data() reads it."""

    R_LOGICALS = {
        'T': True, 'TRUE': True, 'true': True, 'True': True,
        'F': False, 'FALSE': False, 'false': False, 'False': False,
    }  # fmt: skip

    @staticmethod
    def read(file: Path) -> tuple[dict[str, pd.DataFrame | None], Reader]:
        if file.suffix.lower() == '.r':
            return _DataFolder._deparse(file), 'deparse'
        return _DataFolder._read_table(file), 'pandas'

    # ------------------------------------------------------------------------------------------
    # file -> deparse | read.table -> tables
    # ------------------------------------------------------------------------------------------

    @staticmethod
    def _deparse(file: Path) -> dict[str, pd.DataFrame | None]:
        try:
            return Deparse(file).tables()
        except DeparseError:  # most of base R's data/*.R files: time series, matrices
            return {file.stem: None}

    @staticmethod
    def _read_table(file: Path) -> dict[str, pd.DataFrame | None]:
        """read.table(header = TRUE, as.is = FALSE), with `sep = ';'` for a `.csv`.
        Levels sort by code point, as R sorts them in the C locale, not by ICU collation."""
        unwrapped = _bare(file, cran=True)
        sep = r'\s+'
        if unwrapped.suffix == '.csv':
            sep = ';'
        options = {'sep': sep, 'quotechar': '"', 'na_values': ['NA'], 'keep_default_na': False}
        table = _read_csv(file, **options)
        # data() reads BTdata.tab.gz as BTdata: the bare stem's length, in the file name's case
        stem = file.name[: len(unwrapped.stem)]
        return {stem: _DataFolder._type_convert(table)}

    @staticmethod
    def _type_convert(table: pd.DataFrame) -> pd.DataFrame:
        """R's type.convert on the columns pandas read: integers int32 (float where they hold NA),
        logicals and factors as R types them."""
        converted = table.copy(deep=False)  # the columns are replaced, never written into
        for column in table.columns[table.dtypes == 'int64']:
            converted[column] = table[column].astype('int32')
        for column in table.columns[table.dtypes.map(pd.api.types.is_string_dtype)]:
            converted[column] = _DataFolder._logical_or_factor(table[column])
        return converted

    @staticmethod
    def _logical_or_factor(values: pd.Series) -> pd.Series:
        """A column of R's logical spellings (`T`, `FALSE`) is bool, or float where it holds NA."""
        present = set(values.dropna())
        if not present <= set(_DataFolder.R_LOGICALS):
            return values.astype('category')
        logical = values.map(_DataFolder.R_LOGICALS)
        if logical.isna().any():
            return logical.astype('float64')
        return logical.astype('bool')


# =====================================================================================
# JSON files
# =====================================================================================
class _JsonFile:
    """A .json or .json.zip file: JSON records, or a Stan data dict as the table of its
    observations."""

    # ------------------------------------------------------------------------------------------
    # file -> dict -> observations -> table
    # ------------------------------------------------------------------------------------------

    @staticmethod
    def read(file: Path) -> pd.DataFrame | None:
        data = _JsonFile._unwrap(file)
        content = json.loads(data)
        if not isinstance(content, dict):
            return pd.read_json(io.BytesIO(data), precise_float=True)
        return _JsonFile._observations(content)

    @staticmethod
    def _unwrap(file: Path) -> bytes:
        if file.suffix.lower() != '.zip':
            return file.read_bytes()
        with zipfile.ZipFile(file) as z:
            member = z.namelist()[0]
            return z.read(member)

    @staticmethod
    def _observations(content: dict) -> pd.DataFrame | None:
        """The arrays of the modal length are the columns, a dict without arrays no table.
        Scalars, arrays of another length and of three or more dimensions are no columns."""
        n = _JsonFile._observation_length(content)
        if n is None:
            return None
        columns = {}
        for name, value in content.items():
            if not isinstance(value, list) or len(value) != n:
                continue
            depth = _JsonFile._depth(value)
            if depth > 2:
                continue
            if depth == 2:  # a matrix, one row per observation, as numbered columns
                for k in range(len(value[0])):
                    columns[f'{name}_{k + 1}'] = [row[k] for row in value]
            else:
                columns[name] = value
        return pd.DataFrame(columns)

    @staticmethod
    def _observation_length(content: dict) -> int | None:
        """The modal length of the dict's arrays, a Stan data dict's number of observations.
        A tie goes to the longer length, since observations outnumber groups."""
        lengths = Counter(len(value) for value in content.values() if isinstance(value, list))
        if not lengths:
            return None
        return max(lengths, key=lambda length: (lengths[length], length))

    @staticmethod
    def _depth(value: list) -> int:
        """Dimensions of a nested array: 1 for a vector, 2 for a matrix, and so on."""
        depth = 0
        while isinstance(value, list):
            depth += 1
            value = value[0] if value else None
        return depth


# =====================================================================================
# pandas files
# =====================================================================================
class _PandasFile:
    """Any other file, through pandas: one table named by its label,
    or one per data sheet of a workbook."""

    # the names of a workbook's codebook sheets
    NOTE_SHEETS = ('contents', 'readme', 'codebook', 'notes', 'description')

    # ------------------------------------------------------------------------------------------
    # file -> workbook | layout | extension -> tables
    # ------------------------------------------------------------------------------------------

    @staticmethod
    def read(
        file: Path, label: str, layout: tuple[str, ...] | None
    ) -> dict[str, pd.DataFrame | None]:
        """`layout` declares the columns of a headerless text file."""
        if _bare(file).suffix in ('.xlsx', '.xls'):
            return _PandasFile._read_workbook(file, label)
        if layout is not None:
            return {label: _PandasFile._read_layout(file, layout)}
        return {label: _PandasFile._read_by_extension(file)}

    @staticmethod
    def _read_workbook(file: Path, label: str) -> dict[str, pd.DataFrame | None]:
        """One object per data sheet, `<label>!<sheet>`, a workbook of one data sheet the file.
        Sheets named like documentation (`Contents`) and empty ones (`Sheet2`) are none."""
        sheets = pd.read_excel(file, sheet_name=None)
        objects = {}
        for name, table in sheets.items():
            if not _PandasFile._is_note_sheet(name) and len(table):
                # names stripped as in text files
                objects[f'{label}!{name}'] = table.rename(columns=lambda c: str(c).strip())
        if len(objects) == 1:
            (table,) = objects.values()
            return {label: table}
        return objects

    @staticmethod
    def _is_note_sheet(name: str) -> bool:
        return any(stem in name.lower() for stem in _PandasFile.NOTE_SHEETS)

    @staticmethod
    def _read_layout(file: Path, layout: tuple[str, ...]) -> pd.DataFrame:
        """`name:start-end` entries are fixed-width columns, plain names whitespace-separated ones.
        Character positions count from 1, as layout sheets do."""
        names, spans = [], []
        for entry in layout:
            name, _, span = entry.partition(':')
            names.append(name)
            if span:
                start, _, end = span.partition('-')
                spans.append((int(start) - 1, int(end or start)))
        if spans:
            return _read_fixed_width(file, colspecs=spans, names=names, header=None)
        return _read_csv(file, sep=r'\s+', names=names, header=None)

    @staticmethod
    def _read_by_extension(file: Path) -> pd.DataFrame | None:
        suffix = _bare(file).suffix
        if suffix == '.json':
            return _JsonFile.read(file)
        if suffix == '.dta':
            return _PandasFile._read_stata(file)
        if suffix == '.sav':
            return _PandasFile._read_spss(file)
        if suffix == '.arrow':
            return pd.read_feather(file)
        if suffix in ('.pq', '.parquet'):
            return pd.read_parquet(file)
        return _PandasFile._read_delimited(file)

    @staticmethod
    def _read_stata(file: Path) -> pd.DataFrame:
        """Read by pandas, or by pyreadstat where pandas misparses the value-label section,
        with the labels applied the same way."""
        try:
            return pd.read_stata(file)
        except struct.error:
            labeled = {'apply_value_formats': True, 'formats_as_category': True}
            table, _ = pyreadstat.read_dta(str(file), **labeled)
            return table

    @staticmethod
    def _read_spss(file: Path) -> pd.DataFrame:
        """Value labels that cover every value of a column make it a categorical in code order.
        Labels on a scale's extremes alone (`lowest`, `highest`) leave it numeric."""
        table, meta = pyreadstat.read_sav(str(file))
        for column, labels in meta.variable_value_labels.items():
            present = set(table[column].dropna())
            if present <= set(labels):  # pandas would make every value a category
                levels = [labels[code] for code in sorted(labels)]
                table[column] = pd.Categorical(table[column].map(labels), categories=levels)
        return table

    @staticmethod
    def _read_delimited(file: Path) -> pd.DataFrame | None:
        """The separator sniffed from the header, or whitespace where it holds none of the usual
        ones. A `#` banner above the table is skipped, and what does not parse is no table."""
        # undecodable bytes (a latin-1 degree sign) replaced, a byte-order mark dropped
        options = {'encoding': 'utf-8-sig', 'encoding_errors': 'replace'}
        banner, header, first_row = _PandasFile._read_banner(file)
        sep = r'\s+'  # columns aligned with runs of spaces
        if any(mark in header for mark in ',;\t|'):
            # what pandas' python engine sniffs (sep=None), read by the C engine in one pass;
            # pandas decodes utf-8-sig, so its sniffer never sees a byte-order mark
            sep = csv.Sniffer().sniff(header.removeprefix('\ufeff')).delimiter
            # read.table splits a header on whitespace, so names parted by a space
            # (`pop/1000 births`) head a body one field wider than the header under its separator
            fields = len(first_row.split(sep))
            if len(header.split(sep)) == fields - 1 and len(header.split()) == fields:
                sep = r'\s+'
        decimal = '.'
        if ';' in header:  # R's write.csv2 writes decimal commas
            decimal = ','
        try:  # pandas opens a `.gz` itself
            table = _read_csv(file, sep=sep, skiprows=banner, **options)
        except pd.errors.ParserError:
            return None
        return _PandasFile._tidy_text(table, decimal)

    @staticmethod
    def _read_banner(file: Path) -> tuple[int, str, str]:
        """Returns the count of lines starting with `#` that open the file, the header line
        after them and the first row."""
        opener = open
        if file.suffix.lower() == '.gz':
            opener = gzip.open
        banner = 0
        # text mode ends a line at `\r` too, as classic Mac OS wrote them; the header keeps its
        # line ending, as the line pandas' sniffer reads does
        with opener(file, 'rt', encoding='utf-8', errors='replace', newline='') as f:
            for line in f:
                if not line.startswith('#'):
                    return banner, line, f.readline()
                banner += 1
        return banner, '', ''

    @staticmethod
    def _tidy_text(table: pd.DataFrame, decimal: str) -> pd.DataFrame:
        """Padded names and fields (`NA       `) stripped,
        so that a column of numbers with `NA` is numeric with missing values."""
        table = table.rename(columns=lambda name: str(name).strip())
        for column in table.columns[table.dtypes.map(pd.api.types.is_string_dtype)]:
            if pd.api.types.infer_dtype(table[column]) == 'boolean':  # TRUE, FALSE and NA
                continue
            values = table[column].str.strip().replace({'': None, 'NA': None})
            points = values.str.replace(decimal, '.', regex=False)
            parsed = pd.to_numeric(points, errors='coerce')
            if parsed.notna().sum() == values.notna().sum():  # every present value a number
                values = numbers(points)
            table[column] = values
        return table


# =====================================================================================
# the reader of a file
# =====================================================================================
def read(
    file: Path, label: str, *, layout: tuple[str, ...] | None = None, cran: bool = False
) -> tuple[dict[str, pd.DataFrame | None], Reader]:
    """The file's objects as tables, by name, and the reader that read them."""
    if file.suffix.lower() in R_FILES:
        return _RFile.read(file)
    if cran:
        return _DataFolder.read(file)
    return _PandasFile.read(file, label, layout), 'pandas'
