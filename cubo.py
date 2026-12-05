#!/usr/bin/env python3
import time,base64,hmac,concurrent.futures as cf,html,json,math,os,re,sqlite3,threading,unicodedata,urllib.parse as up,urllib.request as ur,xml.etree.ElementTree as ET
from datetime import datetime,timezone
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from pathlib import Path
ROOT=Path(__file__).resolve().parent
DB=ROOT/'cubo.sqlite3'
PASSWORD=os.getenv('CUBO_PASSWORD','')
LOCK=threading.BoundedSemaphore(1)
JOBS={}
JOBS_GUARD=threading.Lock()
FACE={
 'Busca geral':['casa para alugar {loc}','alugo casa {loc}','aluguel residencial casa {loc}'],
 'Classificados':['site:olx.com.br casa aluguel {loc}','site:vivareal.com.br casa aluguel {loc}','site:zapimoveis.com.br casa aluguel {loc}'],
 'Redes públicas':['site:facebook.com "alugo" casa {loc}','site:instagram.com "aluguel" casa {loc}'],
 'Imobiliárias':['imobiliária casa aluguel {loc}','corretor imóveis casa locação {loc}'],
 'Fontes regionais':['classificados locais aluga-se casa {loc}','"casa para locação" {loc} anúncio'],
 'Exploração':['"direto com proprietário" aluguel casa {loc}','"casa disponível" aluguel {loc}']}
def norm(s): return ''.join(c for c in unicodedata.normalize('NFKD',str(s).lower()) if not unicodedata.combining(c))
def clean(s): return re.sub(r'\s+',' ',html.unescape(re.sub('<[^>]*>',' ',s or ''))).strip()
def safe(u):
 try:
  p=up.urlsplit(u);return p.scheme in ('https','http') and bool(p.hostname) and not p.username and not p.password
 except ValueError:return False
def canonical(u):
 p=up.urlsplit(u);pairs=[(k,v) for k,v in up.parse_qsl(p.query,keep_blank_values=True) if not k.lower().startswith('utm_') and k.lower() not in ('fbclid','gclid','msclkid')]
 return up.urlunsplit((p.scheme.lower(),p.netloc.lower(),p.path.rstrip('/') or '/',up.urlencode(sorted(pairs)),''))
def request(url,headers=None):
 req=ur.Request(url,headers={'User-Agent':'CuboIA/0.2 public-search','Accept':'application/rss+xml, application/json, */*',**(headers or {})})
 with ur.urlopen(req,timeout=6) as r:
  data=r.read(2000001)
  if len(data)>2000000:raise ValueError('Resposta excede limite')
  return data
