import os, sys
# Add lib directory to path
sys.path.append(os.path.join(os.path.dirname(__file__), 'lib'))

import re, json, boto3, pystache, gzip, colorsys
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from urllib.parse import urljoin, urlparse
from bs4 import BeautifulSoup
from requests import get

# Import embedded images
from base64_images import LOGO_DATA_URI, FAVICON_DATA_URI, FONT_DATA_URI
from botocore.exceptions import ClientError
import history

# Optional: Wählen Sie Datenquelle und Verzeichnis-API-Größe über die Umgebung
# Unterstützte Quellen: scrape, directory, esc (merged verhält sich derzeit wie directory)
SUPPORTED_SOURCES = ['scrape', 'directory', 'esc']
def default_source(value):
    """Source of index.html; 'merged' is an alias of 'directory'."""
    value = {'merged': 'directory'}.get(value, value)
    if value not in SUPPORTED_SOURCES:
        print(f"WARNING: unknown PERIODIC_DATA_SOURCE {value!r} - using 'directory'")
        return 'directory'
    return value


# Directory is the most complete global tab, so index.html shows it unless configured otherwise
DEFAULT_SOURCE = default_source(os.environ.get('PERIODIC_DATA_SOURCE', 'directory'))

# AWS Products Directory endpoint base (pagination handled by fetch_directory_items)
AWS_PRODUCTS_API_BASE = (
    "https://aws.amazon.com/api/dirs/items/search?"
    "item.directoryId=products-cards-interactive-aws-products-ams"
    "&item.locale=en_US"
    "&tags.id=GLOBAL%23local-tags-aws-products-type%23service%7CGLOBAL%23local-tags-aws-products-type%23feature"
    "&sort_by=item.dateCreated&sort_order=asc"
)

# Common HTTP headers to mimic a browser (helps aws.com endpoints return full data)
HEADERS = {
  'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/119.0.0.0 Safari/537.36',
  'Accept': 'application/json, text/plain, */*',
  'Accept-Language': 'en-US,en;q=0.9',
  'Referer': 'https://aws.amazon.com/products/',
}

bucket = os.environ.get('bucket', '')
key = os.environ.get('key', 'index.html')
key_prefix = key.rsplit('.', 1)[0] if '.' in key else key

# Initialisiere S3-Client
s3 = boto3.client('s3')

# CloudFront distribution to invalidate after upload (optional, as in deploy.sh)
cloudfront_id = os.environ.get('cloudfront_id', '')


def invalidate_cloudfront(paths, distribution_id=None, client=None):
    """Invalidate the uploaded HTML paths so the monthly run is visible at once."""
    distribution_id = cloudfront_id if distribution_id is None else distribution_id
    if not distribution_id or not paths:
        return None
    client = client or boto3.client('cloudfront')
    items = sorted({'/' + p.lstrip('/') for p in paths})
    # Errors propagate: a wrong ID or missing permission must fail the run and reach the alarm
    resp = client.create_invalidation(
        DistributionId=distribution_id,
        InvalidationBatch={'Paths': {'Quantity': len(items), 'Items': items},
                           'CallerReference': f"periodic-{datetime.now().strftime('%Y%m%d%H%M%S%f')}"})
    inv_id = resp['Invalidation']['Id']
    print(f"CloudFront invalidation {inv_id} started for {items}")
    return inv_id

# Reserve keywords for special cases, including single and 3-letter symbols
reserved_symbols = {
  "Mx"  : "Apache MXNet on AWS",
  "Tf"  : "TensorFlow on AWS",
  "Eks" : "Elastic Container Service for Kubernetes",
  "Ecs" : "Elastic Container Service",
  "Db"  : "DocumentDB",
  "53"  : "Route 53",
  "X"   : "X-Ray",
  "Ami" : "Deep Learning AMIs",
  "Phd" : "Personal Health Dashboard",
  "Cs"  : "CloudSearch",
  "L"   : "Lambda",
  "S3"  : "Simple Storage Service",
  "A"   : "Athena",
  "Vpc" : "VPC",
  "Ec2" : "EC2",
  "C9"  : "Cloud9",
  "Gt"  : "SageMaker Ground Truth",
  "Sns" : "Simple Notification Service",
  "Sqs" : "Simple Queue Service",
  "Hsm" : "CloudHSM",
  "Ebs" : "Elastic Block Store",
  "Cli" : "Command Line Interface",
  "Cf"  : "CloudFront",
  "Cm"  : "Cloud Map",
  "Gl"  : "S3 Glacier",
  "Sdk" : "Tools and SDKs",
  "Lx"  : "Lex",
  "M"   : "Macie",
  "K"   : "Managed Streaming for Kafka",
  "Emr" : "EMR",
  "F"   : "Fargate"
}

# For reverse lookup
reserved_services = dict(map(reversed, reserved_symbols.items()))

# Some names are just to long to display, shorten them here
preferred_names = {
  "Elastic Container Service for Kubernetes": "ECS for Kubernetes",
  "Serverless Application Repository":"Serverless App Repo"
}

ESC_DOCS_BASE = 'https://docs.aws.eu'
DOCS_GLOBAL_BASE = 'https://docs.aws.amazon.com'

# Cross-cutting cards on the docs landing pages: a service listed there and in a specific card
# (S3 under "Serverless" and "Storage") belongs to the specific one.
_WEAK_DOC_CARDS = {'serverless', 'general reference', 'decision guides', 'partner central',
                   'customer enablement services', 'aws management console'}

# ESC catalog cache: loaded once per Lambda execution
_ESC_CATALOG = None


def _parse_esc_catalog(xml_data, base=ESC_DOCS_BASE):
    """Services from the 'Product guides & references' section of a docs landing page
    (docs.aws.eu or docs.aws.amazon.com). Returns [{name, category, link, desc}].
    Services are cross-listed: the first specific card wins over cross-cutting ones (_WEAK_DOC_CARDS)."""
    if '<!DOCTYPE' in xml_data or '<!ENTITY' in xml_data:
        raise ValueError('ESC catalog XML contains a DTD - refusing to parse (entity expansion)')
    root = ET.fromstring(xml_data)
    catalog, by_key = [], {}
    for section in root.iter('section'):
        if section.get('id') != 'products':
            continue
        for card in section.iter('list-card'):
            category = ' '.join((card.findtext('title') or '').split())
            for item in card.iter('list-card-item'):
                name = ' '.join((item.findtext('title') or '').split())
                key = service_key(name)
                if not name or is_non_service(name):
                    continue
                if key in by_key:
                    first = by_key[key]
                    if (_category_key(first['category']) in _WEAK_DOC_CARDS
                            and _category_key(category) not in _WEAK_DOC_CARDS):
                        first['category'] = category
                    continue
                by_key[key] = {
                    'name': name,
                    'category': category,
                    'link': urljoin(base + '/', item.get('href', '')),
                    'desc': ' '.join((item.findtext('abstract') or '').split()),
                }
                catalog.append(by_key[key])
    return catalog


def fetch_docs_catalog(base):
    """Catalog of a docs landing page; the page embeds its content as URL-encoded XML."""
    import urllib.parse
    response = get(base + '/', headers=HEADERS, timeout=20)
    response.raise_for_status()
    xml_input = BeautifulSoup(response.content, 'html.parser').find('input', {'id': 'landing-page-xml'})
    if not xml_input or not xml_input.get('value'):
        return []
    return _parse_esc_catalog(urllib.parse.unquote(xml_input['value']), base)


