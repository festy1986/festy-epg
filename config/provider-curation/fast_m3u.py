"""Public, personal-use FAST playlist ingestion; never call a playback endpoint."""
import collections
import concurrent.futures
import csv
import hashlib
import json
import os
import re
from pathlib import Path
from urllib.parse import urlsplit, unquote
from urllib.request import Request, urlopen

P = Path(__file__).parent
GROUP_NAMES = {'Pluto':'Pluto TV','Tubi':'Tubi','Plex':'Plex','Xumo':'Xumo Play',
               'Roku':'The Roku Channel','Samsung':'Samsung TV Plus','LG':'LG Channels','Sling':'Sling Freestream'}
CATEGORY_IDS = {provider:2100000000+i for i,provider in enumerate(GROUP_NAMES)}
# A public URL without device/auth tokens is required, not a locally synthesized link.
LG_IDENTITIES = {'the shield - rescue me':'FREQ1718-US',
                 "dawson's creek - party of five":'FREQ1660-US',
                 'america says':'FREQ1647-US','jewelry tv':'jewelrytv_amg01579c2_us'}

FIRST_ID = 1200000000
SPAN = 890000000
MAX_BYTES = 16 * 1024 * 1024
ATTR = re.compile(r'([\w-]+)\s*=\s*(?:"([^"]*)"|\'([^\']*)\'|([^\s,]+))')

def public_url(s):
    try:
        u = urlsplit(s)
        return (u.scheme in ('http', 'https') and bool(u.hostname)
                and not u.username and not u.password and not any(ord(c) < 33 for c in s)
                and not any(c in s for c in ('|', '\\', '"', '<', '>'))
                and not re.search(r'\[[^\]]+\]|\{[^}]+\}', unquote(s)))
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
                'logo': attrs.get('tvg-logo', ''), 'url': line,
                'group':attrs.get('group-title',''), 'language':attrs.get('tvg-language',attrs.get('language',''))})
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
    if row['provider']=='LG' and not row['ids']:
        name=re.sub(r'^\d+\s*[-:.]?\s*','',row['name']).strip().casefold()
        native=LG_IDENTITIES.get(name)
        # Exact reviewed labels only; never admit Pluto redirects as LG feeds.
        if native and urlsplit(row['url']).hostname!='jmp2.uk' and ('LG',native) in audit:
            candidates.add(('LG',native))
    for value in row['ids']:
        for v in variants(row['provider'], value):
            k = (row['provider'], v)
            if k in audit: candidates.add(k)
    return next(iter(candidates)) if len(candidates) == 1 else None

# Only Pluto is active for now. Other source definitions, audit rows and
# exclusion rules remain intact for future reactivation.
ACTIVE_FAST_PROVIDERS = frozenset({'Pluto'})
# Exact user-curated Pluto channel IDs; no name/genre heuristics for this list.
PLUTO_MANUAL_IDS = frozenset((
    '569546031a619b8f07ce6e25',  # Pluto TV Horror
    '5c6dc88fcd232425a6e0f06e',  # Pluto TV Terror
))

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
    # The explicit Pluto selection overrides automatic exclusions for Pluto alone.
    manual_keys = {('Pluto', native_id) for native_id in PLUTO_MANUAL_IDS}
    if not manual_keys <= {k for k,r in audit.items() if r['decision']=='keep' and r.get('epg')}:
        raise ValueError('Curated Pluto ID missing from master audit; review before publishing')
    for k,r in audit.items():
        if r['decision'] != 'keep':
            continue
        if k[0] not in ACTIVE_FAST_PROVIDERS:
            excluded[k] = 'dormant_provider'
        elif k[0] == 'Pluto':
            if k in manual_keys:
                excluded.pop(k, None)
            else:
                excluded[k] = 'manual_pluto'
    approved = {k:r for k,r in audit.items() if r['decision']=='keep' and k not in excluded}
    print('FAST policy: approved',len(approved),'excluded',len(excluded),
          dict(collections.Counter(excluded.values())),flush=True)
    return approved, excluded

