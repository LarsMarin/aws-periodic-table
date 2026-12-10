"""Daily breakdown of the CloudFront access logs for the statistics page.

Reads the JSON access logs from the log bucket and writes aggregates only (no IP addresses):
date, dimension, value, requests. traffic (Bot/Mensch) counts every request; all other dimensions
count people only: country, edge (CloudFront location, IATA code), referrer (domain), page (HTML pages),
status, cache (x-edge-result-type), browser, os, device.
visitors: Besucher = distinct people per day (IP + user agent), Besuche = their visits (a visit ends after
VISIT_GAP without a request). visitor_device / visitor_search: device of each person and the search engines
people came from, each once per person and day. visit_referrer: referrer of the first page view of each visit. IP + user agent is only held in memory to count, never written.
Bot = bot user agent, or a client (IP) that got a 4xx for a path browsers never request by themselves
(scans for /.env, /login, ...): the site serves only a handful of files, so people hardly ever see a 4xx.
Also bot: a person (IP + user agent) who views no page that day, e.g. crawlers with a browser user agent that
ask http:// for /robots.txt and never follow the redirect. Visits count from their first page view.

Run from the repo root: AWS_PROFILE=... python3 debug/access_log_stats.py [bucket] [out.csv]
"""
import csv
import gzip
import json
import os
import re
import sys
from collections import Counter
from datetime import datetime, timezone
from urllib.parse import unquote, urlparse

TOP = 30  # values kept per date and dimension, the rest becomes "Andere"
BOTS = re.compile(r'bot|crawl|spider|slurp|scan|curl|wget|python|go-http|java/|okhttp|httpclient|axios|node-fetch'
                  r'|headless|lighthouse|monitor|preview|facebookexternalhit|feed|^-$', re.I)
PAGE = re.compile(r'^/$|\.html$')
VISIT_GAP = 30 * 60
SEARCH = re.compile(r'(^|\.)(google\.[a-z.]+|bing\.com|duckduckgo\.com|baidu\.com|yahoo\.com|ecosia\.org'
                    r'|qwant\.com|startpage\.com|search\.brave\.com|yandex\.[a-z]+)$')
BROWSER_AUTO = re.compile(r'^/(favicon\.ico|apple-touch-icon[\w-]*\.png)$')  # a 4xx here is no sign of a bot


def client(user_agent):
    """(browser, os, device, is_bot) from a user agent as CloudFront logs it (URL-encoded or plain)."""
    ua = unquote(user_agent or '-')
    if BOTS.search(ua) or not ua.startswith('Mozilla/'):
        return 'Bot', 'Bot', 'Bot', True
    browser = ('Edge' if 'Edg/' in ua else 'Opera' if 'OPR/' in ua else 'Firefox' if 'Firefox/' in ua
               else 'Chrome' if 'Chrome/' in ua or 'CriOS/' in ua else 'Safari' if 'Safari/' in ua else 'Andere')
    system = ('iOS' if re.search(r'iPhone|iPad|iPod', ua) else 'Android' if 'Android' in ua
              else 'Windows' if 'Windows' in ua else 'macOS' if 'Mac OS X' in ua
              else 'Linux' if 'Linux' in ua or 'X11' in ua else 'Andere')
    device = 'Tablet' if re.search(r'iPad|Tablet', ua) else 'Mobil' if 'Mobi' in ua else 'Desktop'
    return browser, system, device, False


def referrer(value):
    if not value or value == '-':
        return '(direkt)'
    host = urlparse(unquote(value)).hostname or '(unbekannt)'
    return host[4:] if host.startswith('www.') else host


def is_scan(r):
    """A 4xx for a path a browser never asks for by itself."""
    return str(r.get('sc-status') or '').startswith('4') and not BROWSER_AUTO.search(r.get('cs-uri-stem') or '')


def scanners(records):
    """IPs of clients that scanned at least once; kept in memory only, never written."""
    return {r['c-ip'] for r in records if r.get('c-ip') and is_scan(r)}


def day_of(r):
    return datetime.fromtimestamp(int(float(r['timestamp'])), timezone.utc).date().isoformat()