def load_esc_catalog():
    """
    Load the services available in AWS European Sovereign Cloud from docs.aws.eu.
    Falls back to esc_services.json if the dynamic fetch fails.
    """
    global _ESC_CATALOG
    if _ESC_CATALOG is not None:
        return _ESC_CATALOG
    try:
        print("Fetching ESC services from docs.aws.eu...")
        catalog = fetch_docs_catalog(ESC_DOCS_BASE)
        if len(catalog) >= 50:  # Expect at least 50 real services
            print(f"Fetched {len(catalog)} ESC services dynamically")
            _ESC_CATALOG = catalog
            return catalog
        print(f"WARNING: docs.aws.eu returned only {len(catalog)} services")
    except Exception as e:
        print(f"WARNING: docs.aws.eu fetch failed: {e}")

    print("Using fallback ESC service list from esc_services.json")
    try:
        esc_json_path = os.path.join(os.path.dirname(__file__), 'esc_services.json')
        with open(esc_json_path, 'r', encoding='utf-8') as f:
            esc_data = json.load(f)
        warning = check_esc_freshness(esc_data.get('updated', ''))
        if warning:
            print(warning)
        # Older files list bare names; keep them usable
        catalog = [e if isinstance(e, dict) else
                   {'name': e, 'category': 'Other', 'link': ESC_DOCS_BASE + '/', 'desc': ''}
                   for e in esc_data.get('services', [])]
        catalog = [e for e in catalog if not is_non_service(e['name'])]
        print(f"Loaded {len(catalog)} services from esc_services.json")
        _ESC_CATALOG = catalog
        return catalog
    except Exception as e:
        print(f"ERROR: Failed to load esc_services.json: {e}")
    return []


def load_esc_services():
    """Names of all ESC services (used for the ESC highlight filter on the global tabs)."""
    return {e['name'] for e in load_esc_catalog()}

# Default colors
# Symbol text sits on black tiles: every color needs at least 4.5:1 against #000 (WCAG AA).
colors = ["#99639d", "#878541", "#458741", "#9f676a",
          "#cf4651", "#3ac92d", "#5d6fd5", "#c9762d",
          "#ef8d22", "#6962f4", "#ef22e5", "#e5ef22",
          "#fcc438", "#9648fc", "#fc38a7", "#a7fc38",
          "#7ab648", "#ba5382", "#b66548", "#48adb6",
          "#3aa6dd", "#dd703a", "#ddc23a", "#ab44df",
          "#9a9a9a"]

# Canonical categories, each with a fixed palette color so a category looks the same on every tab.
CANONICAL_CATEGORIES = [
    "Analytics", "Application Integration", "Artificial Intelligence", "Business Applications",
    "Cloud Financial Management", "Compute", "Containers", "Databases", "Developer Tools",
    "End User Computing", "Front-End Web & Mobile", "Games", "Internet of Things",
    "Management & Governance", "Media Services", "Migration & Transfer", "Multicloud & Hybrid",
    "Networking & Content Delivery", "Quantum Technologies", "Satellite",
    "Security, Identity & Compliance", "Storage", "Blockchain", "Other",
    "Programs & Offerings",  # gray, shown last, dashed tiles
]
PROGRAMS_CATEGORY = "Programs & Offerings"
assert len(CANONICAL_CATEGORIES) <= len(colors)


def _category_key(name):
    return re.sub(r'[^a-z0-9]+', ' ', (name or '').lower()).strip()


# Category names, slugs and doc headings from all sources -> canonical name
_CATEGORY_SYNONYMS = {_category_key(c): c for c in CANONICAL_CATEGORIES}
_CATEGORY_SYNONYMS.update({
    'artificial intelligence ai': 'Artificial Intelligence', 'machine learning': 'Artificial Intelligence',
    'ai ml': 'Artificial Intelligence', 'ai': 'Artificial Intelligence',
    'networking': 'Networking & Content Delivery', 'networking content dev': 'Networking & Content Delivery',
    'security': 'Security, Identity & Compliance', 'security identity': 'Security, Identity & Compliance',
    'cryptography pki': 'Security, Identity & Compliance',
    'data analytics': 'Analytics',
    'end user computing euc': 'End User Computing', 'euc': 'End User Computing',
    'migration': 'Migration & Transfer', 'migration modernization': 'Migration & Transfer',
    'management tools': 'Management & Governance', 'mgmt govern': 'Management & Governance',
    'operations': 'Management & Governance', 'cloud operations': 'Management & Governance',
    'aws management console': 'Management & Governance', 'general reference': 'Management & Governance',
    'architecture strategy': 'Management & Governance', 'arch strategy': 'Management & Governance',
    'game tech': 'Games', 'mobile': 'Front-End Web & Mobile', 'database': 'Databases',
    'aerospace satellite': 'Satellite', 'cost mgmt': 'Cloud Financial Management',
    'serverless': 'Compute', 'devtools': 'Developer Tools',
    'app integration': 'Application Integration', 'business apps': 'Business Applications',
    'iot': 'Internet of Things', 'quantum': 'Quantum Technologies',
    'customer experience': 'Business Applications', 'supply chain': 'Business Applications',
    'marketplace': 'Other', 'aws marketplace listing': 'Other',
    'compute hpc': 'Compute', 'game development': 'Games', 'quantum computing': 'Quantum Technologies',
    'internet of things iot': 'Internet of Things',
})


def canonical_category(name):
    return _CATEGORY_SYNONYMS.get(_category_key(name)) or (name or '').strip() or 'Other'


def category_class(cname):
    return re.sub(r"[^A-Za-z0-9-]", '', cname)  # must be a valid CSS class


def category_color(cname):
    if cname in CANONICAL_CATEGORIES:
        return colors[CANONICAL_CATEGORIES.index(cname)]
    print(f"WARNING: unknown category {cname!r} - add it to _CATEGORY_SYNONYMS")
    hue = (sum(map(ord, cname)) * 0.618033988749895) % 1  # stable color derived from the name
    r, g, b = colorsys.hls_to_rgb(hue, 0.5, 0.65)
    return '#%02x%02x%02x' % (int(r * 255), int(g * 255), int(b * 255))


def new_category(cname):
    return {"name": cname, "services": [], "color": category_color(cname), "class": category_class(cname)}


def safe_link(link):
    """Links come from third-party pages: allow https only (no javascript:/data: URLs)."""
    if link and urlparse(link).scheme == 'https':
        return link
    if link:
        print(f"WARNING: dropped non-https link {link!r}")
    return ''


def script_json(value):
    """JSON safe to embed in an inline <script> (no </script> or HTML breakout)."""
    return json.dumps(value).replace('<', '\\u003c').replace('>', '\\u003e').replace('&', '\\u0026')


# Renamed services whose sources still show the old name (service_key -> current full name)
_RENAMED = {'devops agent': 'AWS Ops Agent'}  # aws.amazon.com/devops-agent/ -> /ops-agent/


def make_service(full_name, desc, link, cclass, symbols):
    full_name = _RENAMED.get(service_key(full_name), full_name)
    prefix, clean_name = parse_name(full_name)
    clean_name = _ESC_SHORT_NAMES.get(clean_name, clean_name)
    symbol = create_symbol(symbols, clean_name)
    clean_name = preferred_names.get(clean_name, clean_name)
    return {
        'name': clean_name,
        'full_name': full_name,  # Original full name for ESC filtering
        'desc': desc,
        'link': safe_link(link),
        'prefix': prefix,
        'symbol': symbol,
        'category': cclass,
        'long': len(clean_name) > 11,
        'reallong': len(clean_name) > 20,
        'program': is_program(full_name),
    }

# Parse prefix and name
# service_key -> 'AWS' | 'Amazon', learned from Directory API titles (filled by get_data_from_directory,
# which lambda_handler runs before the other sources). Scraped nav titles carry no prefix.
# Seeded with official prefixes of services the Directory API does not list.
_KNOWN_PREFIXES = {
    'billing & cost management': 'AWS', 'resource explorer': 'AWS', 'internet of things': 'AWS',
    'software development kits': 'AWS', 'elemental inference': 'AWS', 'b2b data interchange': 'AWS',
    'elastic vmware service': 'Amazon', 'fsx for netapp ontap': 'Amazon', 'relational database service': 'Amazon',
    'workspaces desktop as a service': 'Amazon', 'workspaces secure browser': 'Amazon',
}


def parse_name(name):
    search = re.search(r"(AWS|Amazon)*\s*(.*)", name)
    # Unknown prefix stays empty: "Elastic Load Balancing" or "Kiro" have none
    # The prefix learned from the Directory API wins: the nav says "AWS EMR", the service is Amazon EMR
    prefix = _KNOWN_PREFIXES.get(service_key(name)) or search.group(1) or ''
    name = search.group(2)
    name = re.sub(r"\s*\([^)]*\)", "", name).strip()  # keep text after "(MSK)", e.g. "Serverless"
    return prefix, name

