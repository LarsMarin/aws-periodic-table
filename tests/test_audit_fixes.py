"""Regression tests for the data-quality and reliability audit (2026-12-04)."""
import pytest


def _tab(*cats):
    """Build a tab: cats = [(category name, [(full_name, link), ...]), ...]."""
    from lambda_handler import new_category, make_service
    syms, out = {}, []
    for cname, services in cats:
        c = new_category(cname)
        for full, link in services:
            c['services'].append(make_service(full, '', link, c['class'], syms))
        out.append(c)
    return {'categories': out}


def _names(tab):
    return {c['name']: [s['full_name'] for s in c['services']] for c in tab['categories']}


# 1 + 14: a failed upload must fail the run, after invalidating what was uploaded
def test_publish_raises_when_an_upload_fails_and_invalidates_the_rest(monkeypatch):
    from unittest.mock import MagicMock
    import lambda_handler as L

    def put_object(**kw):
        if kw['Key'] == 'index_esc.html':
            raise Exception('AccessDenied')
        return {}
    s3 = MagicMock()
    s3.put_object.side_effect = put_object
    inv = MagicMock()
    monkeypatch.setattr(L, 's3', s3)
    monkeypatch.setattr(L, 'invalidate_cloudfront', inv)
    with pytest.raises(RuntimeError, match='index_esc.html'):
        L.publish_html({'index.html': '<a>', 'index_esc.html': '<b>'}, 'bucket')
    inv.assert_called_once_with(['index.html'])


# 5: a service listed under "Serverless" first keeps its specific category
def test_esc_catalog_prefers_specific_card_over_serverless():
    from lambda_handler import _parse_esc_catalog
    xml = """<main-landing-page><sections><section id="products"><cards>
      <list-card><title>Serverless</title><list-card-items>
        <list-card-item href="/s3/"><title>Amazon Simple Storage Service</title></list-card-item>
        <list-card-item href="/lambda/"><title>AWS Lambda</title></list-card-item>
      </list-card-items></list-card>
      <list-card><title>Storage</title><list-card-items>
        <list-card-item href="/s3/"><title>Amazon Simple Storage Service</title></list-card-item>
      </list-card-items></list-card>
    </cards></section></sections></main-landing-page>"""
    cats = {e['name']: e['category'] for e in _parse_esc_catalog(xml)}
    assert cats['Amazon Simple Storage Service'] == 'Storage'
    assert cats['AWS Lambda'] == 'Serverless'  # only listed there: keep it


# 6: one category per service on every tab, taken from the AWS documentation
def test_doc_categories_regroup_tab_and_keep_programs_last():
    from lambda_handler import apply_categories, docs_category_map
    cat_map = docs_category_map([
        {'name': 'Amazon CloudWatch', 'category': 'Management & Governance'},
        {'name': 'Amazon Elastic Compute Cloud', 'category': 'Compute'},
    ])
    tab = _tab(('Multicloud & Hybrid', [('Amazon CloudWatch', 'https://a/cw'), ('AWS Outposts', 'https://a/o')]),
               ('Storage', [('Amazon EC2', 'https://a/ec2')]),
               ('Programs & Offerings', [('Buy with AWS', 'https://a/b')]),
               ('Management & Governance', [('AWS Config', 'https://a/c')]))
    apply_categories(tab, cat_map)
    assert _names(tab) == {
        'Multicloud & Hybrid': ['AWS Outposts'],
        'Compute': ['Amazon EC2'],
        'Management & Governance': ['Amazon CloudWatch', 'AWS Config'],  # tab order of services kept
        'Programs & Offerings': ['Buy with AWS'],
    }
    assert tab['categories'][-1]['name'] == 'Programs & Offerings'
    for c in tab['categories']:
        assert all(s['category'] == c['class'] for s in c['services'])


def test_category_overrides_cover_services_missing_from_docs():
    from lambda_handler import apply_categories
    tab = _tab(('Artificial Intelligence', [('AWS Graviton', 'https://a/g')]))
    apply_categories(tab, {})
    assert _names(tab) == {'Compute': ['AWS Graviton']}


