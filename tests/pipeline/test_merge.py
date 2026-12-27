"""The merge script at its file seams: shard in, canonical CSVs and refusals out (#17)."""

import hashlib
import subprocess
import sys
from pathlib import Path
from typing import get_args

import pandas as pd
import pytest
import yaml
from mixedbench.datasets import Loader
from mixedbench.registry.row import read_csv, write_csv
from mixedbench.suite.members import Tier
from pipeline import copies
from pipeline.merge import Merger, ShardRefused
from pipeline.schema import TIERS

from .conftest import (
    FIXTURES,
    ROOT,
    WRITTEN,
    empty_registry,
    read_rows,
    run_measure,
    scratch_merger,
    serve_plots,
)


def test_passing_registry_shard_merges_with_tier_and_reader_filled_in(merger):
    """The whole contract on one good shard: two documented models of the herds table land in
    registry.csv with the script columns the agent never types."""
    merger.merge(FIXTURES / 'registry_herds.csv')
    rows = read_rows(merger.registry / 'registry.csv')
    assert [(r['source'], r['object'], r['model_index']) for r in rows] == [
        ('herds', 'herds.csv', '1'),
        ('herds', 'herds.csv', '2'),
    ]
    assert {r['tier'] for r in rows} == {'D'}
    assert {r['reader'] for r in rows} == {'pandas'}
    assert rows[0]['sources'] == 'herds:herds.csv'
    assert rows[1]['formula'] == 'cbind(cases, trials - cases) ~ breed + (1 | herd)'
    assert {r['license'] for r in rows} == {'CC0-1.0'}  # sources.yaml: `CC0 1.0 Universal`
    columns = list(rows[0])
    assert columns[columns.index('trials') + 1] == 'family'
    assert columns[columns.index('formula') + 1] == 'documented_prior'
    assert columns[columns.index('reader') + 1] == 'license'


def test_select_takes_the_tiers_the_merge_fills_in():
    """The merge parses a shard's rows before it fills their tier, so `Row` refuses no tier
    and `suite.select` names the tiers apart from the frame."""
    assert get_args(Tier) == TIERS


def write_shard(path: Path, rows: list[dict]) -> Path:
    write_csv(pd.DataFrame(rows), path)
    return path


RENAMED_TYPES = 'area=categorical;farm=categorical;type=categorical;diet=categorical'
# a wide table, repeated measures as columns, and the row of its long form: its response, its
# grouping factor and the occasion are columns of the long form alone
BDI = 'subject,treatment,bdi.pre,bdi.2m,bdi.4m,wt2,wt4\ns1,TAU,29,2,,60,61\ns2,BtheB,32,16,24,70,72\ns3,TAU,25,20,19,80,79\n'
STACK = 'varying=bdi:bdi.2m<bdi.4m;varying=wt:wt2<wt4;times=time:2<4;idvar=subject'
BDI_ROW = {
    'source': 'plots', 'object': 'bdi.csv', 'model_index': '1', 'response': 'bdi',
    'response_type': 'continuous', 'trials': '', 'family': '', 'grouping_factors': 'subject',
    'covariates': 'time;treatment', 'interactions': '', 'random_slopes': '',
    'ignore': 'bdi.pre;wt', 'types': 'subject=categorical;treatment=categorical',
    'stack': STACK, 'missing': '', 'formula': 'bdi ~ time + treatment + (1 | subject)',
    'documented_prior': '',
    'published_model': 'yes', 'domain': 'biomedicine', 'confidence': 'high', 'verified': 'hand',
    'notes': 'reshaped as the vignette does',
}  # fmt: skip
# a table that writes `?` where a score is missing, and its row, which declares the code
SCORES = 'student,test,score\na,1,55\na,2,?\nb,1,70\nb,2,58\nc,1,61\nc,2,64\n'
SCORES_ROW = BDI_ROW | {
    'object': 'scores.csv', 'response': 'score', 'grouping_factors': 'student',
    'covariates': 'test', 'ignore': '', 'types': 'student=categorical;score=continuous',
    'stack': '', 'missing': 'score=?', 'formula': 'score ~ test + (1 | student)',
    'notes': 'the codebook names ? as not recorded',
}  # fmt: skip


def wide_merger(tmp_path: Path) -> Merger:
    """The scratch merger with one more url source, `plots` (Tier O), serving the wide table
    and the table with a missing code."""
    merger = scratch_merger(tmp_path)
    entry, fetch = serve_plots({'bdi.csv': BDI, 'scores.csv': SCORES})
    sources = yaml.safe_load((merger.registry / 'sources.yaml').read_text())
    sources['tiers']['O'] = {'plots': entry}
    (merger.registry / 'sources.yaml').write_text(yaml.safe_dump(sources, sort_keys=False))
    return Merger(merger.registry, loader=Loader(merger.registry / 'cache', fetch=fetch))  # fmt: skip