def strip_prefix(name):
    """Strip 'AWS ' or 'Amazon ' prefix for normalized ESC matching."""
    if not name:
        return name
    return re.sub(r'^\s*(AWS|Amazon)\s+', '', name).strip()


def _normalize_for_esc(name):
    """Strip prefix and trailing parenthetical abbreviation, e.g. '(S3)', '(AWS CDK)'."""
    n = strip_prefix(name)
    return re.sub(r'\s*\([^)]+\)\s*$', '', n).strip()


# ponytail: explicit alias dict for services where Directory API uses abbreviations
# but ESC list uses full names. Only needed when normalization cannot bridge the gap.
_ESC_SHORT_NAMES = {
    'Elastic Compute Cloud': 'EC2',
    'Relational Database Service': 'RDS',
    'Virtual Private Cloud': 'VPC',
    'Virtual Private Network': 'VPN',
}
_ESC_NAME_ALIASES = {short: full for full, short in _ESC_SHORT_NAMES.items()}
_ESC_NAME_ALIASES.update({  # names used by Directory API / scraped nav -> docs.aws.eu
    'End User Messaging': 'End User Messaging SMS',
    'S3': 'Simple Storage Service',
    'Billing & Cost Management': 'Billing and Cost Management',
})

# Category for services the AWS docs do not list or file only under a cross-cutting card
# (match_key -> canonical category). Everything else takes its category from the AWS docs.
_CATEGORY_OVERRIDES = {
    'graviton': 'Compute',  # processor family; the Directory API tags it as AI
    'q': 'Artificial Intelligence',  # docs file Amazon Q under "AWS Management Console"
}
_MATCH_ALIASES = {k.lower(): v.lower() for k, v in _ESC_NAME_ALIASES.items()}


def match_key(name):
    """service_key that also bridges abbreviations: 'Amazon EC2' == 'Amazon Elastic Compute Cloud'."""
    key = service_key(name)
    return _MATCH_ALIASES.get(key, key)


def docs_category_map(catalog):
    """match_key -> canonical category from a docs catalog; cross-cutting and unknown cards are skipped."""
    cat_map = {}
    for entry in catalog:
        cname = canonical_category(entry['category'])
        if _category_key(entry['category']) not in _WEAK_DOC_CARDS and cname in CANONICAL_CATEGORIES:
            name = _RENAMED.get(service_key(entry['name']), entry['name'])  # docs may lag a rename
            cat_map.setdefault(match_key(name), cname)
    return cat_map


def load_docs_categories():
    """Categories of the global AWS docs (docs.aws.amazon.com), so a service sits in the same
    category on every tab. Falls back to the snapshot docs_categories.json."""
    try:
        cat_map = docs_category_map(fetch_docs_catalog(DOCS_GLOBAL_BASE))
        if len(cat_map) >= 100:
            print(f"Loaded {len(cat_map)} service categories from {DOCS_GLOBAL_BASE}")
            return cat_map
        print(f"WARNING: only {len(cat_map)} categories from {DOCS_GLOBAL_BASE}")
    except Exception as e:
        print(f"WARNING: docs categories fetch failed: {e}")
    path = os.path.join(os.path.dirname(__file__), 'docs_categories.json')
    with open(path, encoding='utf-8') as f:
        print("Using docs_categories.json snapshot")
        return json.load(f)['categories']


def apply_categories(periodic, cat_map):
    """Move every service into its AWS-docs category (overrides first); programs stay in their category."""
    regrouped = {c['name']: new_category(c['name']) for c in periodic['categories']}
    for cat in periodic['categories']:
        for s in cat['services']:
            cname = cat['name']
            if cname != PROGRAMS_CATEGORY:
                key = match_key(s['full_name'])
                cname = _CATEGORY_OVERRIDES.get(key) or cat_map.get(key) or cname
            target = regrouped.setdefault(cname, new_category(cname))
            s['category'] = target['class']
            target['services'].append(s)
    periodic['categories'] = sorted((c for c in regrouped.values() if c['services']),
                                    key=lambda c: c['name'] == PROGRAMS_CATEGORY)

# Programs, features, instance types, docs pages and duplicates that are not services.
# Matched case-insensitively on the normalized name (no AWS/Amazon prefix, no trailing parenthetical).
NON_SERVICES = {n.lower() for n in [
    # Directory API: features and duplicates of other entries
    'Control Tower Data Residency Guardrails', 'The next generation of Amazon SageMaker',
    'Automated data-prep for Amazon QuickSight Q', 'EC2 C7g Instances & Graviton3',
    'EC2 Spot Instances', 'NVIDIA GPU-based Amazon EC2 Instances',
    'FSx Intelligent-Tiering for FSx for OpenZFS', 'MemoryDB Multi-Region',
    'Q in AWS Supply Chain', 'Q Developer Code Reviewer', 'Q Developer Code Comprehension',
    'Q Code Transformation', 'Q in QuickSight', 'Q Business index', 'Trainium2',
    'S3 Express One Zone', 'Personal Health Dashboard',
    # Scraped navigation: umbrella entries duplicating the individual tiles
    'The Amazon Connect Family', 'Internet of Things',
    # docs.aws.eu: documentation pages and tools
    'Service Endpoints', 'Security Documentation', 'Pricing Calculator', 'Tools for PowerShell',
]}


# Discontinued services the sources still list. Evidence (checked 2026-12-04): "End of support notice"
# on the product page or user guide, or the product page redirects to aws.amazon.com or to a successor.
DISCONTINUED = {n.lower() for n in [
    'Chime', 'Proton', 'Pinpoint', 'App Mesh',  # end-of-support notices (Feb, Oct, Oct, Sep 2026)
    'QLDB', 'Quantum Ledger Database', 'Elastic Transcoder', 'IoT Button',  # page redirects to successor
    'DeepComposer', 'Dash Cart', 'FinSpace', 'Lookout for Equipment', 'Lookout for Metrics',
    'Lookout for Vision', 'Elemental MediaStore', 'MediaStore', 'Nimble Studio', 'One Enterprise',
]}

# Programs and offerings (not services): shown in their own category with dashed tiles.
PROGRAMS = {n.lower() for n in [
    'Migration Acceleration Program', 'Experience-Based Acceleration',
    'Optimization and Licensing Assessment', 'WorkSpaces for VDI partners', 'Buy with AWS',
]}


def is_program(name):
    return service_key(name) in PROGRAMS


def is_non_service(name):
    n = service_key(name)
    return n in NON_SERVICES or n in DISCONTINUED or n.startswith('sdk for ')


def service_key(name):
    """Dedupe key: 'AWS Control Tower' and 'Control Tower' are the same service."""
    return _normalize_for_esc(name).lower()

def check_esc_freshness(updated_str):
    """Return warning string if esc_services.json fallback is >30 days old, else None."""
    if not updated_str:
        return None
    try:
        from datetime import date
        updated_date = date.fromisoformat(updated_str)
        days_old = (date.today() - updated_date).days
        if days_old > 30:
            return (f"WARNING: esc_services.json fallback is {days_old} days old "
                    f"(updated: {updated_str}). Refresh the file.")
    except ValueError:
        pass
    return None


def fetch_directory_items():
    """Fetch all items from AWS Directory API.
    ponytail: AWS API silently returns 0 when 'from=' is passed — no cursor pagination.
    Single request with size=500 (safe ceiling above current ~267 items).
    """
    url = f"{AWS_PRODUCTS_API_BASE}&size=500"
    try:
        resp = get(url, headers=HEADERS, timeout=20)
        resp.raise_for_status()
        items = resp.json().get('items', [])
    except Exception as e:
        print(f"Failed to fetch directory API: {e}")
        return []
    if len(items) >= 500:
        print(f"WARNING: Directory API returned {len(items)} items (= size limit) — may be truncated, raise size")
    else:
        print(f"Fetched {len(items)} items from Directory API")
    return items