# Whole-word geography: all US states, Canadian provinces and the city/metro
# names encountered in the audited feeds. Ambiguous names are excluded on purpose.
GEO = re.compile(r"\b(?:alabama|alaska|arizona|arkansas|california|colorado|connecticut|delaware|florida|georgia|hawaii|idaho|illinois|indiana|iowa|kansas|kentucky|louisiana|maine|maryland|massachusetts|michigan|minnesota|mississippi|missouri|montana|nebraska|nevada|new hampshire|new jersey|new mexico|new york|north carolina|north dakota|ohio|oklahoma|oregon|pennsylvania|rhode island|south carolina|south dakota|tennessee|texas|utah|vermont|virginia|washington|west virginia|wisconsin|wyoming|alberta|british columbia|manitoba|new brunswick|newfoundland|nova scotia|ontario|quebec|saskatchewan|atlanta|baltimore|boston|charlotte|chicago|cleveland|dallas|denver|detroit|houston|indianapolis|los angeles|miami|minneapolis|nashville|orlando|philadelphia|phoenix|pittsburgh|portland|raleigh|durham|sacramento|salt lake city|san diego|san francisco|seattle|st[. ]+louis|tampa|las vegas|beverly hills|hollywood|laguna beach|providence|el dorado|hong kong|madrid|manchester|london|toronto|montreal|vancouver|ottawa|calgary|edmonton|winnipeg|birmingham|glasgow|liverpool|bristol|cardiff|belfast|leeds|york|paris|jersey shore|socal|chgo|phly|msg sportszone|man city|gotham|bondi|tribeca|beyblade city|lone star|dq?cc: making the team)\b|(?:^|[:/ ]+)(?:LA|NY|NWT)(?:$|[ /:])", re.I)
NEWS = re.compile(r"\b(?:news(?:now|nation|[0-9]+)?|[0-9]+news|newscast|weather\w*|accuweather\w*|wn[ ]|cnn|bloomberg|business insider|today all day|daily wire|blaze live|thegrio|fox soul|hollywire|tmz|et|vice|60 minutes|sports hq|locked on|sportsgrid|sports illustrated tv|yahoo!? sports|sports talk|nbc sports now|unbeaten sports|the jim rome show|the ringer from spotify|the prof g channel|court tv(?! legendary trials)|law\s*&\s*crime|localish|politics|opinion|financial)\b",re.I)
FOREIGN = re.compile(r"\b(?:español|espanol|spanish|latino|latinx|latin[ -]american|portuguese|brazilian|french|français|german|italian|italiano|korean|chinese|mandarin|cantonese|japanese|hindi|arabic|turkish|russian|tagalog|vietnamese|thai|indonesian|filipino|non[ -]english|asian(?:crush| drama)?|amasian|aliwko|jubao|clic|combatv|corazón|corazon|historias de|películas|peliculas|movieitaly|kanal d|latv|americatevé|afrolandtv|demand africa|nolly africa|mera mera|rakuten viki|free tv asia|freetv asia|tvb pearl|k[ ._-]?(?:drama|pop|food|movie[s]?|reality|stories)|cj enm|kocowa|series k|smtown|hi-yah|mhz mysteries|grjngo|joysauce|combate global|el rey rebel|historia|classica|qwest tv|trace urban|reggae vibes|euro hits|zenlife|genie k|new k|romcom k|anime|crunchyroll|naruto|boruto|retrocrush|inuyasha|hunter x hunter|jojo.s bizarre adventure|one piece|sailor moon|tock tock movies|cindie tv|feva tv|freetv live)\b",re.I)
def display_name(name,provider):
    name=re.sub(r'^\d+\s+','',name) if provider=='LG' else name
    name=re.sub(r'^(?:Pluto TV|Pluto|Xumo Free|Xumo Play|Xumo|The Roku Channel|Roku|Samsung TV Plus|Samsung|LG Channels|Sling Freestream|Tubi|Plex)\s*[:|–-]?\s+(?=\S)','',name,flags=re.I)
    name=re.sub(r'\s+(?:on |by )?(?:Pluto TV|Pluto|Tubi|Plex|Xumo Play|Xumo|The Roku Channel|Roku|Samsung TV Plus|LG Channels|Sling Freestream)\s*$','',name,flags=re.I)
    # Clean marketing wrappers on every provider, not just Dateline.
    tail = re.compile(r"\s*(?:\[(?:FAST|HD|FHD|UHD|4K|US|CA|UK)\]|\((?:FAST|HD|FHD|UHD|4K|US|CA|UK)\)|\bFAST CHANNEL|\bFAST|\b24\s*/\s*7|\b24\s*7|\b(?:HD|FHD|UHD|4K)|\bEnglish|\b(?:presented |powered |hosted )?by (?:A&E|MGM|HISTORY|Lionsgate|Lifetime|Food Network|Magnolia Network|DUST|ALTER|Mech\+|TV One|Stingray|Shudder|Nancy Grace|Sen)|\bon (?:iHeartRadio|Tubi)|\bfrom Spotify)\s*$",re.I)
    while True:
        cleaned=tail.sub('',name).strip(' -–|')
        if cleaned==name:break
        name=cleaned
    name=re.sub(r'^(?:Warner Bros\. TV|A&E(?:[’\']s)?|ABC)(?:\s+)(?=\S)','',name,flags=re.I)
    name=re.sub(r'\s+',' ',name).strip(' -–|')
    # Remove TV/Channel on recognizable individual shows (not on genuine
    # network brands such as Tennis Channel 2 or Gusto TV).
    show_wrappers = {
      'AFV with Alfonso Ribeiro':"America's Funniest Home Videos",
      'The Bob Ross Channel':'Bob Ross','The Carol Burnett Show':'The Carol Burnett Show',
      'Ghost Hunters Channel':'Ghost Hunters','The FBI Files':'FBI Files',
      'The Emeril Lagasse Channel':'Emeril Lagasse','Emeril Lagasse Channel':'Emeril Lagasse',
      'The Jamie Oliver Channel':'Jamie Oliver','The Martha Stewart Channel':'Martha Stewart',
      'The Johnny Carson Show':'Johnny Carson','Johnny Carson TV':'Johnny Carson',
      'Jimmy Fallon TV':'Jimmy Fallon','Letterman TV':'Letterman','Conan O\'Brien TV':"Conan O'Brien",
      'The Judge Judy Channel':'Judge Judy','The Jack Hanna Channel':'Jack Hanna',
      'The Sherlock Holmes Channel':'Sherlock Holmes','The Great British Baking Channel':'The Great British Baking Show',
      'The Celebrity Name Game Channel':'Celebrity Name Game','Family Affair Channel':'Family Affair',
      'iCarly TV':'iCarly','Sonic TV':'Sonic','Dora TV':'Dora','Mark Rober TV':'Mark Rober',
      'iShowSpeed TV':'iShowSpeed','Ninja Kidz TV':'Ninja Kidz','TNA Wrestling Channel':'TNA Wrestling',
      'TV One CRIME & JUSTICE':'TV One Crime & Justice','Are We There Yet':'Are We There Yet?',
      'Murder; She Wrote':'Murder, She Wrote','Murder She Wrote':'Murder, She Wrote',
      'ACCDN':'ACC Digital Network','Dateline 24/7':'Dateline',
      "America’s Funniest Home Videos":"America's Funniest Home Videos",
      'Dr. Phil Envoy':'Dr. Phil Envoy',
    }
    aliases={key.casefold():value for key,value in show_wrappers.items()}
    return aliases.get(name.casefold(),name)

