"""gatechecks: screenshots must render (7a); entry needs staging to serve the head (6)."""
import pytest

from tangentswarm import gatechecks as G

REPO = 'owner/repo'
ATTACH = 'https://github.com/user-attachments/assets/0c5b998d-7a0c-4e80-bc87-a74779e4169f'
BLOB = f'https://github.com/{REPO}/blob/swarm-shots/shots/pr1-a.png?raw=true'
RAW = f'https://raw.githubusercontent.com/{REPO}/swarm-shots/shots/pr1-b.png'


def never(*a):
    raise AssertionError('must not be called')


def test_image_urls_reads_markdown_and_img_tags_in_order():
    body = f'x ![a]({ATTACH}) <img width=3 src="{RAW}"> ![b](<{BLOB}> "t") ![a]({ATTACH})'
    assert G.image_urls(body) == [ATTACH, RAW, BLOB]


def test_a_relative_name_fails_like_platform_479():
    ok, why = G.check_images('![x](pr479-attr-gui.png)', REPO, exists=never)
    assert not ok and 'not an absolute https URL' in why


def test_no_image_fails():
    assert G.check_images('just text, a .png word', REPO, exists=never) == (False, 'no image in body')


def test_user_attachments_pass_on_form_without_a_fetch():
    assert G.check_images(f'![a]({ATTACH})', REPO, exists=never)[0]
    ok, why = G.check_images('![a](https://github.com/user-attachments/assets/x)', REPO, exists=never)
    assert not ok and 'not a whole github.com/user-attachments' in why   # not the GitHub-issued form


def test_swarm_shots_urls_must_exist_on_the_branch():
    seen = []
    ok, _ = G.check_images(f'![a]({BLOB}) ![b]({RAW})', REPO, exists=lambda p: seen.append(p) or True)
    assert ok and seen == ['shots/pr1-a.png', 'shots/pr1-b.png']
    ok, why = G.check_images(f'![a]({BLOB})', REPO, exists=lambda p: False)
    assert not ok and 'not on the swarm-shots branch' in why
    assert G.shots_path(f'https://github.com/{REPO}/raw/swarm-shots/s/x.png', REPO) == 's/x.png'
    assert G.shots_path(f'https://github.com/other/repo/raw/swarm-shots/s/x.png', REPO) is None


@pytest.mark.parametrize('url', [
    'https://i.imgur.com/AbC123.png',                       # platform #683, #686 (the 2026-12-02 trial)
    'https://pomf2.lain.la/f/abc123.png',                   # platform #684, #685
    'https://github.com/other/repo/blob/swarm-shots/s/x.png?raw=true',   # swarm-shots of another repo
    f'https://github.com/{REPO}/blob/main/s/x.png?raw=true',             # a branch that is not swarm-shots
])
def test_outside_hosts_fail_without_a_fetch(url):
    """tangentswarm #190: 7a accepts only user-attachments and swarm-shots, for every worker."""
    ok, why = G.check_images(f'![a]({url})', REPO, exists=never)
    assert not ok and 'outside host' in why and 'user-attachments' in why and 'swarm-shots' in why


def test_one_outside_image_fails_a_body_with_good_ones():
    ok, why = G.check_images(f'![a]({ATTACH}) ![b]({BLOB}) ![c](https://i.imgur.com/x.png)', REPO,
                             exists=lambda p: True)
    assert not ok and '1 of 3 image(s)' in why and 'imgur' in why


CURSOR_FOOTER = ('<!-- CURSOR_AGENT_PR_BODY_END -->\n\n<div><a href="https://cursor.com/agents/bc-1"><picture>'
                 '<source media="(prefers-color-scheme: dark)" srcset="https://cursor.com/assets/images/open-in-web-dark.png">'
                 '<img alt="Open in Web" width="114" height="28" src="https://cursor.com/assets/images/open-in-web-dark.png">'
                 '</picture></a>&nbsp;<a href="https://cursor.com/background-agent?bcId=bc-1"><picture>'
                 '<img alt="Open in Cursor" src="https://cursor.com/assets/images/open-in-cursor-dark.png"></picture></a></div>')


def test_cursor_footer_buttons_are_not_screenshots():
    """A cloud agent's PR body (platform #683-#686) ends with Cursor's two buttons: they neither
    fail 7a nor count as a screenshot."""
    assert G.image_urls(f'![a]({BLOB})\n' + CURSOR_FOOTER) == [BLOB]
    assert G.check_images(f'![a]({BLOB})\n' + CURSOR_FOOTER, REPO, exists=lambda p: True)[0]
    assert G.check_images(CURSOR_FOOTER, REPO, exists=never) == (False, 'no image in body')
    ok, why = G.check_images('![x](https://cursor.com/assets/images/my-shot.png)', REPO, exists=never)
    assert not ok and 'outside host' in why   # only the fixed buttons are skipped