def generate_manifest():
    return json.dumps({
        "name": "Periodic Table of Amazon Web Services",
        "short_name": "AWS Table",
        "description": "All AWS services in one periodic table",
        "start_url": "/index.html",
        "display": "standalone",
        "background_color": "#ffffff",
        "theme_color": "#f86b00",
        "icons": [
            {"src": "/icon-192.png", "sizes": "192x192", "type": "image/png"},
            {"src": "/icon-512.png", "sizes": "512x512", "type": "image/png"}
        ]
    }, indent=2)


def generate_service_worker(cache_version):
    return (
        f"const CACHE = 'aws-periodic-{cache_version}';\n"
        "const FILES = ['/', '/index.html', '/index_directory.html',\n"
        "               '/index_scrape.html', '/index_esc.html', '/manifest.json'];\n"
        "\n"
        "self.addEventListener('install', e => e.waitUntil(\n"
        "  caches.open(CACHE).then(c => c.addAll(FILES.map(f => new Request(f, {cache: 'reload'})))).then(() => self.skipWaiting())\n"
        "));\n"
        "\n"
        "self.addEventListener('activate', e => e.waitUntil(\n"
        "  caches.keys().then(keys => Promise.all(\n"
        "    keys.filter(k => k !== CACHE).map(k => caches.delete(k))\n"
        "  )).then(() => self.clients.claim())\n"
        "));\n"
        "\n"
        "// pages network-first: fresh data, and every page view reaches the CloudFront access log.\n"
        "// No fetch init: it would reset the Referer to sw.js. Pages are max-age=0, so the browser revalidates.\n"
        "self.addEventListener('fetch', e => e.respondWith(\n"
        "  e.request.mode === 'navigate'\n"
        "    ? fetch(e.request).catch(() => caches.match(e.request))\n"
        "    : caches.match(e.request).then(r => r || fetch(e.request))\n"
        "));\n"
    )


def upload_pwa_assets(bucket_name, cache_version):
    """Upload manifest.json, sw.js and icon PNGs to S3 root."""
    text_assets = [
        ('manifest.json',  generate_manifest(),                   'application/json',        'public, max-age=86400'),
        ('sw.js',          generate_service_worker(cache_version), 'application/javascript',  'public, max-age=0, must-revalidate'),
    ]
    for key, content, content_type, cache_control in text_assets:
        s3.put_object(
            Bucket=bucket_name, Key=key,
            Body=content.encode('utf-8'),
            ContentType=content_type,
            CacheControl=cache_control,
        )
        print(f"Uploaded {key}")

    icons_dir = os.path.join(os.path.dirname(__file__), 'img')
    for icon_file in ['icon-192.png', 'icon-512.png']:
        icon_path = os.path.join(icons_dir, icon_file)
        if os.path.exists(icon_path):
            with open(icon_path, 'rb') as f:
                s3.put_object(
                    Bucket=bucket_name, Key=icon_file,
                    Body=f.read(),
                    ContentType='image/png',
                    CacheControl='public, max-age=2592000',
                )
            print(f"Uploaded {icon_file}")
        else:
            print(f"WARNING: {icon_path} not found — run create_base64_images.py first")


# Create a symbol, roughly:
# 1. Use a pre-defined symbol
# 2. Create a 2 letter symbol using first letters of words in name
# 3. Create a 2 letter symbol using fallback sequence if needed (handles 1-letter names)
def create_symbol(symbols, name):
    """Unique symbol within one tab (`symbols` maps symbol -> name for that tab)."""
    reserved = reserved_services.get(name)
    if reserved and reserved not in symbols:
        symbols[reserved] = name
        return reserved

    def free(candidate):
        # Reserved symbols stay free for their own service
        return candidate not in symbols and candidate not in reserved_symbols

    cleaned = re.sub(r"[&,-/.]", '', name)
    words = [w for w in cleaned.split(' ') if w and not w.islower()]
    chars = "".join([w[0:1] for w in words] + [w[1:] for w in words if len(w) > 1])

    candidates = [first.upper() + char.lower()
                  for idx, first in enumerate(chars) for char in chars[idx + 1:]]
    if chars:
        first_up = chars[0].upper()
        candidates += [first_up] + [first_up + suf for suf in
                                    'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789']
    for candidate in candidates:
        if free(candidate):
            symbols[candidate] = name
            return candidate

    print("Couldn't generate symbol for %s: %s" % (name, chars))
    return ""

def directory_category(item_obj):
    """Canonical category of a Directory API item. The badge is the category the card shows;
    the tags also list secondary categories (CloudHSM: 'Storage'), so they only fill in."""
    candidates = []
    badge = item_obj.get('item', {}).get('additionalFields', {}).get('badge')
    if isinstance(badge, str):
        try:
            vals = json.loads(badge).get('value')
            candidates += vals[:1] if isinstance(vals, list) else []
        except (ValueError, AttributeError):
            pass
    tags = item_obj.get('tags', [])
    for namespace in ('GLOBAL#aws-technology-categories', 'GLOBAL#aws-tech-category'):
        candidates += [t.get('name') for t in tags if t.get('tagNamespaceId') == namespace and t.get('name')]
    for cand in candidates:
        if canonical_category(cand) in CANONICAL_CATEGORIES:
            return canonical_category(cand)
    return 'Other'


def order_directory_items(items):
    """Featured cards (hp=fa) and cards without category tags last: the dedupe keeps the first item, and
    those duplicates point to other pages ('SageMaker AI' -> /sagemaker/studio/ or /sagemaker/).
    Some services exist only as such cards, so they are kept, just ordered last."""
    def rank(it):
        featured = 'hp=fa' in (it.get('item', {}).get('additionalFields', {}).get('ctaLink') or '')
        untagged = not any('categor' in (t.get('tagNamespaceId') or '') for t in it.get('tags', []))
        return featured, untagged
    return sorted(items, key=rank)


# Minimum sizes of a healthy source; less means the source failed or changed (about 280 and 105 today)
MIN_DIRECTORY_ITEMS = 150
MIN_SCRAPE_SERVICES = 60


# Funktion zum Sammeln von Daten aus der Verzeichnis-API
def get_data_from_directory():
    periodic = {'categories': [], 'title': "Periodic Table of Amazon Web Services",
              'description': "AWS Services from Directory API"}
    
    # Symbols already used
    symbols = {}
    
    # Services already processed
    names = {}
    
    # Use AWS Products Directory endpoint to get services/features
    items = order_directory_items(fetch_directory_items())
    if len(items) < MIN_DIRECTORY_ITEMS:
        # Otherwise the tab would be rebuilt from the scrape and ESC entries and look plausible
        raise RuntimeError(f"Directory API returned only {len(items)} items (about 280 expected)")

    for it in items:
        title = (it.get('item', {}).get('additionalFields', {}).get('title') or '').strip()
        m = re.match(r'(AWS|Amazon)\s', title)
        if m:
            # Also learn the abbreviation ("... (S3)" -> "S3") and the name without "Elemental"
            abbrev = re.search(r'\(([^)]+)\)\s*$', title)
            keys = [service_key(title), re.sub(r'^elemental ', '', service_key(title))]
            for key in keys + ([abbrev.group(1).lower()] if abbrev else []):
                _KNOWN_PREFIXES.setdefault(key, m.group(1))


    categories_by_name = {}

    for it in items:
        fields = it.get('item', {}).get('additionalFields', {})

        # Prefer human-readable title from additionalFields
        name = (
            fields.get('title')
            or fields.get('productTitle')
            or fields.get('cardTitle')
            or it.get('item', {}).get('title')
        )
        # Fallback: derive from the slug "item.name" if needed
        if not name:
            slug = it.get('item', {}).get('name')
            if isinstance(slug, str) and slug:
                name = slug.replace('-', ' ').replace('_', ' ').title()

        if not name:
            # Still no usable name, skip this entry
            continue

        name = name.strip()
        if is_non_service(name) or service_key(name) in names:
            continue
        names[service_key(name)] = 1

        # Description: prefer rich body text, strip HTML tags if present
        desc = fields.get('body') or fields.get('blurb') or fields.get('description') or ''
        if isinstance(desc, str) and '<' in desc and '>' in desc:
            try:
                desc = BeautifulSoup(desc, 'html.parser').get_text(" ", strip=True)
            except Exception:
                pass

        # Link: prefer CTA link, then other known link fields
        link = (
            fields.get('ctaLink')
            or fields.get('primaryCTALink')
            or fields.get('secondaryCTALink')
            or fields.get('url')
        )
        if not link:
            lnk = fields.get('link') or fields.get('learnMoreLink')
            if isinstance(lnk, dict):
                link = lnk.get('href')
            elif isinstance(lnk, str):
                link = lnk

        # Determine category
        cname = PROGRAMS_CATEGORY if is_program(name) else directory_category(it)
        if cname not in categories_by_name:
            categories_by_name[cname] = new_category(cname)
        categories_by_name[cname]['services'].append(
            make_service(name, desc, link, categories_by_name[cname]['class'], symbols))

    # Append categories in insertion order, programs last
    for cat in sorted(categories_by_name.values(), key=lambda c: c['name'] == PROGRAMS_CATEGORY):
        if cat['services']:
            periodic['categories'].append(cat)
            
    return periodic

