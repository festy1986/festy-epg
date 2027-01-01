"""Public, personal-use FAST playlist ingestion; never call a playback endpoint."""
import collections
import concurrent.futures
import csv
import hashlib
import json
import os
import re
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

P = Path(__file__).parent
CATEGORY = 2100000000
FIRST_ID = 1200000000
SPAN = 890000000
MAX_BYTES = 16 * 1024 * 1024
ATTR = re.compile(r'([\w-]+)\s*=\s*(?:"([^"]*)"|\'([^\']*)\'|([^\s,]+))')

def public_url(s):
    try:
        u = urlsplit(s)
        return (u.scheme in ('http', 'https') and bool(u.hostname)
                and not u.username and not u.password and not any(ord(c) < 33 for c in s)
                and not any(c in s for c in ('|', '\\', '"', '<', '>')))
    except ValueError:
        return False

def parse_m3u(text, provider):
    if not text.lstrip('\ufeff \r\n').startswith('#EXTM3U'):
        raise ValueError('Not an M3U playlist')
    rows = []
    pending = None
    rejected = 0
    for line in text.splitlines():
        line = line.strip()
        if line.startswith('#EXTINF:'):
            if pending is not None:
                rejected += 1
            # Split at the first comma outside the quoted metadata.
            quote = None
            split = None
            for i, ch in enumerate(line):
                if quote:
                    if ch == quote: quote = None
                elif ch in ('"', "'") and (i > 0 and line[i - 1] == '='):
                    quote = ch
                elif ch == ',':
                    split = i
                    break
            if split is None:
                pending = None
                rejected += 1
                continue
            attrs = {m[0].lower(): next((v for v in m[1:] if v), '') for m in ATTR.findall(line[:split])}
            name = line[split+1:].strip() or attrs.get('tvg-name', '')
            pending = (attrs, name, False)
        elif line.startswith(('#KODIPROP:', '#EXTVLCOPT:', '#EXTHTTP:')) and pending:
            # Redirect-only player integration cannot implement custom playback headers/DRM.
            pending = (pending[0], pending[1], True)
        elif line and not line.startswith('#') and pending:
            attrs, name, special = pending
            pending = None
            if special or not name or not public_url(line):
                rejected += 1
                continue
            rows.append({'provider': provider, 'name': name, 'ids': list(dict.fromkeys(
                v for v in (attrs.get('channel-id'), attrs.get('tvg-id')) if v)),
                'logo': attrs.get('tvg-logo', ''), 'url': line})
    if pending is not None:
        rejected += 1
    if not rows:
        raise ValueError('Empty playable playlist')
    return rows, rejected

def download(source):
    # No private credentials, no upstream API authorization, no stream probing.
    provider, url = source['provider'], source['url']
    if not public_url(url) or urlsplit(url).scheme != 'https':
        raise ValueError('Expected a public HTTPS M3U URL')
    with urlopen(Request(url, headers={'User-Agent':'FestyPersonalFilter/3.0'}), timeout=45) as r:
        if urlsplit(r.geturl()).scheme != 'https':
            raise ValueError('Insecure playlist redirect')
        data = r.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError('Playlist too large')
    return parse_m3u(data.decode('utf-8-sig'), provider)

def variants(provider, value):
    yield value
    if provider == 'Plex' and re.fullmatch(r'[0-9a-fA-F]{24}-[0-9a-fA-F]{24}', value):
        yield value.rsplit('-', 1)[1]
    if provider == 'Xumo' and re.fullmatch(r'\d+(?:\.xumo)?', value):
        yield value.removesuffix('.xumo') + '.xumo'

def identified(row, audit):
    candidates = set()
    for value in row['ids']:
        for v in variants(row['provider'], value):
            k = (row['provider'], v)
            if k in audit: candidates.add(k)
    return next(iter(candidates)) if len(candidates) == 1 else None