def query(face,q,try_keyless=False):
 key=os.getenv('BRAVE_API_KEY')
 tavily_key=os.getenv('TAVILY_API_KEY')
 provider='Brave API' if key else 'Bing RSS'
 attempts=[]
 def bing():
  root=ET.fromstring(request('https://www.bing.com/search?'+up.urlencode({'q':q,'format':'rss','setlang':'pt-br','cc':'br'})))
  return [(clean(i.findtext('title')),i.findtext('link') or '',clean(i.findtext('description'))) for i in root.findall('.//item')]
 def duck():
  raw=request('https://html.duckduckgo.com/html/?'+up.urlencode({'q':q,'kl':'br-pt'}),{'Accept':'text/html'}).decode('utf-8','replace')
  if re.search(r'anomaly-modal|challenge-form|captcha',raw,re.I) and 'result__a' not in raw:raise ValueError('Consulta bloqueada pelo provedor')
  items=[]
  for m in re.finditer(r'<a\b(?=[^>]*\bclass=["\x27][^"\x27]*\bresult__a\b)[^>]*href=["\x27]([^"\x27]+)["\x27][^>]*>(.*?)</a>',raw,re.I|re.S):
   u=html.unescape(m.group(1));u=up.urljoin('https://duckduckgo.com',u)
   p=up.urlsplit(u)
   if p.hostname in ('duckduckgo.com','html.duckduckgo.com') and p.path.startswith('/l/'):u=up.parse_qs(p.query).get('uddg',[''])[0]
   tail=raw[m.end():m.end()+5000]
   sm=re.search(r'<(?:a|div)\b[^>]*class=["\x27][^"\x27]*\bresult__snippet\b[^"\x27]*["\x27][^>]*>(.*?)</(?:a|div)>',tail,re.I|re.S)
   if safe(u):items.append((clean(m.group(2)),u,clean(sm.group(1)) if sm else ''))
  if not items and 'result__a' in raw:raise ValueError('Formato HTML não reconhecido')
  return items
 def brave():
  data=json.loads(request('https://api.search.brave.com/res/v1/web/search?'+up.urlencode({'q':q,'count':10,'country':'BR','search_lang':'pt-br'}),{'X-Subscription-Token':key,'Accept':'application/json'}))
  return [(clean(i.get('title')),i.get('url',''),clean(i.get('description'))) for i in data.get('web',{}).get('results',[])]
 def tavily():
  payload={'query':q,'search_depth':'basic','max_results':10,'include_answer':False,'include_raw_content':False,'auto_parameters':False}
  domain=re.search(r'\bsite:([a-z0-9.-]+)',q,re.I)
  if domain:
   payload['include_domains']=[domain.group(1)];payload['query']=re.sub(r'\bsite:[a-z0-9.-]+\s*','',q,flags=re.I)
  headers={'Content-Type':'application/json'}
  if tavily_key:headers['Authorization']='Bearer '+tavily_key
  else:headers['X-Tavily-Access-Mode']='keyless'
  req=ur.Request('https://api.tavily.com/search',data=json.dumps(payload).encode(),headers=headers,method='POST')
  with ur.urlopen(req,timeout=12) as r:data=json.loads(r.read(2000000))
  return [(clean(i.get('title')),i.get('url',''),clean(i.get('content'))) for i in data.get('results',[])]
 methods=[('Tavily API',tavily)] if tavily_key else [('Brave API',brave)] if key else [('Tavily sem chave',tavily)] if try_keyless else [('Bing RSS',bing)]
 collected=[]
 answered=False
 for name,fn in methods:
  try:
   items=fn();answered=True;attempts.append(name+': '+str(len(items))+' resultados brutos');collected+=items
   if any(classify(t,d+' '+up.unquote(u),'',0)[3] for t,u,d in items):break
  except Exception as e:
   attempts.append(name+': falhou ('+str(e)[:120]+')')
 return {'face':face,'query':q,'provider':' / '.join(name for name,fn in methods),'status':'ok' if answered else 'falhou','diagnostic':'; '.join(attempts),'raw_count':len(collected),'items':collected}
def classify(title,desc,loc,budget):
 text=title+' '+desc;t=norm(text);tokens=set(re.findall(r'\w+',t));words=[w for w in re.findall(r'\w+',norm(loc)) if len(w)>1]
 rent=bool(re.search(r'\b(alug\w*|loca[cç][aã]o|locar|locavel|rent\w*|arrend\w*)\b',t))
 house=bool(re.search(r'\b(casas?|sobrados?|residencias?|houses?|homes?|kitnets?|imoveis|imovel)\b',t))
 vals=set(float(m.group(1).replace('.','')+'.'+(m.group(2) or '00')) for m in re.finditer(r'R\$\s*(\d{1,3}(?:\.\d{3})+|\d+)(?:,(\d{2}))?',text,re.I))
 price=next(iter(vals)) if len(vals)==1 else None
 comp={'locação':(.40,100 if rent else 0),'tipo casa':(.25,100 if house else 0)}
 if words:comp['localização textual']=(.25,100*sum(w in tokens for w in words)/len(words))
 if budget and price and price>0:comp['orçamento']=(.1,min(100,100*budget/price))
 cov=sum(w for w,v in comp.values());score=sum(w*v for w,v in comp.values())/cov
 return round(score,1),round(cov*100),price,rent and house,{k:round(v,1) for k,(w,v) in comp.items()}