# Funktion zum Sammeln von Daten durch Scraping
def get_data_from_scrape():
    periodic = {'categories': [], 'title': "Periodic Table of Amazon Web Services",
              'description': "AWS Services from Web Scraping"}
    
    # Symbols already used
    symbols = {}
    
    # Services already processed
    names = {}
    
    try:
        raw = get('https://aws.amazon.com/products/', headers=HEADERS, timeout=20)
        soup = BeautifulSoup(raw.content, 'html.parser')
        
        # Extract JSON data from the page
        scripts = soup.find_all('script')
        nav_data = None
        for script in scripts:
            if script.string and 'globalNav' in script.string and len(script.string) > 10000:
                text = script.string
                start_idx = text.find('{"data":{"items"')
                if start_idx != -1:
                    brace_count = 0
                    for i in range(start_idx, len(text)):
                        if text[i] == '{':
                            brace_count += 1
                        elif text[i] == '}':
                            brace_count -= 1
                            if brace_count == 0:
                                json_text = text[start_idx:i+1]
                                data = json.loads(json_text)
                                nav_json_str = data['data']['items'][0]['fields']['globalNav']
                                nav_data = json.loads(nav_json_str)
                                break
                break
        
        if not nav_data:
            print("Could not find product data in page")
        else:
            # Parse the navigation data
            categories_by_name = {}
            products_menu = None
            for item in nav_data['items']:
                if item['name'] == 'Products':
                    products_menu = item
                    break

            if not products_menu or 'subNav' not in products_menu:
                raise RuntimeError("Could not find Products menu")

            # Process each category
            for cat_item in products_menu['subNav']:
                if cat_item['name'] == 'Featured Products' or 'columns' not in cat_item:
                    continue

                cname = canonical_category(cat_item['name'])
                category = categories_by_name.setdefault(cname, new_category(cname))

                # Process services in this category
                for column in cat_item['columns']:
                    items_to_process = []

                    if 'items' in column:
                        items_to_process.extend(column['items'])

                    if 'sections' in column:
                        for section in column['sections']:
                            if 'items' in section:
                                items_to_process.extend(section['items'])

                    for item in items_to_process:
                        name = item['title'].strip()
                        if is_non_service(name) or service_key(name) in names:
                            continue
                        names[service_key(name)] = 1
                        link = urljoin('https://aws.amazon.com/', item.get('hyperLink', ''))  # nav links are relative
                        target = (categories_by_name.setdefault(PROGRAMS_CATEGORY, new_category(PROGRAMS_CATEGORY))
                                  if is_program(name) else category)
                        target["services"].append(
                            make_service(name, item.get('body', ''), link, target['class'], symbols))

            periodic['categories'] = sorted((c for c in categories_by_name.values() if c['services']),
                                            key=lambda c: c['name'] == PROGRAMS_CATEGORY)  # programs last
    
    except Exception as e:
        print(f"Error during scraping: {e}")

    total_services = sum(len(cat['services']) for cat in periodic['categories'])
    if total_services < MIN_SCRAPE_SERVICES:
        raise RuntimeError(
            f"Scraping returned only {total_services} services — "
            "AWS page structure may have changed. Check https://aws.amazon.com/products/"
        )
    return periodic

def _page(url):
    """Host + path, the identity of a page (query and trailing slash ignored)."""
    p = urlparse(url or '')
    return p.netloc.lower() + p.path.rstrip('/').lower()


def tab_entries(periodic):
    """Services of a tab as plain entries for add_missing_services."""
    return [{'full_name': s['full_name'], 'category': c['name'], 'link': s['link'], 'desc': s['desc']}
            for c in periodic['categories'] for s in c['services']]


def add_missing_services(periodic, entries):
    """Append services periodic lacks. Same match_key or same page = same service.
    entries: [{full_name, category, link, desc}]; docs.aws.eu links become docs.aws.amazon.com links."""
    services = [s for c in periodic['categories'] for s in c['services']]
    symbols = {s['symbol']: s['name'] for s in services}  # keep symbols unique within this tab
    keys = {match_key(s['full_name']) for s in services}
    pages = {_page(s['link']) for s in services if s['link']}
    by_name = {c['name']: c for c in periodic['categories']}
    for e in entries:
        link = e['link'] or ''
        if link.startswith(ESC_DOCS_BASE + '/'):
            link = DOCS_GLOBAL_BASE + link[len(ESC_DOCS_BASE):]
        key = match_key(_RENAMED.get(service_key(e['full_name']), e['full_name']))
        page = _page(link)
        if key in keys or (page and page in pages) or is_non_service(e['full_name']):
            continue
        cname = PROGRAMS_CATEGORY if is_program(e['full_name']) else canonical_category(e['category'])
        if cname not in by_name:
            by_name[cname] = new_category(cname)
            periodic['categories'].append(by_name[cname])
        by_name[cname]['services'].append(
            make_service(e['full_name'], e['desc'], link, by_name[cname]['class'], symbols))
        keys.add(key)
        if page:
            pages.add(page)
    periodic['categories'].sort(key=lambda c: c['name'] == PROGRAMS_CATEGORY)  # programs last


def add_programs(periodic, extra):
    """Append the programs of another tab (the Directory API lists almost none)."""
    add_missing_services(periodic, [e for e in tab_entries(extra) if is_program(e['full_name'])])


# Share of a tab the link check may remove; more means a network or site problem, not dead services
MAX_PRUNE_SHARE = 0.15
# aws.amazon.com pages that mean "product page gone": home page, localized home (/de/, /pt-br/), /products/.
# Locales are listed explicitly: /ai/ or /iq/ are real pages.
_GENERIC_PAGE = re.compile(r'^/?(?:(?:ar|cn|de|en|es|fr|id|it|ja|ko|pt|ru|th|tr|tw|vi|zh)(?:-[a-z]{2})?/?)?'
                           r'(?:products/?)?$')


def resolve_links(urls, fetch=None):
    """url -> (HTTP status, final url after redirects); (None, error) if the request failed."""
    from concurrent.futures import ThreadPoolExecutor
    fetch = fetch or (lambda u: get(u, headers=HEADERS, timeout=10, stream=True))  # stream: skip bodies

    def one(url):
        try:
            resp = fetch(url)
            resp.close()
            return url, (resp.status_code, resp.url)
        except Exception as e:
            return url, (None, f"{type(e).__name__}: {str(e)[:120]}")
    with ThreadPoolExecutor(max_workers=32) as pool:
        resolved = dict(pool.map(one, urls))
    failed = [u for u, (status, _) in resolved.items() if status is None]
    if failed:  # transient timeouts under load: retry once, more gently
        with ThreadPoolExecutor(max_workers=8) as pool:
            resolved.update(pool.map(one, failed))
    return resolved