def test_a_stacked_row_is_checked_on_its_long_form_and_merges_with_its_stack(tmp_path):
    """A wide table's row names the long form's columns (ADR 0007): the response `bdi`, the
    unit `subject` and the occasion `time` exist only once the stack is applied, and the row
    lands with its stack cell as written."""
    merger = wide_merger(tmp_path)
    merger.merge(write_shard(merger.registry / 'shards' / 'registry_bdi.csv', [BDI_ROW]))
    [merged] = read_rows(merger.registry / 'registry.csv')
    assert (merged['object'], merged['stack']) == ('bdi.csv', STACK)


@pytest.mark.parametrize(
    'stack, problem',
    [
        ('varying=bdi:bdi.2m<bdi.6m;times=time:2<4;idvar=subject', 'no such column: bdi.6m'),
        (
            'varying=bdi:bdi.2m<bdi.4m;times=treatment:2<4;idvar=subject',
            'treatment is a column of the table',
        ),  # fmt: skip
        (
            'varying=treatment:bdi.2m<bdi.4m;times=time:2<4;idvar=subject',
            'treatment is a column outside the stack',
        ),  # fmt: skip
        (
            'varying=bdi:bdi.2m<bdi.4m;times=time:2<4;idvar=treatment',
            'treatment repeats a value',
        ),  # fmt: skip
    ],
)
def test_a_stack_the_wide_table_contradicts_is_refused(tmp_path, stack, problem):
    """The stack's own names are checked on the wide table before any other name is checked
    on the long form: a measure's column must exist, the occasion column must not, and a
    measure must not be named as a column outside the stack, since the stack would write it
    twice. An existing unit column names each wide row once, as R's `reshape` requires."""
    merger = wide_merger(tmp_path)
    shard = write_shard(
        merger.registry / 'shards' / 'registry_bad.csv', [BDI_ROW | {'stack': stack}]
    )
    problems = refusal(merger, shard)
    assert problems[['line', 'column', 'problem']].values.tolist() == [[2, 'stack', problem]]


def test_rows_of_one_object_that_disagree_on_the_stack_are_refused(tmp_path):
    """A table has one long form: every model row of an object, in the shard and already
    merged, carries the same stack."""
    merger = wide_merger(tmp_path)
    other = STACK.replace('idvar=subject', 'idvar=person')
    second = BDI_ROW | {'model_index': '2', 'stack': other}
    shard = write_shard(merger.registry / 'shards' / 'registry_two.csv', [BDI_ROW, second])
    problems = refusal(merger, shard)
    assert problems[['line', 'column', 'problem']].values.tolist() == [
        [2, 'stack', 'the rows of the object disagree'],
        [3, 'stack', 'the rows of the object disagree'],
    ]
    merger.merge(write_shard(merger.registry / 'shards' / 'registry_one.csv', [BDI_ROW]))
    problems = refusal(merger, write_shard(merger.registry / 'shards' / 'registry_second.csv', [second]))  # fmt: skip
    assert problems[['line', 'column', 'problem']].values.tolist() == [[2, 'stack', 'the rows of the object disagree']]  # fmt: skip


def test_a_row_is_checked_on_its_table_without_the_missing_codes_and_merges_with_them(tmp_path):
    """A row declares the values its table writes for a missing one (#210): the scores load
    as numbers only once `?` reads as missing, so the response is checked on that table, and
    the row lands with its cell as written."""
    merger = wide_merger(tmp_path)
    merger.merge(write_shard(merger.registry / 'shards' / 'registry_scores.csv', [SCORES_ROW]))
    [merged] = read_rows(merger.registry / 'registry.csv')
    assert (merged['object'], merged['missing']) == ('scores.csv', 'score=?')


@pytest.mark.parametrize(
    'missing, problem',
    [
        ('score=?;scor=?', 'no such column: scor'),
        ('score=?;test=9', 'no value of test equals 9'),
    ],
)
def test_a_missing_code_the_table_contradicts_is_refused(tmp_path, missing, problem):
    """A code names a column of the table and a value the column holds: one that equals no
    value is a typo, or a code the pinned file does not write."""
    merger = wide_merger(tmp_path)
    row = SCORES_ROW | {'missing': missing}
    shard = write_shard(merger.registry / 'shards' / 'registry_bad.csv', [row])
    problems = refusal(merger, shard)
    assert problems[['line', 'column', 'problem']].values.tolist() == [[2, 'missing', problem]]


def test_a_cran_sources_license_is_read_from_its_description(merger):
    """CRAN entries of sources.yaml carry no `license:` key: the merge reads the package's own
    DESCRIPTION through the loader and normalizes it (ADR 0003)."""
    rows = read_rows(FIXTURES / 'registry_herds.csv')
    rows[0] |= {'source': 'pens', 'object': 'herds'}
    merger.merge(write_shard(merger.registry / 'shards' / 'registry_pens.csv', rows[:1]))
    merged = read_rows(merger.registry / 'registry.csv')
    assert [(r['source'], r['license']) for r in merged] == [('pens', 'GPL-2.0-or-later')]


