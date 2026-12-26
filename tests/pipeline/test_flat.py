"""The flat module at its seams: the merged files and `flat_screen.csv` in; the frame and the
flat files out; a table's measures on hand-made tables."""

from pathlib import Path

import pandas as pd
import pytest
import yaml
from mixedbench.contract import column_kind
from mixedbench.datasets import Loader
from mixedbench.registry.row import write_csv
from pipeline import columns, dimensions
from pipeline.columns import COLUMN_STATISTICS, MEASURED_TYPES
from pipeline.flat import FLAT_COLUMNS, FlatSample, derive_frame, measure_table
from pipeline.frame import read_frame
from pipeline.measure import Measurer
from pipeline.schema import (
    CANDIDATE_COLUMNS,
    EXCLUDED,
    FLAT_RESPONSES,
    FLAT_TYPES,
    FLAT_VERDICTS,
)

from .conftest import (
    FIXTURES,
    RATINGS,
    VISITS,
    as_ordered,
    declaration,
    measured_columns,
    parsed,
    read_rows,
    scratch_merger,
    serve_plots,
)

# source, object, the pre-screen's verdict, the exclusion's reason and detail ('' for none)
OBJECTS = [
    ('pens', 'grouped', 'pass', '', ''),
    ('pens', 'read', 'pass', 'no grouping structure', 'one row per school'),
    ('pens', 'unique', 'no repeated column', 'no grouping structure', 'no repeated column'),
    ('pens', 'single', 'one column', 'no grouping structure', 'one column'),
    ('pens', 'tiny', 'under 3 rows', 'no grouping structure', 'under 3 rows'),
    ('pens', 'broken', 'no frame', 'no grouping structure', 'help page only'),
    ('pens', 'copy', 'pass', 'derived or duplicated table', 'same table as read'),
]


@pytest.fixture
def flat(tmp_path: Path) -> FlatSample:
    """The flat sample over the scratch registry of the merge's tests."""
    merger = scratch_merger(tmp_path)
    return FlatSample(merger.registry, loader=merger.loader)


def write_frame(flat: FlatSample, objects: list[tuple[str, str, str, str, str]]) -> None:
    """The objects as rows of `candidates.csv` and, where excluded, `excluded.csv`, and the
    frame's tables as rows of `flat_screen.csv`."""
    tiers = read_frame(flat.registry).tiers
    candidates, excluded = [], []
    for source, object, screen, reason, detail in objects:
        tier = tiers[source]
        candidates.append({'tier': tier, 'source': source, 'object': object, 'screen': screen, 'capped': 'no'})  # fmt: skip
        if reason != '':
            excluded.append({'source': source, 'tier': tier, 'object': object, 'reason': reason, 'detail': detail})  # fmt: skip
    candidates = pd.DataFrame(candidates).reindex(columns=CANDIDATE_COLUMNS, fill_value='')
    write_csv(candidates, flat.registry / 'candidates.csv')
    write_csv(pd.DataFrame(excluded, columns=EXCLUDED.columns), flat.registry / 'excluded.csv')
    write_screen(flat, derive_frame(flat.registry))


def write_screen(flat: FlatSample, tables: pd.DataFrame) -> None:
    """`flat_screen.csv` over the given frame tables as the screen left it, those in `FLAGGED`
    flagged."""
    flagged = tables['object'].isin(FLAGGED).map({True: 'yes', False: 'no'})
    screen = tables[['source', 'object', 'tier', 'stratum']].assign(
        words='', id_columns='', integer_columns='', flagged=flagged
    )
    write_csv(screen, flat.registry / 'flat_screen.csv')


def test_the_frame_holds_the_read_and_the_prescreened_tables_filed_no_grouping_structure(flat):
    """The frame is derived from the merged files, never a hand list, so a re-filed table leaves
    it at the next run; the other screens' tables cannot be measured."""
    write_frame(flat, OBJECTS)
    frame = derive_frame(flat.registry)
    assert list(zip(frame['object'], frame['stratum'])) == [
        ('read', 'read'),
        ('unique', 'prescreened'),
    ]


# the herds table without model 2's response, trials, factor and ignored id
MODEL_2_COLUMNS = ['region', 'breed', 'feed', 'parity', 'weight', 'sick']