# 4: the badge is the category AWS shows on the card; tags list secondary categories too
def test_directory_category_prefers_badge_over_secondary_tag():
    from lambda_handler import directory_category
    item = {'tags': [{'tagNamespaceId': 'GLOBAL#aws-technology-categories', 'name': 'Storage'},
                     {'tagNamespaceId': 'GLOBAL#aws-tech-category', 'name': 'security-identity-compliance'}],
            'item': {'additionalFields': {'badge': '{"value":["Security & Identity"]}'}}}
    assert directory_category(item) == 'Security, Identity & Compliance'


def test_directory_category_ignores_unknown_badge():
    from lambda_handler import directory_category
    item = {'tags': [{'tagNamespaceId': 'GLOBAL#aws-tech-category', 'name': 'ai-ml'}],
            'item': {'additionalFields': {'badge': '{"value":["Machine Learning vs Deep Learning"]}'}}}
    assert directory_category(item) == 'Artificial Intelligence'


# 7: featured cards (hp=fa) must not win the dedupe against the real product card
def test_featured_directory_items_come_last():
    from lambda_handler import order_directory_items
    def item(title, link):
        return {'item': {'additionalFields': {'title': title, 'ctaLink': link}}}
    items = [item('SageMaker AI', 'https://aws.amazon.com/sagemaker/studio/?hp=fa'),
             item('Amazon SageMaker AI', 'https://aws.amazon.com/sagemaker-ai/?did=ap_card')]
    assert [i['item']['additionalFields']['title'] for i in order_directory_items(items)] == \
        ['Amazon SageMaker AI', 'SageMaker AI']


# 8: the official prefix (learned from the Directory API) beats a wrong one in the nav
def test_known_prefix_beats_scraped_prefix(monkeypatch):
    import lambda_handler as L
    monkeypatch.setitem(L._KNOWN_PREFIXES, 'emr', 'Amazon')
    assert L.parse_name('AWS EMR') == ('Amazon', 'EMR')


# 2: discontinued services are not shown
@pytest.mark.parametrize('name', ['Amazon Chime', 'AWS Proton', 'Amazon Pinpoint', 'AWS App Mesh',
                                  'Amazon QLDB', 'Amazon Quantum Ledger Database', 'Amazon Elastic Transcoder',
                                  'AWS Elemental MediaStore', 'Amazon Lookout for Vision', 'AWS IoT Button'])
def test_discontinued_services_are_filtered(name):
    from lambda_handler import is_non_service
    assert is_non_service(name)


# 3: renamed services show their current name
def test_renamed_service_shows_current_name():
    from lambda_handler import make_service
    s = make_service('AWS DevOps Agent', '', 'https://aws.amazon.com/devops-agent/', 'X', {})
    assert (s['prefix'], s['name'], s['full_name']) == ('AWS', 'Ops Agent', 'AWS Ops Agent')


# 2 + 3 + 12: what the link check removes
def test_prune_drops_dead_and_merged_services_only():
    from lambda_handler import prune_services
    A = 'https://aws.amazon.com'
    tab = _tab(('Compute', [('AWS Continuum', f'{A}/continuum/?did=x'), ('AWS Security Agent', f'{A}/security-agent/'),
                            ('AWS DeepComposer', f'{A}/deepcomposer/?did=x'), ('AWS Old', 'https://docs.aws.eu/old/'),
                            ('Amazon QuickSight', f'{A}/quicksight/'), ('AWS Flaky', f'{A}/flaky/')] +
               [(f'AWS Keep{i}', f'{A}/keep{i}/') for i in range(30)]))
    resolved = {
        f'{A}/continuum/?did=x': (200, f'{A}/continuum/?did=x'),
        f'{A}/security-agent/': (200, f'{A}/continuum/'),          # merged into an existing tile
        f'{A}/deepcomposer/?did=x': (200, f'{A}/?trk=x'),           # product page gone
        'https://docs.aws.eu/old/': (404, 'https://docs.aws.eu/old/'),
        f'{A}/quicksight/': (200, f'{A}/quick/quicksight/'),       # moved, no other tile: keep, new link
        f'{A}/flaky/': (None, None),                                # network error: keep
    }
    prune_services(tab, resolved)
    names = [s['full_name'] for s in tab['categories'][0]['services']]
    assert 'AWS Security Agent' not in names and 'AWS DeepComposer' not in names and 'AWS Old' not in names
    assert 'AWS Continuum' in names and 'AWS Flaky' in names
    qs = next(s for s in tab['categories'][0]['services'] if s['full_name'] == 'Amazon QuickSight')
    assert qs['link'] == f'{A}/quick/quicksight/'


