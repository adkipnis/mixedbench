"""flat.py runs the flat pass: the survey's tables filed `no grouping structure`, screened for
the registry's two oversights before they are measured beside the registry as the flat sample.

pipeline:
---------
excluded.csv and candidates.csv
-> the frame: each flat table with its stratum              FlatPass.derive_frame
-> a read table's filing words and id-like columns          FlatPass.screen_table
-> flat_screen.csv, the second reading's worklist           FlatPass.screen
-> the sample: the screened frame decided by the verdicts   FlatPass._select_sample
-> each sample table with its response, or none             FlatPass._select_responded
-> a named response's statistics, by its type               FlatPass._measure_response
-> a table's sizes, design and column statistics            FlatPass.measure_table
-> flat.csv, flat_columns.csv, flat_response_statistics.csv FlatPass.measure
-> quantiles.yaml and SUMMARY.md with the flat split        Summarizer.flush
-> a hand check's sample: 50 verdicts, 25 or 15 responses   FlatPass.draw
-> one batch as a prompt with page and download URLs        FlatPass.handoff
-> the share of the hand check that stood per stratum       FlatPass.agree
-> the wide tables as an issue's list                       FlatPass.list_wide

Run a step from the repo root; a hand check's steps name it, `verdict`, `response` or `recheck`:

    uv run python survey/flat.py screen
    uv run python survey/flat.py measure
    uv run python survey/flat.py draw --check response
    uv run python survey/flat.py handoff --check response --batch 1
    uv run python survey/flat.py agree --check response
    uv run python survey/flat.py draw --check recheck
    uv run python survey/flat.py wide
"""

from __future__ import annotations

import argparse
import re
from pathlib import Path

import pandas as pd
from columns import COLUMN_STATISTICS, measure_max_abs_rho, measure_shape
from dimensions import compute_condition_index
from mixedbench.contract import code_covariate, column_kind, count_width, drop_aliased
from mixedbench.datasets import Loader
from mixedbench.registry.row import read_csv, split_list, write_csv
from pull import Puller
from responses import MARGINAL_COLUMNS, code_response, measure_response
from schema import FLAT_RESPONSES, FLAT_VERDICTS, Table
from sources import read_frame
from verify import Links, draw_sample, render_help_page

HERE = Path(__file__).parent

