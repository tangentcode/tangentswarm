"""tangentswarm #167: the one PR body template and its 7b check. No network."""
import pytest

from tangentswarm import brief, flow, gatechecks, launcher, launches, prbody as P, questioncard as qc


def filled(n=5, steps='1. Open /play.\n2. Press Record: it fails.\n3. Pull this branch and press Record: it works.'):
    return (P.template(n)
            .replace(f'<!-- {P.HINTS[P.BEFORE]} -->', 'Record failed.')
            .replace(f'<!-- {P.HINTS[P.AFTER]} -->', 'Record works.')
            .replace(f'<!-- {P.HINTS[P.STEPS]} -->', steps))


def test_the_template_has_the_exact_headings_in_order():
    t = P.template(42)
    assert t.startswith('Fixes #42\n')
    assert P.HEADINGS == ('## Before', '## After', '## Steps to reproduce')
    assert [t.index(h) for h in P.HEADINGS] == sorted(t.index(h) for h in P.HEADINGS)
    assert t.isascii() and P.RULE.isascii() and '\n' not in P.RULE


def test_a_body_made_from_the_template_passes():
    assert P.problem(filled()) is None
    assert gatechecks.template_problem(filled()) is None
    assert gatechecks.body_problem(['api/x.py'], filled()) is None


def test_the_empty_template_fails_on_the_steps_not_on_a_heading():
    why = P.problem(P.template(5))
    assert "'## Steps to reproduce' has no step" in why


@pytest.mark.parametrize('heading', P.HEADINGS)
def test_a_body_missing_a_heading_fails_with_that_heading_named(heading):
    body = filled().replace(heading + '\n', '')
    why = P.problem(body)
    assert why and f"'{heading}'" in why
    assert [h for h in P.HEADINGS if f"'{h}'" in why] == [heading]
    assert heading in gatechecks.body_problem(['api/x.py'], body)


def test_every_missing_heading_is_named():
    why = P.problem('Fixes #5\n\nIt works now.')
    assert all(f"'{h}'" in why for h in P.HEADINGS)


@pytest.mark.parametrize('wrong', [
    '## before',                   # case
    '### Before',                  # level
    '# Before',
    '## Before:',                  # punctuation
    '## Before the change',        # extra words
    '**Before**',                  # bold, not a heading
    'Before:',
])
def test_only_the_exact_heading_name_counts(wrong):
    why = P.problem(filled().replace('## Before\n', wrong + '\n'))
    assert why and "'## Before'" in why


@pytest.mark.parametrize('old', [
    '## How to see it', '## Where to see it', 'Where to see: /x on staging.', 'Check it on staging',
])
def test_the_old_where_to_see_phrases_are_not_a_steps_section(old):
    why = P.problem(filled().replace('## Steps to reproduce', old))
    assert why and "'## Steps to reproduce'" in why


@pytest.mark.parametrize('steps', [
    '1. Open /play.', '1) Open /play.', '- Open /play.', '* Open /play.', '+ Open /play.',
    '  1. Open /play.', '10. Open /play.', 'Run it like this:\n1. Open /play.',
])
def test_a_steps_section_with_one_step_passes(steps):
    assert P.problem(filled(steps=steps)) is None


@pytest.mark.parametrize('steps', [
    '',                                         # empty
    'Open /play and press Record.',             # prose, no list
    '1.',                                       # a number with no text
    '-',
    '<!-- 1. Open /play. -->',                  # only in a comment (GitHub hides it)
    '```\n1. Open /play.\n```',                 # only in a code block
    '1.Open /play.',                            # no space: not a markdown list
])
def test_a_steps_section_with_no_step_fails(steps):
    why = P.problem(filled(steps=steps))
    assert why and 'has no step' in why


def test_a_step_under_another_heading_does_not_count():
    body = filled(steps='See below.') + '\n## Notes\n\n1. Open /play.\n'
    assert 'has no step' in P.problem(body)


def test_a_heading_in_a_code_block_does_not_count():
    body = filled().replace('## After\n', '```md\n## After\n```\n')
    assert "'## After'" in P.problem(body)


def test_a_heading_in_the_brief_section_does_not_count():
    body = brief.with_brief('Fixes #5\n\n## Before\n\nx', 'Fill in:\n## After\n## Steps to reproduce\n1. y')
    why = P.problem(body)
    assert "'## After'" in why and "'## Steps to reproduce'" in why


def test_crlf_and_trailing_spaces_still_match():
    """GitHub stores bodies edited in the web UI with CRLF line ends."""
    body = filled().replace('## After\n', '## After   \n').replace('\n', '\r\n')
    assert P.problem(body) is None


def test_other_headings_and_the_brief_are_allowed():
    body = qc.SUMMARY_MARK + '\n## Summary\n\nx\n\n' + filled() + '\n## Screenshots\n\n![a](https://x.test/a.png)\n'
    assert P.problem(brief.with_brief(body, 'the brief')) is None


def test_an_unclosed_fence_hides_the_rest():
    body = filled().replace('## After\n', '```\n## After\n')
    assert "'## After'" in P.problem(body)


def test_the_empty_template_is_still_a_brief_only_body():
    """questioncard.summarize must still add a summary to a body that is only the template."""
    assert qc.brief_only(P.template(5)) is True
    assert qc.brief_only(brief.with_brief(P.template(5), 'the brief')) is True
    assert qc.brief_only(filled()) is False


def test_the_fast_move_names_the_missing_heading():
    class F:
        g = {}
    body = filled().replace('## After\n', '')
    why = flow.Flow.evidence_problem(F(), {'body': body, 'files': {'nodes': [{'path': 'api/x.py'}]}})
    assert why.startswith('7b: ') and "'## After'" in why


def test_the_worker_brief_names_the_template_sections_and_drops_the_old_wording():
    text = launcher.brief_text(1, 't', 'b', 2)
    assert P.RULE in text
    assert all(h in text for h in P.HEADINGS)
    assert 'how to see it' not in text.lower() and 'where-to-see' not in text.lower()
    for t in (text, launches.brief_line('/b/1.txt'), flow.shots_text(7)):
        assert 'where-to-see' not in t and 'Check it on staging' not in t


def test_the_draft_pr_is_opened_with_the_template():
    calls = []

    def run(argv, **k):
        calls.append(argv)
        out = 'https://github.com/tangentcode/platform/pull/9\n' if argv[1:3] == ['pr', 'create'] else ''

        class R:
            returncode, stdout, stderr = 0, out, ''
        return R()
    pr, _ = launcher.Launcher(g={}, run=run).draft_pr(5, 'T', 'b')
    create = next(a for a in calls if a[1:3] == ['pr', 'create'])
    assert pr == 9 and create[create.index('--body') + 1] == P.template(5)
    assert launcher.closes(P.template(5), 5)


def test_the_where_to_see_phrase_list_is_gone():
    assert not hasattr(gatechecks, 'WHERE_RE')