def test_prune_does_nothing_when_too_many_links_look_dead():
    from lambda_handler import prune_services
    tab = _tab(('Compute', [(f'AWS S{i}', f'https://aws.amazon.com/s{i}/') for i in range(10)]))
    prune_services(tab, {f'https://aws.amazon.com/s{i}/': (404, None) for i in range(5)})
    assert len(tab['categories'][0]['services']) == 10


def test_resolve_links_reports_status_and_final_url_and_survives_errors():
    from lambda_handler import resolve_links
    class R:
        def __init__(self, url): self.status_code, self.url = 200, url + 'x/'
        def close(self): pass
    def fetch(url):
        if 'bad' in url:
            raise OSError('timeout')
        return R(url)
    assert resolve_links(['https://a/', 'https://bad/'], fetch) == {
        'https://a/': (200, 'https://a/x/'), 'https://bad/': (None, 'OSError: timeout')}


def test_moved_link_is_not_reported_as_unresolved(capsys):
    # The new link of a moved page was looked up after the rewrite and counted as unresolved
    from lambda_handler import prune_services
    tab = _tab(('Analytics', [('Amazon QuickSight', 'https://aws.amazon.com/quicksight/')]))
    prune_services(tab, {'https://aws.amazon.com/quicksight/': (200, 'https://aws.amazon.com/quick/quicksight/')})
    assert 'could not resolve' not in capsys.readouterr().out


def test_unresolved_links_are_named_with_reason_in_the_log(capsys):
    # A bare count gave no way to tell which pages failed in Lambda, or why
    from lambda_handler import prune_services
    tab = _tab(('Compute', [('AWS Flaky', 'https://aws.amazon.com/flaky/'), ('AWS Fine', 'https://aws.amazon.com/fine/')]))
    prune_services(tab, {'https://aws.amazon.com/flaky/': (None, 'ReadTimeout: read timed out'),
                         'https://aws.amazon.com/fine/': (200, 'https://aws.amazon.com/fine/')})
    out = capsys.readouterr().out
    assert 'could not resolve 1 of 2 links' in out
    assert 'AWS Flaky' in out and 'ReadTimeout' in out and 'AWS Fine' not in out


# 12: wrong links on docs.aws.eu
def test_esc_link_overrides():
    from lambda_handler import esc_link
    assert esc_link('Amazon Aurora', 'https://docs.aws.eu/rds/?x') == \
        'https://docs.aws.eu/AmazonRDS/latest/AuroraUserGuide/'
    assert esc_link('AWS Lambda', 'https://docs.aws.eu/lambda/') == 'https://docs.aws.eu/lambda/'


# 15: the global Directory tab also shows services only the nav or docs.aws.eu list
def test_add_missing_services_skips_known_names_aliases_and_links():
    from lambda_handler import add_missing_services
    tab = _tab(('Compute', [('Amazon EC2', 'https://aws.amazon.com/ec2/')]),
               ('Developer Tools', [('AWS Tools and SDKs', 'https://aws.amazon.com/getting-started/tools-sdks/')]),
               ('Programs & Offerings', [('Buy with AWS', 'https://b')]))
    add_missing_services(tab, [
        {'full_name': 'Amazon Elastic Compute Cloud', 'category': 'Compute', 'link': 'https://docs.aws.eu/ec2/', 'desc': ''},
        {'full_name': 'AWS Software Development Kits (SDK)', 'category': 'Developer Tools',
         'link': 'https://aws.amazon.com/getting-started/tools-sdks/?nc2=x', 'desc': ''},
        {'full_name': 'AWS Signer', 'category': 'Security, Identity & Compliance',
         'link': 'https://docs.aws.eu/signer/', 'desc': ''},
    ])
    assert _names(tab)['Security, Identity & Compliance'] == ['AWS Signer']
    assert tab['categories'][-1]['name'] == 'Programs & Offerings'
    signer = tab['categories'][-2]['services'][0]
    assert signer['link'] == 'https://docs.aws.amazon.com/signer/'  # global docs, not the ESC partition
    syms = [s['symbol'] for c in tab['categories'] for s in c['services']]
    assert len(syms) == len(set(syms))