def load_selection(audit_rows):
    """Read the separate reversible policy; never modify the Stage-08 audit."""
    audit = {(r['provider'], r['id']): r for r in audit_rows}
    if len(audit) != len(audit_rows):
        raise ValueError('Duplicate master audit identity')
    cfg = json.loads((P/'fast-exclusions.json').read_text(encoding='utf-8'))
    if cfg.get('version') != 1 or not isinstance(cfg.get('exclusions'), list):
        raise ValueError('Invalid FAST exclusion configuration')
    excluded = {}
    for item in cfg['exclusions']:
        key = (item['provider'], item['id'])
        if key in excluded or key not in audit or audit[key]['decision'] != 'keep':
            raise ValueError('Invalid/stale FAST policy identity; review before publishing')
        if item['reason'] not in ('news', 'non_english', 'non_english_news'):
            raise ValueError('Invalid FAST exclusion reason')
        excluded[key] = item['reason']
    approved = {k:r for k,r in audit.items() if r['decision']=='keep' and k not in excluded}
    print('FAST policy: approved',len(approved),'excluded',len(excluded),
          dict(collections.Counter(excluded.values())),flush=True)
    return approved, excluded

def curate(rows, audit_rows, excluded=None):
    """Only one stream for each exact retained Stage-08 provider + native ID."""
    audit = {(r['provider'], r['id']): r for r in audit_rows}
    excluded = excluded if excluded is not None else load_selection(audit_rows)[1]
    allowed = {k for k, r in audit.items() if r['decision'] == 'keep' and k not in excluded}
    kept, review, seen = [], [], set()
    for r in rows:
        r['audit_key'] = identified(r, audit)
        a = audit.get(r['audit_key'])
        if not a:
            reason = 'excluded: not an exact audited channel ID'
        elif r['audit_key'] in excluded:
            reason = 'excluded: FAST policy ' + excluded[r['audit_key']]
        elif r['audit_key'] not in allowed:
            reason = 'excluded: duplicate from completed Stage-08 audit'
        elif r['audit_key'] in seen:
            reason = 'excluded: repeated audited provider channel ID'
        else:
            seen.add(r['audit_key'])
            kept.append(r)
            reason = 'retained: Stage-08 approved channel'
        review.append({'provider':r['provider'], 'channel':r['name'],
                       'playlist_id':r['ids'][0] if r['ids'] else '',
                       'audit_id':a['id'] if a else '', 'decision':reason,
                       'replacement':'; '.join(f'{p}:{i}' for p,i in a.get('targets', [])) if a else ''})
    if len(kept) > len(allowed):
        raise ValueError('Curated count exceeds approved audit')
    return kept, review