def measure_flat(
    table: pd.DataFrame, declared: pd.DataFrame = columns.UNDECLARED
) -> tuple[dict, list[dict]]:
    """A table measured as the flat sample measures one without a response."""
    table, declared_types = columns.declare(table, declared)
    column_types = {c: column_kind(table[c]) for c in table.columns}
    return measure_table(table, column_types, declared_types)


def test_a_flat_columns_statistics_equal_the_registrys_for_the_same_column(herds, rows):
    """One home per statistic: cut to model 2's covariate columns, the herds table is a flat
    table whose every column statistic equals the number columns.csv holds under model 2,
    whose response is observed on every row."""
    _, measured = measure_flat(herds[MODEL_2_COLUMNS])
    statistics = ['type', 'K', 'missing_share', *COLUMN_STATISTICS]
    flat_columns = pd.DataFrame(measured).set_index('column').reindex(columns=statistics)
    registry = measured_columns(herds, rows[1])[statistics]
    pd.testing.assert_frame_equal(flat_columns, registry, check_dtype=False)


def test_a_flat_tables_declared_columns_measure_as_the_registrys_same_declarations(herds, rows):
    """One home per declaration: a count and an ordered scale declared in the cut herds table
    measure as columns.csv measures them under model 2."""
    table = herds.assign(visits=VISITS, rating=RATINGS)
    declared = pd.concat([
        declaration('visits', 'count', zero='88'),
        declaration('rating', 'ordered', missing='9'),
    ])  # fmt: skip
    _, measured = measure_flat(table[[*MODEL_2_COLUMNS, 'visits', 'rating']], declared)
    statistics = ['type', 'K', 'missing_share', *COLUMN_STATISTICS]
    flat_columns = pd.DataFrame(measured).set_index('column').reindex(columns=statistics)
    registry = measured_columns(table, rows[1], declared)[statistics]
    pd.testing.assert_frame_equal(flat_columns, registry, check_dtype=False)


def _weigh_pounds(table: pd.DataFrame) -> pd.Series:
    return table['weight'] * 2.2046


@pytest.mark.parametrize(
    'extra',
    [
        pytest.param({}, id='the cut table'),
        pytest.param({'pen': 1.0}, id='a column of one value leaves both designs'),
        pytest.param({'pounds': _weigh_pounds}, id='a column the others span leaves both designs'),
    ],
)
def test_a_flat_tables_design_statistics_equal_the_registrys_over_the_same_columns(
    herds, rows, extra
):
    """d_all and condition_all count and code every measured column as dimensions.csv does,
    the design centered as the contract centers it and a column the columns before it span
    dropped as the contract drops it, so the cut table gives model 2's."""
    table = herds.assign(**extra)
    measured, _ = measure_flat(table[[*MODEL_2_COLUMNS, *extra]])
    dimension = dimensions.measure(Measurer(table, parsed(rows[1])))[0]
    assert measured['d_all'] == dimension['d_all']
    assert measured['condition_all'] == dimension['condition_all']


def test_an_all_distinct_label_column_is_measured_but_left_out_of_the_design(herds):
    """A column of names or ids would make the design as wide as the table is long, so a
    categorical whose present values are all distinct is measured, counted and flagged, but left
    out of d_all and condition_all; its one missing name drops no row from the design."""
    cut = herds[MODEL_2_COLUMNS]
    names = [f'cow {i}' for i in range(len(cut))]
    names[0] = None
    measured, columns = measure_flat(cut.assign(name=names))
    alone, _ = measure_flat(cut)
    assert [c['column'] for c in columns] == [*MODEL_2_COLUMNS, 'name']
    assert [c['id_column'] for c in columns] == ['no'] * len(MODEL_2_COLUMNS) + ['yes']
    assert (measured['n_id_columns'], alone['n_id_columns']) == (1, 0)
    assert measured['d_all'] == alone['d_all']
    assert measured['condition_all'] == alone['condition_all']


def test_a_flat_tables_sizes_count_every_row_and_every_column_by_its_type(herds):
    """A flat table has no response, so n_obs counts every row, a row missing a weight too.
    The labels count among the categoricals and among the columns."""
    table = herds[MODEL_2_COLUMNS].assign(
        parity=as_ordered(herds['parity'], [1, 2, 3, 4]),
        name=[f'cow {i}' for i in range(len(herds))],
    )
    table.loc[0, 'weight'] = float('nan')
    measured, _ = measure_flat(table)
    sizes = ['n_obs', 'n_columns', 'n_continuous', 'n_binary', 'n_categorical', 'n_ordered']
    assert [measured[s] for s in sizes] == [14, 7, 1, 1, 4, 1]