def test_untagged_directory_items_lose_the_dedupe_too():
    from lambda_handler import order_directory_items
    def item(title, link, tags):
        return {'tags': tags, 'item': {'additionalFields': {'title': title, 'ctaLink': link}}}
    tagged = [{'tagNamespaceId': 'GLOBAL#aws-tech-category', 'name': 'ai-ml'}]
    items = [item('Amazon SageMaker AI', 'https://aws.amazon.com/sagemaker/?did=ap_card', []),
             item('Amazon SageMaker AI', 'https://aws.amazon.com/sagemaker-ai/?did=ap_card', tagged)]
    assert order_directory_items(items)[0]['item']['additionalFields']['ctaLink'].startswith(
        'https://aws.amazon.com/sagemaker-ai/')


def test_docs_category_follows_a_renamed_service():
    from lambda_handler import docs_category_map, match_key
    cat_map = docs_category_map([{'name': 'AWS DevOps Agent', 'category': 'Management & Governance'}])
    assert cat_map[match_key('AWS Ops Agent')] == 'Management & Governance'


# Review follow-ups: a failed source must fail the run, never publish a degraded tab
def test_directory_tab_fails_when_the_api_returns_too_little(monkeypatch):
    import lambda_handler as L
    monkeypatch.setattr(L, 'fetch_directory_items', lambda: [])
    with pytest.raises(RuntimeError, match='Directory API'):
        L.get_data_from_directory()


def test_esc_tab_fails_without_catalog(monkeypatch):
    import lambda_handler as L
    monkeypatch.setattr(L, 'load_esc_catalog', lambda: [])
    with pytest.raises(RuntimeError, match='ESC'):
        L.get_data_from_esc()


def test_scrape_guard_leaves_room_below_the_normal_nav_size():
    import lambda_handler as L
    assert L.MIN_SCRAPE_SERVICES <= 70  # the nav lists about 105 services


def test_prune_keeps_link_when_redirect_leaves_the_host():
    from lambda_handler import prune_services
    tab = _tab(('Compute', [('AWS Tools and SDKs', 'https://aws.amazon.com/getting-started/tools-sdks/')] +
                [(f'AWS Keep{i}', f'https://aws.amazon.com/keep{i}/') for i in range(10)]))
    prune_services(tab, {'https://aws.amazon.com/getting-started/tools-sdks/': (200, 'https://evil.example/x')})
    assert tab['categories'][0]['services'][0]['link'] == 'https://aws.amazon.com/getting-started/tools-sdks/'


def test_add_missing_services_does_not_treat_empty_links_as_one_page():
    from lambda_handler import add_missing_services
    tab = _tab(('Compute', [('Amazon Foo', '')]))
    add_missing_services(tab, [{'full_name': n, 'category': 'Compute', 'link': '', 'desc': ''}
                               for n in ('Amazon Baz', 'Amazon Qux')])
    assert _names(tab)['Compute'] == ['Amazon Foo', 'Amazon Baz', 'Amazon Qux']


def test_add_missing_services_knows_renamed_services():
    from lambda_handler import add_missing_services
    tab = _tab(('Management & Governance', [('AWS DevOps Agent', 'https://aws.amazon.com/ops-agent/')]))
    add_missing_services(tab, [{'full_name': 'AWS DevOps Agent', 'category': 'Management & Governance',
                                'link': 'https://docs.aws.eu/devops-agent/', 'desc': ''}])
    assert _names(tab) == {'Management & Governance': ['AWS Ops Agent']}


