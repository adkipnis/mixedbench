"""merge.py merges agent-written shards into the registry's files, one after another.

A shard is `shards/<table>_<label>.csv` with exactly the agent columns of its table (schema.py).
`Merger.merge` refuses a shard that the schema or the loaded tables contradict, printing the
offending rows, and otherwise upserts it on the table's row key, so a shard merged twice changes
nothing and a corrected shard replaces its earlier rows. A registry, duplicates or dropped shard
can change registry.csv, so its merge also folds the confirmed duplicates, flags new candidates
and rewrites the manifest. One run merges several shards and profiles each registry object for
the duplicate flag once. A merge measures nothing.

pipeline:
---------
a shard
-> its rows by line                                       Merger.load
-> refused, or checked against the schema and the tables  Merger.validate
-> upserted, the script columns filled                    Merger.upsert
-> its objects out of the files it wins over              Merger.supersede
-> the duplicates folded, new candidates flagged          Merger.reconcile
-> each registry object's file, digest and size           Merger.write_manifest
-> the counts printed                                     Merger.report

Run from the repo root:

    uv run python -m pipeline.merge shards/registry_lme4.csv [shards/<shard>.csv ...]
"""

from __future__ import annotations

import argparse
import hashlib
import re
import sys
from collections.abc import Callable
from functools import partial
from pathlib import Path

import pandas as pd
from mixedbench.contract import with_composites
from mixedbench.datasets import DataObject, Loader
from mixedbench.registry.row import (
    COLUMN_LIST_COLUMNS,
    TERM_COLUMNS,
    Row,
    parse_stack,
    parts,
    read_csv,
    split_list,
    write_csv,
)
from pipeline import copies
from pipeline.frame import Key, read_frame
from pipeline.schema import (
    ALLOWED,
    LICENSES,
    MAX_MODELS_PER_OBJECT,
    MAX_ORDINAL_LEVELS,
    MIN_ORDINAL_LEVELS,
    REQUIRED,
    SHARDS,
    TABLES,
    Table,
)

# =====================================================================================
# globals
# =====================================================================================
HERE = Path(__file__).parent
# An object is in the registry or in the exclusions, never both: the second shard is refused.
RIVALS = {'registry': 'excluded', 'excluded': 'registry'}
# the shards about an object registry.csv or excluded.csv holds
ON_FILED = ('dropped', 'flat_verdicts', 'flat_responses', 'flat_types', 'types')
# A dropped object leaves both files; re-filing it leaves dropped.csv. The later merge wins.
SUPERSEDES = {
    'registry': ('dropped',),
    'excluded': ('dropped',),
    'dropped': ('registry', 'excluded'),
    'duplicates': (),
    'flat_verdicts': (),
    'flat_responses': (),
    'flat_types': (),
    'types': (),
}
# the merges that can change registry.csv, so its duplicate fold and its manifest
REGISTRY_MERGES = ('registry', 'duplicates', 'dropped')
MANIFEST_COLUMNS = ['source', 'object', 'file', 'sha256', 'size']


class ShardRefused(Exception):
    """Carries the offending rows as a DataFrame (line, key, column, value, problem)."""

    def __init__(self, problems: pd.DataFrame) -> None:
        self.problems = problems
        super().__init__(
            f'shard refused, {len(problems)} problems:\n{problems.to_string(index=False)}'
        )


