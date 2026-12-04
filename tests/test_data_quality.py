import re
import pytest

ESC_XML = """<?xml version="1.0" encoding="UTF-8"?>
<main-landing-page version="2.1">
  <sections>
    <section id="welcome"><cards><list-card><title>Featured content</title><list-card-items>
      <list-card-item href="/ec2/"><title>Amazon Elastic Compute Cloud</title></list-card-item>
    </list-card-items></list-card></cards></section>
    <section id="products"><cards>
      <list-card><title>Cryptography &amp; PKI</title><list-card-items>
        <list-card-item href="/acm/?icmpid=x"><title> AWS Certificate Manager </title><abstract>Certs</abstract></list-card-item>
      </list-card-items></list-card>
      <list-card><title>Security, Identity, &amp; Compliance</title><list-card-items>
        <list-card-item href="/acm/"><title>AWS Certificate Manager</title></list-card-item>
        <list-card-item href="/security/"><title>Security Documentation</title></list-card-item>
      </list-card-items></list-card>
      <list-card><title>Developer Tools</title><list-card-items>
        <list-card-item href="/sdk-for-go/"><title>AWS SDK for Go</title></list-card-item>
        <list-card-item href="/codebuild/"><title>AWS CodeBuild</title></list-card-item>
      </list-card-items></list-card>
    </cards></section>
  </sections>
</main-landing-page>"""


def test_esc_catalog_reads_products_section_with_category_and_link():
    from lambda_handler import _parse_esc_catalog
    catalog = _parse_esc_catalog(ESC_XML)
    assert [e['name'] for e in catalog] == ['AWS Certificate Manager', 'AWS CodeBuild']
    acm = catalog[0]
    assert acm['category'] == 'Cryptography & PKI'  # first listing wins
    assert acm['link'] == 'https://docs.aws.eu/acm/?icmpid=x'
    assert acm['desc'] == 'Certs'


def test_esc_catalog_refuses_dtd():
    from lambda_handler import _parse_esc_catalog
    with pytest.raises(ValueError):
        _parse_esc_catalog('<!DOCTYPE x [<!ENTITY a "aaaa">]><main-landing-page/>')


@pytest.mark.parametrize('raw,canonical', [
    ('Artificial Intelligence (AI)', 'Artificial Intelligence'),
    ('Machine Learning', 'Artificial Intelligence'),
    ('Networking-Content-Delivery', 'Networking & Content Delivery'),
    ('networking-content-dev', 'Networking & Content Delivery'),
    ('Security', 'Security, Identity & Compliance'),
    ('Security & Identity', 'Security, Identity & Compliance'),
    ('Security, Identity, & Compliance', 'Security, Identity & Compliance'),
    ('security-identity-compliance', 'Security, Identity & Compliance'),
    ('Cryptography & PKI', 'Security, Identity & Compliance'),
    ('Data & Analytics', 'Analytics'),
    ('End-User Computing (EUC)', 'End User Computing'),
    ('Management Tools', 'Management & Governance'),
    ('Operations', 'Management & Governance'),
    ('Database', 'Databases'),
    ('Serverless', 'Compute'),
])
def test_canonical_category(raw, canonical):
    from lambda_handler import canonical_category
    assert canonical_category(raw) == canonical


def test_every_canonical_category_has_own_color_and_valid_css_class():
    from lambda_handler import CANONICAL_CATEGORIES, category_color, category_class
    assert len({category_color(c) for c in CANONICAL_CATEGORIES}) == len(CANONICAL_CATEGORIES)
    for c in CANONICAL_CATEGORIES:
        assert re.fullmatch(r'[A-Za-z][A-Za-z0-9-]*', category_class(c)), c


def test_symbols_unique_even_when_generated_symbol_is_reserved_for_later_service():
    from lambda_handler import create_symbol
    symbols = {}
    # "Cm" is reserved for Cloud Map; Certificate Manager comes first and must not take it
    a = create_symbol(symbols, 'Certificate Manager')
    b = create_symbol(symbols, 'Cloud Map')
    assert b == 'Cm' and a != b


def test_symbols_do_not_leak_between_tabs():
    from lambda_handler import create_symbol
    tab1, tab2 = {}, {}
    create_symbol(tab1, 'Backup')
    s1 = create_symbol(tab2, 'Billing & Cost Management')
    s2 = create_symbol(tab2, 'Backup')
    assert s1 != s2


def test_parse_name_keeps_text_after_parenthetical():
    from lambda_handler import parse_name
    assert parse_name('Amazon Managed Streaming for Apache Kafka (Amazon MSK) Serverless')[1] == \
        'Managed Streaming for Apache Kafka Serverless'
    assert parse_name('Amazon DocumentDB (with MongoDB compatibility)') == ('Amazon', 'DocumentDB')


def test_parse_name_has_no_made_up_prefix():
    from lambda_handler import parse_name
    assert parse_name('Elastic Load Balancing (ELB)')[0] == ''


@pytest.mark.parametrize('name', [
    'AWS Control Tower Data Residency Guardrails', 'Amazon Q in AWS Supply Chain (coming soon)',
    'NVIDIA GPU-based Amazon EC2 Instances', 'The Amazon Connect Family',
    'AWS SDK for Python (Boto3)', 'Security Documentation',
])
def test_non_services_are_filtered(name):
    from lambda_handler import is_non_service
    assert is_non_service(name)


@pytest.mark.parametrize('name', ['AWS Control Tower', 'Amazon SageMaker AI', 'AWS Signer', 'Kiro'])
def test_services_are_kept(name):
    from lambda_handler import is_non_service
    assert not is_non_service(name)


