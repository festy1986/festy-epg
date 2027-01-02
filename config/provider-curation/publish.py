import os,json,time,hashlib,hmac,re,uuid,collections,base64,datetime
from pathlib import Path
from urllib.request import Request,urlopen
from urllib.parse import urlencode,quote,urlsplit
from urllib.error import HTTPError
from fast_m3u import build as build_fast, GROUP_NAMES, CATEGORY_IDS
P=Path(__file__).parent
D=lambda x:json.dumps(x,ensure_ascii=False,separators=(',',':')).encode()
H=lambda b:hashlib.sha256(b).hexdigest()
DAILY_LIMIT=200
RUN_LIMIT=100
BLOCKED_THROUGH_UTC='2026-12-30'
PACK_BYTES=2*1024*1024
LEDGER_PATH='config/provider-curation/kv-write-budget.json'
def utc_day():
 return datetime.datetime.now(datetime.timezone.utc).date().isoformat()
def pack_groups(grouped,put,limit=PACK_BYTES):
 # Pack each row exactly once. Keep the old all-catalogue order and original IDs.
 keys=[];index=collections.defaultdict(list);batch=[];ids=set();size=2
 def flush():
  nonlocal batch,ids,size
  if not batch:return
  key=put(batch);keys.append(key)
  for cid in ids:index[cid].append(key)
  batch=[];ids=set();size=2
 for cid,rows in grouped.items():
  for row in rows:
   n=len(D(row))+1
   if n>8*1024*1024:raise ValueError('Oversized record')
   if batch and size+n>limit:flush()
   batch.append(row);ids.add(cid);size+=n
 flush()
 return keys,dict(index)
def ledger(request):
 # Contents API compare-and-swap uses the current file SHA. Reserve before any KV PUT;
 # failed/cancelled jobs retain their reservations. No secrets are stored here.
 repo=os.environ['GITHUB_REPOSITORY'];token=os.environ['GITHUB_TOKEN']
 if os.environ.get('GITHUB_REF')!='refs/heads/main':raise ValueError('Publishing is allowed only on main')
 url='https://api.github.com/repos/'+repo+'/contents/'+LEDGER_PATH
 headers={'Authorization':'Bearer '+token,'Accept':'application/vnd.github+json','Content-Type':'application/json','X-GitHub-Api-Version':'2022-11-28'}
 def load():
  x=json.loads(request(url+'?ref=main',headers=headers))
  v=json.loads(base64.b64decode(x['content']))
  if not isinstance(v.get('reserved'),int) or v['reserved']<0 or not re.fullmatch(r'\d{4}-\d{2}-\d{2}',v.get('utc_day','')):raise ValueError('Invalid KV budget ledger')
  day=utc_day()
  if v['utc_day']>day:raise ValueError('KV budget ledger date is in the future')
  used=v['reserved'] if v['utc_day']==day else 0
  return day,used,x['sha']
 def save(day,used,sha):
  if day!=utc_day():raise ValueError('UTC day changed; retry in the new quota window')
  payload={'utc_day':day,'reserved':used,'daily_limit':DAILY_LIMIT}
  request(url,'PUT',D({'message':'Reserve KV write budget [skip ci]','content':base64.b64encode(D(payload)+b'\n').decode(),'sha':sha,'branch':'main'}),headers)
 def reserve(n):
  day,used,sha=load()
  if day<=BLOCKED_THROUGH_UTC or used+n>DAILY_LIMIT:
   print('KV daily budget unavailable; existing snapshot unchanged',flush=True);return None
  save(day,used+n,sha)
  print('KV daily reservation:',used+n,'/',DAILY_LIMIT,'UTC day',day,flush=True)
  return day
 def block():
  day,used,sha=load()
  if used<DAILY_LIMIT:save(day,DAILY_LIMIT,sha)
 return load,reserve,block