def location_match(text,loc):
 # Match the complete municipality phrase, not just generic tokens like "do" or "Ceará".
 # Comma-separated fields: all substantial locality components other than state qualifiers.
 state_names=set('acre alagoas amapa amazonas bahia ceara espirito-santo goias maranhao mato-grosso mato-grosso-do-sul minas-gerais para paraiba parana pernambuco piaui rio-de-janeiro rio-grande-do-norte rio-grande-do-sul rondonia roraima santa-catarina sao-paulo sergipe tocantins distrito-federal'.replace('-','_').split())
 state_names={x.replace('_',' ') for x in state_names}
 state_codes=set('ac al ap am ba ce df es go ma mt ms mg pa pb pr pe pi rj rn rs ro rr sc sp se to'.split())
 parts=[norm(p).strip() for p in re.split(r'[,;]',loc) if p.strip()]
 if not parts:return True
 def words(t):return ' '.join(re.findall(r'[a-z0-9]+',norm(t)))
 flat=' '+words(text)+' '
 required=[p for p in parts if p not in state_names and p not in state_codes] or parts
 return all(' '+words(p)+' ' in flat for p in required if words(p))
def listing_kind(title,desc,url,loc):
 text=title+' '+desc+' '+up.unquote(url).replace('-',' ').replace('/',' ')
 if not location_match(text,loc):return None
 t=norm(text);p=up.urlsplit(url);path=norm(up.unquote(p.path));h=p.hostname or ''
 if not re.search(r'\b(casas?|sobrados?|residencias?|houses?)\b',t):return None
 if not re.search(r'\b(alug\w*|locacao|locar|rent\w*|arrend\w*)\b',t):return None
 if path in ('','/'):return None
 detail_id=bool(re.search(r'(?:-|\b)(?:id-?)?\d{6,}(?:/|\.html|$)',path)) or bool(re.search(r'/(?:imovel|imoveis|property|anuncio|listing|properties)/[^/]+/\d{3,}/?$',path))
 has_rooms=bool(re.search(r'\b\d+\s*(?:quartos?|dormitorios?|suites?)\b',t))
 has_price=bool(re.search(r'R\$\s*\d',title+' '+desc,re.I))
 category_title=bool(re.search(r'\b(casas|imoveis|apartamentos)\s+(?:para\s+)?(?:alug\w*|locacao)\b',norm(title)))
 social=any(h==domain or h.endswith('.'+domain) for domain in ('facebook.com','instagram.com'))
 individual=detail_id or (social and bool(re.search(r'/(?:p|reel|posts|permalink|videos)/',path))) or (has_rooms and has_price and not category_title and bool(re.search(r'\b(casa|sobrado|residencia)\b',norm(title))))
 return 'anuncio' if individual else 'pagina_local'