# =====================================================================================
# globals
# =====================================================================================
# the pre-screen's verdict -> the stratum of a table filed `no grouping structure`; a table
# stopped at `one column`, `under 3 rows` or `no frame` cannot be measured
STRATA = {'pass': 'read', 'no repeated column': 'prescreened'}
# the screen's two rules flag a read table for a second reading, all that a false positive costs
FILING_WORDS = re.compile(r'\b(?:wide|repeat|occasion|visit)\w*', re.IGNORECASE)
ID_STEMS = (
    'subj', 'participant', 'patient', 'person', 'site', 'school', 'plot', 'block', 'unit',
    'household', 'cluster', 'animal', 'family', 'pair', 'group', 'country', 'region', 'state',
    'county', 'city', 'team', 'firm', 'cow', 'rat', 'litter', 'tree', 'field', 'farm', 'herd',
    'clinic', 'hospital', 'center', 'centre', 'ward', 'class', 'student', 'pupil', 'teacher',
    'judge', 'rater', 'item', 'word', 'trial', 'session', 'wave', 'year', 'time', 'day', 'week',
    'month', 'date',
)  # fmt: skip
MANY_LEVELS = 10  # a repeated integer column with more levels is recorded for the hand sample
# opens a response reading's evidence where the reader found the table grouped or wide, which
# flags the table as the screen does
NOT_FLAT = 'NOT FLAT:'
# a prescreened table's filing line is the pre-screen's verdict, and it holds no repeated column
UNSCREENED = {'words': '', 'id_columns': '', 'integer_columns': '', 'flagged': 'no'}
# flat_screen.csv: one row per frame table; a list of words or columns is `;`-separated
SCREEN_COLUMNS = ('source', 'object', 'tier', 'stratum', *UNSCREENED)
COLUMN_TYPES = ('continuous', 'binary', 'categorical', 'ordered')  # the kinds `column_kind` gives
# flat.csv: one row per table of the flat sample, how it got in, its response, its sizes and
# its design
FLAT_COLUMNS = (
    'source', 'object', 'tier', 'stratum', 'basis', 'evidence', 'response', 'n_obs',
    'n_columns', 'n_continuous', 'n_binary', 'n_categorical', 'n_ordered', 'n_id_columns',
    'd_all', 'condition_all',
)  # fmt: skip
# flat_columns.csv: columns.csv's columns less those a registry row's model binds, and whether
# the column labels its rows
FLAT_COLUMN_COLUMNS = (
    'source', 'object', 'tier', 'column', 'type', 'K', 'id_column', 'missing_share',
    *COLUMN_STATISTICS,
)  # fmt: skip
# flat_response_statistics.csv: responses.csv's columns for each table that names a response,
# less the registry row's model index
FLAT_RESPONSE_STATISTIC_COLUMNS = ('source', 'object', 'tier', *MARGINAL_COLUMNS)
# a batch's handoff opens with a prompt that a checker who knows neither the survey nor the
# repository can act on, one for the verdicts and one for the responses
VERDICT_HEAD = """# Flat tables, {title}, batch {batch}

You check {n} tables from public statistics sources that a survey filed as having no grouping
structure, so that they can serve as a reference sample of flat tables beside a registry of
grouped ones.
A language model read each table once, and read the flagged ones a second time.
Open each table's page and download, read its documentation and its columns, and decide which
verdict holds.

## Verdicts

- **flat:** no documented model fits the table with a random effect, and no column indexes a
  unit the rows repeat within. A design factor of fixed levels (treatment, dose, sex), a field
  coordinate each plot holds once, a count and an id with one row per unit are no grouping
  factor.
- **wide:** grouped data stored wide, its repeated measures as columns (`y1` to `y4` for four
  visits, one column per year), whether or not the source also holds a long form.
- **hidden grouping:** a column indexes a unit the rows repeat within, a subject, plot, school,
  site or wave with two or more rows each, whether or not the documentation fits a model with
  it.

Four rules settle the edge cases:

- **Levels:** a grouping factor no documented model fits needs at least five levels sampled
  from a larger population (Harrison et al. 2018; Bolker et al. 2009). Fewer levels, or a few
  exhaustive ones (a city's boroughs, a country's regions), make a design factor.
- **Plots:** coordinates that identify one plot observed on several occasions on the same land
  group as `row:col`, even where some plots are observed once.
- **Waves:** a wave that a documented model fits as fixed, or separately per wave, keeps the
  table flat.
- **Wide first:** a wide table that also has a grouping column is `wide`.

## Per table

- **page, download:** the source at the version the survey read; the file names the table
  inside an archive.
- **filing:** the first reading's reason for calling the table flat, or `no repeated column`
  where no column repeats a value.
- **screen:** the filing words or id-like columns that flagged the table for the second
  reading. Integer columns of more than ten repeated levels flag nothing yet; this check
  decides whether they should. The screen is a reason to look, never evidence.
- **second reading:** its evidence for `flat`, where the table had one.
- **help page:** the documentation the first reading saw, where one exists, ending with the
  table's column types and first rows; cut at 20,000 characters.

## Answer

One bullet per table in this order, nothing else:

- `<n> · <source> · <object>: stands - <what makes it flat>`
- `<n> · <source> · <object>: wide - <the columns that repeat a measure>`
- `<n> · <source> · <object>: hidden grouping <column or a:b> - <its levels, rows per level,
  the documented model and its link if any>`

Take the evidence from the source, not from the filing or the screen alone.
"""