def test_a_flat_table_without_a_complete_row_has_no_condition_index(herds):
    """A column missing on every row leaves no row complete in every designed column."""
    empty = pd.Categorical([None] * len(herds), categories=['low', 'high'], ordered=True)
    measured, _ = measure_flat(herds[MODEL_2_COLUMNS].assign(empty=empty))
    assert 'condition_all' not in measured


def test_a_flat_table_wider_than_its_complete_rows_keeps_an_infinite_condition_index():
    """A design whose coded columns outnumber its complete rows is singular by count, so it
    skips the drop, which takes hours on the widest flat table, 29,573 coded columns on 22,356
    rows. With the intercept, three columns over the three complete rows are four."""
    table = pd.DataFrame({
        'a': [0.3, 1.2, 2.9, 4.1],
        'b': [5.0, 3.1, 2.2, None],
        'c': [7.7, 1.4, 0.2, 3.3],
    })  # fmt: skip
    measured, _ = measure_flat(table)
    assert measured['condition_all'] == float('inf')


def test_flat_csv_counts_every_measured_type():
    """A kind the typing rule gives, or a declared count, without its count column in flat.csv
    would go uncounted."""
    counts = [c for c in FLAT_COLUMNS if c.removeprefix('n_') in MEASURED_TYPES]
    assert counts == [f'n_{kind}' for kind in MEASURED_TYPES]


# ---------------------------------------------------------------------------------
# the sample: the screen and the verdicts read, the sample measured into the flat files
# ---------------------------------------------------------------------------------
PLAIN = 'dose,response\n1.5,0.5\n2.5,0.7\n3.5,0.9\n'  # nothing repeats, so nothing flags
HERDED = 'herd,dose,response\na,1.5,0.5\na,2.5,0.7\nb,3.5,0.9\n'  # a repeated id-like column
DISTINCT = 'x,y\n1,4\n2,5\n3,6\n'  # every column all-unique, as the pre-screen stops at
PLOTS = {
    'plain.csv': PLAIN, 'stored.csv': PLAIN, 'decided.csv': PLAIN, 'herded.csv': HERDED,
    'hidden.csv': HERDED, 'distinct.csv': DISTINCT,
}  # fmt: skip
NO_GROUPING = 'no grouping structure'
# the plots tables the screen flagged, on a repeated id-like column (`herd`, `trials`) or the
# filing word `wide`
FLAGGED = ('herded.csv', 'hidden.csv', 'stored.csv', 'cows.csv')


@pytest.fixture
def plots(tmp_path: Path) -> FlatSample:
    return plots_sample(tmp_path, PLOTS)


def plots_sample(tmp_path: Path, files: dict[str, str]) -> FlatSample:
    """The flat sample over the scratch registry with one more url source, `plots` (Tier O),
    serving `files` from memory: every table the scratch sources pin has a repeated column named
    like an id, so none would pass the screen unflagged."""
    merger = scratch_merger(tmp_path)
    entry, fetch = serve_plots(files)
    sources = yaml.safe_load((merger.registry / 'sources.yaml').read_text())
    sources['tiers']['O'] = {'plots': entry}
    (merger.registry / 'sources.yaml').write_text(yaml.safe_dump(sources, sort_keys=False))
    loader = Loader(merger.registry / 'cache', fetch=fetch)
    return FlatSample(merger.registry, loader=loader)


def test_the_sample_refuses_naming_every_flagged_table_without_a_verdict(plots):
    """A half-read sample never ships: a table the screen flagged waits for its second
    reading."""
    write_frame(plots, [
        ('plots', 'plain.csv', 'pass', NO_GROUPING, 'one row per plot'),
        ('plots', 'herded.csv', 'pass', NO_GROUPING, 'one row per cow'),
        ('plots', 'stored.csv', 'pass', NO_GROUPING, 'wide: visits as columns'),
    ])  # fmt: skip
    with pytest.raises(ValueError, match='2 flagged .*\nplots herded.csv\nplots stored.csv$'):
        plots.measure()