KINDS=(('live','get_live_categories','get_live_streams'),('movies','get_vod_categories','get_vod_streams'),('series','get_series_categories','get_series'))
def load_rules(directory=None):
 # The three text files are the authoritative, editable allowlists.
 directory=Path(directory) if directory is not None else Path(os.environ.get('FESTY_GROUPS_DIR', str(P/'groups')))
 rules={'live':[],'movies':[],'series':[],'live_exceptions':[]}
 for kind,filename in (('live','Live-Groups.txt'),('movies','Movie-Groups.txt'),('series','Series-Groups.txt')):
  seen=set();first=True
  for number,raw in enumerate((directory/filename).read_text(encoding='utf-8-sig').splitlines(),1):
   line=raw.strip()
   if not line or line.startswith('#'):continue
   if first and kind=='series' and line.casefold()=='series groups':
    first=False;continue
   first=False
   match=re.fullmatch(r'(.+?) = ONLY KEEP (.+?) FROM THIS GROUP',line)
   if match:
    if kind!='live':raise ValueError(f'{filename}:{number}: channel exceptions are live only')
    name,title=map(str.strip,match.groups())
    if not name or not title or name in seen:raise ValueError(f'{filename}:{number}: invalid or duplicate group')
    rules['live_exceptions'].append({'group':name,'title_contains':title})
   else:
    if ' = ' in line:raise ValueError(f'{filename}:{number}: unsupported group directive')
    name=line
    if name in seen:raise ValueError(f'{filename}:{number}: duplicate group')
    rules[kind].append(name)
   seen.add(name)
  if not rules[kind]:raise ValueError(f'{filename}: no full groups approved')
 print('Approved groups:', ', '.join(f'{k}={len(rules[k])}' for k in ('live','movies','series')), '; live single-channel exceptions:',len(rules['live_exceptions']),flush=True)
 return rules

def credential_list(primary_u,primary_p):
 # Discovery step contains only matching secret values, never unrelated secrets.
 path=os.environ.get('FESTY_EXTRA_ACCOUNTS_FILE')
 raw=json.loads(Path(path).read_text()) if path else []
 if not isinstance(raw,list):raise ValueError('Invalid additional account configuration')
 accounts=[(primary_u,primary_p)];seen={primary_u:primary_p}
 for entry in raw:
  if not isinstance(entry,dict):raise ValueError('Invalid additional account configuration')
  u,p=entry.get('username'),entry.get('password')
  if not isinstance(u,str) or not isinstance(p,str) or not u or not p or any(ord(c)<32 for c in u+p):raise ValueError('Invalid additional account credentials')
  if u in seen:
   if seen[u]!=p:raise ValueError('Duplicate username with different passwords')
   continue
  seen[u]=p;accounts.append((u,p))
 return accounts
def tag(key,u,p):
 return hmac.new(key.encode(),D([u,p]),hashlib.sha256).hexdigest()
def validated_login(login,now):
 info=login.get('user_info',{})
 if str(info.get('auth'))!='1' or str(info.get('status','')).lower()!='active':raise ValueError('Provider account is not active')
 expiry=int(info.get('exp_date') or 0)
 valid=min(now+18*3600,expiry) if expiry else now+18*3600
 if valid<=now:raise ValueError('Expired account')
 # Only known client fields, never upstream credentials or account-specific URLs.
 user={k:info[k] for k in ('auth','status','exp_date','is_trial','active_cons','created_at','max_connections','allowed_output_formats') if k in info}
 server=login.get('server_info',{})
 return {'user_info':user,'server_info':{k:server[k] for k in ('timezone','timestamp_now','time_now','rtmp_port','process') if k in server}},valid