RESPONSE_HEAD = """# Flat tables, {title}, batch {batch}

You check {n} tables from public statistics sources that a survey holds as flat tables, tables
with no grouping structure, kept as a reference sample beside a registry of grouped ones.
A language model read each table's documentation and named its response, or `none`.
Open each table's page and download, read its documentation, and decide whether the response
holds.

## The response

- **A column:** the outcome of the first model the documentation fits or states on this table:
  the help page's first, else the first in the files the source ships with it at the version
  read (example and chapter scripts, vignettes, notebooks, Stan programs, a deposit's code),
  else the first in the material its authors or publisher wrote, wherever it is hosted (a
  documentation site, a book's companion page or code, course scripts), each in the order the
  source presents them. A fit of one column's distribution has that column as
  its outcome, and a model fitted on a subset, a renaming or a re-export of the table's rows
  documents the table too; test code does not. Without a model, a column the documentation
  calls the response or the outcome, or the quantity it says an analysis of the table relates
  to the other columns, is the response. It is named as the table names the column; a
  transformed outcome (`log(y)`) names the raw column `y`; successes out of trials name the
  successes.
- **none:** no model is documented and no outcome named (the table is only described, plotted
  or summarized, or the documentation names a topic but no column, or two outcomes without an
  order), the outcomes are analyzed jointly (e.g. a correlation, a principal component or
  cluster analysis, a test of independence), or the outcome is no column of the table
  (computed from several columns, aggregated to other units, or found only in a table that
  does not hold these rows).

A response is never inferred: a table whose documentation neither models nor names an outcome
is `none`, even where one column is plainly the outcome. A model recalled from a book that
neither the source's files nor its authors' or publisher's material hold does not count, nor
does an analysis by others (a blog, another author's course).

## Per table

- **page, download:** the source at the version the survey read; the file names the table
  inside an archive. A CRAN package's files are on GitHub's mirror beside the download.
- **response, evidence:** the reading and the model or the reason it rests on. `NOT FLAT:`
  opens the evidence of a table the reader found grouped or wide; the response is checked all
  the same.
- **help page:** the documentation the reader saw, where one exists, ending with the table's
  column types and first rows; cut at 20,000 characters.

## Answer

One bullet per table in this order, nothing else:

- `<n> · <source> · <object>: stands - <the documented model, or why there is none>`
- `<n> · <source> · <object>: response <column> - <the first documented model and where it
  stands>`
- `<n> · <source> · <object>: none - <no model, a joint analysis, or no column, and why>`

Take the evidence from the source, not from the reading alone.
"""


# =====================================================================================
# hand checks
# =====================================================================================
# a hand check is a seeded sample of the flat sample, checked at the source in the browser in
# batches; its agreement file gives the share that stood per stratum.
class VerdictCheck:
    """The verdicts' check: a drawn table stood when it is still in the flat sample."""

    TITLE = 'hand check'
    STRATA = ('prescreened', 'read/unflagged', 'read/flagged', 'read/integer')
    SIZE = 50
    SEED = 2  # the registry's hand samples took 0 and 1
    SAMPLE = 'flat_sample.csv'
    AGREEMENT = 'flat_agreement.csv'
    # per drawn table, its stratum and batch, and what its handoff shows as it stood at the draw
    COLUMNS = (
        'source', 'object', 'tier', 'file', 'stratum', 'batch', 'basis', 'evidence', 'detail',
        'words', 'id_columns', 'integer_columns',
    )  # fmt: skip
    HEAD = VERDICT_HEAD
    # a drawn table's screen columns as its handoff names them
    SCREEN_REASONS = {
        'words': 'filing words',
        'id_columns': 'id-like columns',
        'integer_columns': 'integer columns',
    }

    def select_population(self, flat: FlatPass) -> pd.DataFrame:
        """The sample's tables with how they got in; read/integer holds the unflagged tables the
        dropped integer-levels rule alone would have flagged."""
        population = []
        for _, row in flat._select_sample().iterrows():
            stratum = {'stratum': self._find_stratum(row)}
            population.append(row.to_dict() | flat._find_basis(row) | stratum)
        return pd.DataFrame(population)

    @staticmethod
    def _find_stratum(row: pd.Series) -> str:
        if row['stratum'] == 'prescreened':
            return 'prescreened'
        if row['flagged'] == 'yes':
            return 'read/flagged'
        if row['integer_columns'] != '':
            return 'read/integer'
        return 'read/unflagged'

    def render_lines(self, row: pd.Series) -> list[str]:
        second_reading = row['evidence'] if row['basis'] == 'second reading' else '-'
        return [
            f'- filing: {row["detail"]}',
            f'- screen: {self._render_screen(row)}',
            f'- second reading: {second_reading}',
        ]

    @classmethod
    def _render_screen(cls, row: pd.Series) -> str:
        reasons = []
        for column, name in cls.SCREEN_REASONS.items():
            names = [f'`{c}`' for c in split_list(row[column])]
            if names:
                reasons.append(f'{name} {", ".join(names)}')
        return '; '.join(reasons) or '-'

    @staticmethod
    def find_stood(flat: FlatPass, drawn: pd.DataFrame) -> pd.Series:
        """A table the check took out of the frame or the sample did not stand."""
        kept = flat._select_sample()[['source', 'object']]
        joined = drawn.merge(kept, on=['source', 'object'], how='left', indicator=True)
        return joined['_merge'] == 'both'