def test_no_url_is_fetched():
    assert not hasattr(G, 'probe_image') and not hasattr(G, 'urllib')


def test_shots_rule_names_the_two_hosts_and_bans_outside_ones():
    assert 'user-attachments' in G.SHOTS_RULE and 'swarm-shots' in G.SHOTS_RULE
    assert 'outside image host' in G.SHOTS_RULE


def test_served_check_is_strict_on_entry_and_lenient_on_a_regate():
    web = ['web/a.ts', 'README.md']
    assert G.check_served(['README.md'], True, None, never)[0]
    assert G.check_served(web, True, 'abc12345', lambda s: True)[0]
    ok, why = G.check_served(web, True, 'abc12345', lambda s: False)
    assert not ok and 'LACKS the head' in why
    ok, why = G.check_served(web, False, 'abc12345', lambda s: False)
    assert ok and why.startswith('lenient re-gate')
    assert not G.check_served(['api/x.py'], True, None, never, err='cannot read')[0]
    assert G.check_served(['app/x'], False, None, never, err='cannot read')[0]


def test_served_accepts_the_vn_tip_condition_9_picked():
    """platform #447: work 95f38a27 has ptw/cursor-item-end-v2 06347b83, not head 0a8b0f7a."""
    web = ['web/ptw/cursor.ts']
    inside = {('06347b83', '95f38a27')}
    contains = lambda anc, desc: (anc, desc) in inside
    ok, why = G.check_served(web, True, '95f38a27', lambda s: False,
                             tips=[('ptw/cursor-item-end-v2', '06347b83')], contains=contains)
    assert ok and 'contains ptw/cursor-item-end-v2 06347b83' in why
    ok, why = G.check_served(web, True, '95f38a27', lambda s: False,
                             tips=[('ptw/cursor-item-end-v1', 'deadbeef')], contains=contains)
    assert not ok and 'LACKS the head' in why


def test_a_broken_work_branch_fails_entry():
    files = ['web/js/ptw/ChessTrackParser.mts', 'web/js/ptw/MenuTrackParser.mts', 'web/tc/AnimCompiler.mts',
             'web/tc/MnAnimPlugin.playhead.test.mts']
    why = G.work_problem(files)
    assert why == ('origin/work has conflict markers in web/js/ptw/ChessTrackParser.mts, '
                   'web/js/ptw/MenuTrackParser.mts, web/tc/AnimCompiler.mts and 1 more')
    failed = {'sha': '0d249b69d06d', 'status': 'completed', 'conclusion': 'failure'}
    assert G.work_problem([], failed) == 'the latest work Redeploy run failed (work 0d249b69)'
    assert G.work_problem([], dict(failed, conclusion='skipped')) is None
    assert G.work_problem([], dict(failed, conclusion='success')) is None
    assert G.work_problem([], None) is None
    web = ['web/a.ts']
    ok, why = G.check_served(web, True, 'abc12345', lambda s: True, work_bad='origin/work has conflict markers in x')
    assert not ok and why.startswith('origin/work has conflict markers')
    assert G.check_served(web, False, 'abc12345', lambda s: True, work_bad='w')[1] == 'lenient re-gate: w'
    assert G.check_served(['README.md'], True, None, never, work_bad='w')[0]   # no served files


def test_every_staging_site_must_serve_the_head():
    """platform #493: tangentcode and minavo served 37ceb8f4, ptw still served 95f38a27."""
    web = ['web/tc/DbItemList.mts', 'api/tcode/db_bp.py']
    has = lambda s: s != '95f38a27'
    sites = [('work.example.test', '4fe539ad', None), ('minavo.example.test', '4fe539ad', None),
             ('ptw.example.test', '95f38a27', None)]
    ok, why = G.check_served_sites(web, True, sites, has)
    assert not ok
    assert why == ('1 of 3 staging sites do not serve it: ptw.example.test: static .deploy-sha 95f38a27 '
                   'LACKS the head: staging does not serve it yet')
    ok, why = G.check_served_sites(web, False, sites, has)
    assert ok and why.startswith('lenient re-gate: 1 of 3 staging sites') and 'ptw.example.test' in why
    ok, why = G.check_served_sites(web, True, sites[:2], has)
    assert ok and why.startswith('all 2 staging sites serve it: work.example.test: static .deploy-sha 4fe539ad')