def select_catalogue(cats,items,kind,rules):
 if not isinstance(cats,list) or not isinstance(items,list) or not cats or not items:raise ValueError('Empty provider catalogue')
 allowed=set(rules[kind]);names={str(c['category_id']):c['category_name'].strip() for c in cats}
 if len(names)!=len(cats):raise ValueError('Duplicate category IDs')
 grouped=collections.defaultdict(list);hits=collections.Counter();prime_mapped=0
 for row in items:
  cid=str(row.get('category_id'));name=names.get(cid,'')
  if name in allowed:
   # Prime 24/7 XMLTV uses provider stream IDs as its stable channel IDs.
   # Only the confirmed Prime group and its 101 published XMLTV IDs are mapped.
   if kind=='live' and name=='US| 24/7 PRIME VIDEO ᴿᴬᵂ ⁶⁰ᶠᵖˢ' and cid=='2213':
    sid=str(row.get('stream_id',''))
    if sid.isdecimal() and 1834952<=int(sid)<=1835052:
     row={**row,'epg_channel_id':sid};prime_mapped+=1
   grouped[cid].append(row)
  elif kind=='live':
   for rule in rules['live_exceptions']:
    if name==rule['group'] and rule['title_contains'].casefold() in str(row.get('name','')).casefold():grouped[cid].append(row);hits[name]+=1;break
 if kind=='live' and 'US| 24/7 PRIME VIDEO ᴿᴬᵂ ⁶⁰ᶠᵖˢ' in names.values():
  print(f'Prime 24/7 EPG IDs mapped: {prime_mapped}/101',flush=True)
 if kind=='live' and any(hits[r['group']]!=1 for r in rules['live_exceptions']):raise ValueError('Single-channel exception must match exactly one channel')
 selected=[c for c in cats if names[str(c['category_id'])] in allowed or hits[names[str(c['category_id'])]]]
 if not selected or not grouped:raise ValueError('Empty filtered catalogue')
 return selected,grouped,sorted(allowed-set(names.values()))
