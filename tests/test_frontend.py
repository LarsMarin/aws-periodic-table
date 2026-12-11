"""Frontend checks for the rendered page: standards mode, accessibility, no third-party requests, size."""
import os
import re

import pystache
import pytest

PERIODIC = os.path.join(os.path.dirname(__file__), '..', 'periodic')


def _luminance(hex_color):
    channels = [int(hex_color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    channels = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]


def contrast(a, b):
    high, low = sorted([_luminance(a), _luminance(b)], reverse=True)
    return (high + 0.05) / (low + 0.05)


@pytest.fixture(scope='module')
def html():
    import lambda_handler as L
    from base64_images import LOGO_DATA_URI, FAVICON_DATA_URI, FONT_DATA_URI
    with open(os.path.join(PERIODIC, 'base_template.mustache'), encoding='utf-8') as f:
        template = f.read()
    data = {
        'title': 'Periodic Table of Amazon Web Services', 'grid_rows': 10,
        'logo_data_uri': LOGO_DATA_URI, 'favicon_data_uri': FAVICON_DATA_URI, 'font_data_uri': FONT_DATA_URI,
        'show_esc_filter': True, 'esc_services_json': '[]',
        'categories': [{'name': 'Analytics', 'class': 'Analytics', 'color': L.colors[0],
                        'services': [{'name': 'Athena', 'symbol': 'A', 'row': 1, 'column': 1, 'full_name': 'Amazon Athena',
                                      'desc': 'Query data in S3 using SQL', 'prefix': 'Amazon',
                                      'link': 'https://aws.amazon.com/athena/', 'category': 'Analytics'}]}],
        'last_update': 'December 10, 2026', 'history_since': 'December 10, 2026',
        'data_sources': [{'filename': 'index.html', 'label': 'Directory', 'active': True},
                         {'filename': 'index_esc.html', 'label': 'ESC', 'active': False}],
    }
    return pystache.Renderer(search_dirs=[PERIODIC]).render(template, data)


def test_page_renders_in_standards_mode(html):
    assert html.lstrip().startswith('<!DOCTYPE html>')


def test_no_requests_to_google_fonts(html):
    # GDPR: loading fonts from Google sends every visitor's IP address to Google
    assert 'fonts.googleapis.com' not in html and 'fonts.gstatic.com' not in html
    assert re.search(r"@font-face\s*{[^}]*font-family:\s*'Yanone Kaffeesatz'[^}]*url\(data:font/woff2;base64,", html)
    assert "font-src data:" in html  # CSP allows the embedded font


def test_landmarks_and_heading(html):
    assert '<main' in html
    assert re.search(r'<h1[^>]*>\s*Periodic Table of Amazon Web Services', html)


def test_esc_toggle_has_accessible_name(html):
    toggle = re.search(r'<input[^>]*id="esc-filter-toggle"[^>]*>', html).group(0)
    assert 'aria-label="' in toggle


def test_logo_is_small():
    from base64_images import LOGO_DATA_URI
    assert LOGO_DATA_URI.startswith('data:image/webp;base64,')
    assert len(LOGO_DATA_URI) < 40_000  # was 334 KB, three quarters of the page


def test_category_colors_readable_on_black_tiles():
    import lambda_handler as L
    low = {c: round(contrast(c, '#000000'), 2) for c in L.colors if contrast(c, '#000000') < 4.5}
    assert not low, f"symbol text below WCAG AA 4.5:1 on black: {low}"


def test_orange_only_where_contrast_does_not_matter(html):
    # #f86b00 has 2.96:1 on white; the accessible shade is used for text and for text backgrounds
    assert contrast('#c15300', '#ffffff') >= 4.5
    css_and_markup = html.replace('<meta name="theme-color" content="#f86b00">', '')
    assert '#f86b00' not in css_and_markup.lower()


def test_search_field_filters_tiles(html):
    field = re.search(r'<input[^>]*id="service-search"[^>]*>', html).group(0)
    assert 'type="search"' in field and 'aria-label="' in field
    assert "params.get('q')" in html  # search term restored from the shareable #q= fragment


def test_tile_shows_full_name_and_description_on_hover(html):
    assert 'title="Amazon Athena: Query data in S3 using SQL"' in html


def test_default_tab_is_directory():
    import lambda_handler as L
    assert L.default_source(os.environ.get('PERIODIC_DATA_SOURCE_UNSET_FOR_TEST', 'directory')) == 'directory'
    import inspect
    assert "os.environ.get('PERIODIC_DATA_SOURCE', 'directory')" in inspect.getsource(L)


def test_logo_cropped_to_visible_area(html):
    # A square logo with white margins pushed the tabs ~100 px down
    import base64, io
    from PIL import Image
    from base64_images import LOGO_DATA_URI
    w, h = Image.open(io.BytesIO(base64.b64decode(LOGO_DATA_URI.split(',', 1)[1]))).size
    assert w > 3 * h
    img = re.search(r'<img[^>]*alt="tecRacer"[^>]*>', html).group(0)
    assert f'width="{w}"' in img and f'height="{h}"' in img  # reserves the space, no layout shift


def test_mobile_tab_bar_does_not_reflow_while_loading():
    # Flex-wrap moved tabs between rows while the HTML streamed in (layout shift on phones)
    with open(os.path.join(PERIODIC, 'base_template.mustache'), encoding='utf-8') as f:
        tpl = f.read()
    mobile = tpl[tpl.index('@media (max-width: 767px)'):]
    assert '.tabs { display: grid; grid-template-columns: 1fr 1fr;' in mobile
    assert '.service-search { grid-column: 1 / -1;' in mobile


def test_search_also_matches_tooltip_description(html):
    # "kafka" should also find services whose tooltip mentions it, not only the name
    js = html[html.index('function applyFilters'):html.index('function writeHash')]
    assert ".title" in js


def test_tile_animations_respect_reduced_motion(html):
    # Load-in wave, hover lift and filter fade; nothing moves for users who ask for reduced motion
    motion = html[html.index('@media (prefers-reduced-motion: no-preference)'):]
    motion = motion[:motion.index('/* end tile animations */')]
    assert 'transition: opacity' in motion and 'animation: tile-in' in motion
    assert '@media (hover: hover)' in motion and '.Service:hover' in motion
    assert 'transition' not in html[html.index('.Service {'):html.index('.Service.Program')]  # only inside the media query
    assert re.search(r'class="Service[^>]*style="[^"]*--col: 1; --row: 1;', html)  # diagonal wave delay
    assert 'calc((var(--row, 0) + var(--col, 0)) * 14ms)' in motion
    assert 'scale(.6)' in motion and 'scale(1.05)' in motion  # pop with a small overshoot


def test_original_author_is_credited(html):
    # The project started as Jerry Hargrove's aws-periodic-table (2019)
    original = 'https://github.com/Dad-0ps/aws-periodic-table'
    footer = html[html.index('class="FooterContent"'):]
    assert 'Jerry Hargrove' in footer and original in footer
    with open(os.path.join(PERIODIC, '..', 'README.md'), encoding='utf-8') as f:
        readme = f.read()
    assert 'Jerry Hargrove' in readme and original in readme


def test_footer_links_do_not_break_inside():
    # On phones "Inspired by the original by Jerry Hargrove" broke between first and last name
    with open(os.path.join(PERIODIC, 'base_template.mustache'), encoding='utf-8') as f:
        tpl = f.read()
    block = tpl[tpl.index('.FooterContent a {'):]
    assert 'white-space: nowrap' in block[:block.index('}')]


def test_credit_is_a_small_separate_line(html):
    # No separator dangling at a line end; the credit is a quiet note, not a third main link
    footer = html[html.index('class="FooterContent"'):]
    credit = footer.index('Jerry Hargrove')
    assert 'FooterSeparator' not in footer[footer.rindex('Datenschutz', 0, credit):credit]
    assert '<div class="FooterCredit">' in footer
    css = html[html.index('.FooterCredit {'):]
    assert 'font-size: .75rem' in css[:css.index('}')]


SW_HARNESS = r"""
const handlers = {};
const self = {addEventListener: (t, f) => { handlers[t] = f; }};
const caches = {match: async () => new Response('cached')};
let online = true;
const fetched = [];
const fetch = async (req, init) => {
  fetched.push({url: req.url, init: init !== undefined});
  if (!online) throw new TypeError('offline');
  return new Response('network');
};
eval(process.argv[1]);
const run = async (url, mode) => {
  let p;
  handlers.fetch({request: {url, mode}, respondWith: r => { p = r; }});
  return (await p).text();
};
(async () => {
  const out = {};
  out.page = await run('/index_esc.html', 'navigate');
  out.asset = await run('/icon-192.png', 'no-cors');
  online = false;
  out.offline = await run('/index.html', 'navigate');
  out.fetched = fetched;
  console.log(JSON.stringify(out));
})();
"""


@pytest.mark.skipif(not __import__('shutil').which('node'), reason='node not installed')
def test_service_worker_loads_pages_from_the_network_so_every_page_view_is_logged():
    import json
    import subprocess
    import lambda_handler as L
    sw = L.generate_service_worker('2026-12-09')
    out = json.loads(subprocess.run(['node', '-e', SW_HARNESS, sw], capture_output=True, text=True,
                                    check=True).stdout)
    assert out['page'] == 'network'  # tab switch reaches CloudFront and lands in the access log
    # the original request, no init: an init resets the Referer to sw.js and hides where the visitor came from
    assert out['fetched'][0] == {'url': '/index_esc.html', 'init': False}
    assert out['asset'] == 'cached'  # icons and manifest stay cache-first
    assert out['offline'] == 'cached'  # offline still works


def test_pages_are_revalidated_by_the_browser_on_every_view(monkeypatch):
    from unittest.mock import MagicMock
    import lambda_handler as L
    s3 = MagicMock()
    monkeypatch.setattr(L, 's3', s3)
    monkeypatch.setattr(L, 'invalidate_cloudfront', MagicMock())
    L.publish_html({'index.html': '<a>'}, 'bucket')
    # max-age=0: every view asks CloudFront (mostly a 304) and lands in the access log
    assert s3.put_object.call_args.kwargs['CacheControl'] == 'public, max-age=0, s-maxage=3600'


def test_tab_links_are_absolute_so_they_work_on_the_404_page(html):
    # unknown paths like /a/b show index.html: a relative link would point to /a/index_esc.html
    hrefs = re.findall(r'<a href="([^"]*)" class="tab', html)
    assert hrefs == ['/index.html', '/index_esc.html']


def test_tab_pages_link_to_the_history(html):
    assert 'href="/history.html"' in html


def test_history_link_sits_in_the_header_below_the_last_update(html):
    # in the footer alone nobody saw it
    header = html[html.index('<h1 class="Title">'):html.index('<main')]
    assert 'href="/history.html"' in header and header.index('Last Update') < header.index('/history.html')


def test_header_history_link_is_a_button(html):
    # a plain text link was overlooked; a button stands out
    header = html[html.index('<h1 class="Title">'):html.index('<main')]
    assert '<a href="/history.html" class="history-button">' in header
    assert re.search(r'\.history-button\s*\{[^}]*background-color:\s*#c15300', html)


def test_history_button_says_since_when(html):
    assert '<a href="/history.html" class="history-button">What changed since December 10, 2026</a>' in html