@pytest.mark.parametrize(
    'screened, refusal',
    [
        pytest.param(
            ['plain.csv'],
            '1 frame tables without a screen:\nplots decided.csv$',
            id='a table filed into the frame after the screen ran',
        ),
        pytest.param(
            ['plain.csv', 'decided.csv', 'gone.csv'],
            '1 screened tables outside the frame:\nplots gone.csv$',
            id='a table filed out of the frame after the screen ran',
        ),
    ],
)
def test_the_sample_refuses_naming_every_table_the_screen_and_the_frame_list_apart(
    plots, screened, refusal
):
    """The sample reads the screen instead of recomputing it, and a merge can move a table in or
    out of the frame without rerunning the screen (#286)."""
    write_frame(plots, [
        ('plots', 'plain.csv', 'pass', NO_GROUPING, 'one row per plot'),
        ('plots', 'decided.csv', 'pass', NO_GROUPING, 'one row per plot'),
    ])  # fmt: skip
    tables = pd.DataFrame({'source': 'plots', 'object': screened, 'tier': 'O', 'stratum': 'read'})
    write_screen(plots, tables)
    with pytest.raises(ValueError, match=refusal):
        plots.measure()


def write_verdicts(flat: FlatSample, verdicts: list[tuple[str, str, str, str]]) -> None:
    """The verdicts as the merge leaves them in `flat_verdicts.csv`, the tier filled."""
    tiers = read_frame(flat.registry).tiers
    rows = []
    for source, object, verdict, evidence in verdicts:
        rows.append({'source': source, 'tier': tiers[source], 'object': object, 'verdict': verdict, 'evidence': evidence})  # fmt: skip
    write_csv(
        pd.DataFrame(rows, columns=FLAT_VERDICTS.columns), flat.registry / 'flat_verdicts.csv'
    )


def write_responses(
    flat: FlatSample,
    responses: list[tuple[str, str, str]],
    not_flat: tuple[str, ...] = (),
    types: dict[str, tuple[str, str]] = {},
) -> None:
    """The responses as the merge leaves them in `flat_responses.csv`, the tier filled; the
    evidence of an object in `not_flat` opens as a reader who found it grouped writes it. A
    named response is continuous unless `types` gives an object's type and trials."""
    tiers = read_frame(flat.registry).tiers
    rows = []
    for source, object, response in responses:
        evidence = 'NOT FLAT: cows repeat within herds' if object in not_flat else 'its help page'
        default = ('', '') if response == 'none' else ('continuous', '')
        response_type, trials = types.get(object, default)
        rows.append({'source': source, 'tier': tiers[source], 'object': object, 'response': response, 'evidence': evidence, 'response_type': response_type, 'trials': trials})  # fmt: skip
    path = flat.registry / 'flat_responses.csv'
    write_csv(pd.DataFrame(rows, columns=FLAT_RESPONSES.columns), path)


def test_the_sample_refuses_naming_every_table_the_response_reading_found_not_flat_without_a_verdict(
    plots,
):
    """The response reading finds tables not flat that the screen let through, a prescreened
    one too; its `NOT FLAT:` flags them as the screen does, so each waits for its second
    reading, and one with a verdict is decided by it."""
    write_frame(plots, [
        ('plots', 'plain.csv', 'pass', NO_GROUPING, 'one row per plot'),
        ('plots', 'decided.csv', 'pass', NO_GROUPING, 'one row per plot'),
        ('plots', 'distinct.csv', 'no repeated column', NO_GROUPING, 'no repeated column'),
    ])  # fmt: skip
    write_verdicts(plots, [('plots', 'decided.csv', 'wide', 'two plots per row')])
    responses = [
        ('plots', 'plain.csv', 'none'), ('plots', 'decided.csv', 'none'),
        ('plots', 'distinct.csv', 'none'),
    ]  # fmt: skip
    write_responses(plots, responses, not_flat=('decided.csv', 'distinct.csv'))
    with pytest.raises(ValueError, match='1 flagged .*\nplots distinct.csv$'):
        plots.measure()