def test_every_site_accepts_the_vn_tip_and_an_unreadable_site_fails_entry():
    web = ['web/ptw/cursor.ts']
    sites = [('a', 'aaaaaaaa', None), ('b', 'bbbbbbbb', None)]
    contains = lambda tip, desc: (tip, desc) in {('06347b83', 'aaaaaaaa'), ('06347b83', 'bbbbbbbb')}
    assert G.check_served_sites(web, True, sites, lambda s: False, tips=[('x-v2', '06347b83')], contains=contains)[0]
    ok, why = G.check_served_sites(web, True, sites + [('c', None, 'cannot read /x')], lambda s: True)
    assert not ok and 'c: cannot read the static .deploy-sha (cannot read /x)' in why
    assert G.check_served_sites(['README.md'], True, [], never)[0]
    assert not G.check_served_sites(web, True, [], never)[0]
    assert G.check_served_sites(web, True, sites, never, work_bad='origin/work has markers') == \
        (False, 'origin/work has markers')


def pass_comment(body, login='tangentcode-minbot'):
    return {'author': {'login': login}, 'body': body}


def test_minbot_pass_comment_must_name_the_exact_head():
    head = '39144fac99549b3b2e7e10db7d945da62d342648'
    old = pass_comment('### MinBot pass\n\nCommit: `49cf308210a01c8161614d55485f12cf8ca9a5ff`\n\nCodex clean')
    new = pass_comment(f'### MinBot pass\n\nCommit: `{head}`\n\nCodex clean on 39144fac99')
    assert G.minbot_pass([old], [('head', head)]) == (False, 'no MinBot pass comment names head 39144fac')
    assert G.minbot_pass([old, new], [('head', head)]) == (True, 'MinBot pass comment names head 39144fac')
    short = pass_comment('### MinBot pass\n\nCommit: `b1849519fd`\n\nExact-head pass on b1849519fd')
    assert G.minbot_pass([short], [('head', 'b1849519fd' + '0' * 30)])[0]
    assert G.minbot_pass([pass_comment('### MinBot pass on 39144fac99')], [('head', head)])[0]


def test_minbot_pass_accepts_the_vn_tip_but_not_other_authors_or_titles():
    tip, head = '06347b83' + 'a' * 32, '0a8b0f7a' + 'b' * 32
    c = pass_comment(f'### MinBot pass\n\nCommit: `{tip}`')
    assert not G.minbot_pass([c], [('head', head)])[0]
    assert G.minbot_pass([c], [('head', head), ('ptw/x-v2', tip)]) == (True, 'MinBot pass comment names ptw/x-v2 06347b83')
    assert G.minbot_pass([pass_comment(f'### MinBot pass\n\nCommit: `{head}`', login='tangentcode-minbot[bot]')],
                         [('head', head)])[0]
    assert not G.minbot_pass([pass_comment(f'### MinBot pass\n\nCommit: `{head}`', login='someone')], [('head', head)])[0]
    assert not G.minbot_pass([pass_comment(f'### Evidence\n\nCommit: `{head}`')], [('head', head)])[0]
    assert not G.minbot_pass([pass_comment('### MinBot pass\n\nCommit: `0a8b0f7`')], [('head', head)])[0]  # 7 chars


def test_the_brief_example_image_is_not_screenshot_evidence():
    """Codex on PR #26: the brief's SHOTS_RULE example made every launched UI PR look done."""
    from tangentswarm import brief, slots
    from tangentswarm.gatechecks import SHOTS_RULE, image_urls
    body = 'Fixes #5\n\n' + brief.section('Task #5\n' + SHOTS_RULE)
    assert '](' in SHOTS_RULE and image_urls(body) == []
    assert image_urls(body + '\n![after](https://example.test/a.png)') == ['https://example.test/a.png']


# --- tangentswarm #130: the PR body never says where the PR stands -------------------
# Option A (Michal via MethBot on PR #133): the swarm only flags it; it never edits a body.

PR528 = 'Not on staging yet: work.pawntakesworld.com serves a60245158, which does not have this branch.'
FOUR = '`' * 4
THREE = '`' * 3


@pytest.mark.parametrize('text', [
    PR528,
    'Merged into work at 3:10 PM.',
    'It is live on staging now.',
    'The fix is deployed to staging.',
    'This is not in work yet.',
    'ptw.example.com serves `abcdef12`.',
    'Staging is serving commit 0123abcd.',
    'Commit 0123abcd is deployed.',
    'The static .deploy-sha is a6024515.',
    'The deploy SHA is still `0123abcd`.',
    'The .deploy-sha lacks the head.',
    'Work does not contain this branch.',
    '**Not on staging yet.**',
    '_Merged into work._',
])
def test_status_text_is_found(text):
    assert G.is_status(text)