def prune_services(periodic, resolved):
    """Remove services whose page is gone (404/410, or redirect to the aws.amazon.com home page) or
    redirects to another tile's page (merged/renamed). Moved pages get their new link.
    Unknown results (network errors, 403, 5xx) never remove anything.
    Returns the removed services by match_key: {'reason', 'successor', 'successor_link'} (successor: the tile
    the page redirects to); {} if nothing or too much would go."""
    services = [s for c in periodic['categories'] for s in c['services']]
    pages = {_page(s['link']) for s in services}
    tile_of_page = {_page(s['link']): s for s in services if s['link']}
    # Before the loop: it rewrites moved links to URLs that were never checked
    unresolved = [s for s in services if s['link'] and resolved.get(s['link'], (None,))[0] is None]
    if unresolved:
        print(f"WARNING: link check could not resolve {len(unresolved)} of {len(services)} links")
        for s in unresolved:
            print(f"  unresolved {s.get('full_name') or s['name']} {s['link']}: {resolved.get(s['link'], (None, 'not checked'))[1]}")
    drop, successor = {}, {}
    for s in services:
        status, final = resolved.get(s['link'], (None, None))
        if status in (404, 410):
            drop[id(s)] = f"HTTP {status}"
        elif status == 200 and final and final.startswith('https://') and _page(final) != _page(s['link']):
            target = urlparse(final)
            if target.netloc == 'aws.amazon.com' and _GENERIC_PAGE.match(target.path):
                drop[id(s)] = f"product page redirects to the generic page {final}"
            elif _page(final) in pages:
                drop[id(s)] = f"redirects to another tile's page {final}"
                successor[id(s)] = tile_of_page.get(_page(final))
            elif target.netloc == urlparse(s['link']).netloc:  # never adopt a link to another site
                s['link'] = final
                pages.add(_page(final))  # a second tile moving to the same page is a duplicate
                tile_of_page[_page(final)] = s
    if len(drop) > MAX_PRUNE_SHARE * len(services):
        print(f"WARNING: link check would remove {len(drop)} of {len(services)} services - skipped")
        return {}
    removed = {}
    for s in services:
        if id(s) in drop:
            print(f"Removed {s['full_name']}: {drop[id(s)]}")
            to = successor.get(id(s))
            to = None if to is None or id(to) in drop else to  # never name a successor that is gone too
            removed[match_key(s['full_name'])] = {
                'reason': f"page redirects to {to['full_name']}" if to else drop[id(s)],
                'successor': to['full_name'] if to else None, 'successor_link': to['link'] if to else None}
    for c in periodic['categories']:
        c['services'] = [s for s in c['services'] if id(s) not in drop]
    periodic['categories'] = [c for c in periodic['categories'] if c['services']]
    return removed


# Wrong links on docs.aws.eu (service_key -> path on docs.aws.eu)
_ESC_LINK_OVERRIDES = {
    'aurora': '/AmazonRDS/latest/AuroraUserGuide/',  # docs.aws.eu links the RDS guide
    'trusted advisor': '/awssupport/latest/user/trusted-advisor.html',  # links the Support guide
    'account management': '/accounts/latest/reference/',  # links the Organizations guide
}


def esc_link(name, link):
    path = _ESC_LINK_OVERRIDES.get(service_key(name))
    return ESC_DOCS_BASE + path if path else link


# Funktion zum Sammeln von ESC-Daten (filtert AWS Directory-Daten)
def get_data_from_esc():
    periodic = {'categories': [], 'title': "Periodic Table of AWS European Sovereign Cloud",
              'description': "AWS Services available in the European Sovereign Cloud"}

    # Tiles come straight from docs.aws.eu: many ESC services are missing from the Directory API
    catalog = load_esc_catalog()
    if not catalog:
        raise RuntimeError("No ESC services: docs.aws.eu fetch and esc_services.json fallback both failed")

    symbols, categories_by_name = {}, {}
    for entry in catalog:
        cname = canonical_category(entry['category'])  # final category: apply_categories
        category = categories_by_name.setdefault(cname, new_category(cname))
        category['services'].append(make_service(
            entry['name'], entry['desc'], esc_link(entry['name'], entry['link']), category['class'], symbols))
    periodic['categories'] = list(categories_by_name.values())

    # Füge ESC-spezifische Metadaten hinzu
    periodic['esc_region'] = 'eusc-de-east-1 (Brandenburg, Germany)'
    periodic['esc_note'] = 'European Sovereign Cloud - Operated exclusively by EU residents in the EU'
    
    periodic['esc_regions'] = load_esc_regions()

    return periodic

# ESC region names; the announced Local Zones have no codes yet, so none are shown
_ESC_REGION_NAMES = {'eusc-de-east-1': 'Brandenburg, Germany'}


def load_esc_regions():
    """ESC region and announced Local Zones (aws.eu) from the regions block of esc_services.json."""
    try:
        with open(os.path.join(os.path.dirname(__file__), 'esc_services.json'), encoding='utf-8') as f:
            regions = json.load(f).get('regions', {})
    except (OSError, ValueError) as e:
        print(f"WARNING: no ESC regions from esc_services.json: {e}")
        regions = {}
    return {
        'available': {'regions': [{'name': _ESC_REGION_NAMES.get(c, c), 'code': c} for c in regions.get('available', [])]},
        'planned': {'regions': [{'name': z.replace(' (Sovereign Local Zone)', ''), 'code': ''} for z in regions.get('planned', [])]},
    }


# Snapshot of SSM /aws/service/global-infrastructure/regions (2026-12-04), used when SSM fails
GLOBAL_REGIONS_FALLBACK = [
    {'name': 'US East (N. Virginia)', 'code': 'us-east-1'},
    {'name': 'US East (Ohio)', 'code': 'us-east-2'},
    {'name': 'US West (N. California)', 'code': 'us-west-1'},
    {'name': 'US West (Oregon)', 'code': 'us-west-2'},
    {'name': 'Africa (Cape Town)', 'code': 'af-south-1'},
    {'name': 'Asia Pacific (Hong Kong)', 'code': 'ap-east-1'},
    {'name': 'Asia Pacific (Hyderabad)', 'code': 'ap-south-2'},
    {'name': 'Asia Pacific (Jakarta)', 'code': 'ap-southeast-3'},
    {'name': 'Asia Pacific (Malaysia)', 'code': 'ap-southeast-5'},
    {'name': 'Asia Pacific (Melbourne)', 'code': 'ap-southeast-4'},
    {'name': 'Asia Pacific (Mumbai)', 'code': 'ap-south-1'},
    {'name': 'Asia Pacific (New Zealand)', 'code': 'ap-southeast-6'},
    {'name': 'Asia Pacific (Osaka)', 'code': 'ap-northeast-3'},
    {'name': 'Asia Pacific (Seoul)', 'code': 'ap-northeast-2'},
    {'name': 'Asia Pacific (Singapore)', 'code': 'ap-southeast-1'},
    {'name': 'Asia Pacific (Sydney)', 'code': 'ap-southeast-2'},
    {'name': 'Asia Pacific (Taipei)', 'code': 'ap-east-2'},
    {'name': 'Asia Pacific (Thailand)', 'code': 'ap-southeast-7'},
    {'name': 'Asia Pacific (Tokyo)', 'code': 'ap-northeast-1'},
    {'name': 'Canada (Central)', 'code': 'ca-central-1'},
    {'name': 'Canada West (Calgary)', 'code': 'ca-west-1'},
    {'name': 'China (Beijing)', 'code': 'cn-north-1'},
    {'name': 'China (Ningxia)', 'code': 'cn-northwest-1'},
    {'name': 'Europe (Frankfurt)', 'code': 'eu-central-1'},
    {'name': 'Europe (Ireland)', 'code': 'eu-west-1'},
    {'name': 'Europe (London)', 'code': 'eu-west-2'},
    {'name': 'Europe (Milan)', 'code': 'eu-south-1'},
    {'name': 'Europe (Paris)', 'code': 'eu-west-3'},
    {'name': 'Europe (Spain)', 'code': 'eu-south-2'},
    {'name': 'Europe (Stockholm)', 'code': 'eu-north-1'},
    {'name': 'Europe (Zurich)', 'code': 'eu-central-2'},
    {'name': 'Israel (Tel Aviv)', 'code': 'il-central-1'},
    {'name': 'Mexico (Central)', 'code': 'mx-central-1'},
    {'name': 'Middle East (Bahrain)', 'code': 'me-south-1'},
    {'name': 'Middle East (UAE)', 'code': 'me-central-1'},
    {'name': 'South America (Sao Paulo)', 'code': 'sa-east-1'},
    {'name': 'AWS GovCloud (US-East)', 'code': 'us-gov-east-1'},
    {'name': 'AWS GovCloud (US-West)', 'code': 'us-gov-west-1'},
]
_REGIONS_PATH = '/aws/service/global-infrastructure/regions'