# =====================================================================================
# pipeline: shard -> validate -> upsert -> supersede -> reconcile duplicates -> manifest
# -> report
# =====================================================================================
class Merger:
    def __init__(self, registry: Path, loader: Loader | None = None) -> None:
        self.registry = Path(registry)
        self.loader = loader or Loader(self.registry / 'cache')
        self.frame = read_frame(self.registry)
        # each registry object's profile for the flag, computed once over the merges this
        # merger runs: a pinned table never changes, and a large one takes minutes
        self.profiles: dict[Key, copies.Profile] = {}

    def merge(self, shard: Path) -> None:
        """Merges one shard, or raises `ShardRefused` before writing anything."""
        self.load(shard)
        self.validate()
        self.upsert()
        self.supersede()
        self.reconcile()
        self.write_manifest()
        self.report()

    # ---------------------------------------------------------------------------------
    # load
    # ---------------------------------------------------------------------------------
    def load(self, shard: Path) -> None:
        shard = Path(shard)
        self.table = SHARDS[shard.stem.split('_')[0]]
        self.shard = read_csv(shard)
        self.shard.columns = [c.strip() for c in self.shard.columns]
        self.shard = self.shard.apply(lambda col: col.str.strip())
        self.shard.index = range(2, len(self.shard) + 2)  # line numbers in the shard file
        self.shard.index.name = 'line'
        if self.table.name == 'duplicates':
            self.order_pairs()

    def order_pairs(self) -> None:
        """A pair is keyed earliest tier first, whichever way the agent wrote it."""
        ordered = []
        for _, row in self.shard.iterrows():
            a = (row['source_a'], row['object_a'])
            b = (row['source_b'], row['object_b'])
            ordered.append(sorted([a, b], key=self.frame.rank))
        self.shard[['source_a', 'object_a']] = [a for a, _ in ordered]
        self.shard[['source_b', 'object_b']] = [b for _, b in ordered]

    # ---------------------------------------------------------------------------------
    # validate
    # ---------------------------------------------------------------------------------
    def validate(self) -> None:
        self.refuse(self.validate_header())  # the checks below index every agent column
        problems = self.validate_values()
        if self.table.name == 'registry':
            problems += self.validate_against_tables()
            problems += self.license_problems()
        if self.table.name in RIVALS:
            problems += self.rival_problems()
        if self.table.name in ON_FILED:
            problems += self.unknown_objects()
        self.refuse(problems)
        # every object is filed, so it loads
        if self.table.name == 'flat_responses':
            self.refuse(self.flat_response_problems())
        if self.table.name in ('flat_types', 'types'):
            self.refuse(self.declared_type_problems())

    @staticmethod
    def refuse(problems: list[dict]) -> None:
        if problems:
            raise ShardRefused(pd.DataFrame(problems))

    def validate_header(self) -> list[dict]:
        """The shard's header is the table's agent columns; line 1 is the header line."""
        present = set(self.shard.columns)
        expected = set(self.table.agent_columns)
        problems = [self.header_problem(c, 'missing') for c in sorted(expected - present)]
        problems += [self.header_problem(c, 'unknown') for c in sorted(present - expected)]
        return problems

    @staticmethod
    def header_problem(column: str, text: str) -> dict:
        return {'line': 1, 'key': '', 'column': column, 'value': '', 'problem': text}

    def validate_values(self) -> list[dict]:
        name = self.table.name
        problems = []
        for col in REQUIRED[name]:
            problems += self.flag(self.shard[col] == '', col, 'required')
        for col, allowed in ALLOWED[name].items():
            bad = ~self.shard[col].isin(allowed) & (self.shard[col] != '')
            problems += self.flag(bad, col, 'not allowed')
        if name == 'registry':
            problems += self.grammar_problems()
            problems += self.model_index_problems()
            problems += self.stack_agreement_problems()
            prior = self.shard['documented_prior'] != ''
            unpublished = self.shard['published_model'] == 'no'
            problems += self.flag(prior & unpublished, 'documented_prior', 'only on a published model')  # fmt: skip
        return problems

    def grammar_problems(self) -> list[dict]:
        """The package's row grammar, in its words (`Row.refusals`)."""
        problems = []
        for line, cells in self.shard.iterrows():
            refusals = Row.refusals(cells.to_dict())
            problems += [self.problem(line, column, reason) for column, reason in refusals]
        return problems

    def model_index_problems(self) -> list[dict]:
        number = pd.to_numeric(self.shard['model_index'], errors='coerce')
        outside = number.notna() & ~number.between(1, MAX_MODELS_PER_OBJECT)
        return self.flag(outside, 'model_index', f'at most {MAX_MODELS_PER_OBJECT} models per object')  # fmt: skip

    def stack_agreement_problems(self) -> list[dict]:
        """A table has one long form: the rows of an object, in the shard and already in the
        registry but for those the shard replaces, carry the same stack."""
        registry = self.canonical(TABLES['registry'])
        key = ['source', 'object', 'model_index']
        replaced = registry.set_index(key).index.isin(self.shard.set_index(key).index)
        rows = pd.concat([registry[~replaced], self.shard])
        stacks = rows.groupby(['source', 'object'])['stack'].nunique()
        disagreeing = set(stacks[stacks > 1].index)
        return self.flag(self.keys_of(self.shard).isin(disagreeing), 'stack', 'the rows of the object disagree')  # fmt: skip

    def license_problems(self) -> list[dict]:
        """Every registry source's license is in the lookup, the shard's and those merged
        earlier, since the merge rewrites every row's license."""
        merged = set(self.canonical(TABLES['registry'])['source'])
        named = merged | set(self.shard['source'])
        # a label not in sources.yaml is flagged by its row
        labels = named & set(self.frame.sources)
        problems = []
        for label in sorted(labels):
            verbatim = self.verbatim_license(label)
            problem = {'line': '', 'key': label, 'column': 'license', 'value': verbatim or ''}
            if verbatim is None:
                problems.append(problem | {'problem': 'no license: key in sources.yaml'})
            elif verbatim not in LICENSES:
                problems.append(problem | {'problem': 'not in the license lookup'})
        return problems

    def verbatim_license(self, label: str) -> str | None:
        """The source's `license:` key, else the `License` field of its CRAN package's
        DESCRIPTION, verbatim (base R's has none, so `datasets` carries a key); None for a git
        or url source nobody has looked at."""
        source = self.frame.sources[label]
        if label in self.frame.licenses:
            return self.frame.licenses[label]
        if source.kind == 'cran':
            description = (self.loader.tree(source) / 'DESCRIPTION').read_text()
            return re.search(r'^License:\s*(.+)$', description, re.MULTILINE).group(1)
        return None

    def rival_problems(self) -> list[dict]:
        rival = TABLES[RIVALS[self.table.name]]
        taken = self.objects_in(rival)
        return self.flag(
            self.keys_of(self.shard).isin(taken), 'object', f'also in {rival.name}.csv'
        )

    def unknown_objects(self) -> list[dict]:
        """An object is dropped or given a verdict only where registry.csv or excluded.csv holds
        it, and its columns get declared types only where registry.csv does."""
        filed = ('registry',) if self.table.name == 'types' else ('registry', 'excluded')
        known = set().union(*[self.objects_in(TABLES[name]) for name in filed])
        unknown = ~self.keys_of(self.shard).isin(known)
        return self.flag(unknown, 'object', f'not in {" or ".join(f"{name}.csv" for name in filed)}')  # fmt: skip

    def flat_response_problems(self) -> list[dict]:
        """A flat table's response is `none`, or a column of its loaded table that shows what its
        type says."""
        problems = []
        for line, row in self.shard.iterrows():
            response, response_type, trials = row['response'], row['response_type'], row['trials']
            if response == 'none':
                continue
            table = self.loader.load(self.frame.sources[row['source']], row['object'])
            if response not in table.columns:
                problems.append(self.problem(line, 'response', 'not a column of the table'))
            elif response_type == '':
                problems.append(self.problem(line, 'response_type', 'required'))
            else:
                problems += self.response_problems(line, table, response, response_type, trials)
        return problems

    def declared_type_problems(self) -> list[dict]:
        """Each object's declared columns, checked on its table, which loads once."""
        problems = []
        for (label, name), rows in self.shard.groupby(['source', 'object'], sort=False):
            load = self.find_loading(label, name, rows['column'])
            table = load()
            for line, row in rows.iterrows():
                problems += self.declared_problems(line, row, load, table)
        return problems

    def find_loading(
        self, label: str, name: str, declared: pd.Series
    ) -> Callable[..., pd.DataFrame]:
        """How a declared column's table loads: a registry table as its first registry row loads
        it, its missing codes kept as values and the declared columns as the numbers they store,
        and a flat table as its file stores it."""
        source = self.frame.sources[label]
        if self.table.name == 'flat_types':
            return partial(self.loader.load, source, name)
        registry = self.canonical(TABLES['registry'])
        cells = registry[(registry['source'] == label) & (registry['object'] == name)].iloc[0]
        row = Row.parse(cells.to_dict())
        # a row may type a declared column as a category for its model
        types = row.types | {column: 'continuous' for column in declared if column in row.types}
        return partial(self.loader.load, source, name, types, row.stack)

    def declared_problems(
        self, line: int, row: pd.Series, load: Callable[..., pd.DataFrame], table: pd.DataFrame
    ) -> list[dict]:
        """A declared column is a column of the table that holds each of its missing and zero
        codes and, once its missing codes read as missing, shows its type. Only a count writes a
        code for zero."""
        column = row['column']
        if column not in table.columns:
            return [self.problem(line, 'column', 'not a column of the table')]
        problems = []
        values = table[column]
        codes = {'missing': split_list(row['missing']), 'zero': split_list(row['zero'])}
        if codes['zero'] and row['type'] != 'count':
            problems.append(self.problem(line, 'zero', 'only on a count'))
        for cell, listed in codes.items():
            for code in listed:
                coded = load(missing={column: (code,)})
                if coded[column].isna().sum() == values.isna().sum():
                    problems.append(self.problem(line, cell, f'no value of {column} equals {code}'))  # fmt: skip
        if codes['missing']:
            values = load(missing={column: codes['missing']})[column]
        complaint = self.type_complaint(row['type'], values.dropna())
        if complaint is not None:
            problems.append(self.problem(line, 'type', f'{column} {complaint}'))
        return problems

    def type_complaint(self, kind: str, values: pd.Series) -> str | None:
        """What a declared column fails to show of its type; None when it fits. Its codes may
        leave an ordered scale two levels, so a response's three-level minimum does not apply."""
        whole = self.is_count(values) if kind == 'count' else self.is_whole(values)
        if not whole:
            return 'is not integer-valued'
        if kind == 'ordered' and values.nunique() > MAX_ORDINAL_LEVELS:
            return f'has more than {MAX_ORDINAL_LEVELS} levels'
        return None

    def objects_in(self, table: Table) -> set[Key]:
        return set(self.keys_of(self.canonical(table)))

    @staticmethod
    def keys_of(rows: pd.DataFrame) -> pd.Series:
        """Each row's (source, object), on the rows' index."""
        return pd.Series(list(zip(rows['source'], rows['object'])), index=rows.index)

    def canonical(self, table: Table) -> pd.DataFrame:
        """The table's file in its current columns: a file of an older shape gains the new
        columns empty (#7)."""
        path = self.find_file(table.name)
        if not path.exists():
            return pd.DataFrame(columns=table.columns)
        return read_csv(path).reindex(columns=table.columns, fill_value='')

    def find_file(self, name: str) -> Path:
        return self.registry / f'{name}.csv'

    def flag(self, mask: pd.Series, column: str, text: str) -> list[dict]:
        return [self.problem(line, column, text) for line in self.shard.index[mask]]

    def problem(self, line: int, column: str, text: str) -> dict:
        key = ' '.join(self.shard.loc[line, list(self.table.key)])
        return {
            'line': line,
            'key': key,
            'column': column,
            'value': self.shard.at[line, column],
            'problem': text,
        }

    # ---------------------------------------------------------------------------------
    # validate against the loaded tables
    # ---------------------------------------------------------------------------------
    def validate_against_tables(self) -> list[dict]:
        """Every reading the data can contradict, row by row: the source and object exist,
        every named column exists, the grouping factors group, the response is what it says. A
        row the grammar refuses is read again at the next merge."""
        blank = {c: '' for c in self.table.script_columns}
        problems = []
        for line, cells in self.shard.iterrows():
            if not Row.refusals(cells.to_dict()):
                problems += self.validate_row(line, Row.parse(blank | cells.to_dict()))
        return problems

    def validate_row(self, line: int, row: Row) -> list[dict]:
        if row.source not in self.frame.sources:
            return [self.problem(line, 'source', 'not in sources.yaml')]
        if row.object not in self.objects(row.source):
            return [self.problem(line, 'object', f'not an object of {row.source}')]
        source = self.frame.sources[row.source]
        wide = self.loader.load(source, row.object)
        problems = self.stack_problems(line, row, wide)
        if problems:
            return problems
        untyped = self.loader.load(source, row.object, stack=row.stack)
        problems = self.missing_columns(line, row, set(untyped.columns))
        if problems:
            return problems
        problems = self.code_problems(line, row, untyped)
        if problems:
            return problems
        loaded = self.loader.load(source, row.object, row.types, row.stack, row.missing)
        table = with_composites(loaded, row.grouping_factors)
        problems += self.grouping_problems(line, row, table)
        problems += self.response_problems(line, table, row.response, row.response_type, row.trials)
        return problems

    def objects(self, label: str) -> dict[str, DataObject]:
        return {o.name: o for o in self.loader.objects(self.frame.sources[label])}

    def stack_problems(self, line: int, row: Row, wide: pd.DataFrame) -> list[dict]:
        """The stack's own names, on the wide table: every measure's columns exist, a measure
        is named as no column outside the stack and the occasion as no column at all, since the
        stack would write it twice, and an existing unit column names each wide row once, as R's
        `reshape` requires."""
        if row.stack is None:
            return []
        problems = []
        columns = set(wide.columns)
        stacked = {name for listed in row.stack.varying.values() for name in listed}
        for measure, listed in row.stack.varying.items():
            for name in listed:
                if name not in columns:
                    problems.append(self.problem(line, 'stack', f'no such column: {name}'))
            if measure in columns - stacked:
                problems.append(self.problem(line, 'stack', f'{measure} is a column outside the stack'))  # fmt: skip
        if row.stack.timevar in columns:
            problems.append(self.problem(line, 'stack', f'{row.stack.timevar} is a column of the table'))  # fmt: skip
        if row.stack.idvar in columns and wide[row.stack.idvar].duplicated().any():
            problems.append(self.problem(line, 'stack', f'{row.stack.idvar} repeats a value'))
        return problems

    def missing_columns(self, line: int, row: Row, columns: set[str]) -> list[dict]:
        """Every column a row names, with the shard column it was named in."""
        named = [('response', row.response), ('trials', row.trials)]
        for col in COLUMN_LIST_COLUMNS:
            named += [(col, name) for name in getattr(row, col)]
        for col in TERM_COLUMNS:
            for term in getattr(row, col):
                named += [(col, name) for name in parts(term)]
        named += [('types', name) for name in row.types]
        named += [('missing', name) for name in row.missing]
        return [
            self.problem(line, col, f'no such column: {name}')
            for col, name in named
            if name != '' and name not in columns
        ]

    def code_problems(self, line: int, row: Row, untyped: pd.DataFrame) -> list[dict]:
        """A missing code no value of its column equals, by the loader's own reading of it:
        the column gains no missing value. A load reads one code per column, so a survey table
        with codes in dozens of columns is loaded once per code of its longest list."""
        source = self.frame.sources[row.source]
        problems = []
        longest = max((len(codes) for codes in row.missing.values()), default=0)
        for position in range(longest):
            single = {}
            for column, codes in row.missing.items():
                if position < len(codes):
                    single[column] = (codes[position],)
            coded = self.loader.load(source, row.object, stack=row.stack, missing=single)
            for column, (code,) in single.items():
                if coded[column].isna().sum() == untyped[column].isna().sum():
                    problems.append(self.problem(line, 'missing', f'no value of {column} equals {code}'))  # fmt: skip
        return problems

    def grouping_problems(self, line: int, row: Row, table: pd.DataFrame) -> list[dict]:
        """A grouping factor has at least two levels and a level with two or more rows."""
        problems = []
        for factor in row.grouping_factors:
            sizes = table[factor].value_counts()
            if len(sizes) < 2:
                problems.append(self.problem(line, 'grouping_factors', f'{factor} has one level'))
            elif sizes.max() < 2:
                problems.append(
                    self.problem(line, 'grouping_factors', f'{factor} has no level with two rows')
                )
        return problems

    def response_problems(
        self, line: int, table: pd.DataFrame, response: str, response_type: str, trials: str
    ) -> list[dict]:
        """The response column shows what its declared type says."""
        complaint = self.response_complaint(response_type, table[response].dropna())
        problems = []
        if complaint is not None:
            problems.append(self.problem(line, 'response_type', f'{response} {complaint}'))
        if response_type == 'binomial':
            problems += self.trials_problems(line, table, response, trials)
        return problems

    def response_complaint(self, kind: str, values: pd.Series) -> str | None:
        """What the response column fails to show of its declared type; None when it fits."""
        if kind == 'continuous' and not pd.api.types.is_numeric_dtype(values):
            return 'is not numeric'
        if kind == 'binary' and values.nunique() != 2:
            return 'does not have two distinct values'
        if kind in ('count', 'binomial') and not self.is_count(values):
            return 'is not integer-valued'
        if kind == 'ordinal' and values.nunique() < MIN_ORDINAL_LEVELS:
            return f'has fewer than {MIN_ORDINAL_LEVELS} levels'
        if kind == 'ordinal' and values.nunique() > MAX_ORDINAL_LEVELS:
            return f'has more than {MAX_ORDINAL_LEVELS} levels'
        if kind == 'categorical' and pd.api.types.is_float_dtype(values):
            return 'is not categorical'
        return None

    @staticmethod
    def is_whole(values: pd.Series) -> bool:
        if not pd.api.types.is_numeric_dtype(values):
            return False
        return bool((values == values.round()).all())

    @classmethod
    def is_count(cls, values: pd.Series) -> bool:
        return cls.is_whole(values) and bool((values >= 0).all())

    def trials_problems(
        self, line: int, table: pd.DataFrame, response: str, trials: str
    ) -> list[dict]:
        """A binomial response names integer trials it never exceeds."""
        if trials == '':
            return [self.problem(line, 'trials', 'binomial names its trials')]
        if not self.is_count(table[trials].dropna()):
            return [self.problem(line, 'trials', f'{trials} is not integer-valued')]
        if (table[response] > table[trials]).any():
            return [self.problem(line, 'trials', f'{response} exceeds {trials}')]
        return []

    # ---------------------------------------------------------------------------------
    # upsert
    # ---------------------------------------------------------------------------------
    def upsert(self) -> None:
        """Upsert on the row key: existing keys are replaced in place, new rows appended."""
        self.fill_script_columns()
        old = self.canonical(self.table)
        shard = self.shard
        if self.table.name == 'dropped':
            shard = shard[self.mark_enumerated()]
        new = shard.reindex(columns=self.table.columns).reset_index(drop=True)
        key = list(self.table.key)
        # groups in order of first appearance: a replaced key keeps its place
        merged = pd.concat([old, new]).groupby(key, sort=False).last().reset_index()[old.columns]
        if self.table.name == 'registry':
            merged = self.with_licenses(merged)
        self.replaced = len(old) + len(new) - len(merged)
        self.added = len(new) - self.replaced
        self.merged = merged.reset_index(drop=True)
        write_csv(self.merged, self.find_file(self.table.name))

    def fill_script_columns(self) -> None:
        if 'tier' in self.table.script_columns:
            self.shard['tier'] = self.shard['source'].map(self.frame.tiers)
        if 'reader' in self.table.script_columns:
            self.shard['reader'] = [self.objects(s)[o].reader for s, o in self.keys_of(self.shard)]
        if 'sources' in self.table.script_columns:
            self.shard['sources'] = self.shard['source'] + ':' + self.shard['object']

    def mark_enumerated(self) -> pd.Series:
        """A dropped object the loader no longer enumerates can never be re-filed, so its key
        leaves every file instead of waiting in dropped.csv (#14)."""
        present = [o in self.objects(s) for s, o in self.keys_of(self.shard)]
        return pd.Series(present, index=self.shard.index)

    def with_licenses(self, registry: pd.DataFrame) -> pd.DataFrame:
        """Every row's license, rows merged earlier too: a license is its source's, so a
        corrected key reaches every row of the source at the next merge."""
        licenses = {
            label: LICENSES[self.verbatim_license(label)] for label in set(registry['source'])
        }
        return registry.assign(license=registry['source'].map(licenses))

    def supersede(self) -> None:
        """The shard's objects leave the files this merge wins over."""
        objects = set(self.keys_of(self.shard)) if 'source' in self.shard else set()
        for name in SUPERSEDES[self.table.name]:
            path = self.find_file(name)
            if not path.exists():
                continue
            rows = read_csv(path)
            write_csv(rows[~self.keys_of(rows).isin(objects)], path)

    # ---------------------------------------------------------------------------------
    # reconcile duplicates: fold confirmed groups, flag new candidates
    # ---------------------------------------------------------------------------------
    def reconcile(self) -> None:
        """Only a merge that changes the registry or the verdicts can change the fold."""
        self.flagged = 0
        if self.table.name not in REGISTRY_MERGES:
            return
        registry = self.canonical(TABLES['registry'])
        duplicates = self.canonical(TABLES['duplicates'])
        registry = self.fold(registry, self.same_groups(duplicates))
        flagged = self.flag_candidates(registry, duplicates)
        write_csv(registry, self.find_file('registry'))
        if len(duplicates) + len(flagged) > 0:
            duplicates = pd.concat([duplicates, pd.DataFrame(flagged)]).reset_index(drop=True)
            write_csv(duplicates, self.find_file('duplicates'))
        self.flagged = len(flagged)

    @staticmethod
    def same_groups(duplicates: pd.DataFrame) -> list[set[Key]]:
        """Connected components of the `same` pairs (radon in three sources is one group)."""
        groups: list[set[Key]] = []
        same = duplicates[duplicates['verdict'] == 'same']
        for _, row in same.iterrows():
            pair = {(row['source_a'], row['object_a']), (row['source_b'], row['object_b'])}
            touching = [g for g in groups if g & pair]
            for g in touching:
                groups.remove(g)
                pair |= g
            groups.append(pair)
        return groups

    def fold(self, registry: pd.DataFrame, groups: list[set[Key]]) -> pd.DataFrame:
        """Each confirmed group becomes the row(s) of its earliest member in the registry,
        `sources` listing every member of the group, present or already folded away; the
        other present members' rows leave the registry."""
        keys = self.keys_of(registry)
        sources = registry['source'] + ':' + registry['object']
        keep = pd.Series(True, index=registry.index)
        for group in groups:
            members = sorted(group, key=self.frame.rank)
            present = [m for m in members if m in set(keys)]
            if not present:
                continue
            keep &= ~keys.isin(present[1:])
            listed = ';'.join(f'{s}:{o}' for s, o in members)
            sources = sources.where(keys != present[0], listed)
        return registry.assign(sources=sources)[keep].reset_index(drop=True)

    def flag_candidates(self, registry: pd.DataFrame, duplicates: pd.DataFrame) -> list[dict]:
        """Pairs of registry objects that may be copies and no verdict row covers yet, earliest
        tier first."""
        profiles = {}
        stacks = dict(zip(self.keys_of(registry), registry['stack']))  # one per object
        for label, name in sorted(set(self.keys_of(registry)), key=self.frame.rank):
            if (label, name) not in self.profiles:
                stack = parse_stack(stacks[label, name])
                table = self.loader.load(self.frame.sources[label], name, stack=stack)
                self.profiles[label, name] = copies.profile_table(table)
            profiles[label, name] = self.profiles[label, name]
        first = zip(duplicates['source_a'], duplicates['object_a'])
        second = zip(duplicates['source_b'], duplicates['object_b'])
        decided = set(zip(first, second))  # pairs are stored earliest tier first too
        undecided = [(a, b) for a, b in copies.find_pairs(profiles) if (a, b) not in decided]
        return [
            {'source_a': a[0], 'object_a': a[1], 'source_b': b[0], 'object_b': b[1], 'verdict': 'flagged', 'notes': ''}
            for a, b in undecided
        ]  # fmt: skip

    # ---------------------------------------------------------------------------------
    # manifest: registry -> manifest.csv
    # ---------------------------------------------------------------------------------
    def write_manifest(self) -> None:
        """The file each registry object loads from, with its digest and size (#4).
        A merge that changes no registry row leaves the manifest, which reads every file."""
        if self.table.name not in REGISTRY_MERGES:
            return
        registry = self.canonical(TABLES['registry'])
        rows = []
        for label, name in registry[['source', 'object']].drop_duplicates().itertuples(index=False):  # fmt: skip
            file = self.objects(label)[name].file
            path = self.loader.tree(self.frame.sources[label]) / file
            with path.open('rb') as data:  # in chunks: a file reaches gigabytes
                sha256 = hashlib.file_digest(data, 'sha256').hexdigest()
            rows.append({'source': label, 'object': name, 'file': file, 'sha256': sha256, 'size': path.stat().st_size})  # fmt: skip
        manifest = pd.DataFrame(rows, columns=MANIFEST_COLUMNS)
        write_csv(manifest, self.find_file('manifest'))

    # ---------------------------------------------------------------------------------
    # report
    # ---------------------------------------------------------------------------------
    def report(self) -> None:
        print(f'{self.table.name}: {self.added} rows added, {self.replaced} replaced, {len(self.merged)} total')  # fmt: skip
        if self.flagged:
            print(f'duplicates: {self.flagged} candidate pairs flagged, confirm through a duplicates shard')  # fmt: skip


# =====================================================================================
# main
# =====================================================================================
if __name__ == '__main__':
    # fmt: off
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('shards', type=Path, nargs='+', help='shards/<table>_<label>.csv, merged in turn; a refused one stops the run')
    parser.add_argument('--registry', type=Path, default=HERE.parent / 'registry', help='directory holding sources.yaml and the files a merge writes')
    args = parser.parse_args()
    # fmt: on
    merger = Merger(args.registry)
    for shard in args.shards:
        try:
            merger.merge(shard)
        except ShardRefused as e:
            sys.exit(str(e))
