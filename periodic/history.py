"""Service history: what changed on a tab since the last run (state in history.json, see the design
docs/superpowers/specs/2026-12-10-service-history-design.md).

New tiles count at once. A tile the link check removed counts at once, with the tile its page redirects to
as successor. A tile that is only missing goes to pending and counts as removed if it is still missing in a run
at least CONFIRM_DAYS later: the Directory API drops a tile for a run now and then, and retries or deploys run
the Lambda again the same day. A removed tile that comes back (often just a link check that could not reach its
page) counts as new only if it is still there a run CONFIRM_DAYS later.
"""
from datetime import date

TABS = ('global', 'esc')
UNLISTED = {'global': 'no longer listed by the AWS Directory API', 'esc': 'no longer listed on docs.aws.eu'}
CONFIRM_DAYS = 7


def _days(since, today):
    return (date.fromisoformat(today) - date.fromisoformat(since)).days


def _entry(today, tab, service, change, reason=None, successor=None, successor_link=None, old_name=None):
    return {'date': today, 'tab': tab, 'service': service, 'change': change, 'reason': reason,
            'successor': successor, 'successor_link': successor_link, 'old_name': old_name}


def _removed(today, tab, name, r):
    return _entry(today, tab, name, 'removed', r['reason'], r['successor'], r['successor_link'])


def _diff_tab(tab, prev, pending, returning, current, removals, removed_before, today, page, curated):
    """(entries, pending, returning, risky) for one tab; prev, pending, returning, current: match_key ->
    {'name', 'link', ...}. risky counts the removals and new pending tiles of this run (the outage symptoms)."""
    entries, pending, returning = [], dict(pending), dict(returning)
    known_by_page = {page(v['link']): k for d in (prev, pending) for k, v in d.items() if v.get('link')}
    renamed = {}  # new key -> old key: same page under another name
    for k, v in current.items():
        old = known_by_page.get(page(v['link'])) if v.get('link') and k not in prev and k not in pending else None
        if old and old not in current:
            renamed[k] = old
            entries.append(_entry(today, tab, v['name'], 'renamed', old_name=(prev.get(old) or pending[old])['name']))
            pending.pop(old, None)
    for k, v in current.items():
        if k in pending:
            del pending[k]  # back before the removal was confirmed: never recorded
        elif k in prev or k in renamed:
            continue
        elif k in removed_before:
            back = returning.setdefault(k, {'name': v['name'], 'since': today})
            if _days(back['since'], today) >= CONFIRM_DAYS:
                entries.append(_entry(today, tab, v['name'], 'new'))
                del returning[k]
        else:
            entries.append(_entry(today, tab, v['name'], 'new'))
    returning = {k: v for k, v in returning.items() if k in current}
    for k in [k for k in pending if k not in current]:
        if curated(pending[k]['name']):
            del pending[k]  # taken off the table by us, not by AWS
        elif k in removals:
            entries.append(_removed(today, tab, pending.pop(k)['name'], removals[k]))
        elif _days(pending[k]['missing_since'], today) >= CONFIRM_DAYS:
            entries.append(_entry(today, tab, pending.pop(k)['name'], 'removed', UNLISTED[tab]))
    risky = 0
    for k in sorted(set(prev) - set(current) - set(renamed.values())):
        if curated(prev[k]['name']):
            continue
        risky += 1
        if k in removals:
            entries.append(_removed(today, tab, prev[k]['name'], removals[k]))
        else:
            pending[k] = dict(prev[k], missing_since=today)
    return entries, pending, returning, risky


def update_history(state, tiles, removals, today, key, page, max_share, curated=lambda name: False):
    """New state after a run. tiles: {'global'|'esc': [{'full_name', 'link'}]}; removals: per tab, match_key ->
    {'reason', 'successor', 'successor_link'} from prune_services; today: 'YYYY-MM-DD' (UTC); curated(name): the
    tile is filtered out by our own lists (NON_SERVICES, DISCONTINUED), so its absence is no AWS change."""
    state = state or {}
    new = {f: dict(state.get(f, {})) for f in ('tabs', 'pending', 'returning', 'held', 'last_run')}
    new.update(entries=list(state.get('entries', [])), since=state.get('since', today))
    rekey = lambda d: {key(v['name']): v for v in d.values()}  # match_key may have changed since the last run
    added = []
    for tab in TABS:
        current = {key(t['full_name']): {'name': t['full_name'], 'link': t['link']} for t in tiles.get(tab, [])}
        if tab not in new['tabs']:  # first run: baseline, nothing recorded
            new['tabs'][tab], new['pending'][tab], new['last_run'][tab] = current, {}, today
            continue
        prev = rekey(new['tabs'][tab])
        removed_before = {key(e['service']) for e in new['entries'] if e['tab'] == tab and e['change'] == 'removed'}
        entries, pending, returning, risky = _diff_tab(
            tab, prev, rekey(new['pending'].get(tab, {})), rekey(new['returning'].get(tab, {})), current,
            removals.get(tab, {}), removed_before, today, page, curated)
        if prev and risky > max_share * len(prev):
            held = new['held'].setdefault(tab, today)
            if _days(held, today) < CONFIRM_DAYS:
                print(f"WARNING: history change too large on {tab}: {risky} of {len(prev)} tiles - not recorded")
                continue
            print(f"WARNING: history change too large on {tab} since {held}: taken as the new baseline, not recorded")
            entries, pending, returning = [], {}, {}
        new['held'].pop(tab, None)
        new['tabs'][tab] = {k: v for k, v in current.items() if k not in returning}
        new['pending'][tab], new['returning'][tab], new['last_run'][tab] = pending, returning, today
        added += entries
    new['entries'] = sorted(added + new['entries'], key=lambda e: e['date'], reverse=True)
    return new

MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October',
          'November', 'December']
NOTE_FIELDS = ('status', 'successor', 'successor_link', 'evidence', 'date')


def history_rows(entries, notes, key):
    """Rows for history.html: entries with the curated notes (periodic/history_notes.json) merged in.
    A note matches an entry by key(service) and tab ('all' matches every tab) and overrides NOTE_FIELDS;
    a note without an entry is a row of its own (change defaults to 'removed')."""
    rows = [dict(e, status=None, evidence=None) for e in entries]
    for n in notes:
        hits = [r for r in rows if key(r['service']) == key(n['service']) and n['tab'] in ('all', r['tab'])
                and r['change'] == n.get('change', 'removed')]
        hits = [h for h in hits if h['date'] == max(x['date'] for x in hits)]  # the change it describes
        for r in hits:
            r.update({f: n[f] for f in NOTE_FIELDS if n.get(f)})
        if not hits:
            rows.append({'date': n['date'], 'tab': n['tab'], 'service': n['service'],
                         'change': n.get('change', 'removed'), 'reason': None, 'old_name': None,
                         **{f: n.get(f) for f in NOTE_FIELDS}})
    for r in rows:
        for f in ('successor_link', 'evidence'):  # names and links come from scraped pages
            if r.get(f) and not r[f].startswith('https://'):
                r[f] = None
        r['tab_label'] = {'global': 'Global', 'esc': 'ESC'}.get(r['tab'], 'Global, ESC')
        r['change_label'] = r['change'].capitalize()
        r['month'] = f"{MONTHS[int(r['date'][5:7]) - 1]} {r['date'][:4]}"
    rows.sort(key=lambda r: r['service'].lower())
    rows.sort(key=lambda r: r['date'], reverse=True)
    return rows