def build(old, selected, grouped):
    sources = json.loads((P/'fast-sources.json').read_text())
    sling = os.environ.get('FAST_SLING_M3U_URL', '').strip()
    if sling:
        sources.insert(5, {'provider':'Sling', 'url':sling})
    audit_rows = json.loads((P/'fast-audit.json').read_text())
    approved, excluded = load_selection(audit_rows)
    allowed_providers = {k[0] for k in approved}
    sources = [source for source in sources if source['provider'] in allowed_providers]
    if len({source['provider'] for source in sources}) != len(sources):
        raise ValueError('Duplicate FAST source configuration')
    rows, counts, failed, rejected = [], {}, [], {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        futures = [(s, pool.submit(download, s)) for s in sources]
        for s, future in futures:
            p = s['provider']
            try:
                result, bad = future.result()
                counts[p] = len(result)
                rejected[p] = bad
                rows.extend(result)
                print('FAST', p, len(result), 'playable-format rows;', bad, 'unsupported/malformed', flush=True)
            except Exception:
                failed.append(p)
                print('FAST', p, 'source unavailable; no credentials/URL printed', flush=True)
    if not sling:
        print('FAST Sling: no verified public non-DRM M3U; optional source not configured', flush=True)
    # Any existing source failure or major shrink keeps previous live snapshot untouched.
    # Initial publication may use available sources, but Pluto must be present.
    previous = {p:n for p,n in old.get('fast', {}).get('counts', {}).items() if p in {s['provider'] for s in sources}}
    if 'Pluto' not in counts:
        raise ValueError('FAST Pluto baseline unavailable; no publication')
    if any(counts.get(p, 0) < n * .7 for p,n in previous.items()):
        raise ValueError('Existing FAST source missing or substantially smaller; no publication')
    kept, review = curate(rows, audit_rows, excluded)
    matched = {r['audit_key'] for r in kept}
    missing = sorted(set(approved)-matched)
    if not any(r['provider']=='Pluto' for r in kept):
        raise ValueError('No approved Pluto channels found; no publication')
    report_dir = Path(os.environ.get('RUNNER_TEMP', '/tmp'))
    report_dir.mkdir(parents=True, exist_ok=True)
    with (report_dir/'festy-fast-review.csv').open('w', encoding='utf-8-sig', newline='') as f:
        w = csv.DictWriter(f, fieldnames=['provider','channel','playlist_id','audit_id','decision','replacement'])
        w.writeheader()
        w.writerows(review)
        for k in missing:
            a = approved[k]
            w.writerow({'provider':a['provider'],'channel':a['name'],'playlist_id':'','audit_id':a['id'],'decision':'missing: approved ID not found in public M3U','replacement':''})
    (report_dir/'festy-fast-summary.json').write_text(json.dumps({
        'sources': counts, 'failed': failed, 'unsupported_entries': rejected,
        'sling_configured': bool(sling), 'kept': len(kept),
        'master_audit_kept': len(approved)+len(excluded),
        'policy_exclusions': dict(collections.Counter(excluded.values())),
        'approved_audit_channels': len(approved), 'missing_approved_channels': len(missing),
        'retained_by_provider': dict(collections.Counter(r['provider'] for r in kept)),
        'decisions': dict(collections.Counter(r['decision'] for r in review))
    }, indent=2))
    with (report_dir/'festy-fast-missing.csv').open('w', encoding='utf-8-sig', newline='') as f:
        w = csv.DictWriter(f, fieldnames=['provider','id','name','epg'])
        w.writeheader()
        for k in missing:
            w.writerow({field:approved[k].get(field,'') for field in w.fieldnames})
    if str(CATEGORY) in {str(c['category_id']) for c in selected}:
        raise ValueError('FAST category ID collides with private category')
    if any(c.get('category_name') == 'FAST M3U' for c in selected):
        raise ValueError('Existing category named FAST M3U; review before publishing')
    upstream = {str(r.get('stream_id')) for group in grouped.values() for r in group}
    routes, public = {}, []
    signatures = {(r['provider'],tuple(r['ids']),r['name'],r['url']) for r in rows if r['audit_key'] in matched}
    repetitions = collections.Counter((p,ids) for p,ids,_,_ in signatures)
    audit_index = {(x['provider'],x['id']):x for x in audit_rows}
    for r in kept:
        a = audit_index.get(r['audit_key'])
        # Stable IDs use the native identifier when available. For repeated distinct
        # entries with the same identifier, include the URL so both remain visible.
        identity = [r['provider'], (a['id'] if a else r['ids'][0]) if r['ids'] else r['name']]
        if not r['ids'] or repetitions[(r['provider'], tuple(r['ids']))] > 1:
            identity.append(r['url'])
        digest = hashlib.sha256(json.dumps(identity,ensure_ascii=False,separators=(',',':')).encode()).digest()
        sid = FIRST_ID + int.from_bytes(digest[:8], 'big') % SPAN
        key = str(sid)
        if key in routes or key in upstream:
            raise ValueError('FAST stream ID collision; no publication')
        routes[key] = r['url']
        if not a or a['decision'] != 'keep' or not a.get('epg'):
            raise ValueError('Approved channel is missing its audited EPG ID')
        epg = a['epg']
        public.append({'num':len(public)+1, 'name':f"{r['name']} [{r['provider']}]",
                       'stream_id':sid,'stream_type':'live','stream_icon':r['logo'],
                       'epg_channel_id':epg,'category_id':str(CATEGORY),'category_ids':[CATEGORY],
                       'added':'0','custom_sid':'','tv_archive':0,'tv_archive_duration':0,
                       'direct_source':''})
    print('APPROVED AUDIT:',len(approved),'matched:',len(matched),'missing:',len(missing),flush=True)
    print('FAST M3U:',len(public),'retained;',len(review)-len(public),'excluded;',len(failed),'source failures',flush=True)
    return public, routes, counts
