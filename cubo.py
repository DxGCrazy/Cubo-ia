#!/usr/bin/env python3
import base64,hmac,concurrent.futures as cf,html,json,math,os,re,sqlite3,threading,unicodedata,urllib.parse as up,urllib.request as ur,xml.etree.ElementTree as ET
from datetime import datetime,timezone
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from pathlib import Path
ROOT=Path(__file__).resolve().parent
DB=ROOT/'cubo.sqlite3'
PASSWORD=os.getenv('CUBO_PASSWORD','')
LOCK=threading.BoundedSemaphore(1)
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
 with ur.urlopen(req,timeout=10) as r:
  data=r.read(2000001)
  if len(data)>2000000:raise ValueError('Resposta excede limite')
  return data
def query(face,q):
 key=os.getenv('BRAVE_API_KEY')
 provider='Brave API' if key else 'Bing RSS'
 try:
  if key:
   data=json.loads(request('https://api.search.brave.com/res/v1/web/search?'+up.urlencode({'q':q,'count':10}),{'X-Subscription-Token':key,'Accept':'application/json'}))
   items=[(clean(i.get('title')),i.get('url',''),clean(i.get('description'))) for i in data.get('web',{}).get('results',[])]
  else:
   root=ET.fromstring(request('https://www.bing.com/search?'+up.urlencode({'q':q,'format':'rss','setlang':'pt-br'})))
   items=[(clean(i.findtext('title')),i.findtext('link') or '',clean(i.findtext('description'))) for i in root.findall('.//item')]
  return {'face':face,'query':q,'provider':provider,'status':'ok','items':items}
 except Exception as e:return {'face':face,'query':q,'provider':provider,'status':'falhou: '+str(e)[:180],'items':[]}
def classify(title,desc,loc,budget):
 text=title+' '+desc;t=norm(text);tokens=set(re.findall(r'\w+',t));words=[w for w in re.findall(r'\w+',norm(loc)) if len(w)>1]
 rent=bool(re.search(r'\b(alug\w*|locacao|rent\w*|arrend\w*)\b',t))
 house=bool(re.search(r'\b(casas?|sobrados?|residencias?|houses?|homes?)\b',t))
 vals=set(float(m.group(1).replace('.','')+'.'+(m.group(2) or '00')) for m in re.finditer(r'R\$\s*(\d{1,3}(?:\.\d{3})+|\d+)(?:,(\d{2}))?',text,re.I))
 price=next(iter(vals)) if len(vals)==1 else None
 comp={'locação':(.40,100 if rent else 0),'tipo casa':(.25,100 if house else 0)}
 if words:comp['localização textual']=(.25,100*sum(w in tokens for w in words)/len(words))
 if budget and price:comp['orçamento']=(.1,min(100,100*budget/price))
 cov=sum(w for w,v in comp.values());score=sum(w*v for w,v in comp.values())/cov
 return round(score,1),round(cov*100),price,rent and house,{k:round(v,1) for k,(w,v) in comp.items()}
def search(loc,budget,deep):
 loc=' '.join(str(loc).split())[:150];budget=float(budget or 0)
 if not math.isfinite(budget) or budget<0:raise ValueError('Orçamento inválido')
 qs=[(f,t.format(loc=loc)) for f,ts in FACE.items() for t in (ts if deep else ts[:1])]
 with cf.ThreadPoolExecutor(max_workers=3) as ex:runs=list(ex.map(lambda a:query(*a),qs))
 if deep:
  hosts={}
  for r in runs:
   for t,u,d in r['items']:
    if safe(u) and classify(t,d,loc,budget)[3]:
     h=up.urlsplit(u).hostname
     if h and re.fullmatch(r'[A-Za-z0-9.-]+',h):hosts[h]=hosts.get(h,0)+1
  extra=[('Exploração de fontes',f'site:{h} aluga-se casa {loc}') for h in sorted(hosts,key=lambda h:(-hosts[h],h))[:3]]
  with cf.ThreadPoolExecutor(max_workers=2) as ex:runs+=list(ex.map(lambda a:query(*a),extra))
 rows={}
 for r in runs:
  for t,u,d in r.pop('items'):
   if not safe(u):continue
   score,cov,price,match,details=classify(t,d,loc,budget)
   if not match:continue
   u=canonical(u)
   if u not in rows:rows[u]={'title':t[:300],'desc':d[:1000],'url':u,'score':score,'coverage':cov,'price':price,'details':details,'faces':[]}
   if r['face'] not in rows[u]['faces']:rows[u]['faces'].append(r['face'])
   if score>rows[u]['score']:rows[u].update(title=t[:300],desc=d[:1000],score=score,coverage=cov,price=price,details=details)
 result=sorted(rows.values(),key=lambda r:(-r['score'],-r['coverage'],r['url']))[:150]
 now=datetime.now(timezone.utc).isoformat(timespec='seconds')
 with sqlite3.connect(DB,timeout=10) as db:
  db.execute('CREATE TABLE IF NOT EXISTS ads(url TEXT PRIMARY KEY,first_seen TEXT,last_seen TEXT)')
  for r in result:
   old=db.execute('SELECT first_seen FROM ads WHERE url=?',(r['url'],)).fetchone();r['novo']=old is None;r['primeira_coleta']=old[0] if old else now
   db.execute('INSERT INTO ads VALUES(?,?,?) ON CONFLICT(url) DO UPDATE SET last_seen=excluded.last_seen',(r['url'],r['primeira_coleta'],now))
 return {'rows':result,'runs':runs,'successes':sum(r['status']=='ok' for r in runs),'total':len(runs),'location':loc,'collected':now}
def crime(count,pop,months):
 count=float(count);pop=float(pop);months=float(months)
 if not all(math.isfinite(v) for v in (count,pop,months)) or count<0 or count!=int(count) or pop<=0 or not 0<months<=120:raise ValueError('Dados inválidos')
 scale=100000/pop*12/months
 def wh(k,z):return max(0,k*(1-1/(9*k)+z/(3*math.sqrt(k)))**3)
 lo=0 if count==0 else wh(count,-1.95996398454)
 hi=-math.log(.025) if count==0 else wh(count+1,1.95996398454)
 return {'rate':round(count*scale,2),'lo':round(lo*scale,2),'hi':round(hi*scale,2),'note':'IC 95% Poisson aproximado; não inclui subnotificação nem mede risco individual.'}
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
  if up.urlsplit(self.path).path=='/health':self.send(200,{'status':'ok'});return
  if not self.auth():return
  if up.urlsplit(self.path).path in ('/','/index.html'):self.send(200,(ROOT/'index.html').read_bytes(),'text/html; charset=utf-8')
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
   if up.urlsplit(self.path).path=='/search':
    if not LOCK.acquire(False):self.send(429,{'error':'Outra pesquisa em andamento'});return
    try:self.send(200,search(d.get('loc',''),d.get('budget',0),bool(d.get('deep'))))
    finally:LOCK.release()
   elif up.urlsplit(self.path).path=='/crime':self.send(200,crime(d['count'],d['pop'],d['months']))
   else:self.send(404,{'error':'Não encontrado'})
  except Exception as e:self.send(400,{'error':str(e)[:200]})
if __name__=='__main__':
 if len(PASSWORD)<16:raise SystemExit('Configure CUBO_PASSWORD (16+ caracteres)')
 ThreadingHTTPServer(('0.0.0.0',int(os.getenv('PORT','8765'))),Handler).serve_forever()
