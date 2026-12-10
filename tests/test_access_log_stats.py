"""Daily breakdown of the CloudFront access logs for the statistics page: aggregates only, no IPs."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'debug'))

CHROME_MAC = ('Mozilla/5.0%20(Macintosh;%20Intel%20Mac%20OS%20X%2010_15_7)%20AppleWebKit/537.36'
              '%20(KHTML,%20like%20Gecko)%20Chrome/131.0.0.0%20Safari/537.36')
SAFARI_IPHONE = ('Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15'
                 ' (KHTML, like Gecko) Version/18.1 Mobile/15E148 Safari/604.1')


def rec(**kw):
    base = {'timestamp': '1796458336', 'c-ip': '192.0.2.10', 'c-country': 'DE', 'x-edge-location': 'FRA56-P1',
            'cs-uri-stem': '/index.html', 'sc-status': '200', 'sc-bytes': '64000', 'cs(Referer)': '-',
            'cs(User-Agent)': CHROME_MAC, 'x-edge-result-type': 'Hit', 'asn': '3320'}
    base.update(kw)
    return base


def test_user_agent_is_split_into_browser_os_device():
    import access_log_stats as S
    assert S.client(CHROME_MAC) == ('Chrome', 'macOS', 'Desktop', False)
    assert S.client(SAFARI_IPHONE) == ('Safari', 'iOS', 'Mobil', False)
    assert S.client('Mozilla/5.0%20(compatible;%20Googlebot/2.1)')[3] is True
    assert S.client('curl/8.7.1')[3] is True
    assert S.client('-')[3] is True


def test_breakdown_counts_people_only_without_ips():
    import access_log_stats as S
    rows = S.breakdown([
        rec(),
        rec(**{'c-ip': '198.51.100.7', 'c-country': 'US', 'x-edge-location': 'IAD89-C1',
               'cs(Referer)': 'https://www.linkedin.com/feed/'}),
        rec(**{'c-ip': '203.0.113.5', 'c-country': 'CN', 'cs-uri-stem': '/wp-login.php', 'sc-status': '404',
               'cs(User-Agent)': 'python-requests/2.31'}),
        rec(**{'cs-uri-stem': '/sw.js'}),
    ])
    get = {(r['dimension'], r['value']): r['requests'] for r in rows}
    assert get[('country', 'DE')] == 2 and get[('country', 'US')] == 1 and ('country', 'CN') not in get
    assert get[('edge', 'FRA')] == 2 and get[('edge', 'IAD')] == 1
    assert get[('referrer', 'linkedin.com')] == 1 and get[('referrer', '(direkt)')] == 2
    assert get[('page', '/index.html')] == 2  # only pages a person opens, not sw.js
    assert get[('traffic', 'Bot')] == 1 and get[('traffic', 'Mensch')] == 3
    assert get[('cache', 'Hit')] == 3
    assert all(r['date'] == '2026-12-05' for r in rows)
    assert '192.0.2.10' not in repr(rows)


def test_client_that_scans_for_missing_paths_is_a_bot_even_with_a_browser_user_agent():
    import access_log_stats as S
    scanner = {'c-ip': '203.0.113.9', 'c-country': 'NL'}
    rows = S.breakdown([
        rec(**scanner),  # opens the page first, looks like a person
        rec(**scanner, **{'cs-uri-stem': '/.env', 'sc-status': '403'}),
        rec(),
        rec(**{'cs-uri-stem': '/favicon.ico', 'sc-status': '403'}),  # browsers ask for it by themselves
    ])
    get = {(r['dimension'], r['value']): r['requests'] for r in rows}
    assert get[('traffic', 'Bot')] == 2 and get[('traffic', 'Mensch')] == 2
    assert ('country', 'NL') not in get and get[('country', 'DE')] == 2


def test_visitors_are_distinct_people_and_a_visit_ends_after_30_minutes_without_requests():
    import access_log_stats as S
    t = 1796458336
    rows = S.breakdown([
        rec(timestamp=str(t)),
        rec(timestamp=str(t + 60), **{'cs-uri-stem': '/sw.js'}),  # same visit
        rec(timestamp=str(t + 60 + 31 * 60)),  # same person, new visit after a 30-minute pause
        rec(timestamp=str(t), **{'cs(User-Agent)': SAFARI_IPHONE}),  # same IP, other device: other person
        rec(timestamp=str(t), **{'c-ip': '203.0.113.5', 'cs(User-Agent)': 'python-requests/2.31'}),  # bot
    ])
    get = {(r['dimension'], r['value']): r['requests'] for r in rows}
    assert get[('visitors', 'Besucher')] == 2
    assert get[('visitors', 'Besuche')] == 3
    assert '192.0.2.10' not in repr(rows)


def test_service_worker_precache_is_no_page_view():
    import access_log_stats as S
    rows = S.breakdown([
        rec(),
        rec(**{'cs-uri-stem': '/index_esc.html', 'cs(Referer)': 'https://www.awsperiodictable.com/sw.js'}),
    ])
    pages = {r['value']: r['requests'] for r in rows if r['dimension'] == 'page'}
    assert pages == {'/index.html': 1}


def test_device_and_search_engine_count_once_per_visitor_and_day():
    import access_log_stats as S
    t = 1796458336
    google = 'https://www.google.de/'
    rows = S.breakdown([
        rec(timestamp=str(t), **{'cs(Referer)': google}),
        rec(timestamp=str(t + 60), **{'cs(Referer)': google}),  # same person, counted once
        rec(timestamp=str(t + 120), **{'cs(Referer)': 'https://www.awsperiodictable.com/'}),
        rec(timestamp=str(t), **{'cs(User-Agent)': SAFARI_IPHONE}),
        rec(timestamp=str(t + 60), **{'cs(User-Agent)': SAFARI_IPHONE, 'cs(Referer)': 'https://www.linkedin.com/'}),
        rec(timestamp=str(t), **{'c-ip': '203.0.113.5', 'cs(User-Agent)': 'python-requests/2.31',
                                 'cs(Referer)': google}),  # bot
    ])
    get = lambda dim: {r['value']: r['requests'] for r in rows if r['dimension'] == dim}
    assert get('visitor_device') == {'Desktop': 1, 'Mobil': 1}
    assert get('visitor_search') == {'google.de': 1}


def test_a_visit_counts_the_referrer_of_its_first_page_view():
    import access_log_stats as S
    t = 1796458336
    rows = S.breakdown([
        # logs have whole seconds: an asset of the page can come first
        rec(timestamp=str(t), **{'cs-uri-stem': '/manifest.json', 'cs(Referer)': 'https://www.awsperiodictable.com/'}),
        rec(timestamp=str(t), **{'cs-uri-stem': '/', 'cs(Referer)': 'https://www.linkedin.com/'}),
        rec(timestamp=str(t + 60), **{'cs(Referer)': 'https://www.awsperiodictable.com/'}),  # tab switch, same visit
        rec(timestamp=str(t + 60 + 31 * 60)),  # new visit, typed in
        rec(timestamp=str(t), **{'c-ip': '203.0.113.5', 'cs(User-Agent)': 'python-requests/2.31',
                                 'cs(Referer)': 'https://www.google.com/'}),  # bot
    ])
    assert {r['value']: r['requests'] for r in rows if r['dimension'] == 'visit_referrer'} == {
        'linkedin.com': 1, '(direkt)': 1}


def test_only_people_who_view_a_page_are_people():
    import access_log_stats as S
    t = 1796458336
    rows = S.breakdown([
        rec(timestamp=str(t)),
        rec(timestamp=str(t + 31 * 60), **{'cs-uri-stem': '/sw.js'}),  # update check, nobody looks: no visit
        # browser user agent, never follows the redirect to HTTPS: a crawler
        rec(timestamp=str(t), **{'c-ip': '203.0.113.7', 'cs-uri-stem': '/robots.txt', 'sc-status': '301'}),
    ])
    get = {(r['dimension'], r['value']): r['requests'] for r in rows}
    assert get[('visitors', 'Besucher')] == 1
    assert get[('visitors', 'Besuche')] == 1
    assert get[('traffic', 'Mensch')] == 2
    assert get[('traffic', 'Bot')] == 1
