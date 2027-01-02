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
    '51c75f7bb6f26ba1cd00002f',
    '545943f1c9f133a519bbac92',
    '554158e864526b29254ff105',
    '56171fafada51f8004c4b40f',
    '561c5b0dada51f8004c4d855',
    '561d7d484dc7c8770484914a',
    '563a970aa1a1f7fe7c9daad7',
    '569546031a619b8f07ce6e25',
    '580e87ff497c73ba2f321dd3',
    '5812bcc8237a6ff45d16c407',
    '5812bd9f249444e05d09cc4e',
    '5812be1c249444e05d09cc50',
    '5812bfbe4ced4f7b601b12e6',
    '5873fc21cad696fb37aa9054',
    '5877ac8cb791f4eb4a140d81',
    '58af4c093a41ca9d4ecabe96',
    '58d947b9e420d8656ee101ab',
    '58e55b14ad8e9c364d55f717',
    '5a4d35dfa5c02e717a234f86',
    '5a4d3a00ad95e4718ae8d8db',
    '5a66795ef91fef2c7031c599',
    '5adf96e3e738977e2c31cb04',
    '5aea40b35126c2157123aa64',
    '5aec96ec5126c2157123c657',
    '5b4e69e08291147bd04a9fd7',
    '5b4e92e4694c027be6ecece1',
    '5b4e94282d4ec87bdcbb87cd',
    '5b4e96a0423e067bd6df6901',
    '5b4e99f4423e067bd6df6903',
    '5b4fc274694c027be6ed3eea',
    '5b64a245a202b3337f09e51d',
    '5ba3fb9c4b078e0f37ad34e8',
    '5bb1ad55268cae539bcedb08',
    '5bb1af6a268cae539bcedb0a',
    '5bb3fea0f711fd76340eebff',
    '5bee1a7359ee03633e780238',
    '5bf48085851dd5632e2f7b4d',
    '5c2d64ffbdf11b71587184b8',
    '5c37d6712de254456f7ec340',
    '5c665db3e6c01b72c4977bc2',
    '5c6dc88fcd232425a6e0f06e',
    '5c6eeb85c05dfc257e5a50c4',
    '5ca525b650be2571e3943c63',
    '5ca670f6593a5d78f0e85aed',
    '5ca671f215a62078d2ec0abf',
    '5ca672f515a62078d2ec0ad2',
    '5ca673e0d0bd6c2689c94ce3',
    '5ca6748a37b88b269472dad9',
    '5cb0cae7a461406ffe3f5213',
    '5cbf6a868a1bce4a3d52a5e9',
    '5ce4475cd43850831ca91ce7',
    '5ce44810b421747ae467b7cd',
    '5ce5a8954311f992edbe1da2',
    '5d0c16d686454ead733d08f8',
    '5d14fb6c84dd37df3b4290c5',
    '5d14fc31252d35decbc4080b',
    '5d14fd1a252d35decbc4080c',
    '5d14fdb8ca91eedee1633117',
    '5d40bebc5e3d2750a2239d7e',
    '5d48678d34ceb37d3c458a55',
    '5d48685da7e9f476aa8a1888',
    '5d51ddf0369acdb278dfb05e',
    '5d51e2bceca5b4b2c0e06c50',
    '5d51e791b7dba3b2ae990ab2',
    '5d81607ab737153ea3c1c80e',
    '5d8beeb39b5d5d5f8c672530',
    '5d8bf0b06d2d855ee15115e3',
    '5d93b635b43dd1a399b39eee',
    '5d9ccd538661290009ecbdb7',
    '5da0d75e84830900098a1ea0',
    '5da0d83f66c9700009b96d0e',
    '5dae084727c8af0009fe40a4',
    '5dae0b4841a7d0000938ddbd',
    '5db0ad56edc89300090d2ebb',
    '5dc1cb279c91420009db261d',
    '5e1f7e089f23700009d66303',
    '5e54187aae660e00093561d6',
    '5e82530945600e0007ca076c',
    '5e825550e758c700077b0aef',
    '5e84f54a82f05300080e6746',
    '5e8df4bc16e34700077e77d3',
    '5e9debf8c881310007d7bde1',
    '5e9decb953e157000752321c',
    '5ef3977e5d773400077de284',
    '5efbd29e4aa26700076c0d06',
    '5efbd39f8c4ce900075d7698',
    '5f15e32b297f96000768f928',
    '5f15e3cccf49290007053c67',
    '5f21e7b24744c60007c1f6fc',
    '5f21e8a6e2f12b000755afdb',
    '5f21ea08007a49000762d349',
    '5f24662bebe0f0000767de32',
    '5f31fd1b4c510e00071c3103',
    '5f32f26bcd8aea00071240e5',
    '5f36d726234ce10007784f2a',
    '5f4d83e0a382c00007bc02e7',
    '5f4d8594eb979c0007706de7',
    '5f4d863b98b41000076cd061',
    '5f4d86f519358a00072b978e',
    '5f4d878d3d19b30007d2e782',
    '5f68f53eb1e5800007390bf8',
    '5f7791b8372da90007fd45e6',
    '5f77939a630f530007dde654',
    '5f7794162a4559000781fc12',
    '5f7794a788d29000079d2f07',
    '5f7796e470510900070d4e3d',
    '5f77977bd924d80007eee60c',
    '5fb584b7613a31000789de5a',
    '5fd7b8bf927e090007685853',
    '5fd7bb1f86d94a000796e2c2',
    '5fd7bca3e0a4ee0007a38e8c',
    '5ff8c708653d080007361b14',
    '6000a5a9e767980007b497ca',
    '601a0342dcf4370007566891',
    '6036e6e7ac69c400072afca2',
    '6036e7c385749f00075dbd3b',
    '603fde9026ecbf0007752c2c',
    '60807fd5db701400078219c2',
    '609bfa51fbecc1000733152e',
    '60a3d889a5b3690008dc7fe8',
    '60f5d389985a0c0007357304',
    '60f75178e7f8aa0007e9c259',
    '60f754f98185580007eb0754',
    '60f75771dfc72a00071fd0e0',
    '60f760bbdf090700075d7bfe',
    '60f85644a9493e0007a1f035',
    '60faf9ddfcc1f200070a5932',
    '60faffc3fbbc120007fc4376',
    '60fb01a24795a6000762fe83',
    '60fb040d4795a6000762fe8f',
    '6127e12ed140e900077e7b6f',
    '61325c4f982acd000723287e',
    '61325d18f5166c00081b84e0',
    '613260e4bdb71c00070d63fa',
    '6132619f9ddaa50007e7dd86',
    '61326275b3c86a00078e4833',
    '614501c653ceee000772b0ca',
    '615b8ec39e878900073f419a',
    '6176f39e709f160007ec61c3',
    '6176fd25e83a5f0007a464c9',
    '617b37b361e0fd0008cfd8c5',
    '6197086891ddd4000739941a',
    '61b3b8c645b45d0007a9bb8d',
    '61d4b38226b8a50007fe03a6',
    '61d4c2817a823d00070ba53e',
    '61f07513227feb00073ee6bc',
    '61f33318210549000806a530',
    '620bfa7df72827000703ddb1',
    '623a1b5188ecdc0007c9ef5a',
    '623b92a2ccefed0007b1db48',
    '623b93628e6ded0007337d4d',
    '6267352efcf21c0007c76642',
    '627d355aa95efd00077afcc7',
    '6283d51144ad8f0007fa382d',
    '628e685ba3811100070551a8',
    '62ba60f059624e000781c436',
    '62f54c11b3af68000702c304',
    '62f54c6439183b000769fb8f',
    '62fa8176b9884200074ef5ae',
    '633354b63df9700007f6a1b7',
    '63335b193583440007c859fb',
    '63335df531a7590007c226b9',
    '6334a3355471ee0007609e21',
    '6334a3ffdc283500076acf92',
    '634dacf51d90320007fcd5fa',
    '634ee8f95aa9870007248333',
    '634f3011f4fff20007431641',
    '634f307c7a068e00072c9982',
    '636adc255bcf470007d6e0e2',
    '636c2b3c55d2e700074105c4',
    '637413d8531e0c0007442d6d',
    '640a64bd73e013000893d4e0',
    '643f035d5a0cd50008361534',
    '643f03b9d8436e0008edf021',
    '6450209d939a5900084dba1d',
    '6452c77ed3fdde00080eb3a8',
    '6452c814939a590008567a3b',
    '645e7828e1979c00087b75b4',
    '649ddbfb6f29ec000874ca9e',
    '64b585f84ea480000838e446',
    '64d1606b4c5ed80008e3b8b9',
    '64d2b6bf9b414d0008187d83',
    '64dab9df3d48f40008868091',
    '64e561a4354251000823a0e0',
    '651f239d9c7aeb0008286823',
    '6532e6a9bdf3cf000887ab29',
    '6532e7fa045c3d0008514ca7',
    '6532e8342cf13100083b404c',
    '65453f30085df200085883d8',
    '65492fc7056b9700088560b5',
    '654930a8346f420008d3b0b8',
    '6549310a53fc97000838fcc9',
    '6549316d2c1d330008631496',
    '6549322e53fc97000838febc',
    '654932fa4d6d8f00084c4723',
    '6549337183595c000815ad05',
    '654933ac986ad20008a1f406',
    '654933e253fc970008390114',
    '6549341853fc9700083901ac',
    '656535fc2c46f30008870fae',
    '65653817c917a5000844bc30',
    '656538f8954b020008d389db',
    '6565413e4261ca0008215320',
    '656542ae4261ca00082154a8',
    '6565430c9d5ac4000822f508',
    '65775af3b3801200084a3aa4',
    '65775d29dfed030008cb3db2',
    '65a6dafb7bdc8d0008473c85',
    '65a9b20f0c7ff50008d3a3b6',
    '65c69bbfd77d450008c7ffee',
    '65c69bf23ef47d0008583967',
    '65e23f340d4561000821540d',
    '663946c1b18d700008d9c168',
    '664e640a0120f40008be4582',
    '664fd48894d5580008e45e7c',
    '6661f11a41af6400080e90d8',
    '666b265722acab000885c6aa',
    '666b38a5efa2a10008b15b3a',
    '6675c742ca74680008566b88',
    '6675c7868768aa0008d7f1c7',
    '6675c88da1d7ad00084762cb',
    '667f3852efa2a10008e1e514',
    '667f393836a2f90008fd17c0',
    '66abefe5d2d50d00082c7d12',
    '66ba495ffe11e5000881f049',
    '66c638726838ee00085ac20d',
    '66df8a29b25d2b0008fc5fe0',
    '66df8aa7abec540008ca8cb6',
    '66e0b265dd2d690008c5496b',
    '66e0b4866ad04d0008fff4d8',
    '66e0b4a3f0f17500085cc268',
    '66ff0cf663292d0008320cf8',
    '66ff1d5a565d3a000892bdcd',
    '672e4d915534bb0008c50168',
    '673247127d5da5000817b4d6',
    '67352ed93a61d4000881f9fa',
    '673bf05ddaad7f0008ac7a5c',
    '674f735a2fb8a100087bf253',
    '67882c1c7b11714b795c2008',
    '6793ea255225b515b4ba91a7',
    '67c62ac2095aea2ec805eb34',
    '68487fb3f212bedacf5a53e3',
    '68509fe882d704acfc5bacd1',
    '686c2677ed17cf4c900a496d',
    '686d61503484d6073283059d',
    '68757c45759366af05b3b199',
    '68757c60552299d2b080eab6',
    '68757effdf333e336be1e49f',
    '68758038552299d2b08162e3',
    '687ff00ff6bc08130f16ab81',
    '6887a4e01067b66fa16966ec',
    '6887a86be3703b7d42b3eca3',
    '6887a8fd8e92b5e0a7244e88',
    '6887aaade3703b7d42b64be8',
    '6887aaf4e3703b7d42b71a1e',
    '68939e206727ec919bb39061',
    '68bb162bb3900870ec364cbe',
    '68bb164fb3900870ec368759',
    '68bb167e00a2f063fdf7ee8f',
    '68bb16916523408b14bac7f8',
    '68bb16a500a2f063fdf89f8c',
    '68bb16ba3efb41cd971f3ce6',
    '68bb16e7f89c82a68bcc4397',
    '68c32d88f56983aba40052bd',
    '68e9913c4a666b9054849832',
    '68ee9a999938143525bfc385',
    '68f690e7a25ba0aab32bed92',
    '68fbf8101d26140175db8b58',
    '6913e381b6bf26bb6e798c13',
    '691cf0410a78a9ce61ad2121',
    '69445a9a78c0c45b6c9aa8b9',
    '695c32671ca20bb8ca7fd8f7',
    '695c32e61ca20bb8ca802eb9',
    '696689d13b9ce349c9be3a18',
    '696998915a0ae9e1b563f0c6',
    '69699b6d23ea437206f4a036',
    '698384cb7230043f21f4a3f4',
    '6996296087742204bff43147',
    '69d6c7befde57cd5ba0160c3',
    '69d7ebb726eeec84158e28cb',
    '69d7ebff029c431826bd328e',
    '69eaa34817801c84fca05d94',
    '69fa3faab9c0f0d444e64de3',
    '6a065830853a01a827f6dd65',
    '6a15c9cfee864509203dd2af',
    '6a28827ef4a627f3b07df1ea',
    '6a2b0d669465b98649cd0ba1',
    '6a2b0e66c2b638404f0a4ffb',
    '6a2b0eab9465b98649cd0d2f',
    '6a2b0edf201df02a8bfea30a',
    '6a2b0f2509705ebdf781231d',
    '6a304723ff3691f8e68a2e74',
    '6a4bf0a89ad0c6d75edc026b',
    '6a4fd96d7652851fb490204f',
    '6a4fd9f5445cbf6c14ae3ea2',
    '6a5ff6d9c868f8fd984e005c',
    '6a70da97a4bf6cded4fdaf53',
    '6a8dd1d49547fd4fecc14d86',
    '6aa043fe0c9f5239c2c508c2',
    '6aab1ea02cfd341eb5036c5a',
    '6aab1ec6f2eaa8924745678e',
    '6aab1f18c349e6a78bb489ad',
    '6ac5067030fb504db0658842',
    '6ad12962e6621e77d3b88502',
    '6ad79d62a4021a92c79545a6',
    '6ad79f775db95e3dac2ae44c',
    '6ad7a07e13fe741bc260bfe0',
    '6ad7a1a6887970b5070d3994',
    '6ad7a23d0f04c58afc0110ad',
    '6ad7a32a91d45be5658a50fa',
    '6ad7a4b9e341f17f18906572',
    '6ad7a57b1190f084ae117fe7',
    '6ad7a6a1e341f17f18909399',
    '6ad7a739256eee83f133749e',
    '6ad7a7be43496b8a1caf7082',
    '6ad7a8411beb399aadd298d3',
    '6ad7a903a4021a92c795cced',
    '6ad7a97aa9b3de1ec8f609ad',
    '6aeb65de887970b5077e2196',
    '6aeb66ec8b949dfc56d2e574',
    '6aeb6861a0c7adad77b5fa63',
    '6aeb692ff2095818bac4db50',
    '6aeb69ece2d1f544c5f08906',
    '6afb376f5db95e3dacdebad9',
    '6afb3e44365deb3f0203e1f2',
    '6afc7b4b5db95e3dace4712e',
    '6b04d1bfbd09e527332ff91c',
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
    if old.get('fast_enabled') and any(retained.get(p,0)<n*.7 for p,n in previous.items() if p in {s['provider'] for s in sources}):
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