class ResponseCheck:
    """The responses' check: a drawn table stood when it is still in the flat sample with the
    response drawn."""

    TITLE = 'response check'
    STRATA = ('named', 'none')
    SIZE = 25
    SEED = 3
    SAMPLE = 'flat_response_sample.csv'
    AGREEMENT = 'flat_response_agreement.csv'
    COLUMNS = ('source', 'object', 'tier', 'file', 'stratum', 'batch', 'response', 'evidence')
    HEAD = RESPONSE_HEAD

    @staticmethod
    def select_population(flat: FlatPass) -> pd.DataFrame:
        responded = flat._select_responded()
        named = responded['response'] != 'none'
        stratum = named.map({True: 'named', False: 'none'})
        return responded.assign(evidence=responded['response_evidence'], stratum=stratum)

    @staticmethod
    def render_lines(row: pd.Series) -> list[str]:
        return [f'- response: {row["response"]}', f'- evidence: {row["evidence"]}']

    @staticmethod
    def find_stood(flat: FlatPass, drawn: pd.DataFrame) -> pd.Series:
        """A hand correction replaced the response in flat_responses.csv, and a table the check
        took out of the frame or the sample has none."""
        kept = flat._select_responded()[['source', 'object', 'response']]
        joined = drawn.merge(kept, on=['source', 'object'], how='left', suffixes=('', '_merged'))
        return joined['response'] == joined['response_merged']


class ResponseRecheck(ResponseCheck):
    """The none stratum's second check, after the first missed the bar: fresh none tables, none
    of them drawn by the first check."""

    TITLE = 'response recheck'
    STRATA = ('none',)
    SIZE = 15
    SEED = 4
    SAMPLE = 'flat_response_recheck_sample.csv'
    AGREEMENT = 'flat_response_recheck_agreement.csv'

    def select_population(self, flat: FlatPass) -> pd.DataFrame:
        population = super().select_population(flat)
        drawn = read_csv(flat.survey / ResponseCheck.SAMPLE)[['source', 'object']]
        joined = population.merge(drawn, on=['source', 'object'], how='left', indicator=True)
        fresh = (joined['_merge'] == 'left_only') & (joined['stratum'] == 'none')
        return joined[fresh].drop(columns='_merge')


HandCheck = VerdictCheck | ResponseCheck
CHECKS = {'verdict': VerdictCheck(), 'response': ResponseCheck(), 'recheck': ResponseRecheck()}