def test_a_verdict_decides_its_table_and_every_sample_table_records_how_it_got_in(plots):
    """A table is in the sample when it is prescreened, read and unflagged with no verdict,
    or judged `flat`, with the evidence of the reading that put it there. A verdict decides
    its table whatever the screen said, so a hand sample's correction of an unflagged table
    takes it out too."""
    write_frame(plots, [
        ('plots', 'plain.csv', 'pass', NO_GROUPING, 'one row per plot'),
        ('plots', 'herded.csv', 'pass', NO_GROUPING, 'one row per cow'),
        ('plots', 'stored.csv', 'pass', NO_GROUPING, 'wide: visits as columns'),
        ('plots', 'hidden.csv', 'pass', NO_GROUPING, 'one row per cow'),
        ('plots', 'decided.csv', 'pass', NO_GROUPING, 'one row per plot'),
        ('plots', 'distinct.csv', 'no repeated column', NO_GROUPING, 'no repeated column'),
    ])  # fmt: skip
    write_verdicts(plots, [
        ('plots', 'herded.csv', 'flat', 'herd names the farm a dose came from, once each'),
        ('plots', 'stored.csv', 'wide', 'four visits as columns'),
        ('plots', 'hidden.csv', 'hidden grouping', 'cows repeat within herds'),
        ('plots', 'decided.csv', 'wide', 'two plots per row'),
    ])  # fmt: skip
    write_responses(plots, [
        ('plots', 'plain.csv', 'none'), ('plots', 'herded.csv', 'none'),
        ('plots', 'distinct.csv', 'none'),
    ])  # fmt: skip
    plots.measure()
    rows = read_rows(plots.registry / 'flat.csv')
    assert [(r['object'], r['stratum'], r['basis'], r['evidence']) for r in rows] == [
        ('plain.csv', 'read', 'first reading', 'one row per plot'),
        ('herded.csv', 'read', 'second reading', 'herd names the farm a dose came from, once each'),
        ('distinct.csv', 'prescreened', 'prescreen', 'no repeated column'),
    ]


def test_the_sample_writes_a_row_per_sample_table_and_a_row_per_its_column(plots):
    """flat.csv keys a table by source and object, flat_columns.csv a column, in columns.csv's
    order less what a registry row's model binds. A table without a response keeps every
    column: the plain table's `response` is linear in its dose, so the design drops it and
    keeps the intercept and the centered dose, orthogonal, whose condition index is 1."""
    write_frame(plots, [
        ('plots', 'plain.csv', 'pass', NO_GROUPING, 'one row per plot'),
        ('plots', 'distinct.csv', 'no repeated column', NO_GROUPING, 'no repeated column'),
    ])  # fmt: skip
    write_responses(plots, [('plots', 'plain.csv', 'none'), ('plots', 'distinct.csv', 'none')])
    plots.measure()
    tables = read_rows(plots.registry / 'flat.csv')
    assert list(tables[0].values()) == [
        'plots', 'plain.csv', 'O', 'read', 'first reading', 'one row per plot', 'none',
        '3', '2', '2', '0', '0', '0', '0', '0', '2', '1.0',
    ]  # fmt: skip
    columns = read_rows(plots.registry / 'flat_columns.csv')
    assert [(c['object'], c['column']) for c in columns] == [
        ('plain.csv', 'dose'), ('plain.csv', 'response'), ('distinct.csv', 'x'),
        ('distinct.csv', 'y'),
    ]  # fmt: skip


def test_the_sample_measures_a_column_flat_types_declares_by_its_declared_type(plots):
    """A declaration in flat_types.csv types its column in flat_columns.csv and counts it in
    flat.csv: the distinct table's `x`, declared a count."""
    write_frame(plots, [('plots', 'distinct.csv', 'no repeated column', NO_GROUPING, 'no repeated column')])  # fmt: skip
    write_responses(plots, [('plots', 'distinct.csv', 'none')])
    count = {'source': 'plots', 'tier': 'O', 'object': 'distinct.csv', 'column': 'x', 'type': 'count', 'missing': '', 'zero': '', 'evidence': 'its help page'}  # fmt: skip
    write_csv(pd.DataFrame([count], columns=FLAT_TYPES.columns), plots.registry / 'flat_types.csv')
    plots.measure()
    [table] = read_rows(plots.registry / 'flat.csv')
    assert (table['n_continuous'], table['n_count']) == ('1', '1')
    columns = read_rows(plots.registry / 'flat_columns.csv')
    assert [(c['column'], c['type']) for c in columns] == [('x', 'count'), ('y', 'continuous')]


GAPPY = 'dose,response\n1.5,\n2.5,0.7\n3.5,0.9\n'  # a row without its response


