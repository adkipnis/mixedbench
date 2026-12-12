"""Quantiles and summary of the dimension survey from the measured files (#18):
`quantiles.yaml` from `registry.csv` and the measured files, every axis pooled,
per tier and with agridat removed, and an axis the flat sample shares over its two files too;
`SUMMARY.md` from the digit-free template, the practice
survey's p90 read at merge time from `practice_quantiles.yaml`, a snapshot of the practice
survey's `quantiles.yaml`, which stays in metabeta-v3.
"""

from __future__ import annotations

from pathlib import Path
from string import Template

import pandas as pd
import yaml
from mixedbench.registry.row import read_csv
from pipeline.columns import COLUMN_STATISTICS
from pipeline.dimensions import CONDITIONS, pick_observed
from pipeline.fits import FACTOR_STATISTICS, FIT_STATISTICS, ROW_STATISTICS
from pipeline.flat import NOT_FLAT
from pipeline.groups import COLUMN_FACTOR_STATISTICS
from pipeline.pairs import FACTOR_PAIR_STATISTICS
from pipeline.schema import TIERS

# =====================================================================================
# globals
# =====================================================================================
HERE = Path(__file__).parent
TEMPLATE = HERE / 'SUMMARY.template.md'
PRACTICE = HERE.parent / 'registry' / 'practice_quantiles.yaml'
# the survey's method, kept at its tag; a link the digit-free template cannot spell
SURVEY_METHOD = 'https://github.com/adkipnis/mixedbench/blob/survey-archive-4/survey/README.md'
# the v1 families of the stage table (metabeta-v3's packages/glmm/docs/design/stages.md): the
# practice column takes the maximum of their p90 (envelope rule 1), the minimum for the smallest
# group size.
PRACTICE_FAMILIES = ('Normal', 'Bernoulli', 'Poisson', 'negative binomial', 'binomial', 'Gamma', 'log-normal')  # fmt: skip
PRACTICE_AXES = {
    'n_obs': 'n_obs',
    'n_grouping_factors': 'n_grouping_factors',
    'n_groups': 'n_groups_per_factor',
    'group_size_min': 'group_size_min',
    'group_size_max': 'group_size_max',
    'd_doc': 'n_fixed_effects',  # terms, not columns: the gap this survey's K closes
}
QUANTILE_KEYS = ('n', 'min', 'p5', 'p10', 'p50', 'p90', 'p95', 'max')
# placeholder names of the template carry no digit (asserted by a test)
PLACEHOLDERS = {'group_size_p10': 'group_size_lower', 'group_size_p50': 'group_size_median', 'group_size_p90': 'group_size_upper'}  # fmt: skip
HEAVY_SOURCE = 'agridat'  # the one capped census source large enough to pull the quantiles
LEVELS = {'p5': 0.05, 'p10': 0.1, 'p50': 0.5, 'p90': 0.9, 'p95': 0.95}
# per-factor axes count once per grouping factor, dataset axes once per registry row.
FACTOR_AXES = (
    'n_groups', 'group_size_min', 'group_size_p10', 'group_size_p50', 'group_size_p90',
    'group_size_max', 'singleton_share', 'cv', 'alpha',
)  # fmt: skip
ROW_AXES = {'n_obs': 'n_obs', 'n_grouping_factors': 'n_factors', 'd_doc': 'd_doc', 'd_all': 'd_all'}  # fmt: skip
FLAT_TABLE_AXES = ('n_obs', 'd_all', 'condition_all')  # the axes flat.csv measures once per table
# the agreement files of the flat pass's hand checks, written at the tag survey-archive-4
AGREEMENTS = {
    'verdict': 'flat_agreement.csv',
    'response': 'flat_response_agreement.csv',
    'recheck': 'flat_response_recheck_agreement.csv',
}
# a response's axes, once per registry row, apart from the covariates' axes of the same statistic
RESPONSE_AXES = {
    'response_K': 'K',
    'response_skewness': 'skewness',
    'response_excess_kurtosis': 'excess_kurtosis',
    'response_outlier_share': 'outlier_share',
    'response_zero_share': 'zero_share',
    'response_min_share': 'min_share',
    'response_max_share': 'max_share',
    'response_unique_share': 'unique_share',
    'response_rare_level_share': 'rare_level_share',
    'response_max_abs_rho': 'max_abs_rho',
}
CATEGORICAL_TYPES = ('categorical', 'ordered')
TERMS = (9, 14)  # the practice survey's p90 and p95 of fixed-effect terms (envelope rule 4)
K_TAIL = 10  # the summary's K table pools the levels above this (the columns rule's integer cap)


