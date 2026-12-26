"""schema.py defines the files agents write: each table's agent and script columns, row key and
allowed values, which the merge enforces. `docs/registry.md` and the pipeline's README document
them, and a registry row's dialect, columns, vocabularies and grammars are the package's
(`mixedbench.registry.row`).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import get_args

from mixedbench.registry.row import COLUMNS, ResponseType


# =====================================================================================
# tables
# =====================================================================================
@dataclass(frozen=True)
class Table:
    name: str
    columns: tuple[str, ...]  # in file order
    script_columns: tuple[str, ...]  # filled by the merge; an agent writes the others
    key: tuple[str, ...]

    @property
    def agent_columns(self) -> tuple[str, ...]:
        return tuple(c for c in self.columns if c not in self.script_columns)


# One row per dataset and documented model, the documented model first, at most three.
REGISTRY = Table(
    name='registry',
    columns=COLUMNS,
    # tier from sources.yaml; sources: `source:object` of every confirmed duplicate folded into
    # this row, the row's own first; reader: the loader's route; license: the source's, through
    # LICENSES
    script_columns=('tier', 'sources', 'reader', 'license'),
    key=('source', 'object', 'model_index'),
)

EXCLUDED = Table(
    name='excluded',
    columns=('source', 'tier', 'object', 'reason', 'detail'),
    script_columns=('tier',),
    key=('source', 'object'),
)

# The merge writes `flagged` pairs; an agent's shard answers `same` or `different`.
DUPLICATES = Table(
    name='duplicates',
    columns=('source_a', 'object_a', 'source_b', 'object_b', 'verdict', 'notes'),
    script_columns=(),
    key=('source_a', 'object_a', 'source_b', 'object_b'),
)

# A dropped object leaves registry.csv and excluded.csv, so that a later shard can re-file it.
DROPPED = Table(
    name='dropped',
    columns=('source', 'tier', 'object', 'reason'),
    script_columns=('tier',),
    key=('source', 'object'),
)

# The second reading's verdict on a flat table the screen flagged, or a hand sample's correction.
FLAT_VERDICTS = Table(
    name='flat_verdicts',
    columns=('source', 'tier', 'object', 'verdict', 'evidence'),
    script_columns=('tier',),
    key=('source', 'object'),
)

# A flat table's response, the outcome of its first documented model, or `none`; a named one
# with its type, and a binomial one with its trials, as a registry row records them.
FLAT_RESPONSES = Table(
    name='flat_responses',
    columns=('source', 'tier', 'object', 'response', 'evidence', 'response_type', 'trials'),
    script_columns=('tier',),
    key=('source', 'object'),
)
# opens a response reading's evidence where the reader found the table grouped or wide, which
# flags the table as the screen does
NOT_FLAT = 'NOT FLAT:'

# A flat table's column of whole numbers its documentation declares a count or an ordered scale,
# with the codes it writes where a value is missing and, for a count, where it is zero,
# `;`-separated.
FLAT_TYPES = Table(
    name='flat_types',
    columns=('source', 'tier', 'object', 'column', 'type', 'missing', 'zero', 'evidence'),
    script_columns=('tier',),
    key=('source', 'object', 'column'),
)

# A registry table's column of whole numbers its documentation declares, as FLAT_TYPES declares
# a flat table's.
TYPES = Table(
    name='types',
    columns=('source', 'tier', 'object', 'column', 'type', 'missing', 'zero', 'evidence'),
    script_columns=('tier',),
    key=('source', 'object', 'column'),
)

TABLES = {
    'registry': REGISTRY,
    'excluded': EXCLUDED,
    'duplicates': DUPLICATES,
    'dropped': DROPPED,
    'flat_verdicts': FLAT_VERDICTS,
    'flat_responses': FLAT_RESPONSES,
    'flat_types': FLAT_TYPES,
    'types': TYPES,
}
# a shard `<prefix>_<label>.csv` -> the table it merges into
SHARDS = {
    'registry': REGISTRY,
    'excluded': EXCLUDED,
    'duplicates': DUPLICATES,
    'dropped': DROPPED,
    'flat': FLAT_VERDICTS,
    'response': FLAT_RESPONSES,
    'types': FLAT_TYPES,
    'declared': TYPES,
}
IDENTITY = (
    'source',
    'object',
    'model_index',
    'tier',
)  # a measured file's key: the registry row's, with its tier

# One row per data object the pull script enumerates in a kept source. `screen` is the
# mechanical pre-screen's verdict; `capped` is `yes` for the passing objects a source's cap
# left out. Both stay listed as the screening denominator; agents read `pass` and `no` rows.
CANDIDATE_COLUMNS = (
    'tier', 'source', 'pin', 'object', 'file', 'n_rows', 'n_cols',
    'n_numeric', 'n_categorical', 'n_string', 'n_other', 'reader', 'screen', 'capped',
)  # fmt: skip


# =====================================================================================
# allowed values
# =====================================================================================
TIERS = ('R', 'E', 'T', 'D', 'O')  # frame order; a duplicate keeps the earliest
YES_NO = ('yes', 'no')
DOMAINS = (
    'ecology_biology', 'psychology_neuroscience', 'biomedicine', 'social_humanities',
    'agriculture', 'education', 'economics', 'industry', 'other',
)  # fmt: skip
EXCLUSION_REASONS = (
    'no grouping structure', 'time series without replication', 'fewer than two groups',
    'response missing or undocumented', 'derived or duplicated table', 'simulated data',
    'unreadable format', 'license forbids redistribution', 'too large', 'not the paper\'s data',
    'wide without a long form',
)  # fmt: skip

ALLOWED: dict[str, dict[str, tuple[str, ...]]] = {
    'registry': {  # the package's vocabularies are its row grammar (`Row.refusals`)
        'published_model': YES_NO,
        'domain': DOMAINS,
        'confidence': ('high', 'medium', 'low'),
    },
    'excluded': {'reason': EXCLUSION_REASONS},
    'duplicates': {'verdict': ('same', 'different')},
    'dropped': {},
    'flat_verdicts': {'verdict': ('flat', 'wide', 'hidden grouping')},
    'flat_responses': {'response_type': get_args(ResponseType)},
    'flat_types': {'type': ('count', 'ordered')},
    'types': {'type': ('count', 'ordered')},
}

REQUIRED = {
    'registry': (  # an empty `model_index`, `response_type` or `verified` the grammar refuses
        'source', 'object', 'response', 'grouping_factors', 'formula', 'published_model',
        'domain', 'confidence',
    ),
    'excluded': ('source', 'object', 'reason'),
    'duplicates': ('source_a', 'object_a', 'source_b', 'object_b', 'verdict'),
    'dropped': ('source', 'object', 'reason'),
    'flat_verdicts': ('source', 'object', 'verdict', 'evidence'),
    'flat_responses': ('source', 'object', 'response', 'evidence'),
    'flat_types': ('source', 'object', 'column', 'type', 'evidence'),
    'types': ('source', 'object', 'column', 'type', 'evidence'),
}  # fmt: skip
MAX_MODELS_PER_OBJECT = 3
MIN_ORDINAL_LEVELS = 3  # an ordinal response with fewer distinct values is binary
MAX_ORDINAL_LEVELS = 10  # an ordinal response with more distinct values is refused

# A source's license as `sources.yaml` or its CRAN DESCRIPTION states it, verbatim -> the
# registry's vocabulary. A string not listed refuses the merge, so a new spelling is classified
# on sight.
LICENSES = {
    'CC0 1.0 Universal': 'CC0-1.0',
    'https://spdx.org/licenses/CC0-1.0.html': 'CC0-1.0',
    'CC0: Public Domain': 'CC0-1.0',
    'Kaggle, CC0: Public Domain': 'CC0-1.0',
    'CC0 1.0': 'CC0-1.0',
    'Public Domain (CC0)': 'CC0-1.0',
    'CC-By Attribution 4.0 International': 'CC-BY-4.0',
    'CC BY 4.0': 'CC-BY-4.0',
    'cc-by-4.0': 'CC-BY-4.0',
    'Attribution 4.0 International (CC BY 4.0)': 'CC-BY-4.0',
    'CC BY': 'CC-BY-4.0',  # OpenML names no version
    'Creative Commons CC-BY (Attribution-only) License': 'CC-BY-4.0',  # DataFirst names no version
    'CC BY-SA 4.0': 'CC-BY-SA-4.0',
    'CC-BY-SA 4.0': 'CC-BY-SA-4.0',
    'Attribution-NonCommercial 4.0 International (CC BY-NC 4.0)': 'CC-BY-NC-4.0',
    'CC BY-NC 3.0': 'CC-BY-NC-3.0',
    'CC_BY-NC-SA': 'CC-BY-NC-SA-4.0',  # OpenML names no version
    'CC BY-NC-SA 4.0': 'CC-BY-NC-SA-4.0',
    'Database: Open Database, Contents: Database Contents': 'ODbL-1.0',  # Kaggle's ODbL/DbCL
    'Database Contents License (DbCL) v1.0': 'ODbL-1.0',  # ODbL's license for the contents
    'Open Database License (ODbL)': 'ODbL-1.0',
    'ODC Open Database License': 'ODbL-1.0',
    'Open Government Licence (OGL)': 'OGL-UK-3.0',  # OpenML names no version; 3.0 is current
    'GPL (>= 2)': 'GPL-2.0-or-later',
    'GPL (>= 2.0)': 'GPL-2.0-or-later',
    'GPL': 'GPL-2.0-or-later',  # R's reading of an unversioned GPL: any version
    'GPL-2 | GPL-3': 'GPL-2.0-or-later',  # the nearest value
    'Part of R 4.6.1': 'GPL-2.0-or-later',  # R is GPL-2 | GPL-3 (r-project.org/Licenses)
    'GPL-2': 'GPL-2.0',
    'GPL 2': 'GPL-2.0',
    'GPL (>= 3)': 'GPL-3.0-or-later',
    'GPL-3': 'GPL-3.0',
    'GPL-3 | file LICENSE': 'GPL-3.0',  # the file is the GPL-3 text (joineR, joineRML)
    'GPL-3.0': 'GPL-3.0',
    'GPLv3': 'GPL-3.0',
    'AGPL-3': 'AGPL-3.0',
    'MIT': 'MIT',
    'mit-license': 'MIT',
    'MIT + file LICENSE': 'MIT',
    'BSD-3-Clause': 'BSD-3-Clause',
    'CeCILL-2': 'CECILL-2.0',  # SPDX's identifier
    'Unlimited': 'public-domain',  # R: no restriction beyond the law
    'public domain (U.S. Census Bureau)': 'public-domain',  # a federal work
    'Public': 'other',  # OpenML: access, not a license
    'Publicly available': 'other',
    'other-open': 'other',
    'Kaggle License': 'other',  # a competition's terms, not an open license
    'GroupLens usage license: research use, no redistribution or commercial use without permission': 'other',  # MovieLens' README
    'Kaggle Competition License': 'other',
    'Kaggle Competition Rules': 'other',
    'per table (data/README.md)': 'other',  # a repository of tables from several sources
    'Kaggle and Federal University of Espirito Santo, Brazil': 'not stated',  # an attribution
    'Unknown': 'not stated',  # Kaggle's entry where the uploader chose none
    'not stated': 'not stated',
}