def load_global_regions(client=None, min_regions=30):
    """All AWS Regions (incl. GovCloud and China, without the ESC) from the public SSM parameters,
    US first and GovCloud last; the snapshot if SSM fails or returns implausibly few."""
    try:
        ssm = client or boto3.client('ssm')
        codes = [p['Value'] for page in ssm.get_paginator('get_parameters_by_path').paginate(Path=_REGIONS_PATH)
                 for p in page['Parameters'] if not p['Value'].startswith('eusc-')]
        names = {}
        for i in range(0, len(codes), 10):  # get_parameters takes at most 10 names
            for p in ssm.get_parameters(Names=[f'{_REGIONS_PATH}/{c}/longName' for c in codes[i:i + 10]])['Parameters']:
                names[p['Name'].split('/')[-2]] = p['Value']
        if len(codes) < min_regions:
            raise ValueError(f"only {len(codes)} regions")
        regions = [{'name': names.get(c, c), 'code': c} for c in codes]
        return sorted(regions, key=lambda r: (0 if r['name'].startswith('US ') else 2 if 'GovCloud' in r['name'] else 1,
                                              r['name']))
    except Exception as e:
        print(f"WARNING: region list from SSM failed ({e}), using the snapshot")
        return GLOBAL_REGIONS_FALLBACK