# =====================================================================================
# flat pass
# =====================================================================================
class FlatPass:
    def __init__(self, registry: Path, survey: Path, loader: Loader | None = None) -> None:
        self.registry, self.survey = Path(registry), Path(survey)
        self.loader = loader or Loader(self.registry / 'cache')
        self.sources = read_frame(self.registry).sources

    def screen(self) -> None:
        """flat_screen.csv: every frame table with its stratum, a read one with its screen."""
        screened = self._screen_frame()
        write_csv(screened[list(SCREEN_COLUMNS)], self.survey / 'flat_screen.csv')

    def measure(self) -> None:
        """flat.csv and flat_columns.csv: every table of the flat sample, measured without its
        response; flat_response_statistics.csv: each named response, measured by its type.
        Refuses, naming them, while a flagged table has no verdict, a sample table no response or
        a named response no type."""
        tables, columns, responses = [], [], []
        for _, row in self._select_responded().iterrows():
            table = self.loader.load(self.sources[row['source']], row['object'])
            identity = {c: row[c] for c in ('source', 'object', 'tier')}
            response = row['response']
            covariates = table
            if response != 'none':
                covariates = table.drop(columns=response)
                responses.append(identity | self._measure_response(table, covariates, row))
            measured, measured_columns = self.measure_table(covariates)
            how = {'stratum': row['stratum']} | self._find_basis(row) | {'response': response}
            tables.append(identity | how | measured)
            for column in measured_columns:
                columns.append(identity | column)
        write_csv(pd.DataFrame(tables, columns=FLAT_COLUMNS), self.registry / 'flat.csv')
        flat_columns = pd.DataFrame(columns, columns=FLAT_COLUMN_COLUMNS)
        write_csv(flat_columns, self.registry / 'flat_columns.csv')
        statistics = pd.DataFrame(responses, columns=FLAT_RESPONSE_STATISTIC_COLUMNS)
        write_csv(statistics, self.registry / 'flat_response_statistics.csv')

    # ---------------------------------------------------------------------------------
    # pipeline: merged files -> frame -> a read table's screen
    # ---------------------------------------------------------------------------------

    def derive_frame(self) -> pd.DataFrame:
        """The exclusions filed `no grouping structure` joined to their candidates rows, with
        their stratum, in frame order."""
        excluded = read_csv(self.registry / 'excluded.csv')
        flat = excluded[excluded['reason'] == 'no grouping structure']
        candidates = read_csv(self.survey / 'candidates.csv')
        frame = candidates.merge(flat, on=['tier', 'source', 'object'])
        frame = frame[frame['screen'].isin(STRATA)].reset_index(drop=True)
        return frame.assign(stratum=frame['screen'].map(STRATA))

    def _screen_frame(self) -> pd.DataFrame:
        """The frame with each read table's screen; a prescreened table stays unscreened."""
        frame = self.derive_frame()
        screenings = []
        for _, row in frame.iterrows():
            screening = UNSCREENED
            if row['stratum'] == 'read':
                table = self.loader.load(self.sources[row['source']], row['object'])
                screening = self.screen_table(row['detail'], table)
            screenings.append(screening)
        return frame.join(pd.DataFrame(screenings, index=frame.index, columns=list(UNSCREENED)))

    def screen_table(self, detail: str, table: pd.DataFrame) -> dict[str, str]:
        """A read table's screen: the words of its filing line that say grouped data stored wide
        or repeated, its columns that could index groups and are named like an id, and those of
        many integer levels, which flag nothing."""
        words = sorted({word.lower() for word in FILING_WORDS.findall(detail)})
        id_columns, integer_columns = [], []
        for column in table.columns:
            values = table[column]
            if not Puller.can_group(values):
                continue
            if self._is_id_like(str(column)):
                id_columns.append(str(column))
            if self._is_integer(values) and values.nunique() > MANY_LEVELS:
                integer_columns.append(str(column))
        return {
            'words': ';'.join(words),
            'id_columns': ';'.join(id_columns),
            'integer_columns': ';'.join(integer_columns),
            'flagged': 'yes' if words or id_columns else 'no',
        }

    @staticmethod
    def _is_id_like(name: str) -> bool:
        name = name.lower()
        return name.endswith('id') or name == 'idx' or name.startswith(ID_STEMS)

    @staticmethod
    def _is_integer(values: pd.Series) -> bool:
        """Whether a column that could index groups holds integers: `can_group` refused a
        fractional float."""
        return pd.api.types.is_integer_dtype(values) or pd.api.types.is_float_dtype(values)

    # ---------------------------------------------------------------------------------
    # pipeline: screened frame -> sample -> a table's rows of the two flat files
    # ---------------------------------------------------------------------------------

    def _select_sample(self) -> pd.DataFrame:
        """The screened frame's tables in the flat sample, each with its verdict and its response,
        blank where it has none: a verdict decides its table whatever the screen said; without
        one, a prescreened or unflagged table is in. A table the response reading found not flat
        is flagged as the screen's are."""
        verdicts = self._read_bookkeeping(FLAT_VERDICTS)
        responses = self._read_bookkeeping(FLAT_RESPONSES)
        responses = responses.rename(columns={'evidence': 'response_evidence'})
        screened = self._screen_frame().merge(verdicts, on=['source', 'object'], how='left')
        screened = screened.merge(responses, on=['source', 'object'], how='left').fillna('')
        found_not_flat = screened['response_evidence'].str.startswith(NOT_FLAT)
        flagged = (screened['flagged'] == 'yes') | found_not_flat
        unread = screened[flagged & (screened['verdict'] == '')]
        self._refuse_unread(unread, 'flagged tables without a verdict')
        return screened[screened['verdict'].isin(['', 'flat'])]

    @staticmethod
    def _refuse_unread(unread: pd.DataFrame, waiting: str) -> None:
        """Refuses, naming them, the tables that wait for a reading."""
        if not unread.empty:
            names = '\n'.join(unread['source'] + ' ' + unread['object'])
            raise ValueError(f'{len(unread)} {waiting}:\n{names}')

    @staticmethod
    def _find_basis(row: pd.Series) -> dict[str, str]:
        """How a sample table got in: the second reading's verdict, else the pre-screen's, else
        the first reading's filing line."""
        if row['verdict'] != '':
            return {'basis': 'second reading', 'evidence': row['evidence']}
        if row['stratum'] == 'prescreened':
            return {'basis': 'prescreen', 'evidence': row['screen']}
        return {'basis': 'first reading', 'evidence': row['detail']}

    def _select_responded(self) -> pd.DataFrame:
        """The sample, refused while a table has no response, so that a blank never counts as
        named, or a named response no type. The merge refused a response its table lacks."""
        sample = self._select_sample()
        self._refuse_unread(sample[sample['response'] == ''], 'sample tables without a response')
        untyped = (sample['response'] != 'none') & (sample['response_type'] == '')
        self._refuse_unread(sample[untyped], 'named responses without a type')
        return sample

    def _read_bookkeeping(self, table: Table) -> pd.DataFrame:
        """A merged table of the survey, in its agent columns."""
        return read_csv(self.survey / f'{table.name}.csv')[list(table.agent_columns)]

    @staticmethod
    def _measure_response(table: pd.DataFrame, covariates: pd.DataFrame, row: pd.Series) -> dict:
        """A named response measured as responses.csv measures a registry row's of its type,
        against every other column of its table."""
        response_type = row['response_type']
        values = code_response(table, row['response'], response_type, row['trials'])
        column_types = {c: column_kind(covariates[c]) for c in covariates.columns}
        return measure_response(values, response_type, table, column_types)

    def measure_table(self, table: pd.DataFrame) -> tuple[dict, list[dict]]:
        """A flat table's sizes and design statistics, and each column's statistics by the
        functions that measure the registry's."""
        column_types = {c: column_kind(table[c]) for c in table.columns}
        rho = measure_max_abs_rho(table, column_types)
        columns, designed = [], []
        for column, (kind, levels) in column_types.items():
            id_column = self._is_id_column(table[column], kind, levels)
            typed = {
                'column': column,
                'type': kind,
                'K': levels,
                'id_column': 'yes' if id_column else 'no',
            }
            shape = measure_shape(table[column], kind) | {'max_abs_rho': rho[column]}
            columns.append(typed | shape)
            if not id_column:
                designed.append(column)
        sizes = self._count_columns(table, column_types, designed)
        return sizes | self._measure_condition(table[designed]), columns

    @staticmethod
    def _is_id_column(values: pd.Series, kind: str, levels: int | str) -> bool:
        """Whether a column labels its rows: a categorical whose present values are all
        distinct, a design column per row."""
        return kind == 'categorical' and levels == values.notna().sum()

    @staticmethod
    def _count_columns(
        table: pd.DataFrame, column_types: dict[str, tuple], designed: list[str]
    ) -> dict:
        """Every row and column, the columns of each kind, the id columns, and d_all over the
        designed columns."""
        sizes = {'n_obs': len(table), 'n_columns': len(column_types)}
        kinds = [kind for kind, _ in column_types.values()]
        for kind in COLUMN_TYPES:
            sizes[f'n_{kind}'] = kinds.count(kind)
        sizes['n_id_columns'] = len(column_types) - len(designed)
        sizes['d_all'] = int(sum(count_width(*column_types[c]) for c in designed))
        return sizes

    @staticmethod
    def _measure_condition(table: pd.DataFrame) -> dict:
        """condition_all over the rows complete in every column: the intercept and each column
        coded as the contract codes it, a coded column the columns before it span dropped and a
        continuous one standardized as the contract's full regime standardizes it. Blank when no
        row is complete, `inf` when the coded columns outnumber the rows."""
        complete = table.dropna()
        if complete.empty:
            return {}
        coded = {column: code_covariate(complete[column]) for column in complete.columns}
        width = 1 + sum(len(columns) for columns in coded.values())  # with `Intercept`
        if width > len(complete):  # singular by count, and the widest takes hours to drop
            return {'condition_all': float('inf')}
        kept, _ = drop_aliased(coded, len(complete))
        design = {'Intercept': pd.Series(1.0, index=complete.index)}
        for column, columns in kept.items():
            kind, _ = column_kind(complete[column])
            if kind == 'continuous' and columns:  # empty when dropped
                raw = columns[column]
                columns = {column: (raw - raw.mean()) / raw.std()}
            design |= columns
        return {'condition_all': compute_condition_index(pd.DataFrame(design))}

    # ---------------------------------------------------------------------------------
    # a hand check: sample -> drawn tables -> a batch's prompt -> the share that stood
    # ---------------------------------------------------------------------------------

    def draw(self, check: HandCheck) -> None:
        """The check's sample: its size of the flat sample over its strata, in batches of 25."""
        population = check.select_population(self)
        sample = draw_sample(population, check.STRATA, check.SIZE, check.SEED)
        write_csv(sample[list(check.COLUMNS)], self.survey / check.SAMPLE)

    def handoff(self, check: HandCheck, batch: int) -> str:
        """One batch as a prompt for a check in the browser: page and download URLs, never a
        local path."""
        sample = read_csv(self.survey / check.SAMPLE)
        drawn = sample[sample['batch'] == str(batch)]
        links = Links(self.registry, self.survey)
        sections = []
        for number, (_, row) in enumerate(drawn.iterrows(), start=1):
            sections.append(self._render_section(number, row, links, check))
        head = check.HEAD.format(title=check.TITLE, batch=batch, n=len(sections))
        return head + ''.join(sections)

    def _render_section(self, number: int, row: pd.Series, links: Links, check: HandCheck) -> str:
        page, download = links.resolve_urls(row['source'], row['object'], row['file'])
        lines = [
            f'- page: {page}',
            f'- download: {download} (file `{row["file"]}`)',
            *check.render_lines(row),
        ]
        heading = f'## {number}. {row["source"]} · {row["object"]}'
        help_page = render_help_page(self.registry, row['source'], row['object'])
        return f'\n{heading}\n\n' + '\n'.join(lines) + f'\n\n{help_page}'

    def agree(self, check: HandCheck) -> None:
        """The check's agreement file: the share of drawn tables that stood, per stratum and
        overall."""
        drawn = read_csv(self.survey / check.SAMPLE)
        stood = check.find_stood(self, drawn)
        rows = []
        for stratum in (*check.STRATA, 'all'):
            within = stood if stratum == 'all' else stood[drawn['stratum'] == stratum]
            rows.append(
                {'stratum': stratum, 'tables': len(within), 'stood': round(within.mean(), 3)}
            )
        write_csv(pd.DataFrame(rows), self.survey / check.AGREEMENT)

    # ---------------------------------------------------------------------------------
    # the wide list: verdicts -> the issue for the long forms
    # ---------------------------------------------------------------------------------

    def list_wide(self) -> str:
        """The frame's tables judged `wide`, in frame order, a bullet each with its source and
        evidence. A table that has left the frame (e.g. a copy) is not listed."""
        frame = self.derive_frame()[['source', 'object']]
        judged = frame.merge(self._read_bookkeeping(FLAT_VERDICTS), on=['source', 'object'])
        wide = judged[judged['verdict'] == 'wide']
        bullets = []
        for _, row in wide.iterrows():
            bullets.append(f'- **{row["source"]} · {row["object"]}:** {row["evidence"]}\n')
        return ''.join(bullets)


