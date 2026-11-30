"""Single-product import; only explicitly authorized origins/prefixes may be fetched.
No redirects, cookies, credentials, arbitrary proxying or forwarding of room data.
"""
from __future__ import annotations
import os,re,json,ssl,socket,ipaddress,http.client,threading,time
from collections import deque
from html.parser import HTMLParser
from urllib.parse import urlsplit,urlunsplit
from datetime import datetime,timezone
from supplier_feed import FeedUnavailable, authorized_offers
MAX_HTML=1024*1024
MAX_URL=2000
_lock=threading.Lock()
_recent=deque(maxlen=12)

def canonical(url):
    if not isinstance(url,str) or not url.strip() or len(url)>MAX_URL or any(ord(c)<32 for c in url):raise ValueError('Invalid product URL')
    u=urlsplit(url.strip())
    if u.scheme!='https' or not u.hostname or not re.fullmatch(r'[a-z0-9.-]+',u.hostname) or '.' not in u.hostname or u.username or u.password or u.port not in (None,443):raise ValueError('HTTPS product URL required')
    return urlunsplit(('https',u.hostname,u.path or '/',u.query,''))

def allowed_target(url):
    if os.getenv('OBRA_PRODUCT_IMPORT_AUTHORIZED')!='1':return None
    origin=os.getenv('OBRA_PRODUCT_IMPORT_ORIGIN','');prefix=os.getenv('OBRA_PRODUCT_IMPORT_PATH_PREFIX','')
    if not origin or not prefix:return None
    u=urlsplit(canonical(url)); origin_parts=urlsplit(canonical(origin))
    if origin_parts.path!='/' or origin_parts.query or u.netloc!=origin_parts.netloc:return None
    # Only simple paths beneath an explicitly approved product namespace; no query strings or encoded/traversal paths.
    if prefix=='/' or not prefix.startswith('/') or not prefix.endswith('/') or not re.fullmatch(r'/[A-Za-z0-9/_-]+/',prefix):return None
    if not u.path.startswith(prefix) or u.path==prefix or u.query or not re.fullmatch(r'/[A-Za-z0-9/_\-.]+',u.path) or any(x in ('.','..') for x in u.path.split('/')):return None
    return u.hostname,u.path

def public_ip(host):
    infos=socket.getaddrinfo(host,443,type=socket.SOCK_STREAM)
    addresses=[ipaddress.ip_address(i[4][0]) for i in infos]
    if not addresses or any(not a.is_global or a.is_multicast or a.is_reserved or a.is_loopback or a.is_link_local for a in addresses):raise ValueError('Non-public destination')
    return str(addresses[0])

class PinnedHTTPS(http.client.HTTPSConnection):
    def __init__(self,host,ip):
        super().__init__(host,443,timeout=5,context=ssl.create_default_context());self.ip=ip
    def connect(self):
        raw=socket.create_connection((self.ip,443),timeout=self.timeout)
        try:self.sock=self._context.wrap_socket(raw,server_hostname=self.host)
        except BaseException:raw.close();raise

def fetch_html(target):
    host,path=target;ip=public_ip(host);c=PinnedHTTPS(host,ip)
    deadline=time.monotonic()+12
    try:
        c.request('GET',path,headers={'Accept':'text/html,application/xhtml+xml','Accept-Encoding':'identity','User-Agent':'ObraMetrica-Authorized-Product/1.0','Connection':'close'})
        r=c.getresponse()
        if r.status!=200 or (r.getheader('Content-Type') or '').split(';')[0].strip().lower() not in ('text/html','application/xhtml+xml'):raise ValueError('Product page unavailable')
        if (r.getheader('Content-Encoding') or 'identity').lower()!='identity':raise ValueError('Unsupported encoding')
        length=r.getheader('Content-Length')
        if length and int(length)>MAX_HTML:raise ValueError('Page too large')
        chunks=[];n=0
        while True:
            if time.monotonic()>deadline:raise TimeoutError('Product request timed out')
            b=r.read1(min(32768,MAX_HTML+1-n))
            if not b:break
            n+=len(b)
            if n>MAX_HTML:raise ValueError('Page too large')
            chunks.append(b)
        return b''.join(chunks).decode('utf-8','replace')
    finally:c.close()

