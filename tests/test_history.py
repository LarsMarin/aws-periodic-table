"""Service history: what changed between runs, with successor and evidence."""
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'periodic'))

import lambda_handler as L  # noqa: E402
import history as H  # noqa: E402

A = 'https://aws.amazon.com'
DAY1, DAY2, DAY3 = '2026-12-10', '2027-01-01', '2027-02-01'


def tiles(*names, esc=()):
    t = lambda n: {'full_name': n, 'link': f"{A}/{L.service_key(n).replace(' ', '-')}/"}
    return {'global': [t(n) for n in names], 'esc': [t(n) for n in esc]}


KEEP = [f'AWS Keep{i}' for i in range(30)]


def run(state, current, removals=None, today=DAY2):
    return H.update_history(state, current, removals or {}, today, key=L.match_key, page=L._page,
                            max_share=L.MAX_PRUNE_SHARE)


def test_first_run_is_a_baseline():
    state = run(None, tiles('AWS Glue', *KEEP), today=DAY1)
    assert state['entries'] == []
    assert state['tabs']['global'][L.match_key('AWS Glue')]['name'] == 'AWS Glue'


def test_new_tile_is_recorded_at_once():
    state = run(run(None, tiles(*KEEP), today=DAY1), tiles('AWS Newbie', *KEEP))
    assert [(e['date'], e['tab'], e['service'], e['change']) for e in state['entries']] == [
        (DAY2, 'global', 'AWS Newbie', 'new')]


def test_tile_removed_by_link_check_is_recorded_at_once_with_successor():
    state = run(None, tiles('AWS Security Agent', 'AWS Continuum', *KEEP), today=DAY1)
    removals = {'global': {L.match_key('AWS Security Agent'): {'reason': 'page redirects to AWS Continuum',
                                                    'successor': 'AWS Continuum', 'successor_link': f'{A}/continuum/'}}}
    state = run(state, tiles('AWS Continuum', *KEEP), removals)
    (e,) = state['entries']
    assert (e['service'], e['change'], e['reason'], e['successor'], e['successor_link']) == (
        'AWS Security Agent', 'removed', 'page redirects to AWS Continuum', 'AWS Continuum', f'{A}/continuum/')


def test_tile_missing_once_is_pending_then_removed():
    state = run(None, tiles('AWS Data Pipeline', *KEEP, esc=['AWS Sustainability', *KEEP]), today=DAY1)
    state = run(state, tiles(*KEEP, esc=KEEP))
    assert state['entries'] == []
    assert state['pending']['global'][L.match_key('AWS Data Pipeline')]['missing_since'] == DAY2
    state = run(state, tiles(*KEEP, esc=KEEP), today=DAY3)
    got = {(e['tab'], e['service'], e['change'], e['reason'], e['date']) for e in state['entries']}
    assert got == {('global', 'AWS Data Pipeline', 'removed', 'no longer listed by the AWS Directory API', DAY3),
                   ('esc', 'AWS Sustainability', 'removed', 'no longer listed on docs.aws.eu', DAY3)}
    assert state['pending'] == {'global': {}, 'esc': {}}


def test_tile_back_after_one_run_leaves_no_trace():
    state = run(None, tiles('AWS Flaky', *KEEP), today=DAY1)
    state = run(run(state, tiles(*KEEP)), tiles('AWS Flaky', *KEEP), today=DAY3)
    assert state['entries'] == [] and state['pending']['global'] == {}


def test_same_page_new_name_is_renamed():
    state = run(None, {'global': [{'full_name': 'AWS DevOps Agent', 'link': f'{A}/x/'}] + tiles(*KEEP)['global'],
                       'esc': []}, today=DAY1)
    state = run(state, {'global': [{'full_name': 'AWS Ops Agent', 'link': f'{A}/x/?trk=1'}] + tiles(*KEEP)['global'],
                        'esc': []})
    (e,) = state['entries']
    assert (e['change'], e['service'], e['old_name']) == ('renamed', 'AWS Ops Agent', 'AWS DevOps Agent')