def fingerprint(selected,grouped):
 # Compare the full selected records, independent of provider list order and
 # display ordinal. All category/stream/series/EPG IDs and metadata must match.
 def digest(obj):return H(json.dumps(obj,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode())
 cats=sorted(digest(row) for row in selected)
 rows=sorted(digest({k:v for k,v in row.items() if k!='num'}) for group in grouped.values() for row in group)
 return H(D([cats,rows]))
def shareable(grouped):
 # An upstream direct_source can be account-specific and bypass the Xtream
 # redirect. Do not share a catalogue containing such sources with extra users.
 return not any(row.get('direct_source') for rows in grouped.values() for row in rows)

def main():
 host,u,p,account,token=[os.environ[k].strip() for k in ('XTREAM_URL','XTREAM_USERNAME','XTREAM_PASSWORD','CLOUDFLARE_ACCOUNT_ID','CLOUDFLARE_API_TOKEN')];host=host.rstrip('/')
 if urlsplit(host).scheme not in ('http','https') or not re.fullmatch('[a-fA-F0-9]{32}',account):raise ValueError('Invalid configuration')
 root=f'https://api.cloudflare.com/client/v4/accounts/{account}'
 def request(url,method='GET',data=None,headers=None):
  with urlopen(Request(url,data=data,headers=headers or {},method=method),timeout=240) as r:return r.read()
 def cf(path,method='GET',data=None,mime='application/json',raw=False):
  b=request(root+path,method,data if isinstance(data,bytes) else D(data) if data is not None else None,{'Authorization':'Bearer '+token,'Content-Type':mime})
  if raw:return b
  x=json.loads(b)
  if not x.get('success'):raise ValueError('Cloudflare operation failed')
  return x['result']
 def xc(a,user=u,password=p):return json.loads(request(host+'/player_api.php?'+urlencode(dict(username=user,password=password,**({'action':a} if a else {}))),headers={'User-Agent':'FestyPersonalFilter/2.0'}))
 publishing=os.environ.get('PUBLISH','false').lower()=='true'
 if publishing:
  load_budget,reserve_budget,block_budget=ledger(request)
  day,used,_=load_budget()
  if day<=BLOCKED_THROUGH_UTC or used>=DAILY_LIMIT:
   print('KV daily budget unavailable; no Cloudflare writes attempted',flush=True);return
 rules=load_rules();scope=hmac.new(token.encode(),D([host,u,p]),hashlib.sha256).hexdigest();policy=H(D(rules))
 auth_key=hmac.new(token.encode(),D(['festy-account-tags-v1',host]),hashlib.sha256).hexdigest()
 configured=credential_list(u,p)
 print('Configured accounts:',len(configured),'(including original primary)',flush=True)
 now=int(time.time());login,valid=validated_login(xc(''),now)
 nsroot='/storage/kv/namespaces';ns=next(n['id'] for n in cf(nsroot+'?per_page=100') if n['title']=='festy-personal-live-filter-v1');kv=nsroot+'/'+ns
 def read(key):return cf(kv+'/values/'+quote(key,safe=''),raw=True)
 try:old=json.loads(read('active-v2'))
 except HTTPError as e:
  if e.code!=404:raise
  old={}
 values={};manifest={'scope':scope,'policy':policy,'valid_until':valid,'snapshot_until':now+18*3600,'types':{},'accounts':{}}
 def put(obj):
  b=D(obj);key='v2-'+H(b);values[key]=b;return key
 manifest['login']=put(login) # Legacy Worker compatibility for the primary account.
 manifest['accounts'][tag(auth_key,u,p)]={'login':login,'valid_until':valid}
 expected={};safe_to_share=True
 for kind,ca,ia in KINDS:
  selected,grouped,missing=select_catalogue(xc(ca),xc(ia),kind,rules)
  count=sum(map(len,grouped.values()))
  previous=old.get('types',{}).get(kind,{})
  if old.get('policy')==policy and old.get('scope')==scope and count<previous.get('private_count',previous.get('count',0))*.7:raise ValueError('Unexpected catalogue shrink')
  allkeys,groupkeys=pack_groups(grouped,put)
  manifest['types'][kind]={'categories':put(selected),'all':allkeys,'groups':groupkeys,'count':count,'packed':True}
  if kind=='live':private_live=(selected,grouped)
  expected[kind]=fingerprint(selected,grouped)
  safe_to_share=safe_to_share and shareable(grouped)
  print(kind,len(selected),'groups',count,'items; missing approved groups:',missing,flush=True)
 # Sequential validation keeps provider requests bounded; one shared catalogue.
 # No account carries over unless it was validated during this refresh.
 for number,(user,password) in enumerate(configured[1:],2):
  try:
   if not safe_to_share:raise ValueError('Catalogue contains direct sources that cannot be shared safely')
   metadata,until=validated_login(xc('',user,password),int(time.time()))
   for kind,ca,ia in KINDS:
    selected,grouped,_=select_catalogue(xc(ca,user,password),xc(ia,user,password),kind,rules)
    if fingerprint(selected,grouped)!=expected[kind]:raise ValueError('Curated '+kind+' catalogue differs')
   if until<=int(time.time()):raise ValueError('Account expired during validation')
   manifest['accounts'][tag(auth_key,user,password)]={'login':metadata,'valid_until':until}
   print('Additional account slot',number,': validated',flush=True)
  except (ValueError,KeyError,TypeError,HTTPError,OSError) as exc:
   print('Additional account slot',number,': not authorized (validation unsuccessful)',flush=True)
   if isinstance(exc,HTTPError) and exc.code==429:
    print('Provider rate limit; remaining additional accounts not authorized this refresh',flush=True);break
 print('Authorized accounts:',len(manifest['accounts']),'/',len(configured),flush=True)
 if valid<=int(time.time()) or manifest['snapshot_until']<=int(time.time()):raise ValueError('Primary validation expired before publishing')
 # FAST is appended only after private-account catalogue validation. Public routes
 # never participate in private account fingerprints or change upstream credentials.
 private_selected,private_grouped=private_live
 public,routes,counts=build_fast(old,private_selected,private_grouped)
 live=manifest['types']['live']
 live['private_count']=live['count']
 manifest['fast_enabled']=True
 if public:
  fast_grouped=collections.defaultdict(list)
  for row in public:fast_grouped[row['category_id']].append(row)
  cats=[{'category_id':str(CATEGORY_IDS[provider]),'category_name':name,'parent_id':0}
        for provider,name in GROUP_NAMES.items() if str(CATEGORY_IDS[provider]) in fast_grouped]
  keys,index=pack_groups(fast_grouped,put)
  old_categories=live['categories']
  live.update(categories=put(private_selected+cats),all=live['all']+keys,
              groups={**live['groups'],**index},count=live['private_count']+len(public))
  if old_categories!=live['categories'] and not any(v['categories']==old_categories for v in manifest['types'].values()):values.pop(old_categories,None)
  shards=collections.defaultdict(dict)
  for sid,url in routes.items():shards[str(int(sid)%8)][sid]=url
  manifest['fast']={'routes':{shard:put(table) for shard,table in shards.items()},'counts':counts}
  print('FAST provider groups:',json.dumps(counts),'total:',len(public),flush=True)
 else:print('No verified-source FAST groups available; private catalogue only',flush=True)
 # Reuse content-addressed keys from both the active manifest and interrupted runs.
 known=set(old.get('keys',[]));new={}
 for k,b in values.items():
  if k in known:continue
  try:
   if read(k)==b:continue
   raise ValueError('Unexpected KV content hash mismatch')
  except HTTPError as e:
   if e.code!=404:raise
  new[k]=b
 manifest['keys']=sorted(values)
 budget=min(RUN_LIMIT,max(0,int(os.environ.get('WRITE_BUDGET',str(RUN_LIMIT)))))
 planned=len(new)+1
 if planned>budget:raise ValueError(f'Write budget exceeded: {planned} > {budget}; no writes performed')
 print('KV writes planned:',planned,'reused:',len(values)-len(new),flush=True)
 if not publishing:
  print('Dry run; no Cloudflare changes');return
 if os.environ.get('GITHUB_EVENT_NAME')=='schedule' and not old.get('fast_enabled'):
  print('First FAST-group publication requires a manual publish; no Cloudflare changes');return
 reserved_day=reserve_budget(planned)
 if not reserved_day:return
 def write(key,b):
  if utc_day()!=reserved_day:raise ValueError('UTC day changed; existing snapshot unchanged')
  try:cf(kv+'/values/'+key,'PUT',b,'application/octet-stream')
  except HTTPError as e:
   if e.code==429:
    block_budget()
    raise ValueError('Cloudflare write limit reached; further writes blocked for this UTC day')
   raise
 for k,b in new.items():
  write(k,b)
  if read(k)!=b:raise ValueError('KV readback mismatch')
 worker=(P/'worker.mjs').read_bytes();deploy=H(worker+D([scope,auth_key]));manifest['worker_hash']=deploy
 if old.get('worker_hash')!=deploy:
  meta={'main_module':'worker.mjs','compatibility_date':'2025-01-01','bindings':[{'type':'kv_namespace','name':'INVENTORY','namespace_id':ns}]+[{'type':'secret_text','name':k,'text':v} for k,v in [('XTREAM_URL',host),('XTREAM_USERNAME',u),('XTREAM_PASSWORD',p),('AUTH_SCOPE',scope),('ACCOUNT_AUTH_KEY',auth_key)]]}
  boundary='festy'+uuid.uuid4().hex
  def part(name,b,mime,filename=''):return (f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"'+(f'; filename="{filename}"' if filename else '')+f'\r\nContent-Type: {mime}\r\n\r\n').encode()+b+b'\r\n'
  body=part('metadata',D(meta),'application/json')+part('worker.mjs',worker,'application/javascript+module','worker.mjs')+f'--{boundary}--\r\n'.encode()
  # The new Worker supports the old manifest as well as packed manifests.
  cf('/workers/scripts/festy-personal-live-filter','PUT',body,'multipart/form-data; boundary='+boundary)
 write('active-v2',D(manifest))
 print('Published curated catalogues; verify on separate TiviMate playlist',flush=True)
if __name__=='__main__':
 try:main()
 except Exception as e:
  print('FAILED:',str(e) if isinstance(e,ValueError) else type(e).__name__);raise SystemExit(1)