def published_name(name,provider):
    # Add a provider tag only to the published name; leave curation unchanged.
    suffix = re.compile(r'\s*[-–—]\s*(?:' +
                        '|'.join(re.escape(label) for label in
                                 sorted({provider, GROUP_NAMES[provider]}, key=len, reverse=True)) +
                        r')\s*$', re.I)
    while suffix.search(name):
        name = suffix.sub('', name).strip()
    base = display_name(name,provider)
    while suffix.search(base):
        base = suffix.sub('', base).strip()
    return f'{base} - {provider}'


def policy_reason(row,a):
    names=' '.join((row['name'],a['name']))
    group=row.get('group','')
    lang=row.get('language','').strip().casefold()
    if lang and lang not in ('en','eng','english','en-us','en-ca','en-gb','en_us','en_gb','en_ca'):
        return 'non_english or unverified language'
    # Program-specific feeds are not general news networks, even when grouped
    # under News by a FAST provider. Match the audited title, not the genre.
    program_names = (a['name'].strip(), display_name(a['name'],row['provider']))
    program_feed = any(re.fullmatch(
        r"(?:Dateline|48 Hours|60 Minutes|20\s*/\s*20|Nightline|Inside Edition|"
        r"Unsolved Mysteries|Today All Day|ET|Entertainment Tonight|TMZ|The TMZ Channel)",
        title, re.I) for title in program_names)
    if not program_feed and (NEWS.search(names) or NEWS.search(group)):
        return 'news/current affairs'
    if GEO.search(names):
        return 'state/city/metro in channel name'
    if FOREIGN.search(names) or FOREIGN.search(group):
        return 'non_english or unverified language'
    # Avoid unverified generic storefront and service-only channels.
    if re.fullmatch(r'(?:Plex24|Samsung Television Network|Plex|Pluto TV|Tubi|Xumo Play|Roku|LG Channels)',row['name'],re.I):
        return 'generic provider channel'
    if not display_name(row['name'],row['provider']):
        return 'empty cleaned name'
    return None