def test_service_key_dedupes_prefix_variants():
    from lambda_handler import service_key
    assert service_key('AWS Control Tower') == service_key('Control Tower')
    assert service_key('SageMaker AI') == service_key('Amazon SageMaker AI')


@pytest.mark.parametrize('name', ['Migration Acceleration Program (MAP)', 'Buy with AWS',
                                  'Experience-Based Acceleration (EBA)'])
def test_programs_are_shown_as_programs(name):
    from lambda_handler import is_program, is_non_service, make_service
    assert is_program(name) and not is_non_service(name)
    assert make_service(name, '', 'https://x', 'ProgramsOfferings', {})['program'] is True


def test_programs_category_is_last_and_gray():
    from lambda_handler import CANONICAL_CATEGORIES, PROGRAMS_CATEGORY, category_color
    assert CANONICAL_CATEGORIES[-1] == PROGRAMS_CATEGORY
    assert category_color(PROGRAMS_CATEGORY) == '#9a9a9a'


def test_add_programs_copies_only_new_programs_with_unique_symbols():
    from lambda_handler import add_programs, make_service, new_category, PROGRAMS_CATEGORY
    syms = {}
    compute = new_category('Compute')
    compute['services'].append(make_service('Amazon EC2', '', 'https://a', compute['class'], syms))
    progs = new_category(PROGRAMS_CATEGORY)
    progs['services'].append(make_service('Buy with AWS', '', 'https://b', progs['class'], syms))
    directory = {'categories': [compute, progs]}

    s2 = {}
    nav = new_category(PROGRAMS_CATEGORY)
    for n in ['Buy with AWS', 'Migration Acceleration Program (MAP)']:
        nav['services'].append(make_service(n, '', 'https://c', nav['class'], s2))
    other = new_category('Compute')
    other['services'].append(make_service('Lambda', '', 'https://d', other['class'], s2))
    add_programs(directory, {'categories': [other, nav]})

    names = [s['name'] for s in progs['services']]
    assert names == ['Buy with AWS', 'Migration Acceleration Program']
    all_syms = [s['symbol'] for c in directory['categories'] for s in c['services']]
    assert len(all_syms) == len(set(all_syms))
    assert directory['categories'][-1] is progs


@pytest.mark.parametrize('link,expected', [
    ('https://aws.amazon.com/s3/', 'https://aws.amazon.com/s3/'),
    ('javascript:alert(1)', ''), ('data:text/html,x', ''), ('http://x', ''), ('', ''), (None, ''),
])
def test_safe_link_allows_https_only(link, expected):
    from lambda_handler import safe_link
    assert safe_link(link) == expected


def test_script_json_cannot_close_script_tag():
    import json
    from lambda_handler import script_json
    out = script_json(['</script><script>alert(1)</script>', 'A & B'])
    assert '<' not in out and '>' not in out and '&' not in out
    assert json.loads(out) == ['</script><script>alert(1)</script>', 'A & B']


def test_rendered_link_is_escaped():
    import os, pystache
    tpl = open(os.path.join(os.path.dirname(__file__), '..', 'periodic', 'base_template.mustache')).read()
    assert '{{{link}}}' not in tpl and '{{link}}' in tpl
    assert pystache.render('<a href="{{link}}">', {'link': 'https://a/?x="y"&z'}) == '<a href="https://a/?x=&quot;y&quot;&amp;z">'


def test_legend_is_filter_ui():
    import os
    tpl = open(os.path.join(os.path.dirname(__file__), '..', 'periodic', 'base_template.mustache')).read()
    assert '<button type="button" data-cat="{{class}}" aria-pressed="false"' in tpl
    assert 'data-cat="{{category}}"' in tpl  # tiles carry their category
    assert 'onchange="toggleESCFilter()"' in tpl and 'function applyFilters()' in tpl
    assert 'class="LegendLabels LegendChips"' in tpl  # small screens: chip bar above the grid
    assert '<details class="LegendBar">' in tpl  # collapsible, closed by default
    assert 'id="legend-reset"' not in tpl  # two legends: reset buttons by class, no duplicate id


def test_cloudfront_invalidation_covers_uploaded_paths():
    from unittest.mock import MagicMock
    from lambda_handler import invalidate_cloudfront
    cf = MagicMock()
    cf.create_invalidation.return_value = {'Invalidation': {'Id': 'I1'}}
    assert invalidate_cloudfront(['index_esc.html', 'index.html', 'index.html'], 'D1', cf) == 'I1'
    kwargs = cf.create_invalidation.call_args.kwargs
    assert kwargs['DistributionId'] == 'D1'
    assert kwargs['InvalidationBatch']['Paths'] == {'Quantity': 2, 'Items': ['/index.html', '/index_esc.html']}


def test_cloudfront_invalidation_skipped_without_id_or_uploads():
    from unittest.mock import MagicMock
    from lambda_handler import invalidate_cloudfront
    cf = MagicMock()
    assert invalidate_cloudfront(['index.html'], '', cf) is None
    assert invalidate_cloudfront([], 'D1', cf) is None
    cf.create_invalidation.assert_not_called()


def test_cloudfront_invalidation_error_fails_the_run():
    # A wrong ID or missing permission must reach the alarm, not just the log
    from unittest.mock import MagicMock
    from lambda_handler import invalidate_cloudfront
    cf = MagicMock()
    cf.create_invalidation.side_effect = Exception('AccessDenied')
    with pytest.raises(Exception, match='AccessDenied'):
        invalidate_cloudfront(['index.html'], 'D1', cf)