def test_prefix_and_abbreviation_are_no_change():
    state = run(None, {'global': [{'full_name': 'Amazon EC2', 'link': f'{A}/ec2/'}], 'esc': []}, today=DAY1)
    state = run(state, {'global': [{'full_name': 'Amazon Elastic Compute Cloud (EC2)', 'link': f'{A}/ec2/'}],
                        'esc': []})
    assert state['entries'] == []


def test_too_many_changes_skip_the_tab(capsys):
    old = [f'AWS S{i}' for i in range(20)]
    state = run(None, tiles(*old), today=DAY1)
    after = run(state, tiles(*old[4:]))
    assert after['entries'] == [] and after['pending']['global'] == {}
    assert set(after['tabs']['global']) == set(state['tabs']['global'])
    assert 'WARNING: history change too large' in capsys.readouterr().out


NOTES = os.path.join(os.path.dirname(__file__), '..', 'periodic', 'history_notes.json')


def test_note_overrides_matching_entry():
    entries = [H._entry(DAY2, 'global', 'AWS Migration Hub', 'removed', 'page redirects to AWS Transform',
                        'AWS Transform', f'{A}/transform/')]
    notes = [{'service': 'Migration Hub', 'tab': 'all', 'date': DAY1, 'change': 'removed',
              'status': 'retires on 31.03.2027', 'evidence': 'https://docs.aws.amazon.com/migrationhub/'}]
    (row,) = H.history_rows(entries, notes, key=L.match_key)
    assert (row['service'], row['status'], row['evidence'], row['date'], row['successor']) == (
        'AWS Migration Hub', 'retires on 31.03.2027', 'https://docs.aws.amazon.com/migrationhub/', DAY1,
        'AWS Transform')
    assert (row['tab_label'], row['change_label'], row['month']) == ('Global', 'Removed', 'December 2026')


def test_note_without_entry_is_its_own_row():
    notes = [{'service': 'AWS Sustainability', 'tab': 'esc', 'date': DAY1, 'status': 'page returns 404',
              'evidence': 'https://docs.aws.amazon.com/sustainability/'}]
    rows = H.history_rows([H._entry(DAY2, 'global', 'AWS Newbie', 'new')], notes, key=L.match_key)
    assert [(r['service'], r['tab_label'], r['change']) for r in rows] == [
        ('AWS Newbie', 'Global', 'new'), ('AWS Sustainability', 'ESC', 'removed')]


def test_every_note_has_evidence_and_a_past_date():
    from datetime import date
    for n in json.load(open(NOTES, encoding='utf-8')):
        assert n['evidence'].startswith('https://'), n
        assert n['tab'] in ('global', 'esc', 'all') and date.fromisoformat(n['date']) <= date.today(), n


def test_seed_notes_cover_the_removals_of_2026_12_10():
    names = {n['service'] for n in json.load(open(NOTES, encoding='utf-8')) if n['date'] == '2026-12-10'}
    assert names == {'AWS Migration Hub', 'AWS Application Discovery Service', 'AWS App2Container',
                     'AWS Data Pipeline', 'AWS Security Agent', 'AWS Supply Chain', 'AWS Amplify Studio',
                     'AWS Sustainability'}


def _client_error(code):
    from botocore.exceptions import ClientError
    return ClientError({'Error': {'Code': code, 'Message': code}}, 'GetObject')


def test_missing_state_is_a_baseline():
    from unittest.mock import MagicMock
    client = MagicMock()
    client.get_object.side_effect = _client_error('NoSuchKey')
    assert L.load_history(client, 'bucket') is None


def test_other_read_errors_are_raised():
    import pytest
    from unittest.mock import MagicMock
    client = MagicMock()
    client.get_object.side_effect = _client_error('AccessDenied')  # no ListBucket: never a baseline
    from botocore.exceptions import ClientError
    with pytest.raises(ClientError):
        L.load_history(client, 'bucket')


