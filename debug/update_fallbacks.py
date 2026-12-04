"""Refresh the offline fallbacks from the live AWS docs landing pages.

- periodic/esc_services.json: ESC catalog from docs.aws.eu (keeps the "regions" block)
- periodic/docs_categories.json: service categories from docs.aws.amazon.com

The Lambda fetches both live on every run; these files are only used when a fetch fails.
Run from the repo root: python3 debug/update_fallbacks.py
"""
import json
import os
import sys
from datetime import date

PERIODIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'periodic')
sys.path[:0] = [PERIODIC, os.path.join(PERIODIC, 'lib')]
os.environ.setdefault('AWS_DEFAULT_REGION', 'eu-central-1')  # boto3 client is created on import

import lambda_handler as L  # noqa: E402

today = date.today().isoformat()

catalog = L.fetch_docs_catalog(L.ESC_DOCS_BASE)
if len(catalog) < 50:
    sys.exit(f"Only {len(catalog)} ESC services fetched - not overwriting the fallback")
esc_path = os.path.join(PERIODIC, 'esc_services.json')
with open(esc_path, encoding='utf-8') as f:
    esc = json.load(f)
esc['updated'] = today
esc.setdefault('metadata', {}).update(last_updated=today, total_services=len(catalog))
esc['services'] = catalog
with open(esc_path, 'w', encoding='utf-8') as f:
    json.dump(esc, f, indent=2, ensure_ascii=False)
    f.write('\n')
print(f"{esc_path}: {len(catalog)} services")

cat_map = L.docs_category_map(L.fetch_docs_catalog(L.DOCS_GLOBAL_BASE))
if len(cat_map) < 100:
    sys.exit(f"Only {len(cat_map)} categories fetched - not overwriting the fallback")
cat_path = os.path.join(PERIODIC, 'docs_categories.json')
with open(cat_path, 'w', encoding='utf-8') as f:
    json.dump({'updated': today, 'source': L.DOCS_GLOBAL_BASE, 'categories': dict(sorted(cat_map.items()))},
              f, indent=2, ensure_ascii=False)
    f.write('\n')
print(f"{cat_path}: {len(cat_map)} services")