def is_page_view(r):
    precache = (r.get('cs(Referer)') or '').endswith('/sw.js')  # service worker install, nobody looked
    return str(r.get('sc-status')) in ('200', '304') and PAGE.search(r.get('cs-uri-stem') or '-') and not precache


def breakdown(records):
    records = list(records)
    scan = scanners(records)
    # people (IP + user agent per day) who viewed a page; the rest, e.g. crawlers with a browser user agent
    # that never follow the redirect to HTTPS, count as bots. Held in memory only.
    viewers = {(day_of(r), r['c-ip'], r.get('cs(User-Agent)')) for r in records if r.get('c-ip') and is_page_view(r)}
    counts = Counter()
    last_seen = {}
    searched = set()
    landing = set()  # people whose visit has no page view yet
    for r in sorted(records, key=lambda r: float(r['timestamp'])):
        day = day_of(r)
        path = (r.get('cs-uri-stem') or '-')[:80]
        status = str(r.get('sc-status') or '-')
        browser, system, device, bot = client(r.get('cs(User-Agent)'))
        person = (day, r.get('c-ip'), r.get('cs(User-Agent)'))
        bot = bot or (r['c-ip'] in scan or person not in viewers if r.get('c-ip') else is_scan(r))  # early logs: no c-ip
        counts[(day, 'traffic', 'Bot' if bot else 'Mensch')] += 1
        if bot:
            continue
        if r.get('c-ip'):
            t = float(r['timestamp'])
            if person not in last_seen:
                counts[(day, 'visitors', 'Besucher')] += 1
                counts[(day, 'visitor_device', device)] += 1
            engine = referrer(r.get('cs(Referer)'))
            if SEARCH.search(engine) and (person, engine) not in searched:
                searched.add((person, engine))
                counts[(day, 'visitor_search', engine)] += 1
            if t - last_seen.get(person, -VISIT_GAP - 1) > VISIT_GAP:
                landing.add(person)
            last_seen[person] = t
        dims = [('country', r.get('c-country') or '-'),
                ('edge', (r.get('x-edge-location') or '-')[:3]),
                ('referrer', referrer(r.get('cs(Referer)'))),
                ('status', status[:1] + 'xx' if status[:1].isdigit() else status),
                ('cache', r.get('x-edge-result-type') or '-'),
                ('browser', browser), ('os', system), ('device', device)]
        if is_page_view(r):
            dims.append(('page', path))
            if r.get('c-ip') and person in landing:  # a visit counts from its first page view
                landing.discard(person)
                dims += [('visitors', 'Besuche'), ('visit_referrer', referrer(r.get('cs(Referer)')))]
        for dim in dims:
            counts[(day, *dim)] += 1
    by_group = {}
    for (day, dim, value), n in counts.items():
        by_group.setdefault((day, dim), Counter())[value] = n
    rows = []
    for (day, dim), values in sorted(by_group.items()):
        top = values.most_common(TOP)
        rest = sum(values.values()) - sum(n for _, n in top)
        top += [('Andere', rest)] if rest else []
        rows += [{'date': day, 'dimension': dim, 'value': v, 'requests': n} for v, n in top]
    return rows


def read_logs(bucket):
    import boto3
    s3 = boto3.client('s3')
    for page in s3.get_paginator('list_objects_v2').paginate(Bucket=bucket, Prefix='AWSLogs/'):
        for obj in page.get('Contents', []):
            if obj['Size'] == 0:
                continue
            body = s3.get_object(Bucket=bucket, Key=obj['Key'])['Body'].read()
            for line in gzip.decompress(body).decode('utf-8').splitlines():
                if line.strip():
                    yield json.loads(line)


if __name__ == '__main__':
    root = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
    sys.path.insert(0, os.path.join(root, 'periodic', 'lib'))
    bucket = sys.argv[1] if len(sys.argv) > 1 else 'awsperiodictable-cloudfront-logs-101397279177'
    out = sys.argv[2] if len(sys.argv) > 2 else os.path.join(root, 'output', 'access_log_breakdown.csv')
    rows = breakdown(read_logs(bucket))
    with open(out, 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=['date', 'dimension', 'value', 'requests'])
        w.writeheader()
        w.writerows(rows)
    print(f'{len(rows)} rows, {len({r["date"] for r in rows})} days -> {out}')