def refusal(merger: Merger, shard: Path) -> pd.DataFrame:
    with pytest.raises(ShardRefused) as info:
        merger.merge(shard)
    return info.value.problems


@pytest.mark.parametrize(
    'edit, column, problem',
    [
        ({'domain': 'farming'}, 'domain', 'not allowed'),
        ({'covariates': 'breed;fed'}, 'covariates', 'no such column: fed'),
        ({'grouping_factors': 'region:bred'}, 'grouping_factors', 'no such column: bred'),
        ({'types': 'breed=factor'}, 'types', 'not a column type: factor'),
        ({'response': 'cases', 'response_type': 'binomial'}, 'trials', 'binomial names its trials'),
        ({'response_type': 'count'}, 'response_type', 'weight is not integer-valued'),
        (
            {'response': 'sick', 'response_type': 'ordinal'},
            'response_type',
            'sick has fewer than 3 levels',
        ),  # fmt: skip
        ({'model_index': '4'}, 'model_index', 'at most 3 models per object'),
        ({'covariates': 'breed;herd'}, 'grouping_factors', 'herd is also a covariate'),
        ({'family': 'poisson'}, 'family', 'not a family: poisson'),  # the rule is the empty cell
        ({'verified': 'yes'}, 'verified', 'not a verification: yes'),
        ({'verified': ''}, 'verified', 'not a verification: '),
        ({'random_slopes': 'breed'}, 'random_slopes', 'not a slope term: breed'),
        ({'random_slopes': 'weight|herd'}, 'random_slopes', 'weight is not a covariate'),
        ({'random_slopes': 'breed||farm'}, 'random_slopes', 'farm is not a grouping factor'),
        ({'interactions': 'breed:parity'}, 'interactions', 'parity is not a covariate'),
        (
            {'documented_prior': 'sd ~ student_t(3, 0, 2.5)', 'published_model': 'no'},
            'documented_prior',
            'only on a published model',
        ),
    ],
)
def test_a_reading_the_table_contradicts_is_refused_with_the_row_named(
    merger, edit, column, problem
):
    """Reading errors are caught mechanically: the shard is refused, the line and key of the
    offending row are printed, and nothing is written."""
    rows = read_rows(FIXTURES / 'registry_herds.csv')
    rows[0] |= edit
    shard = write_shard(merger.registry / 'shards' / 'registry_bad.csv', rows)
    problems = refusal(merger, shard)
    assert list(problems['line']) == [2]
    assert problems.iloc[0]['key'].startswith('herds herds.csv')
    assert list(problems['column']) == [column]
    assert problems.iloc[0]['problem'] == problem
    assert read_rows(merger.registry / 'registry.csv') == []


def test_slope_terms_on_a_covariate_over_a_grouping_factor_merge(merger):
    """The gate refuses only what ADR 0001 forbids: a correlated and an uncorrelated slope on
    the row's own covariates and factors pass and land as written."""
    rows = read_rows(FIXTURES / 'registry_herds.csv')
    rows[0] |= {'random_slopes': 'breed|herd;feed||region'}
    merger.merge(write_shard(merger.registry / 'shards' / 'registry_slopes.csv', rows))
    merged = read_rows(merger.registry / 'registry.csv')
    assert [r['random_slopes'] for r in merged] == ['breed|herd;feed||region', '']


def test_a_shard_with_another_header_is_refused_naming_each_column(merger):
    """An agent's misspelt column is reported like any other problem, on the header's line 1,
    before any check reads the misspelt column."""
    rows = read_rows(FIXTURES / 'registry_herds.csv')
    for row in rows:
        row['domains'] = row.pop('domain')
    problems = refusal(merger, write_shard(merger.registry / 'shards' / 'registry_typo.csv', rows))
    assert problems[['line', 'column', 'problem']].values.tolist() == [
        [1, 'domain', 'missing'],
        [1, 'domains', 'unknown'],
    ]


def with_license_key(merger: Merger, label: str, license: str | None) -> Merger:
    """The scratch merger over a sources.yaml whose `label` has another `license:` key, or none."""
    path = merger.registry / 'sources.yaml'
    sources = yaml.safe_load(path.read_text())
    entries = {label: entry for tier in sources['tiers'].values() for label, entry in tier.items()}
    entries[label].pop('license', None)
    if license is not None:
        entries[label]['license'] = license
    path.write_text(yaml.safe_dump(sources, sort_keys=False))
    return Merger(merger.registry, loader=merger.loader)


@pytest.mark.parametrize(
    'license, problem',
    [
        ('Creative Commons Zero', 'not in the license lookup'),
        (None, 'no license: key in sources.yaml'),  # an absent key means nobody has looked
    ],
)
def test_a_license_the_lookup_cannot_classify_refuses_the_merge(merger, license, problem):
    """A new spelling is classified on sight, never silently made `other`: the merge names the
    source and the string and writes nothing."""
    merger = with_license_key(merger, 'herds', license)
    problems = refusal(merger, FIXTURES / 'registry_herds.csv')
    assert list(problems['key']) == ['herds']
    assert list(problems['value']) == [license or '']
    assert list(problems['problem']) == [problem]
    assert read_rows(merger.registry / 'registry.csv') == []