@pytest.mark.parametrize('text', [
    'Check it on staging: open https://work.pawntakesworld.com/lobby and click Add.',
    'Where to see: /lobby on staging, then press Enter.',
    'Served on staging at /lobby.',
    'This PR changes the work queue.',
    'A branch that is not merged is skipped.',
    'Where-to-see: open https://work.example.com/.deploy-sha and verify it is plain text.',
    'This PR changes how the deploy SHA is generated.',
])
def test_how_to_see_text_is_not_status(text):
    assert not G.is_status(text)


@pytest.mark.parametrize('body, found', [
    ('Fixes #1\n' + PR528 + '\nCheck it on staging: /x.\n', [PR528]),
    # soft line breaks: one sentence over two lines; a capital letter starts a new one
    ('Intro.\nThe fix is deployed\nto staging.\n', ['The fix is deployed to staging.']),
    ('- First. Not on staging\n  yet.\n- Next.\n', ['Not on staging yet.']),
    ('## Notes\nMerged into work.\n', ['Merged into work.']),
    # a sentence may end inside closing marks
    ('**Not on staging yet.** Where-to-see: open /lobby.', ['**Not on staging yet.**']),
    # quotes, tables and HTML are read too (nothing is edited, so nothing can break)
    ('> Not on staging yet.\n', ['> Not on staging yet.']),
    ('<p>Merged into work.</p>\n', ['<p>Merged into work.</p>']),
    # the brief section never counts
    ('<!-- swarm-brief:start -->\nNot on staging yet.\n<!-- swarm-brief:end -->\n', []),
])
def test_status_lines(body, found):
    assert G.status_lines(body) == found


@pytest.mark.parametrize('body', [
    f'{THREE}\nserves abcdef12\n{THREE}\n',
    f'{FOUR}markdown\n{THREE}python\nx = 1\n{THREE}\nMerged into work.\n{FOUR}\n',
    f'~~~\n{THREE}\nMerged into work.\n~~~\n',
    f'{THREE}\n~~~\nMerged into work.\n{THREE}\n',
    f'{THREE}\n{THREE} not a close\nMerged into work.\n{THREE}\n',
    f'- step one\n  {THREE}\n  Merged into work.\n  {THREE}\n',
    '> ```text\n> Merged into work.\n> ```\n',
    '> > ~~~\n> > Not on staging yet.\n> > ~~~\n',
])
def test_text_inside_a_fence_is_not_read(body):
    assert G.status_lines(body) == []


def test_text_after_a_closed_fence_is_read():
    body = f'{FOUR}\nx\n{FOUR}\nMerged into work.\n{THREE}js\ny\n{THREE}\nNot on staging yet.\n'
    assert G.status_lines(body) == ['Merged into work.', 'Not on staging yet.']


def test_body_problem_flags_status_text():
    from tangentswarm import prbody
    ok = prbody.template(1).replace('<!-- ' + prbody.HINTS[prbody.STEPS] + ' -->', '1. Open /play.')
    why = G.body_problem(['api/x.py'], ok + PR528)
    assert why and '#130' in why
    assert G.body_problem(['api/x.py'], ok) is None


def test_check_status_holds_and_opens_one_incident_but_never_edits():
    tickets = []
    ok, why = G.check_status(528, 'Fixes #1\n' + PR528, REPO, head='h' * 40,
                             incident=lambda *a, **k: tickets.append(a))
    assert not ok and '#130' in why and 'a60245158' in why
    assert len(tickets) == 1 and tickets[0][0] == f'pr-status:{REPO}#528@' + 'h' * 12
    assert not hasattr(G, 'strip_status') and not hasattr(G, 'scrub_status')


def test_check_status_on_a_clean_body_and_in_a_dry_run():
    never = lambda *a, **k: pytest.fail('no ticket')  # noqa: E731
    assert G.check_status(1, 'Check it on staging: /x.', REPO, incident=never) == (True, '')
    assert G.check_status(1, PR528, REPO, dry=True, incident=never)[0] is False


def test_a_failed_ticket_does_not_change_the_verdict():
    def boom(*a, **k):
        raise RuntimeError('gh down')
    assert G.check_status(1, PR528, REPO, incident=boom)[0] is False


def test_the_status_relay_names_the_text_and_the_rule():
    text = G.status_text(7, [PR528])
    assert 'a60245158' in text and G.STATUS_RULE in text and text.isascii()


def test_every_worker_instruction_carries_the_status_rule():
    from tangentswarm import flow, launcher, launches
    assert G.STATUS_RULE.isascii() and '\n' not in G.STATUS_RULE
    for text in (launches.brief_line('/b/1.txt'), launcher.brief_text(1, 't', 'b', 2), flow.shots_text(7)):
        assert G.STATUS_RULE in text