def test_prune_treats_locale_home_and_shared_new_targets_as_gone():
    from lambda_handler import prune_services
    A = 'https://aws.amazon.com'
    tab = _tab(('Compute', [('AWS A', f'{A}/a/'), ('AWS B', f'{A}/b/'), ('AWS C', f'{A}/c/')] +
                [(f'AWS Keep{i}', f'{A}/keep{i}/') for i in range(20)]))
    prune_services(tab, {f'{A}/a/': (200, f'{A}/en/'), f'{A}/b/': (200, f'{A}/products/'),
                         f'{A}/c/': (200, f'{A}/new/')})
    names = [s['full_name'] for s in tab['categories'][0]['services']]
    assert 'AWS A' not in names and 'AWS B' not in names and 'AWS C' in names


def test_merged_default_source_maps_to_directory():
    from lambda_handler import default_source
    assert default_source('merged') == 'directory'
    assert default_source('esc') == 'esc'
    assert default_source('bogus') == 'directory'  # most complete tab is the default


def test_generic_page_pattern_spares_real_two_letter_pages():
    from lambda_handler import _GENERIC_PAGE
    for path in ('', '/', '/en/', '/de/', '/pt-br/', '/products/', '/de/products/'):
        assert _GENERIC_PAGE.match(path), path
    for path in ('/ai/', '/iq/', '/s3/', '/products/connect/'):
        assert not _GENERIC_PAGE.match(path), path


def test_resolve_links_retries_failed_links_once():
    from lambda_handler import resolve_links
    calls = {}
    class R:
        status_code, url = 200, 'https://a/'
        def close(self): pass
    def fetch(url):
        calls[url] = calls.get(url, 0) + 1
        if calls[url] == 1:
            raise OSError('timeout')
        return R()
    assert resolve_links(['https://a/'], fetch) == {'https://a/': (200, 'https://a/')}
    assert calls['https://a/'] == 2


def test_prune_reports_removed_services_with_successor():
    from lambda_handler import prune_services, match_key
    A = 'https://aws.amazon.com'
    tab = _tab(('Compute', [('AWS Security Agent', f'{A}/security-agent/'), ('AWS Continuum', f'{A}/continuum/'),
                            ('AWS Old', f'{A}/old/'), ('AWS Gone', f'{A}/gone/')] +
               [(f'AWS Keep{i}', f'{A}/keep{i}/') for i in range(30)]))
    removed = prune_services(tab, {f'{A}/security-agent/': (200, f'{A}/continuum/?trk=x'),
                                   f'{A}/old/': (404, f'{A}/old/'),
                                   f'{A}/gone/': (200, f'{A}/?trk=x')})  # generic page: no successor
    assert removed == {
        match_key('AWS Security Agent'): {'reason': 'page redirects to AWS Continuum', 'successor': 'AWS Continuum',
                                          'successor_link': f'{A}/continuum/'},
        match_key('AWS Old'): {'reason': 'HTTP 404', 'successor': None, 'successor_link': None},
        match_key('AWS Gone'): {'reason': f'product page redirects to the generic page {A}/?trk=x',
                                'successor': None, 'successor_link': None}}


def test_prune_reports_nothing_when_guard_skips():
    from lambda_handler import prune_services
    tab = _tab(('Compute', [(f'AWS S{i}', f'https://aws.amazon.com/s{i}/') for i in range(10)]))
    assert prune_services(tab, {f'https://aws.amazon.com/s{i}/': (404, None) for i in range(5)}) == {}


def test_prune_names_no_successor_that_is_removed_itself():
    from lambda_handler import prune_services, match_key
    A = 'https://aws.amazon.com'
    tab = _tab(('Compute', [('AWS A', f'{A}/a/'), ('AWS B', f'{A}/b/')] +
               [(f'AWS Keep{i}', f'{A}/keep{i}/') for i in range(30)]))
    removed = prune_services(tab, {f'{A}/a/': (200, f'{A}/b/'), f'{A}/b/': (404, f'{A}/b/')})
    assert removed[match_key('AWS A')]['successor'] is None