def test_a_one_level_grouping_factor_is_refused(merger):
    """A grouping factor needs at least two levels and one level with two or more rows; a
    constant column has one level, `id` has fourteen singleton levels."""
    rows = read_rows(FIXTURES / 'registry_herds.csv')
    rows[0]['grouping_factors'] = 'id'
    rows[1]['grouping_factors'] = 'herd;feed'  # feed has three levels; herd is fine
    shard = write_shard(merger.registry / 'shards' / 'registry_levels.csv', rows)
    problems = refusal(merger, shard)
    assert list(problems['problem']) == ['id has no level with two rows']


def test_excluded_shard_merges_with_its_tier_and_rivals_the_registry(merger):
    """An object is in the registry or in the exclusions, never both: the merge refuses the
    shard that would put it in the second file, naming the row."""
    merger.merge(FIXTURES / 'excluded_cattle.csv')
    rows = read_rows(merger.registry / 'excluded.csv')
    assert [(r['source'], r['object'], r['tier']) for r in rows] == [('cattle', 'cattle.csv', 'R')]
    merger.merge(FIXTURES / 'registry_herds.csv')
    both = read_rows(FIXTURES / 'excluded_cattle.csv')
    both[0] |= {'source': 'herds', 'object': 'herds.csv'}
    problems = refusal(merger, write_shard(merger.registry / 'shards' / 'excluded_both.csv', both))
    assert list(problems['key']) == ['herds herds.csv']
    assert problems.iloc[0]['problem'] == 'also in registry.csv'
    rows = read_rows(FIXTURES / 'registry_herds.csv')
    rows[0] |= {'source': 'cattle', 'object': 'cattle.csv', 'types': RENAMED_TYPES, 'response': 'kg', 'grouping_factors': 'area;farm', 'covariates': 'type;diet', 'ignore': 'row'}  # fmt: skip
    problems = refusal(
        merger, write_shard(merger.registry / 'shards' / 'registry_both.csv', rows[:1])
    )
    assert list(problems['key']) == ['cattle cattle.csv 1']
    assert problems.iloc[0]['problem'] == 'also in excluded.csv'


def test_merging_the_same_shard_twice_changes_nothing(merger):
    merger.merge(FIXTURES / 'registry_herds.csv')
    merger.merge(FIXTURES / 'excluded_cattle.csv')
    before = {p.name: p.read_bytes() for p in merger.registry.glob('*.csv')}
    merger.merge(FIXTURES / 'registry_herds.csv')
    assert merger.replaced == 2
    merger.merge(FIXTURES / 'excluded_cattle.csv')
    after = {p.name: p.read_bytes() for p in merger.registry.glob('*.csv')}
    assert after == before


def test_a_replaced_row_keeps_its_place(merger, tmp_path):
    """A shard re-merging a row replaces it where it stands, so a correction shows in the
    registry's diff as that row alone and the registry order a seeded draw reads holds."""
    merger.merge(FIXTURES / 'registry_herds.csv')
    first = read_rows(FIXTURES / 'registry_herds.csv')[0]
    shard = write_shard(tmp_path / 'registry_herds_note.csv', [first | {'notes': 're-read'}])
    merger.merge(shard)
    rows = read_rows(merger.registry / 'registry.csv')
    assert [(r['model_index'], r['notes']) for r in rows][0] == ('1', 're-read')
    assert [r['model_index'] for r in rows] == ['1', '2']


def test_an_empty_shard_migrates_a_registry_of_the_old_shape(merger):
    """The one-time migration of #7 is a merge of a shard with the new header and no rows: the
    old rows gain `family` and `documented_prior` empty and `license` filled, in the new column
    order; merging it again changes nothing."""
    merger.merge(FIXTURES / 'registry_herds.csv')
    path = merger.registry / 'registry.csv'
    current = read_csv(path)
    old = current.drop(columns=['family', 'documented_prior', 'license'])
    write_csv(old, path)
    header = ','.join(read_rows(FIXTURES / 'registry_herds.csv')[0])
    shard = merger.registry / 'shards' / 'registry_schema.csv'
    shard.write_text(header + '\n')
    merger.merge(shard)
    migrated = path.read_bytes()
    assert read_csv(path).equals(current)
    merger.merge(shard)
    assert path.read_bytes() == migrated