def search(loc,budget,deep):
 loc=' '.join(str(loc).split())[:150];budget=float(budget or 0)
 if not loc:raise ValueError('Informe a localização desejada. Não há cidade fixa.')
 if not math.isfinite(budget) or budget<0:raise ValueError('Orçamento inválido')
 qs=[(f,t.format(loc=loc)) for f,ts in FACE.items() for t in (ts if deep and not os.getenv('TAVILY_API_KEY') else ts[:1])]
 if os.getenv('TAVILY_API_KEY') or os.getenv('BRAVE_API_KEY'):
  with cf.ThreadPoolExecutor(max_workers=2) as ex:runs=list(ex.map(lambda a:query(*a),qs))
 else:
  runs=[query('Busca geral',f'casa para alugar {loc} anúncios individuais preço quartos',True)]
  if deep and runs[0]['status']=='ok':
   runs.append(query('Classificados',f'casa para alugar {loc} OLX imobiliária anúncios',True))
  if not any(r['status']=='ok' and r['items'] for r in runs):
   # Only use bounded Bing fallback when Tavily fails or returns no results.
   with cf.ThreadPoolExecutor(max_workers=2) as ex:runs+=list(ex.map(lambda a:query(*a),[(f,FACE[f][0].format(loc=loc)) for f in ('Busca geral','Classificados','Imobiliárias')]))
 if deep and os.getenv('BRAVE_API_KEY') and not os.getenv('TAVILY_API_KEY'):
  hosts={}
  for r in runs:
   for t,u,d in r['items']:
    if safe(u) and classify(t,d,loc,budget)[3]:
     h=up.urlsplit(u).hostname
     if h and re.fullmatch(r'[A-Za-z0-9.-]+',h):hosts[h]=hosts.get(h,0)+1
  extra=[('Exploração de fontes',f'site:{h} aluga-se casa {loc}') for h in sorted(hosts,key=lambda h:(-hosts[h],h))[:3]]
  with cf.ThreadPoolExecutor(max_workers=2) as ex:runs+=list(ex.map(lambda a:query(*a),extra))
 rows={}
 raw_results=[]
 seen_raw=set()
 for r in runs:
  r['candidates']=0
  for position,(t,u,d) in enumerate(r.pop('items'),1):
   item={'title':t,'url':u,'desc':d,'face':r['face'],'query':r['query'],'provider':r['provider'],'position':position,'safe_url':safe(u),'duplicate':False,'status':'Descartado','reason':''}
   raw_results.append(item)
   if not item['safe_url']:
    item['reason']='Endereço inválido ou não permitido';continue
   normalized=canonical(u)
   item['duplicate']=normalized in seen_raw
   seen_raw.add(normalized)
   score,cov,price,match,details=classify(t,d+' '+up.unquote(u).replace('-',' ').replace('/',' '),loc,budget)
   kind=listing_kind(t,d,u,loc)
   item.update(score=score,coverage=cov,price=price,details=details)
   if not match or not kind:
    item['reason']='Não atende aos critérios de localização, tipo ou locação';continue
   if budget and price is not None and price>budget:
    item['reason']='Valor citado acima do orçamento';continue
   item['status']='Possível anúncio individual' if kind=='anuncio' else 'Página de busca local'
   item['reason']='Classificação automática; disponibilidade não verificada'
   r['candidates']+=1
   u=normalized
   if u not in rows:rows[u]={'title':t[:300],'desc':d[:1000],'url':u,'kind':kind,'score':score,'coverage':cov,'price':price,'details':details,'faces':[]}
   if r['face'] not in rows[u]['faces']:rows[u]['faces'].append(r['face'])
   if score>rows[u]['score']:rows[u].update(title=t[:300],desc=d[:1000],score=score,coverage=cov,price=price,details=details)
 result=sorted(rows.values(),key=lambda r:(r['kind']!='anuncio',-r['score'],-r['coverage'],r['url']))[:150]
 now=datetime.now(timezone.utc).isoformat(timespec='seconds')
 with sqlite3.connect(DB,timeout=10) as db:
  db.execute('CREATE TABLE IF NOT EXISTS ads(url TEXT PRIMARY KEY,first_seen TEXT,last_seen TEXT)')
  for r in result:
   old=db.execute('SELECT first_seen FROM ads WHERE url=?',(r['url'],)).fetchone();r['novo']=old is None;r['primeira_coleta']=old[0] if old else now
   db.execute('INSERT INTO ads VALUES(?,?,?) ON CONFLICT(url) DO UPDATE SET last_seen=excluded.last_seen',(r['url'],r['primeira_coleta'],now))
 print('Busca concluída: consultas='+str(len(runs))+' brutos='+str(sum(r.get('raw_count',0) for r in runs))+' candidatos='+str(len(result))+' fontes='+str([r['diagnostic'] for r in runs]),flush=True)
 return {'raw_results':raw_results,'rows':[r for r in result if r['kind']=='anuncio'],'local_pages':[r for r in result if r['kind']=='pagina_local'],'runs':runs,'successes':sum(r['status']=='ok' for r in runs),'total':len(runs),'location':loc,'collected':now}
def crime(count,pop,months):
 count=float(count);pop=float(pop);months=float(months)
 if not all(math.isfinite(v) for v in (count,pop,months)) or count<0 or count!=int(count) or pop<=0 or not 0<months<=120:raise ValueError('Dados inválidos')
 scale=100000/pop*12/months
 def wh(k,z):return max(0,k*(1-1/(9*k)+z/(3*math.sqrt(k)))**3)
 lo=0 if count==0 else wh(count,-1.95996398454)
 hi=-math.log(.025) if count==0 else wh(count+1,1.95996398454)
 return {'rate':round(count*scale,2),'lo':round(lo*scale,2),'hi':round(hi*scale,2),'note':'IC 95% Poisson aproximado; não inclui subnotificação nem mede risco individual.'}