def curate(rows, audit_rows, excluded=None):
    """Only one stream for each exact retained Stage-08 provider + native ID."""
    audit = {(r['provider'], r['id']): r for r in audit_rows}
    excluded = excluded if excluded is not None else load_selection(audit_rows)[1]
    allowed = {k for k, r in audit.items() if r['decision'] == 'keep' and k not in excluded}
    kept, review, seen, seen_urls = [], [], set(), set()
    for r in rows:
        r['audit_key'] = identified(r, audit)
        a = audit.get(r['audit_key'])
        if not a:
            reason = 'excluded: not an exact audited channel ID'
        elif r['audit_key'] in excluded:
            reason = 'excluded: FAST policy ' + excluded[r['audit_key']]
        elif r['audit_key'] not in allowed:
            reason = 'excluded: duplicate from completed Stage-08 audit'
        elif not (r['provider'] == 'Pluto' and a['id'] in PLUTO_MANUAL_IDS) and (policy := policy_reason(r,a)):
            reason = 'excluded: ' + policy
        elif r['url'] in seen_urls:
            reason = 'excluded: identical public stream URL already retained'
        elif r['audit_key'] in seen:
            reason = 'excluded: repeated audited provider channel ID'
        else:
            seen.add(r['audit_key'])
            seen_urls.add(r['url'])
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
    if not sling and 'Sling' in ACTIVE_FAST_PROVIDERS:
        print('FAST Sling: no verified public non-DRM M3U; optional source not configured', flush=True)
    # An unavailable public source contributes no routes or empty category.
    # A failed refresh of an already published source preserves the previous
    # atomic snapshot instead of silently removing groups/assignments.
    previous = old.get('fast', {}).get('counts', {})
    kept, review = curate(rows, audit_rows, excluded)
    retained=collections.Counter(r['provider'] for r in kept)
    # Explicit manual Pluto lineup transition: both selected native IDs must
    # be present. The previous count-ratio guard remains for every other provider.
    if 'Pluto' in ACTIVE_FAST_PROVIDERS:
        actual_pluto = {r['audit_key'][1] for r in kept if r['provider']=='Pluto'}
        if actual_pluto != PLUTO_MANUAL_IDS:
            raise ValueError('Requested Pluto lineup incomplete; no publication')
    if old.get('fast_enabled') and any(retained.get(p,0)<n*.7 for p,n in previous.items() if p in {s['provider'] for s in sources} and p != 'Pluto'):
        raise ValueError('Existing FAST source missing or substantially smaller; no publication')
    matched = {r['audit_key'] for r in kept}
    missing = sorted(set(approved)-matched)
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
    active_providers={r['provider'] for r in kept}
    if {str(CATEGORY_IDS[p]) for p in active_providers} & {str(c['category_id']) for c in selected}:
        raise ValueError('FAST category ID collides with private category')
    if {GROUP_NAMES[p].casefold() for p in active_providers} & {str(c.get('category_name','')).casefold() for c in selected}:
        raise ValueError('FAST category name collides with private category')
    upstream = {str(r.get('stream_id')) for group in grouped.values() for r in group}
    routes, public = {}, []
    signatures = {(r['provider'],tuple(r['ids']),r['name'],r['url']) for r in rows if r['audit_key'] in matched}
    repetitions = collections.Counter((p,ids) for p,ids,_,_ in signatures)
    audit_index = {(x['provider'],x['id']):x for x in audit_rows}
    for r in kept:
        a = audit_index.get(r['audit_key'])
        # Stable IDs use the native identifier when available. For repeated distinct
        # entries with the same identifier, include the URL so both remain visible.
        identity = [r['provider'], a['id']]
        if r['ids'] and repetitions[(r['provider'], tuple(r['ids']))] > 1:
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
        category=CATEGORY_IDS[r['provider']]
        public.append({'num':len(public)+1, 'name':published_name(r['name'],r['provider']),
                       'stream_id':sid,'stream_type':'live','stream_icon':r['logo'],
                       'epg_channel_id':epg,'category_id':str(category),'category_ids':[category],
                       'added':'0','custom_sid':'','tv_archive':0,'tv_archive_duration':0,
                       'direct_source':''})
    print('APPROVED AUDIT:',len(approved),'matched:',len(matched),'missing:',len(missing),flush=True)
    print('FAST M3U:',len(public),'retained;',len(review)-len(public),'excluded;',len(failed),'source failures',flush=True)
    return public, routes, dict(collections.Counter(r['provider'] for r in kept))