def test_equal_row_count_and_column_cardinalities_flag_a_duplicate_candidate(merger):
    """The same table under two namings is flagged, not merged: an agent must confirm. The pair
    is written earliest tier first and the registry keeps both until then."""
    merger.merge(FIXTURES / 'registry_herds.csv')
    assert not (merger.registry / 'duplicates.csv').exists()
    merger.merge(FIXTURES / 'registry_cattle.csv')
    flagged = read_rows(merger.registry / 'duplicates.csv')
    assert [(r['source_a'], r['object_a'], r['source_b'], r['object_b'], r['verdict']) for r in flagged] == [
        ('cattle', 'cattle.csv', 'herds', 'herds.csv', 'flagged')
    ]  # fmt: skip
    assert len(read_rows(merger.registry / 'registry.csv')) == 3
    # a `different` verdict keeps both rows and the pair is not flagged again
    verdict = {'source_a': 'herds', 'object_a': 'herds.csv', 'source_b': 'cattle', 'object_b': 'cattle.csv', 'verdict': 'different', 'notes': 'other herds'}  # fmt: skip
    merger.merge(write_shard(merger.registry / 'shards' / 'duplicates_check.csv', [verdict]))
    merger.merge(FIXTURES / 'registry_cattle.csv')
    rows = read_rows(merger.registry / 'duplicates.csv')
    assert [(r['source_a'], r['verdict']) for r in rows] == [('cattle', 'different')]
    assert len(read_rows(merger.registry / 'registry.csv')) == 3


def test_a_merger_profiles_each_registry_object_once_across_its_merges(merger, monkeypatch):
    """A run of several merges profiles each table once, since a large table's profile takes
    minutes (kaggle_safecast's half an hour), and a pinned table never changes."""
    profiled = []

    def counting_profile(table):
        profiled.append(table.shape)
        return profile_table(table)

    profile_table = copies.profile_table
    monkeypatch.setattr(copies, 'profile_table', counting_profile)
    merger.merge(FIXTURES / 'registry_herds.csv')
    merger.merge(FIXTURES / 'registry_cattle.csv')
    merger.merge(FIXTURES / 'registry_herds.csv')
    assert len(profiled) == 2


def test_a_confirmed_duplicate_collapses_into_the_earliest_tier_row_listing_both_sources(merger):
    """Duplicates must not weight the quantiles: the confirmed pair becomes one object, Tier R
    before Tier D, and re-merging the folded shard cannot resurrect it."""
    merger.merge(FIXTURES / 'registry_herds.csv')
    merger.merge(FIXTURES / 'registry_cattle.csv')
    verdict = {'source_a': 'cattle', 'object_a': 'cattle.csv', 'source_b': 'herds', 'object_b': 'herds.csv', 'verdict': 'same', 'notes': 'herds is the deposit cattle was built from'}  # fmt: skip
    merger.merge(write_shard(merger.registry / 'shards' / 'duplicates_check.csv', [verdict]))
    rows = read_rows(merger.registry / 'registry.csv')
    assert [(r['source'], r['model_index'], r['tier']) for r in rows] == [('cattle', '1', 'R')]
    assert rows[0]['sources'] == 'cattle:cattle.csv;herds:herds.csv'
    merger.merge(FIXTURES / 'registry_herds.csv')
    merger.merge(FIXTURES / 'registry_cattle.csv')  # a merge with the folded row absent
    rows = read_rows(merger.registry / 'registry.csv')
    assert [r['source'] for r in rows] == ['cattle']
    assert rows[0]['sources'] == 'cattle:cattle.csv;herds:herds.csv'
    assert len(read_rows(merger.registry / 'duplicates.csv')) == 1


def test_a_dropped_shard_moves_an_object_from_the_exclusions_to_the_registry(merger):
    """The rival rule leaves no way to re-file a misjudged object; a dropped shard empties
    both files of it, the re-filing shard then empties dropped.csv again. An object in neither
    file cannot be dropped."""
    merger.merge(FIXTURES / 'excluded_cattle.csv')
    drop = {'source': 'cattle', 'object': 'cattle.csv', 'reason': 'farms are the grouping'}
    merger.merge(write_shard(merger.registry / 'shards' / 'dropped_cattle.csv', [drop]))
    assert read_rows(merger.registry / 'excluded.csv') == []
    assert [(r['object'], r['tier']) for r in read_rows(merger.registry / 'dropped.csv')] == [
        ('cattle.csv', 'R')
    ]
    merger.merge(FIXTURES / 'registry_cattle.csv')
    assert [r['source'] for r in read_rows(merger.registry / 'registry.csv')] == ['cattle']
    assert read_rows(merger.registry / 'dropped.csv') == []
    stray = {'source': 'herds', 'object': 'herds.csv', 'reason': 'never filed'}
    problems = refusal(
        merger, write_shard(merger.registry / 'shards' / 'dropped_stray.csv', [stray])
    )
    assert list(problems['problem']) == ['not in registry.csv or excluded.csv']


def test_a_dropped_object_the_loader_no_longer_enumerates_leaves_every_file(merger):
    """A re-pull can stop enumerating an excluded object (base R's beaver1 once beavers.R
    reads as one object, #14); nothing can re-file it, so dropping it deletes its key."""
    gone = {'source': 'cattle', 'object': 'cattle.old', 'reason': 'no grouping structure', 'detail': ''}  # fmt: skip
    merger.merge(write_shard(merger.registry / 'shards' / 'excluded_gone.csv', [gone]))
    drop = {'source': 'cattle', 'object': 'cattle.old', 'reason': 'no longer enumerated'}
    merger.merge(write_shard(merger.registry / 'shards' / 'dropped_gone.csv', [drop]))
    assert read_rows(merger.registry / 'excluded.csv') == []
    assert read_rows(merger.registry / 'dropped.csv') == []