# =====================================================================================
# main
# =====================================================================================
if __name__ == '__main__':
    from summarize import Summarizer  # imported here: summarize imports this module

    # fmt: off
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('step', choices=['screen', 'measure', 'draw', 'handoff', 'agree', 'wide'], help='the step to run')
    parser.add_argument('--check', choices=list(CHECKS), help='draw, handoff, agree: the hand check')
    parser.add_argument('--batch', type=int, help='handoff: the batch to render')
    parser.add_argument('--registry', type=Path, default=HERE.parent / 'registry', help='folder holding sources.yaml and the census tables')
    parser.add_argument('--survey', type=Path, default=HERE, help='folder holding candidates.csv and the bookkeeping tables')
    args = parser.parse_args()
    if args.step in ('draw', 'handoff', 'agree') and args.check is None:
        parser.error(f'{args.step} names its hand check: --check verdict, response or recheck')
    # fmt: on
    flat = FlatPass(args.registry, args.survey)
    match args.step:
        case 'screen':
            flat.screen()
        case 'measure':
            flat.measure()
            Summarizer(args.registry, args.survey).flush()
        case 'draw':
            flat.draw(CHECKS[args.check])
        case 'handoff':
            print(flat.handoff(CHECKS[args.check], args.batch))
        case 'agree':
            flat.agree(CHECKS[args.check])
        case 'wide':
            print(flat.list_wide())
