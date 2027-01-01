const headers={'Cache-Control':'private, no-store','Content-Type':'application/json; charset=utf-8'};
const json=(v,status=200)=>new Response(JSON.stringify(v),{status,headers});
const fail=()=>json({error:'Service temporarily unavailable'},503);
const equal=(a,b)=>typeof a==='string'&&typeof b==='string'&&a.length===b.length&&Array.from(a).reduce((d,c,i)=>d|(c.charCodeAt(0)^b.charCodeAt(i)),0)===0;
const encoder=new TextEncoder();
async function authenticate(e,m,a,b){
 if(typeof a!=='string'||typeof b!=='string'||!a||!b||a.length>4096||b.length>4096)return null;
 if(!m||m.scope!==e.AUTH_SCOPE)return null;
 const now=Date.now()/1000;
 if(m.accounts){
  if(!e.ACCOUNT_AUTH_KEY||m.snapshot_until<=now)return null;
  const key=await crypto.subtle.importKey('raw',encoder.encode(e.ACCOUNT_AUTH_KEY),{name:'HMAC',hash:'SHA-256'},false,['sign']);
  const sig=await crypto.subtle.sign('HMAC',key,encoder.encode(JSON.stringify([a,b])));
  const tag=Array.from(new Uint8Array(sig),x=>x.toString(16).padStart(2,'0')).join('');
  const account=Object.hasOwn(m.accounts,tag)?m.accounts[tag]:null;
  return account&&account.valid_until>now?account:null;
 }
 // Before migration, only the original primary account can use the old snapshot.
 if(m.valid_until<=now||!equal(a,e.XTREAM_USERNAME)||!equal(b,e.XTREAM_PASSWORD))return null;
 return {login:await e.INVENTORY.get(m.login,{type:'json'}),valid_until:m.valid_until};
}
async function fastRoute(e,m,id){
 if(!m.fast||!/^\d+$/.test(id))return null;
 const n=Number(id);
 if(n<1200000000||n>=2090000000)return null;
 const key=m.fast.routes[String(n%8)];
 if(!key)return null;
 const table=await e.INVENTORY.get(key,{type:'json'});
 if(!table)throw Error('missing public route pack');
 return Object.hasOwn(table,id)?table[id]:null;
}
export default {async fetch(req,e){try{
 const u=new URL(req.url),q=u.searchParams,p=u.pathname;
 const manifest=()=>e.INVENTORY.get('active-v2',{type:'json'});
 const redirect=()=>new Response(null,{status:302,headers:{Location:e.XTREAM_URL.replace(/\/+$/,'')+p+u.search,'Cache-Control':'private, no-store'}});
 if(!['GET','HEAD'].includes(req.method))return json({},405);
 if(['/player_api.php','/xmltv.php','/streaming/timeshift.php'].includes(p)){
 if(q.getAll('username').length!==1||q.getAll('password').length!==1)return json({user_info:{auth:0}},401);
 const username=q.get('username'),password=q.get('password'),m=await manifest();
 if(!m)return fail();
 const account=await authenticate(e,m,username,password);
 if(!account)return json({user_info:{auth:0}},401);
 if(p!='/player_api.php')return redirect();
 const a=q.get('action')||'', c=q.get('category_id')||'0';
 const kinds={get_live_categories:['live',true],get_live_streams:['live',false],get_vod_categories:['movies',true],get_vod_streams:['movies',false],get_series_categories:['series',true],get_series:['series',false]};
 if(['get_short_epg','get_simple_data_table','get_live_info'].includes(a)&&await fastRoute(e,m,q.get('stream_id')||''))return json({epg_listings:[]});
 if(a&&!kinds[a])return ['get_vod_info','get_series_info','get_short_epg','get_simple_data_table','get_live_info'].includes(a)?redirect():json({},400);
 if(!a){const x=structuredClone(account.login);if(!x)return fail();x.user_info.username=username;x.user_info.password=password;x.server_info={...x.server_info,url:u.hostname,port:'443',https_port:'443',server_protocol:'https'};return json(x);}
 const [k,cat]=kinds[a], d=m.types[k];
 if(cat){const v=await e.INVENTORY.get(d.categories,{type:'stream'});return v?new Response(v,{headers}):fail();}
 if(!/^\d{1,24}$/.test(c))return json({},400);
 const keys=c==='0'?d.all:(d.groups[c]||[]);
 // New packs serve both all-catalogue and individual category requests.
 // Legacy manifests remain supported during migration. Read one pack at a time;
 // full-catalogue requests stitch JSON arrays without parsing or reserializing.
 const enc=new TextEncoder();let first=true,idx=0,opened=false;
 const body=new ReadableStream({async pull(controller){try{
  if(!opened){opened=true;controller.enqueue(enc.encode('['));return;}
  while(idx<keys.length){
   const raw=await e.INVENTORY.get(keys[idx++],{type:'text'});
   if(typeof raw!=='string'||raw[0]!=='['||raw.at(-1)!==']')throw Error('missing chunk');
   let inner=raw.slice(1,-1);
   if(d.packed&&c!=='0')inner=JSON.stringify(JSON.parse(raw).filter(row=>String(row.category_id)===c)).slice(1,-1);
   if(!inner)continue;
   controller.enqueue(enc.encode((first?'':',')+inner));first=false;return;
  }
  controller.enqueue(enc.encode(']'));controller.close();
 }catch(err){controller.error(err);}}});
 return new Response(body,{headers});
 }
 const parts=p.split('/').slice(1).map(decodeURIComponent);if(parts.some(s=>s==='.'||s==='..'||/[\\/\0]/.test(s)))return json({},400);
 const off=['live','movie','series','timeshift'].includes(parts[0])?1:0;
 if(parts.length!==(parts[0]==='timeshift'?6:off+3)||!/^\d+(?:\.[A-Za-z0-9]{1,8})?$/.test(parts.at(-1)))return json({},401);
 const m=await manifest();if(!m)return fail();
 if(!await authenticate(e,m,parts[off],parts[off+1]))return json({},401);
 if(!off||parts[0]==='live'){
  const url=await fastRoute(e,m,parts.at(-1).split('.')[0]);
  if(url){
   const target=new URL(url);
   if(!['https:','http:'].includes(target.protocol)||target.username||target.password)return fail();
   return new Response(null,{status:302,headers:{Location:target.href,'Cache-Control':'private, no-store','Referrer-Policy':'no-referrer'}});
  }
 }
 return redirect();
}catch{return fail();}}};