def test_the_merge_script_merges_several_shards_in_turn(merger):
    """One run merges several shards, so the duplicate flag profiles each registry object once
    per run, not once per shard (safecast alone takes 30 minutes). It loads from the cache the
    merges before it filled, so the run is offline."""
    shards = [FIXTURES / 'registry_herds.csv', FIXTURES / 'registry_cattle.csv']
    for shard in shards:
        merger.merge(shard)
    names = ('registry.csv', 'manifest.csv')
    merged = {name: (merger.registry / name).read_bytes() for name in names}
    empty_registry(merger.registry)

    subprocess.run(
        [sys.executable, '-m', 'pipeline.merge', *shards, '--registry', merger.registry],
        cwd=ROOT,
        check=True,
    )

    assert {name: (merger.registry / name).read_bytes() for name in names} == merged


def test_a_composite_grouping_factor_merges_and_gets_its_own_dimension_row(merger):
    """`region:breed` is no column of the table; the merge checks its parts, builds the
    combination and measures it like any factor (the pilot's split-plot whole plots, #20)."""
    rows = read_rows(FIXTURES / 'registry_herds.csv')
    rows[0]['grouping_factors'] = 'region;region:breed'
    merger.merge(write_shard(merger.registry / 'shards' / 'registry_pairs.csv', rows[:1]))
    run_measure(merger)
    dimensions = read_rows(merger.registry / 'dimensions.csv')
    assert [(r['factor'], r['n_groups'], r['relation']) for r in dimensions] == [
        ('region', '3', 'nested'),
        ('region:breed', '12', 'nested'),
    ]


def test_a_merge_leaves_the_files_the_other_steps_write(merger):
    """The fits, the measurement and the flat sample each run as a step of their own, the
    measurement for hours on the largest tables, so a merge rewrites none of their files, and a
    shard merged during the flat sample's second reading neither reruns it nor fails."""
    for name in ('fits.csv', 'flat.csv', 'flat_columns.csv'):
        (merger.registry / name).write_bytes((FIXTURES / name).read_bytes())
    merger.merge(FIXTURES / 'registry_herds.csv')
    run_measure(merger)
    names = ('fits.csv', 'flat.csv', 'flat_columns.csv', *WRITTEN)
    written = {name: (merger.registry / name).read_bytes() for name in names}
    merger.merge(FIXTURES / 'registry_cattle.csv')
    assert {name: (merger.registry / name).read_bytes() for name in names} == written


def test_every_merge_names_each_registry_objects_file_in_the_manifest(merger):
    """The lean fetch (#4) loads an object from the file the manifest names, checked against
    its sha256: one row per registry object, however many models it has, taken from the
    whole source in the cache."""
    merger.merge(FIXTURES / 'registry_herds.csv')
    herds = (FIXTURES / 'herds.csv').read_text().encode()  # as conftest zips it
    sha256 = hashlib.sha256(herds).hexdigest()
    rows = read_rows(merger.registry / 'manifest.csv')
    assert rows == [
        {'source': 'herds', 'object': 'herds.csv', 'file': 'herds.csv', 'sha256': sha256, 'size': str(len(herds))}
    ]  # fmt: skip
    merger.merge(FIXTURES / 'registry_cattle.csv')
    objects = [r['object'] for r in read_rows(merger.registry / 'manifest.csv')]
    assert objects == ['herds.csv', 'cattle.csv']


VERDICT = {'source': 'cattle', 'object': 'cattle.csv', 'verdict': 'wide', 'evidence': 'calvings as columns'}  # fmt: skip


def test_a_verdict_shard_merges_with_its_tier_filled_in(merger):
    """A verdict decides its flat table and moves the object out of no file."""
    merger.merge(FIXTURES / 'excluded_cattle.csv')
    merger.merge(write_shard(merger.registry / 'shards' / 'flat_second.csv', [VERDICT]))
    assert read_rows(merger.registry / 'flat_verdicts.csv') == [VERDICT | {'tier': 'R'}]
    assert [r['object'] for r in read_rows(merger.registry / 'excluded.csv')] == ['cattle.csv']


@pytest.mark.parametrize(
    'edit, column, problem',
    [
        ({'verdict': 'grouped'}, 'verdict', 'not allowed'),
        ({'evidence': ''}, 'evidence', 'required'),
        ({'object': 'cattle.old'}, 'object', 'not in registry.csv or excluded.csv'),
    ],
    ids=['a-verdict-outside-the-glossary', 'no-evidence', 'an-object-never-filed'],
)
def test_a_verdict_outside_the_vocabulary_or_on_an_unknown_object_is_refused_naming_the_row(
    merger, edit, column, problem
):
    """Checked as a dropped shard is: the glossary's three verdicts, a line of evidence each,
    and an object registry.csv or excluded.csv holds."""
    merger.merge(FIXTURES / 'excluded_cattle.csv')
    verdict = VERDICT | edit
    problems = refusal(merger, write_shard(merger.registry / 'shards' / 'flat_bad.csv', [verdict]))
    assert problems[['line', 'key', 'column', 'problem']].values.tolist() == [
        [2, f'cattle {verdict["object"]}', column, problem]
    ]
    assert read_rows(merger.registry / 'flat_verdicts.csv') == []