# =====================================================================================
# pipeline: measured files -> axes -> shares -> K -> implied columns -> summary
# =====================================================================================
class Summarizer:
    def __init__(self, root: Path, survey: Path) -> None:
        self.root, self.survey = Path(root), Path(survey)  # the registry folder, the survey's
        self.registry = read_csv(self.root / 'registry.csv')
        self.excluded = read_csv(self.root / 'excluded.csv')
        measured = FACTOR_AXES + tuple(ROW_AXES.values()) + CONDITIONS
        self.dimensions = self.numeric(read_csv(self.root / 'dimensions.csv'), measured)
        self.columns = self.numeric(read_csv(self.root / 'columns.csv'), ('K', *COLUMN_STATISTICS))
        column_factors = read_csv(self.root / 'column_factors.csv')
        self.column_factors = self.numeric(column_factors, COLUMN_FACTOR_STATISTICS)
        self.pairs = self.numeric(read_csv(self.root / 'factor_pairs.csv'), FACTOR_PAIR_STATISTICS)
        self.fits = self.numeric(read_csv(self.root / 'fits.csv'), FIT_STATISTICS)
        self.fitted = self.fits.drop_duplicates(['source', 'object', 'model_index'])  # per row
        responses = read_csv(self.root / 'responses.csv')
        self.responses = self.numeric(responses, ('K', *COLUMN_STATISTICS))
        self.rows = self.dimensions.drop_duplicates(['source', 'object', 'model_index'])
        self.modeled = self.columns[self.columns['in_model'] == 'yes']
        self.categoricals = self.modeled[self.modeled['type'].isin(CATEGORICAL_TYPES)]
        self.flat = self.numeric(read_csv(self.root / 'flat.csv'), FLAT_TABLE_AXES)
        flat_columns = read_csv(self.root / 'flat_columns.csv')
        self.flat_columns = self.numeric(flat_columns, ('K', *COLUMN_STATISTICS))
        self.flat_categoricals = self.flat_columns[
            self.flat_columns['type'].isin(CATEGORICAL_TYPES)
        ]
        flat_responses = read_csv(self.root / 'flat_response_statistics.csv')
        self.flat_responses = self.numeric(flat_responses, ('K', *COLUMN_STATISTICS))

    def flush(self) -> None:
        quantiles = self.quantiles()
        (self.root / 'quantiles.yaml').write_text(yaml.safe_dump(quantiles, sort_keys=False))
        (self.root / 'SUMMARY.md').write_text(self.summary(quantiles))

    @staticmethod
    def numeric(frame: pd.DataFrame, columns: tuple[str, ...]) -> pd.DataFrame:
        converted = {c: pd.to_numeric(frame[c], errors='coerce') for c in columns}
        return frame.assign(**converted)

    # ---------------------------------------------------------------------------------
    # quantiles
    # ---------------------------------------------------------------------------------
    def quantiles(self) -> dict:
        axes = {axis: self.axis(self.dimensions, axis) for axis in FACTOR_AXES}
        axes |= {axis: self.axis(self.rows, column) for axis, column in ROW_AXES.items()}
        axes['K'] = self.axis(self.categoricals, 'K')
        axes |= {axis: self.axis(self.columns, axis) for axis in COLUMN_STATISTICS}
        axes |= {axis: self.axis(self.column_factors, axis) for axis in COLUMN_FACTOR_STATISTICS}
        axes |= {axis: self.axis(self.pairs, axis) for axis in FACTOR_PAIR_STATISTICS}
        axes |= {axis: self.axis(self.rows, axis) for axis in CONDITIONS}
        axes |= {axis: self.axis(self.fitted, axis) for axis in ROW_STATISTICS}
        axes |= {axis: self.axis(self.fits, axis) for axis in FACTOR_STATISTICS}
        axes |= {axis: self.axis(self.responses, column) for axis, column in RESPONSE_AXES.items()}
        for axis, values in self.collect_flat_values().items():
            axes[axis]['flat'] = self.quantiles_of(values)
        return {
            'n_rows': len(self.registry),
            'n_objects': len(self.registry.drop_duplicates(['source', 'object'])),
            'n_factor_rows': len(self.dimensions),
            'axes': axes,
            'imbalance': {'balanced_share': self.balanced_share()},
            'shares': {
                'covariate_type': self.shares(self.modeled['type']),
                'level': self.shares(self.modeled['level']),
                'relation': self.shares(self.dimensions['relation']),
                'pair_relation': self.shares(self.pairs['relation']),
                'superior': self.shares(self.find_superior_sides()),
                'response_type': self.shares(self.registry['response_type']),
                'reader': self.shares(self.registry['reader']),
                'published_model': self.shares(self.registry['published_model']),
                'status': self.shares(self.fitted['status']),
                'flat_column_type': self.shares(self.flat_columns['type']),
            },
            'k_distribution': {int(k): v for k, v in self.shares(self.categoricals['K']).items()},
            'implied_columns': self.implied_columns(),
        }

    @staticmethod
    def axis(frame: pd.DataFrame, column: str) -> dict:
        """One axis pooled, per tier present, and without the heavy source."""
        tiers = [t for t in TIERS if (frame['tier'] == t).any()]
        without_agridat = frame.loc[frame['source'] != HEAVY_SOURCE, column]
        return {
            'pooled': Summarizer.quantiles_of(frame[column]),
            'tiers': {
                t: Summarizer.quantiles_of(frame.loc[frame['tier'] == t, column]) for t in tiers
            },
            'without_agridat': Summarizer.quantiles_of(without_agridat),
        }

    def collect_flat_values(self) -> dict[str, pd.Series]:
        """The flat sample's values of each axis both samples share: a size or design axis once
        per flat table, K once per categorical flat column, a column statistic once per flat
        column, a response axis once per named flat response."""
        values = {axis: self.flat[axis] for axis in FLAT_TABLE_AXES}
        values['K'] = self.flat_categoricals['K']
        values |= {axis: self.flat_columns[axis] for axis in COLUMN_STATISTICS}
        values |= {axis: self.flat_responses[column] for axis, column in RESPONSE_AXES.items()}
        return values

    @staticmethod
    def quantiles_of(values: pd.Series) -> dict:
        values = pd.Series(values).dropna()
        out = {'n': len(values), 'min': Summarizer.quantile(values, 0)}
        out |= {k: Summarizer.quantile(values, q) for k, q in LEVELS.items()}
        out['max'] = Summarizer.quantile(values, 1)
        return out

    @staticmethod
    def quantile(values: pd.Series, q: float) -> int | float:
        v = pick_observed(values, q)
        return v if isinstance(v, int) else round(v, 4)

    def balanced_share(self) -> float:
        """Share of grouping factors whose allocation is balanced (α infinite)."""
        return round(float((self.dimensions['alpha'] == float('inf')).mean()), 3)

    def find_superior_sides(self) -> pd.Series:
        """Which factor of each nested pair holds whole groups of the other:
        `factor_a`, `factor_b`, or `none` when the two partition the rows alike."""
        nested = self.pairs[self.pairs['relation'] == 'nested']
        sides = pd.Series('none', index=nested.index)
        sides[nested['superior'] == nested['factor_a']] = 'factor_a'
        sides[nested['superior'] == nested['factor_b']] = 'factor_b'
        return sides

    @staticmethod
    def shares(values: pd.Series) -> dict:
        counts = values.value_counts()
        return {k: round(n / len(values), 3) for k, n in counts.items()}

    def implied_columns(self) -> dict:
        """Expected design columns of a model with T terms under the observed categorical share c
        and mean k − 1: T (c (k − 1) + (1 − c)), one column per non-categorical term."""
        share = float(self.modeled['type'].isin(CATEGORICAL_TYPES).mean())
        per_categorical = float((self.categoricals['K'] - 1).mean())
        per_term = share * per_categorical + (1 - share)
        return {
            'categorical_share': round(share, 3),
            'mean_columns_per_categorical': round(per_categorical, 3),
            **{f'terms_{t}': round(t * per_term, 2) for t in TERMS},
        }

    # ---------------------------------------------------------------------------------
    # summary
    # ---------------------------------------------------------------------------------
    def summary(self, quantiles: dict) -> str:
        practice = yaml.safe_load(PRACTICE.read_text())['families']
        implied = quantiles['implied_columns']
        implied_text = ', '.join(f'{t} terms {implied[f"terms_{t}"]} columns' for t in TERMS)
        fields = {
            'n_rows': quantiles['n_rows'],
            'n_objects': quantiles['n_objects'],
            'n_factor_rows': quantiles['n_factor_rows'],
            'tiers': self.counted(self.registry['tier']),
            'n_excluded': len(self.excluded),
            'excluded_reasons': self.counted(self.excluded['reason']),
            'balanced_share': quantiles['imbalance']['balanced_share'],
            'categorical_share': implied['categorical_share'],
            'mean_columns_per_categorical': implied['mean_columns_per_categorical'],
            'implied_columns': implied_text,
        }
        axes = quantiles['axes']
        for axis in (*FACTOR_AXES, *ROW_AXES, 'K'):
            placeholder = f'table_{PLACEHOLDERS.get(axis, axis)}'
            fields[placeholder] = self.render_axis_table(axis, axes[axis], practice)
        fields |= {
            'table_conditions': self.render_statistic_table(CONDITIONS, axes),
            'table_column_statistics': self.render_statistic_table(COLUMN_STATISTICS, axes),
            'table_column_factor_statistics': self.render_statistic_table(
                COLUMN_FACTOR_STATISTICS, axes
            ),
            'table_pair_statistics': self.render_statistic_table(FACTOR_PAIR_STATISTICS, axes),
            'table_fit_statistics': self.render_statistic_table(FIT_STATISTICS, axes),
            'table_response_statistics': self.render_statistic_table(tuple(RESPONSE_AXES), axes),
            'table_status': self.render_share_table(self.fitted['status'], 'status'),
            'table_pair_relation': self.render_share_table(self.pairs['relation'], 'pair relation'),
            'table_superior': self.render_share_table(self.find_superior_sides(), 'superior'),
            'table_relation': self.render_share_table(self.dimensions['relation'], 'relation'),
            'table_covariate_type': self.render_share_table(self.modeled['type'], 'covariate type'),
            'table_level': self.render_share_table(self.modeled['level'], 'level'),
            'table_k_distribution': self.render_share_table(self.k_bucketed(), 'K'),
            'table_response_type': self.render_share_table(
                self.registry['response_type'], 'response type'
            ),
            'table_reader': self.render_share_table(self.registry['reader'], 'reader'),
            'table_published_model': self.render_share_table(
                self.registry['published_model'], 'published'
            ),
            'survey_method': SURVEY_METHOD,
            'tier_d': self.tier_d(),
            'flat_corpus': self.render_flat_corpus(),
            'table_flat_column_type': self.render_share_table(
                self.flat_columns['type'], 'column type'
            ),
            'table_flat_statistics': self.render_statistic_table(
                ('condition_all', *COLUMN_STATISTICS), axes, 'flat'
            ),
            'table_flat_response_statistics': self.render_statistic_table(
                tuple(RESPONSE_AXES), axes, 'flat'
            ),
        }
        return Template(TEMPLATE.read_text()).substitute(fields)

    def k_bucketed(self) -> pd.Series:
        """K as the summary table shows it: every level count up to the columns rule's 10, the
        long tail (declared factors of dozens of levels) as one `11+` row."""
        k = self.categoricals['K'].astype(int)
        return k.astype(str).where(k <= K_TAIL, f'{K_TAIL + 1}+')

    def tier_d(self) -> str:
        """The deposit-level loss of Tier D (#26) as bullets: the links of `deposit_files.csv`
        by status, the listed files by role, the data files not pulled by reason, the objects
        excluded by reason, and the papers that reached the registry."""
        file = self.survey / 'deposit_files.csv'
        if not file.exists():
            return 'Tier D not pulled.'
        files = read_csv(file)
        links = files.drop_duplicates(['paper_id', 'link'])
        listed = files[files['file'] != '']
        data = listed[listed['role'] == 'data']
        unpulled = data[data['reason'] != '']
        excluded = self.excluded[self.excluded['tier'] == 'D']
        registered = self.registry[self.registry['tier'] == 'D']
        papers = files.loc[files['label'].isin(registered['source']), 'paper_id']
        return '\n'.join([
            f'- Links: {len(links)} over {links["paper_id"].nunique()} papers; by status {self.counted(links["status"])}.',
            f'- Listed files: {len(listed)}; by role {self.counted(listed["role"])}; data files not pulled: {self.counted(unpulled["reason"])}.',
            f'- Objects excluded: {len(excluded)} ({self.counted(excluded["reason"])}).',
            f'- Papers with a registry row: {papers.nunique()}, over {len(registered)} rows.',
        ])  # fmt: skip

    def render_flat_corpus(self) -> str:
        """The flat sample's tables by stratum and tier, the frame's read tables the screen
        flagged, the tables the response reading found not flat, the verdicts by kind, the share
        of the hand sample that stood, the tables that name a response and the shares of the
        response check and its recheck."""
        screen = read_csv(self.survey / 'flat_screen.csv')
        read = screen[screen['stratum'] == 'read']
        flagged = read[read['flagged'] == 'yes']
        responses = read_csv(self.survey / 'flat_responses.csv')
        not_flat = responses['evidence'].str.startswith(NOT_FLAT).sum()
        verdicts = self.counted(read_csv(self.survey / 'flat_verdicts.csv')['verdict'])
        hand = self.read_agreement(AGREEMENTS['verdict'])
        check = self.read_agreement(AGREEMENTS['response'])
        recheck = self.read_agreement(AGREEMENTS['recheck'])
        named = (self.flat['response'] != 'none').sum()
        strata = self.counted(self.flat['stratum'])
        tiers = self.counted(self.flat['tier'])
        return '\n'.join([
            f'**Corpus.** {len(self.flat)} flat tables; per stratum {strata}; per tier {tiers}.',
            f"The screen flagged {len(flagged)} of the frame's {len(read)} read tables for a second reading and the response reading found {not_flat} not flat; verdicts {verdicts}.",
            f'The hand sample of {hand["tables"]} tables stood at {hand["stood"]}.',
            f'{named} of the {len(self.flat)} tables name a response; the response check of {check["tables"]} tables stood at {check["stood"]}, its recheck of {recheck["tables"]} `none` tables at {recheck["stood"]}.',
        ])  # fmt: skip

    def read_agreement(self, name: str) -> pd.Series:
        """A hand check's tables and the share of them that stood, over all its strata."""
        return read_csv(self.survey / name).set_index('stratum').loc['all']

    @staticmethod
    def render_axis_table(axis: str, block: dict, practice: dict) -> str:
        """Rows pooled, per tier, without agridat and, where the axis has one, the flat sample's;
        the pooled row ends with the practice column."""
        head = f'| {axis} | ' + ' | '.join(QUANTILE_KEYS) + ' | practice |'
        rows = {'pooled': block['pooled']}
        rows |= {f'tier {t}': q for t, q in block['tiers'].items()}
        rows['without agridat'] = block['without_agridat']
        if 'flat' in block:
            rows['flat'] = block['flat']
        last = {'pooled': Summarizer.cell(Summarizer.practice_p90(axis, practice))}
        lines = [head, '|' + '---|' * (len(QUANTILE_KEYS) + 2)]
        for name, q in rows.items():
            cells = Summarizer.render_quantile_cells(q)
            lines.append(f'| {name} | {cells} | {last.get(name, "")} |')
        return '\n'.join(lines)

    @staticmethod
    def render_quantile_cells(quantiles: dict) -> str:
        return ' | '.join(Summarizer.cell(quantiles[k]) for k in QUANTILE_KEYS)

    @staticmethod
    def render_statistic_table(
        statistics: tuple[str, ...], axes: dict, split: str = 'pooled'
    ) -> str:
        """One row per statistic, the quantiles of one split as columns, pooled unless named."""
        head = '| statistic | ' + ' | '.join(QUANTILE_KEYS) + ' |'
        lines = [head, '|' + '---|' * (len(QUANTILE_KEYS) + 1)]
        for statistic in statistics:
            cells = Summarizer.render_quantile_cells(axes[statistic][split])
            lines.append(f'| {statistic} | {cells} |')
        return '\n'.join(lines)

    @staticmethod
    def practice_p90(axis: str, practice: dict) -> int | float | None:
        if axis not in PRACTICE_AXES:
            return None
        values = [practice[f]['p90'][PRACTICE_AXES[axis]] for f in PRACTICE_FAMILIES]
        values = [v for v in values if v is not None]
        if axis == 'group_size_min':
            return min(values)
        return max(values)

    @staticmethod
    def render_share_table(values: pd.Series, label: str) -> str:
        counts = values.value_counts()
        rows = [f'| {k} | {n} | {n / len(values):.0%} |' for k, n in counts.items()]
        return '\n'.join([f'| {label} | n | share |', '|---|---|---|', *rows])

    @staticmethod
    def counted(values: pd.Series) -> str:
        """`D 12, R 3` from a column of labels; `none` when empty."""
        return ', '.join(f'{k} {n}' for k, n in values.value_counts().items()) or 'none'

    @staticmethod
    def cell(value: float | None) -> str:
        return '-' if value is None else str(value)