def test_history_json_is_written_last_and_only_after_the_page(monkeypatch, capsys):
    from unittest.mock import MagicMock
    monkeypatch.setattr(L, 'invalidate_cloudfront', MagicMock())
    client = MagicMock()
    assert L.publish_history(client, 'bucket', '<html>', {'entries': []}) is True
    assert [c.kwargs['Key'] for c in client.put_object.call_args_list] == ['history.html', 'history.json']
    page, state = (c.kwargs for c in client.put_object.call_args_list)
    assert page['CacheControl'] == 'public, max-age=0, s-maxage=3600' and page['ContentEncoding'] == 'gzip'
    assert state['ContentType'] == 'application/json' and state['CacheControl'] == 'no-store'
    client = MagicMock()
    client.put_object.side_effect = OSError('boom')
    assert L.publish_history(client, 'bucket', '<html>', {'entries': []}) is False
    assert client.put_object.call_count == 1
    assert 'WARNING: history upload failed' in capsys.readouterr().out


def test_history_page_lists_rows_and_links_back():
    import re
    rows = H.history_rows([H._entry(DAY2, 'global', 'AWS Newbie', 'new')],
                          json.load(open(NOTES, encoding='utf-8')), key=L.match_key)
    html = L.render_history(rows, DAY1)
    assert 'AWS Newbie' in html and 'AWS Migration Hub' in html and 'retires on 31.03.2027' in html
    assert 'href="https://aws.amazon.com/transform/"' in html
    assert 'href="https://docs.aws.amazon.com/migrationhub/latest/ug/whatishub.html"' in html
    assert 'href="/"' in html and 'data-filter="new"' in html and 'data-filter="removed"' in html
    assert 'December 2026' in html and '10.12.2026' not in html
    assert not re.search(r'(src|href)="http://', html) and not re.search(r'src="https?://', html)
    assert 'font-src data:' in html


SOON = '2027-01-02'  # a retry or deploy the day after: not a second monthly run


def test_pending_is_not_confirmed_by_a_run_soon_after():
    state = run(run(None, tiles('AWS Data Pipeline', *KEEP), today=DAY1), tiles(*KEEP))
    state = run(state, tiles(*KEEP), today=SOON)
    assert state['entries'] == [] and L.match_key('AWS Data Pipeline') in state['pending']['global']
    state = run(state, tiles(*KEEP), today=DAY3)
    assert [e['service'] for e in state['entries']] == ['AWS Data Pipeline']


def _removed_by_link_check(today=DAY2):
    state = run(None, tiles('AWS Security Agent', *KEEP), today=DAY1)
    gone = {'global': {L.match_key('AWS Security Agent'): {'reason': 'HTTP 404', 'successor': None,
                                                           'successor_link': None}}}
    return run(state, tiles(*KEEP), gone, today=today), gone


def test_removed_tile_that_flaps_back_is_not_new():
    # the link check could not resolve the page this run (timeout, 5xx), so the tile stayed on the tab
    state, gone = _removed_by_link_check()
    state = run(state, tiles('AWS Security Agent', *KEEP), today=SOON)
    state = run(state, tiles(*KEEP), gone, today=DAY3)
    assert [e['change'] for e in state['entries']] == ['removed']


def test_removed_tile_back_in_two_runs_is_new_again():
    state, _ = _removed_by_link_check()
    state = run(run(state, tiles('AWS Security Agent', *KEEP), today=SOON), tiles('AWS Security Agent', *KEEP),
                today=DAY3)
    assert [e['change'] for e in state['entries']] == ['new', 'removed']


def test_pending_tile_removed_by_link_check_keeps_the_link_check_reason():
    state = run(run(None, tiles('AWS Old', *KEEP), today=DAY1), tiles(*KEEP))
    state = run(state, tiles(*KEEP), {'global': {L.match_key('AWS Old'): {
        'reason': 'page redirects to AWS New', 'successor': 'AWS New', 'successor_link': f'{A}/new/'}}}, today=DAY3)
    (e,) = state['entries']
    assert (e['reason'], e['successor']) == ('page redirects to AWS New', 'AWS New')