RESPONSE = {'source': 'cattle', 'object': 'cattle.csv', 'response': 'kg', 'evidence': 'lm(kg ~ diet + calving) in its help page', 'response_type': 'continuous', 'trials': ''}  # fmt: skip


@pytest.mark.parametrize(
    'reading',
    [
        {},
        {'response': 'positives', 'response_type': 'binomial', 'trials': 'tested'},
        {'response': 'none', 'response_type': ''},
    ],
    ids=['a-continuous-response', 'a-binomial-one-with-its-trials', 'none-without-a-type'],
)
def test_a_response_shard_merges_with_its_tier_filled_in(merger, reading):
    """`none` is a reading too, for a table no documented model fits."""
    merger.merge(FIXTURES / 'excluded_cattle.csv')
    reading = RESPONSE | reading
    merger.merge(write_shard(merger.registry / 'shards' / 'response_first.csv', [reading]))
    assert read_rows(merger.registry / 'flat_responses.csv') == [reading | {'tier': 'R'}]


@pytest.mark.parametrize(
    'edit, column, problem',
    [
        ({'response': ''}, 'response', 'required'),
        ({'evidence': ''}, 'evidence', 'required'),
        ({'object': 'cattle.old'}, 'object', 'not in registry.csv or excluded.csv'),
        ({'response': 'weight'}, 'response', 'not a column of the table'),
        ({'response_type': ''}, 'response_type', 'required'),
        ({'response_type': 'gaussian'}, 'response_type', 'not allowed'),
        ({'response_type': 'count'}, 'response_type', 'kg is not integer-valued'),
        (
            {'response': 'positives', 'response_type': 'binomial'},
            'trials',
            'binomial names its trials',
        ),  # fmt: skip
    ],
    ids=[
        'no-response',
        'no-evidence',
        'an-object-never-filed',
        'no-column-of-the-table',
        'a-named-response-without-its-type',
        'a-type-outside-the-vocabulary',
        'a-type-its-column-contradicts',
        'a-binomial-response-without-its-trials',
    ],  # fmt: skip
)
def test_a_response_the_table_or_its_type_contradicts_is_refused(merger, edit, column, problem):
    """A response is a column of the loaded table or `none`, read with a line of evidence on an
    object registry.csv or excluded.csv holds. A named response carries its type, checked against its column as
    a registry row's is."""
    merger.merge(FIXTURES / 'excluded_cattle.csv')
    reading = RESPONSE | edit
    problems = refusal(
        merger, write_shard(merger.registry / 'shards' / 'response_bad.csv', [reading])
    )
    assert problems[['line', 'key', 'column', 'problem']].values.tolist() == [
        [2, f'cattle {reading["object"]}', column, problem]
    ]
    assert read_rows(merger.registry / 'flat_responses.csv') == []


TYPES = {'source': 'cattle', 'object': 'cattle.csv', 'column': 'positives', 'type': 'count', 'missing': '', 'zero': '', 'evidence': "the help page: 'positives, the number of positive tests'"}  # fmt: skip


@pytest.mark.parametrize(
    'declared',
    [
        {},
        {'column': 'calving', 'type': 'ordered'},
        {'column': 'calving', 'type': 'ordered', 'missing': '4'},
        {'zero': '4'},
    ],
    ids=[
        'a-count',
        'an-ordered-scale',
        'an-ordered-scale-with-a-missing-code',
        'a-count-with-a-zero-code',
    ],
)
def test_a_types_shard_merges_with_its_tier_filled_in(merger, declared):
    merger.merge(FIXTURES / 'excluded_cattle.csv')
    declared = TYPES | declared
    merger.merge(write_shard(merger.registry / 'shards' / 'types_first.csv', [declared]))
    assert read_rows(merger.registry / 'flat_types.csv') == [declared | {'tier': 'R'}]