# Funktion zum Berechnen der Elementpositionen in der Tabelle
def compute_positions(periodic):
    # Vertical order for topmost rows
    vlayout = [
        [1,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,1,1],
        [1,1,0,0,0,0,0,0,0,0,0,0,1,1,1,1,1,1,1],
        [1,1,0,0,0,0,0,0,0,0,0,0,1,1,1,1,1,1,1],
        [1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1],
        [1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1],
        [1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1],
        [1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1],
        [1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1],
        [1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1],
    ]
    vlayout = list(zip(*vlayout)) # transpose for easier handling
    
    # Horizontal layout for bottom 3+ rows
    hlayout = [
        [0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0],
        [0,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1],
        [0,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1]
    ]
    
    indices = []
    hrow = 0
    for row in range(0,len(vlayout)):
        for col in range(0, len(vlayout[row])):
            if vlayout[row][col]:
                indices.append([hrow+col+1, row+1])
                
    hrow = col + 2
    for row in range(0,len(hlayout)):
        for col in range(0, len(hlayout[row])):
            if hlayout[row][col]:
                indices.append([hrow+row+1, col+1])
    
    # Ensure we have enough indices for all services
    total_services = sum(len(cat.get("services", [])) for cat in periodic['categories'])
    if total_services > len(indices):
        extra = total_services - len(indices)
        # Determine starting row after the predefined layout
        start_row = (indices[-1][0] + 1) if indices else 1
        # Fill extra indices row-wise across 19 columns per row
        COLS = 19
        for i in range(extra):
            row = start_row + (i // COLS)
            col = (i % COLS) + 1
            indices.append([row, col])
    
    # Assign computed positions
    count = 0
    for category in periodic['categories']:
        for service in category["services"]:
            service['row'] = indices[count][0]
            service['column'] = indices[count][1]
            count = count + 1
    
    # Compute required grid rows for template based on actual content
    periodic['grid_rows'] = max((pos[0] for pos in indices[:total_services]), default=10)
    
    return periodic

# Lambda-Handler-Funktion für multi_source_periodic.py
MAX_PAGE_AGE = timedelta(days=2)  # the check runs 30 h after the monthly run


def check_freshness(client, bucket_name, page_key, now=None):
    """Fail if the page was not rewritten recently: the monthly run did not happen or did not publish."""
    modified = client.head_object(Bucket=bucket_name, Key=page_key)['LastModified']
    age = (now or datetime.now(timezone.utc)) - modified
    if age > MAX_PAGE_AGE:
        raise RuntimeError(f"{page_key} was last updated {modified:%Y-%m-%d %H:%M} UTC ({age.days} days ago): "
                           "the monthly run did not happen or did not publish")
    print(f"Freshness check passed: {page_key} updated {modified:%Y-%m-%d %H:%M} UTC")


def lambda_handler(event, context):
    # The scheduled freshness check fails the invocation, so the error alarm mails
    if (event or {}).get('check') == 'freshness':
        check_freshness(s3, bucket, key)
        return
    # Generiere die HTML für jede unterstützte Datenquelle
    html_files = {}
    
    # Generiere die Daten für alle Datenquellen
    data_by_source = {}
    
    # Daten aus Directory API (und Merged) holen
    dir_data = get_data_from_directory()
    data_by_source['directory'] = dir_data
    data_by_source['merged'] = dir_data  # Merged verwendet aktuell die Directory-Daten
    
    # Daten aus Web Scraping holen
    scrape_data = get_data_from_scrape()
    data_by_source['scrape'] = scrape_data
    # The Directory API misses programs and some services the nav or docs.aws.eu list
    add_missing_services(dir_data, tab_entries(scrape_data))  # also updates 'merged' (same object)
    
    # Daten aus ESC (filtert Directory-Daten)
    print("Generating ESC data...")
    esc_data = get_data_from_esc()
    data_by_source['esc'] = esc_data
    add_missing_services(dir_data, [dict(e, full_name=e['name'], link=esc_link(e['name'], e['link']))
                                    for e in load_esc_catalog()])

    # Same category for a service on every tab (AWS docs), then drop dead and merged services
    cat_map = load_docs_categories()
    tabs = [dir_data, scrape_data, esc_data]
    for tab in tabs:
        apply_categories(tab, cat_map)
    resolved = resolve_links(sorted({s['link'] for t in tabs for c in t['categories'] for s in c['services']
                                     if s['link']}))
    removals = {name: prune_services(tab, resolved) for name, tab in
                (('global', dir_data), ('scrape', scrape_data), ('esc', esc_data))}
    print(f"ESC data generated with {len(esc_data.get('categories', []))} categories")
    
    # Erstelle die Tab-Navigation für ALLE Quellen VOR der Schleife
    all_sources_meta = []
    for source in SUPPORTED_SOURCES:
        filename = f"{key_prefix}_{source}.html"
        base_filename = os.path.basename(filename)
        
        source_label = {
            'scrape': "AWS Global (Scraping)",
            'directory': "AWS Global (Directory)",
            'esc': "AWS European Sovereign Cloud"
        }.get(source, source.capitalize())
        
        all_sources_meta.append({
            'filename': base_filename, 
            'label': source_label,
            'source': source  # Merke die Quelle für die active-Prüfung
        })
    
    global_regions = load_global_regions()
    since = history_since(s3, bucket) if bucket else None

    # Für jede Datenquelle eine HTML-Datei generieren
    for source in SUPPORTED_SOURCES:
        if source in data_by_source:
            # Berechne Positionen für die Elemente
            periodic_data = compute_positions(data_by_source[source])
            
            # Dateinamen für diese Quelle festlegen
            filename = f"{key_prefix}_{source}.html"
            
            # Erstelle eine Kopie der sources_meta mit korrektem active-Flag
            sources_meta = []
            for src_meta in all_sources_meta:
                sources_meta.append({
                    'filename': src_meta['filename'],
                    'label': src_meta['label'],
                    'active': src_meta['source'] == source  # Aktiv wenn es die aktuelle Quelle ist
                })
            
            # Erweiterung des Datenkontextes für Templating
            periodic_data['data_sources'] = sources_meta  # Tab-Informationen
            periodic_data['logo_data_uri'] = LOGO_DATA_URI  # Eingebettetes Logo
            periodic_data['favicon_data_uri'] = FAVICON_DATA_URI  # Eingebettetes Favicon
            periodic_data['font_data_uri'] = FONT_DATA_URI  # Eingebettete Schrift (kein Google Fonts)
            periodic_data['last_update'] = datetime.now().strftime('%B %d, %Y')  # Aktuelles Datum
            periodic_data['history_since'] = since
            
            # ESC Filter und Global Regions nur für Global-Tabs (scrape und directory)
            if source in ['scrape', 'directory']:
                periodic_data['show_esc_filter'] = True
                # Build normalized ESC set for JS filter.
                # Both sides (ESC names and service full_name in JS) are normalized:
                # strip AWS/Amazon prefix + strip trailing parenthetical abbreviation.
                # Alias keys (EC2, VPC, RDS, VPN) are added so abbreviated full_names match.
                raw_esc = load_esc_services()
                norm_esc = {_normalize_for_esc(s) for s in raw_esc}
                for alias_key, alias_target in _ESC_NAME_ALIASES.items():
                    if alias_target in norm_esc:
                        norm_esc.add(alias_key)
                periodic_data['esc_services_json'] = script_json(sorted(norm_esc))
                
                periodic_data['global_regions'] = {
                    'region_count': len(global_regions),  # loaded once per run, before the loop
                    'regions': global_regions
                }
            else:
                periodic_data['show_esc_filter'] = False
                periodic_data['esc_services_json'] = '[]'
            
            # Debug: Print sources_meta für diese Datei
            print(f"Generiere {filename} mit {len(sources_meta)} Tabs:")
            for sm in sources_meta:
                print(f"  - {sm['label']} ({'aktiv' if sm.get('active') else 'inaktiv'})")
            
            # Template laden und HTML rendern
            template_path = os.path.join(os.path.dirname(__file__), 'base_template.mustache')
            with open(template_path, 'r') as f:  
                template = f.read()
                html = pystache.render(template, periodic_data)
                html_files[filename] = html
    
    # Upload PWA assets (manifest, service worker, icons)
    pwa_error = None
    if bucket:
        cache_version = datetime.now().strftime('%Y-%m-%d')
        try:
            upload_pwa_assets(bucket, cache_version)
        except Exception as e:
            pwa_error = e  # raised after the pages are published
            print(f"ERROR: Failed to upload PWA assets: {e}")

    # Output files: one per source plus the main file (= the default source)
    default_file = f"{key_prefix}_{DEFAULT_SOURCE}.html"
    if default_file in html_files:
        html_files[key] = html_files[default_file]
    history_tiles = {'global': tab_entries(dir_data), 'esc': tab_entries(esc_data)}
    if bucket:
        publish_html(html_files, bucket)
        record_history(bucket, history_tiles, removals)
        if pwa_error:  # a stale sw.js keeps serving old cached pages
            raise RuntimeError(f"PWA asset upload failed: {pwa_error}")
    else:
        state = update_history(None, history_tiles, removals)
        html_files[HISTORY_PAGE] = render_history(history.history_rows(state['entries'], load_history_notes(),
                                                                       match_key), state['since'])
        for filename, html_content in html_files.items():
            with open(filename, 'w', encoding='utf-8') as f:
                f.write(html_content)
            print(f"Datei {filename} wurde lokal gespeichert")


HISTORY_STATE, HISTORY_PAGE = 'history.json', 'history.html'
PAGE_CACHE_CONTROL = 'public, max-age=0, s-maxage=3600'  # browser revalidates every view (logged, mostly 304)


def update_history(state, tiles, removals):
    return history.update_history(state, tiles, removals, datetime.now(timezone.utc).date().isoformat(),
                                  key=match_key, page=_page, max_share=MAX_PRUNE_SHARE, curated=is_non_service)


def load_history_notes():
    with open(os.path.join(os.path.dirname(__file__), 'history_notes.json'), encoding='utf-8') as f:
        return json.load(f)


def load_history(client, bucket_name):
    """State of the last run, None if there is none yet. Any other error raises: AccessDenied must never
    start a new baseline over an existing history."""
    try:
        return json.loads(client.get_object(Bucket=bucket_name, Key=HISTORY_STATE)['Body'].read())
    except ClientError as e:
        if e.response.get('Error', {}).get('Code') == 'NoSuchKey':
            return None
        raise


def since_label(since):
    return f"{history.MONTHS[int(since[5:7]) - 1]} {int(since[8:10])}, {since[:4]}"


def history_since(client, bucket_name):
    """First recorded day for the header button; never fails the run."""
    try:
        state = load_history(client, bucket_name)
        return since_label(state['since']) if state else None
    except Exception as e:
        print(f"WARNING: history since unavailable: {e!r}")
        return None


def render_history(rows, since):
    months = []
    for r in rows:
        r = dict(r, date_label=f"{history.MONTHS[int(r['date'][5:7]) - 1][:3]} {int(r['date'][8:10])}")
        if not months or months[-1]['month'] != r['month']:
            months.append({'month': r['month'], 'rows': []})
        months[-1]['rows'].append(r)
    with open(os.path.join(os.path.dirname(__file__), 'history.mustache'), encoding='utf-8') as f:
        template = f.read()
    return pystache.render(template, {'months': months, 'since': since_label(since), 'logo_data_uri': LOGO_DATA_URI,
                                      'favicon_data_uri': FAVICON_DATA_URI, 'font_data_uri': FONT_DATA_URI})


def publish_history(client, bucket_name, html, state):
    """Upload history.html, then history.json: the state never runs ahead of the published page.
    The history never fails the run."""
    try:
        client.put_object(Bucket=bucket_name, Key=HISTORY_PAGE, Body=gzip.compress(html.encode('utf-8'), 9),
                          ContentType='text/html', ContentEncoding='gzip', CacheControl=PAGE_CACHE_CONTROL)
        invalidate_cloudfront([HISTORY_PAGE])
        client.put_object(Bucket=bucket_name, Key=HISTORY_STATE, Body=json.dumps(state).encode('utf-8'),
                          ContentType='application/json', CacheControl='no-store')
        return True
    except Exception as e:
        print(f"WARNING: history upload failed: {e}")
        return False


def record_history(bucket_name, tiles, removals):
    """The history never fails the run: the tab pages are already published."""
    try:
        state = update_history(load_history(s3, bucket_name), tiles, removals)
        rows = history.history_rows(state['entries'], load_history_notes(), match_key)
        html = render_history(rows, state['since'])
    except Exception as e:
        print(f"WARNING: history unavailable: {e!r}")
        return
    if publish_history(s3, bucket_name, html, state):
        print(f"History: {len(state['entries'])} changes, {len(rows)} rows on {HISTORY_PAGE}")


def publish_html(files, bucket_name):
    """Upload gzip-compressed HTML, invalidate the uploaded files in CloudFront, and fail the run if any
    upload failed: a swallowed error leaves a tab stale while the Lambda reports success."""
    uploaded, failed = [], []
    for filename, html_content in files.items():
        try:
            html_bytes = html_content.encode('utf-8')
            compressed_html = gzip.compress(html_bytes, compresslevel=9)
            s3.put_object(
                ContentType='text/html',
                ContentEncoding='gzip',
                CacheControl=PAGE_CACHE_CONTROL,
                Body=compressed_html,
                Bucket=bucket_name,
                Key=filename)
            uploaded.append(filename)
            compression_ratio = (1 - len(compressed_html) / len(html_bytes)) * 100
            print(f"Datei {filename} wurde in S3-Bucket {bucket_name} hochgeladen (komprimiert: {compression_ratio:.1f}% kleiner)")
        except Exception as e:
            print(f"ERROR: upload of {filename} to S3 failed: {e}")
            failed.append(filename)
    invalidate_cloudfront(uploaded)
    if failed:
        raise RuntimeError(f"S3 upload failed for {', '.join(failed)}")

# Wenn das Skript direkt ausgeführt wird (nicht als Lambda)
if __name__ == "__main__":
    lambda_handler(None, None)