class JsonLd(HTMLParser):
    def __init__(self):super().__init__(convert_charrefs=False);self.active=False;self.buf=[];self.rows=[]
    def handle_starttag(self,tag,attrs):
        if tag=='script' and dict(attrs).get('type','').lower().strip()=='application/ld+json':self.active=True;self.buf=[]
    def handle_data(self,data):
        if self.active:self.buf.append(data)
    def handle_endtag(self,tag):
        if tag=='script' and self.active:
            self.active=False
            try:self.rows.append(json.loads(''.join(self.buf)))
            except (ValueError,RecursionError):pass
            self.buf=[]

def arr(x):return x if isinstance(x,list) else [] if x is None else [x]
def typ(x,t):return isinstance(x,dict) and any(a in (t,'https://schema.org/'+t,'http://schema.org/'+t) for a in arr(x.get('@type')))
def strval(x,n):return x.strip()[:n] if isinstance(x,str) and x.strip() else None
def decimal(x):
    if isinstance(x,bool) or not isinstance(x,(int,float,str)):return None
    s=str(x)
    if not re.fullmatch(r'\d+(?:\.\d{1,4})?',s):return None
    v=float(s)
    return v if 0<v<=1e7 else None
def unit(x):
    if not isinstance(x,str):return None
    v=x.strip().lower()
    if v in ('box','caja','bx'):return 'box'
    if v in ('m2','m²','m^2','mtk','square meter','square metre','metros cuadrados'):return 'm2'
    return None

def unique(vals):
    s={x for x in vals if x is not None};return next(iter(s)) if len(s)==1 else None

def extract(html,url):
    parser=JsonLd();parser.feed(html);rows=[]
    for x in parser.rows:
        for r in arr(x):
            if isinstance(r,dict):rows.extend(arr(r.get('@graph')) if '@graph' in r else [r])
    products=[r for r in rows if typ(r,'Product')]
    if len(products)!=1:return None
    p=products[0];result={'url':url,'supplier':urlsplit(url).hostname,'name':strval(p.get('name'),180),'sku':strval(p.get('sku'),100),'observed_at':datetime.now(timezone.utc).isoformat()}
    offers=arr(p.get('offers'))
    if len(offers)==1 and typ(offers[0],'Offer'):
        o=offers[0];spec=arr(o.get('priceSpecification'))
        x=spec[0] if len(spec)==1 and typ(spec[0],'UnitPriceSpecification') else o
        currency=x.get('priceCurrency') or o.get('priceCurrency');price=decimal(x.get('price'))
        u=unique([unit(x.get('unitCode')),unit(x.get('unitText'))])
        ref=x.get('referenceQuantity')
        if ref is not None and (not isinstance(ref,dict) or decimal(ref.get('value'))!=1):u=None
        if currency=='USD' and price is not None and o.get('priceCurrency') in (None,'USD') and ('price' not in o or decimal(o['price'])==price):result.update(price=price,currency='USD',price_unit=u)
    cover=[]
    for a in arr(p.get('additionalProperty')):
        if not isinstance(a,dict) or (strval(a.get('name'),100) or '').lower() not in ('cobertura por caja','coverage per box','contenido por caja'):continue
        val=a.get('value');m=re.fullmatch(r'(\d+(?:[.,]\d{1,4})?)\s*m(?:²|2|\^2)',str(val).strip(),re.I)
        cover.append(decimal(m[1].replace(',','.')) if m else decimal(val) if unit(a.get('unitCode') or a.get('unitText'))=='m2' else None)
    result['coverage_m2']=unique(cover)
    return {k:v for k,v in result.items() if v is not None}

def import_url(url):
    key=canonical(url)
    if not _lock.acquire(blocking=False):return {'status':'busy'}
    try:
        now=time.monotonic()
        while _recent and now-_recent[0]>60:_recent.popleft()
        if len(_recent)>=8:return {'status':'busy'}
        _recent.append(now)
        try:
            authorized=authorized_offers()
            if authorized is not None:
                rows,_=authorized
                matches=[x for x in rows if canonical(x['url'])==key]
                if len(matches)==1:return {'status':'ok','source':'authorized_feed','draft':matches[0]}
                if len(matches)>1:return {'status':'manual','reason':'multiple_offers'}
        except (FeedUnavailable,ValueError):pass
        target=allowed_target(key)
        if target is None:return {'status':'manual','reason':'not_authorized_or_unsupported'}
        try:draft=extract(fetch_html(target),key)
        except Exception:return {'status':'manual','reason':'page_unavailable'}
        return {'status':'ok','source':'authorized_page','draft':draft} if draft else {'status':'manual','reason':'missing_or_ambiguous_metadata'}
    finally:_lock.release()