def test_the_response_leaves_flat_columns_and_every_count_and_design_statistic_of_flat_csv(
    tmp_path,
):
    """A registry row's response is in neither columns.csv nor its design, so a flat table's
    response leaves both: the dose is left without a partner for max_abs_rho, and its design,
    the intercept and the standardized dose, is orthogonal, of condition index 1. Every row
    stays, the one without its response too."""
    flat = plots_sample(tmp_path, {'gappy.csv': GAPPY})
    write_frame(flat, [('plots', 'gappy.csv', 'pass', NO_GROUPING, 'one row per plot')])
    write_responses(flat, [('plots', 'gappy.csv', 'response')])

    flat.measure()

    [table] = read_rows(flat.registry / 'flat.csv')
    sizes = ['response', 'n_obs', 'n_columns', 'n_continuous', 'n_id_columns', 'd_all', 'condition_all']  # fmt: skip
    assert [table[s] for s in sizes] == ['response', '3', '1', '1', '0', '1', '1.0']
    columns = read_rows(flat.registry / 'flat_columns.csv')
    assert [(c['column'], c['max_abs_rho']) for c in columns] == [('dose', '')]


def test_the_sample_measures_each_named_response_as_responses_csv_measures_one_of_its_type(
    tmp_path,
):
    """A flat table's response is measured by its read type as a registry row's is: the herds
    table's cases as their share of the trials, whose statistics test_responses works by scipy.
    The trials stay a covariate of the flat table, ranking 0.2306 with the share, below weight's
    0.8921. A table whose response is `none` has no row."""
    cows = pd.read_csv(FIXTURES / 'herds.csv').drop(columns=['id', 'region', 'herd'])
    flat = plots_sample(tmp_path, {'cows.csv': cows.to_csv(index=False), 'plain.csv': PLAIN})
    write_frame(flat, [
        ('plots', 'cows.csv', 'pass', NO_GROUPING, 'one row per cow'),
        ('plots', 'plain.csv', 'pass', NO_GROUPING, 'one row per plot'),
    ])  # fmt: skip
    write_verdicts(flat, [('plots', 'cows.csv', 'flat', 'one row per cow')])  # trials is id-like
    responses = [('plots', 'cows.csv', 'cases'), ('plots', 'plain.csv', 'none')]
    write_responses(flat, responses, types={'cows.csv': ('binomial', 'trials')})

    flat.measure()

    assert read_rows(flat.registry / 'flat_response_statistics.csv') == [
        {
            'source': 'plots', 'object': 'cows.csv', 'tier': 'O', 'response': 'cases',
            'response_type': 'binomial', 'K': '', 'missing_share': '0.0', 'skewness': '0.6362',
            'excess_kurtosis': '-0.4856', 'outlier_share': '0.0', 'zero_share': '0.1429',
            'min_share': '0.1429', 'max_share': '0.0714', 'unique_share': '0.8571',
            'rare_level_share': '', 'max_abs_rho': '0.8921',
        }
    ]  # fmt: skip


def test_the_sample_refuses_naming_every_sample_table_without_a_response(plots):
    """A response arrives by shard, so a sample table can lack one, and a blank would count as
    named in the response check. The sample then writes nothing; the merge refused a response its
    table lacks."""
    write_frame(plots, [
        ('plots', 'plain.csv', 'pass', NO_GROUPING, 'one row per plot'),
        ('plots', 'decided.csv', 'pass', NO_GROUPING, 'one row per plot'),
        ('plots', 'distinct.csv', 'no repeated column', NO_GROUPING, 'no repeated column'),
    ])  # fmt: skip
    write_responses(plots, [('plots', 'plain.csv', 'response')])
    with pytest.raises(
        ValueError, match='2 sample tables .*\nplots decided.csv\nplots distinct.csv$'
    ):
        plots.measure()
    assert read_rows(plots.registry / 'flat.csv') == []


def test_the_sample_refuses_naming_every_sample_table_whose_named_response_has_no_type(plots):
    """A type arrives by shard, as the typing pass added them after the responses, so a named
    response can lack one, which the measure cannot code. The sample then writes nothing."""
    write_frame(plots, [
        ('plots', 'plain.csv', 'pass', NO_GROUPING, 'one row per plot'),
        ('plots', 'decided.csv', 'pass', NO_GROUPING, 'one row per plot'),
    ])  # fmt: skip
    responses = [('plots', 'plain.csv', 'response'), ('plots', 'decided.csv', 'response')]
    write_responses(plots, responses, types={'plain.csv': ('', '')})
    with pytest.raises(ValueError, match='1 named responses without a type:\nplots plain.csv$'):
        plots.measure()
    assert read_rows(plots.registry / 'flat.csv') == []