@pytest.mark.parametrize(
    'edit, column, problem',
    [
        ({'column': ''}, 'column', 'required'),
        ({'evidence': ''}, 'evidence', 'required'),
        ({'type': 'rating'}, 'type', 'not allowed'),
        ({'object': 'cattle.old'}, 'object', 'not in registry.csv or excluded.csv'),
        ({'column': 'weight'}, 'column', 'not a column of the table'),
        ({'missing': '99'}, 'missing', 'no value of positives equals 99'),
        ({'column': 'kg'}, 'type', 'kg is not integer-valued'),
        ({'column': 'kg', 'type': 'ordered'}, 'type', 'kg is not integer-valued'),
        ({'column': 'row', 'type': 'ordered'}, 'type', 'row has more than 10 levels'),
        ({'zero': '99'}, 'zero', 'no value of positives equals 99'),
        ({'column': 'calving', 'type': 'ordered', 'zero': '1'}, 'zero', 'only on a count'),
    ],
    ids=[
        'no-column',
        'no-evidence',
        'a-type-outside-the-vocabulary',
        'an-object-never-filed',
        'no-column-of-the-table',
        'a-code-no-value-equals',
        'a-count-of-fractions',
        'an-ordered-scale-of-fractions',
        'an-ordered-scale-of-eleven-levels-or-more',
        'a-zero-code-no-value-equals',
        'a-zero-code-of-an-ordered-scale',
    ],
)
def test_a_declared_type_the_table_contradicts_is_refused(merger, edit, column, problem):
    """A declared column is a column of whole numbers of a filed table once its missing codes
    read as missing, each code a value it holds. A count is never below 0, and an ordered scale
    has at most ten levels, though its codes may leave it two, as a response's three-level
    minimum would not. Only a count writes a code for zero, a value it holds."""
    merger.merge(FIXTURES / 'excluded_cattle.csv')
    declared = TYPES | edit
    problems = refusal(merger, write_shard(merger.registry / 'shards' / 'types_bad.csv', [declared]))  # fmt: skip
    assert problems[['line', 'column', 'problem']].values.tolist() == [[2, column, problem]]
    assert read_rows(merger.registry / 'flat_types.csv') == []


DECLARED = {'source': 'herds', 'object': 'herds.csv', 'column': 'cases', 'type': 'count', 'missing': '', 'zero': '', 'evidence': "the codebook: 'cases, the number of sick calves'"}  # fmt: skip


def test_a_declared_shard_merges_into_types_with_its_tier_filled_in(merger):
    """The registry's declared types merge into a file of their own, apart from flat_types.csv."""
    merger.merge(FIXTURES / 'registry_herds.csv')
    merger.merge(write_shard(merger.registry / 'shards' / 'declared_1.csv', [DECLARED]))
    assert read_rows(merger.registry / 'types.csv') == [DECLARED | {'tier': 'D'}]
    assert read_rows(merger.registry / 'flat_types.csv') == []


def test_a_declared_column_of_a_stacked_table_is_checked_on_its_long_form(tmp_path):
    """A registry table's columns are those its registry row loads: the occasion `time` exists
    only once the row's stack is applied."""
    merger = wide_merger(tmp_path)
    merger.merge(write_shard(merger.registry / 'shards' / 'registry_bdi.csv', [BDI_ROW]))
    occasion = DECLARED | {'source': 'plots', 'object': 'bdi.csv', 'column': 'time', 'type': 'ordered'}  # fmt: skip
    merger.merge(write_shard(merger.registry / 'shards' / 'declared_1.csv', [occasion]))
    assert read_rows(merger.registry / 'types.csv') == [occasion | {'tier': 'O'}]


def test_a_declared_column_its_registry_row_types_is_checked_as_the_numbers_it_stores(merger):
    """A row may type a column of whole numbers as a category for its model, as the herds row
    types `parity` ordered, and the declaration still reads the numbers."""
    merger.merge(FIXTURES / 'registry_herds.csv')
    parity = DECLARED | {'column': 'parity', 'type': 'ordered'}
    merger.merge(write_shard(merger.registry / 'shards' / 'declared_1.csv', [parity]))
    assert read_rows(merger.registry / 'types.csv') == [parity | {'tier': 'D'}]


def test_a_declared_column_of_a_table_outside_the_registry_is_refused(merger):
    """An excluded table has no registry row to load it, so its types are the flat sample's."""
    merger.merge(FIXTURES / 'registry_herds.csv')
    merger.merge(FIXTURES / 'excluded_cattle.csv')
    excluded = DECLARED | {'source': 'cattle', 'object': 'cattle.csv', 'column': 'positives'}
    problems = refusal(merger, write_shard(merger.registry / 'shards' / 'declared_1.csv', [excluded]))  # fmt: skip
    assert problems[['line', 'column', 'problem']].values.tolist() == [[2, 'object', 'not in registry.csv']]  # fmt: skip


def test_a_merge_that_changes_no_registry_row_leaves_the_manifest(merger):
    """An exclusion, a verdict or a response changes no registry row, so its merge skips the
    manifest, which reads every registry object's file."""
    merger.merge(FIXTURES / 'registry_herds.csv')
    manifest = merger.registry / 'manifest.csv'
    written = manifest.stat().st_mtime_ns
    merger.merge(FIXTURES / 'excluded_cattle.csv')
    merger.merge(write_shard(merger.registry / 'shards' / 'flat_second.csv', [VERDICT]))
    merger.merge(write_shard(merger.registry / 'shards' / 'response_first.csv', [RESPONSE]))
    assert manifest.stat().st_mtime_ns == written