def start_job(job_id,d):
 if not re.fullmatch(r'[a-f0-9-]{36}',job_id):raise ValueError('Identificador de pesquisa inválido')
 with JOBS_GUARD:
  now=time.monotonic()
  for k in list(JOBS):
   if JOBS[k]['state']!='running' and now-JOBS[k]['started']>900:del JOBS[k]
  if job_id in JOBS:return {'job':job_id,'state':JOBS[job_id]['state']}
  if len(JOBS)>=20:
   done=[k for k,v in JOBS.items() if v['state']!='running']
   if done:del JOBS[min(done,key=lambda k:JOBS[k]['started'])]
  if not LOCK.acquire(False):raise ValueError('Outra pesquisa em andamento. Aguarde a conclusão antes de iniciar outra.')
  JOBS[job_id]={'state':'running','started':now}
 def worker():
  try:
   result=search(d.get('loc',''),d.get('budget',0),bool(d.get('deep')))
   with JOBS_GUARD:JOBS[job_id].update(state='done',result=result)
  except Exception as e:
   with JOBS_GUARD:JOBS[job_id].update(state='failed',error=str(e)[:200])
  finally:LOCK.release()
 try:threading.Thread(target=worker,daemon=True).start()
 except Exception:
  with JOBS_GUARD:JOBS.pop(job_id,None)
  LOCK.release();raise
 return {'job':job_id,'state':'running'}
class Handler(BaseHTTPRequestHandler):
 def auth(self):
  try:
   raw=self.headers.get('Authorization','')
   if raw.startswith('Basic '):
    user,pw=base64.b64decode(raw[6:],validate=True).decode().split(':',1)
    if user=='cubo' and hmac.compare_digest(pw.encode(),PASSWORD.encode()):return True
  except (ValueError,UnicodeError):pass
  self.send_response(401);self.send_header('WWW-Authenticate','Basic realm="CUBO IA", charset="UTF-8"');self.send_header('Cache-Control','no-store');self.end_headers();return False
 def send(self,status,data,ctype='application/json; charset=utf-8'):
  self.send_response(status);self.send_header('Content-Type',ctype);self.send_header('Cache-Control','no-store');self.send_header('X-Content-Type-Options','nosniff');self.end_headers();self.wfile.write(data if isinstance(data,bytes) else json.dumps(data,ensure_ascii=False).encode()) if self.command!='HEAD' else None
 def do_HEAD(self):
  self.do_GET()
 def do_GET(self):
  if up.urlsplit(self.path).path=='/health':self.send(200,{'status':'ok','version':'0.7'});return
  if not self.auth():return
  path=up.urlsplit(self.path).path
  if path.startswith('/search/status/'):
   job_id=path.rsplit('/',1)[-1]
   with JOBS_GUARD:
    job=JOBS.get(job_id)
    result=dict(job) if job else None
   if result is None:self.send(404,{'error':'Pesquisa expirada ou servidor reiniciado'});return
   result['elapsed']=round(time.monotonic()-result.pop('started'))
   self.send(200,result);return
  if path in ('/','/index.html'):self.send(200,(ROOT/'index.html').read_bytes(),'text/html; charset=utf-8')
  else:self.send(404,{'error':'Não encontrado'})
 def do_POST(self):
  if not self.auth():return
  try:
   host=os.getenv('RENDER_EXTERNAL_HOSTNAME','');origin=self.headers.get('Origin')
   if origin and origin not in ('https://'+host,'http://localhost:8765','http://127.0.0.1:8765'):raise ValueError('Origem não autorizada')
   if not self.headers.get('Content-Type','').startswith('application/json'):raise ValueError('JSON esperado')
   n=int(self.headers.get('Content-Length','0'))
   if not 0<n<20000:raise ValueError('Pedido inválido')
   d=json.loads(self.rfile.read(n))
   if up.urlsplit(self.path).path=='/search/start':
    self.send(202,start_job(str(d.get('job','')),d));return
   if up.urlsplit(self.path).path=='/search':
    if not LOCK.acquire(False):self.send(429,{'error':'Outra pesquisa em andamento'});return
    try:self.send(200,search(d.get('loc',''),d.get('budget',0),bool(d.get('deep'))))
    finally:LOCK.release()
   elif up.urlsplit(self.path).path=='/crime':self.send(200,crime(d['count'],d['pop'],d['months']))
   else:self.send(404,{'error':'Não encontrado'})
  except Exception as e:self.send(400,{'error':str(e)[:200]})
if __name__=='__main__':
 if len(PASSWORD)<16:raise SystemExit('Configure CUBO_PASSWORD (16+ caracteres)')
 server=ThreadingHTTPServer(('0.0.0.0',int(os.getenv('PORT','8765'))),Handler)
 server.serve_forever()