def test_rename_across_a_pending_gap_is_renamed():
    x = {'full_name': 'AWS DevOps Agent', 'link': f'{A}/x/'}
    state = run(None, {'global': [x] + tiles(*KEEP)['global'], 'esc': []}, today=DAY1)
    state = run(state, {'global': tiles(*KEEP)['global'], 'esc': []})
    state = run(state, {'global': [dict(x, full_name='AWS Ops Agent')] + tiles(*KEEP)['global'], 'esc': []},
                today=DAY3)
    assert [(e['change'], e['old_name']) for e in state['entries']] == [('renamed', 'AWS DevOps Agent')]
    assert state['pending']['global'] == {}


def test_state_is_rekeyed_when_match_key_changes():
    state = H.update_history(None, tiles('Amazon MSK', *KEEP), {}, DAY1, key=str.lower, page=L._page,
                             max_share=L.MAX_PRUNE_SHARE)
    state = run(state, tiles('Amazon MSK', *KEEP))
    assert state['entries'] == [] and state['last_run']['global'] == DAY2


def test_tiles_curated_out_of_the_table_leave_no_entry():
    state = run(None, tiles('AWS Old', *KEEP), today=DAY1)
    for today in (DAY2, DAY3):
        state = H.update_history(state, tiles(*KEEP), {}, today, key=L.match_key, page=L._page,
                                 max_share=L.MAX_PRUNE_SHARE, curated=lambda n: n == 'AWS Old')
    assert state['entries'] == [] and state['pending']['global'] == {}


def test_many_new_services_are_recorded():
    state = run(run(None, tiles(*KEEP[:20]), today=DAY1), tiles(*KEEP))
    assert len(state['entries']) == 10


def test_too_large_drop_becomes_the_baseline_when_it_persists(capsys):
    old = [f'AWS S{i}' for i in range(20)]
    state = run(run(None, tiles(*old), today=DAY1), tiles(*old[4:]))
    state = run(state, tiles(*old[4:]), today=DAY3)
    assert state['entries'] == [] and len(state['tabs']['global']) == 16
    assert 'WARNING: history change too large' in capsys.readouterr().out


def test_note_only_matches_the_change_it_describes():
    entries = [H._entry(DAY3, 'global', 'AWS Migration Hub', 'new'),
               H._entry(DAY2, 'global', 'AWS Migration Hub', 'removed', 'HTTP 404')]
    notes = [{'service': 'AWS Migration Hub', 'tab': 'global', 'date': DAY1, 'status': 'retires on 31.03.2027',
              'evidence': 'https://docs.aws.amazon.com/migrationhub/'}]
    rows = H.history_rows(entries, notes, key=L.match_key)
    assert [(r['change'], r['status']) for r in rows] == [('new', None), ('removed', 'retires on 31.03.2027')]


def test_page_links_are_https_only():
    entries = [H._entry(DAY2, 'global', 'AWS X', 'removed', 'r', 'AWS Y', 'javascript:alert(1)')]
    (row,) = H.history_rows(entries, [], key=L.match_key)
    assert row['successor_link'] is None


def test_history_never_fails_the_run(monkeypatch, capsys):
    from unittest.mock import MagicMock
    client = MagicMock()
    client.get_object.side_effect = _client_error('NoSuchKey')
    monkeypatch.setattr(L, 's3', client)
    monkeypatch.setattr(L, 'load_history_notes', MagicMock(side_effect=ValueError('bad note')))
    L.record_history('bucket', tiles(*KEEP), {})
    assert 'WARNING: history' in capsys.readouterr().out and client.put_object.call_count == 0


def test_history_since_labels_the_first_recorded_day(capsys):
    from unittest.mock import MagicMock
    client = MagicMock()
    client.get_object.return_value = {'Body': MagicMock(read=lambda: json.dumps({'since': DAY1}).encode())}
    assert L.history_since(client, 'bucket') == 'December 10, 2026'
    client.get_object.side_effect = _client_error('NoSuchKey')
    assert L.history_since(client, 'bucket') is None
    client.get_object.side_effect = _client_error('AccessDenied')  # the button never fails the run
    assert L.history_since(client, 'bucket') is None
    assert 'WARNING: history since unavailable' in capsys.readouterr().out
