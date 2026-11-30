"""On-demand flooring catalog from an explicitly authorized, operator-configured JSON feed.
No website scraping, database, or user-supplied remote URLs. No room data is sent upstream.
"""
from __future__ import annotations
import json
import math
import os
import threading
import time
import urllib.request
from datetime import datetime
from urllib.parse import urlsplit

MATERIALS={'ceramic','porcelain','wood','laminate','vinyl','marble','other'}
FINISHES={'wood','marble','stone','plain','other'}
LIMIT=1024*1024
_cache=None
_lock=threading.Lock()

class FeedUnavailable(Exception): pass
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs): return None

def valid_https(url):
    if not isinstance(url,str) or not url or len(url)>2000:raise ValueError('Invalid HTTPS URL')
    u=urlsplit(url)
    if u.scheme!='https' or not u.hostname or '.' not in u.hostname or u.username or u.password or u.port not in (None,443):raise ValueError('Invalid HTTPS URL')
    return url

def number(v,minv,maxv):
    if isinstance(v,bool) or not isinstance(v,(int,float,str)) or v=='':raise ValueError('Invalid number')
    v=float(v)
    if not math.isfinite(v) or not minv<=v<=maxv:raise ValueError('Invalid number')
    return v

def normalize(x):
    if not isinstance(x,dict):raise ValueError('Invalid offer')
    material=x['material'];finish=x['finish'];unit=x['price_unit']
    if material not in MATERIALS or finish not in FINISHES or x['currency']!='USD' or unit not in {'box','m2'}:raise ValueError('Invalid product type, currency or selling unit')
    name=x['name'];supplier=x['supplier'];sku=x.get('sku','')
    if not isinstance(name,str) or not name.strip() or len(name.strip())>180 or not isinstance(supplier,str) or not supplier.strip() or len(supplier.strip())>100:raise ValueError('Invalid product name or supplier')
    coverage=x.get('coverage_m2');coverage=None if coverage in ('',None) else number(coverage,.0001,10000)
    if unit=='box' and coverage is None:raise ValueError('Missing box coverage')
    price=number(x['price'],.01,1e7)
    observed=x['observed_at']
    if not isinstance(observed,str) or len(observed)>64:raise ValueError('Invalid observation date')
    datetime.fromisoformat(observed.replace('Z','+00:00'))
    return {'name':name.strip(),'supplier':supplier.strip(),'sku':sku[:100] if isinstance(sku,str) else '', 'material':material,'finish':finish,'currency':'USD','price':price,'price_unit':unit,'coverage_m2':coverage,'url':valid_https(x['url']),'observed_at':observed}

def read_feed(url,token):
    valid_https(url)
    headers={'Accept':'application/json','User-Agent':'ObraMetrica-Authorized-Feed/1.0'}
    if token:headers['Authorization']='Bearer '+token
    req=urllib.request.Request(url,headers=headers)
    with urllib.request.build_opener(NoRedirect()).open(req,timeout=8) as r:
        if r.headers.get_content_type()!='application/json':raise FeedUnavailable('Expected an authorized JSON feed')
        body=r.read(LIMIT+1)
    if len(body)>LIMIT:raise FeedUnavailable('Feed exceeds preview limit')
    data=json.loads(body);rows=data if isinstance(data,list) else data.get('offers') if isinstance(data,dict) else None
    if not isinstance(rows,list) or len(rows)>500:raise FeedUnavailable('Invalid catalog or more than 500 offers')
    offers=[];invalid=0
    for row in rows:
        try:offers.append(normalize(row))
        except (ValueError,TypeError,KeyError,OverflowError):invalid+=1
    if invalid and not offers:raise FeedUnavailable('Feed contains no usable offers')
    return offers,invalid

def authorized_offers():
    global _cache
    if os.environ.get('OBRA_SUPPLIER_FEED_AUTHORIZED')!='1' or not os.environ.get('OBRA_SUPPLIER_FEED_URL'):
        return None
    url=os.environ['OBRA_SUPPLIER_FEED_URL']; token=os.environ.get('OBRA_SUPPLIER_FEED_TOKEN','')
    # Cache only when the supplier permits it. Default: on demand, no persistent catalog.
    ttl=min(300,max(0,int(os.environ.get('OBRA_SUPPLIER_CACHE_SECONDS','0'))))
    if not _lock.acquire(blocking=False):raise FeedUnavailable('Catalog busy')
    try:
        now=time.monotonic()
        if ttl and _cache and _cache[0]==url and now-_cache[1]<ttl:offers,invalid=_cache[2:]
        else:
            try:offers,invalid=read_feed(url,token)
            except Exception as exc:raise FeedUnavailable('Authorized supplier feed unavailable') from exc
            _cache=(url,now,offers,invalid) if ttl else None
    finally:_lock.release()
    return offers,invalid

def search(material,finish,min_price_m2,max_price_m2):
    if material not in MATERIALS or finish not in FINISHES|{'any'}:raise ValueError('Invalid filters')
    low=number(min_price_m2,0,1e7);high=number(max_price_m2,0,1e7)
    if low>high:raise ValueError('Invalid price range')
    result=authorized_offers()
    if result is None:return {'status':'not_configured','offers':[],'message':'No authorized supplier feed configured.'}
    offers,invalid=result
    price=lambda x:x['price']/x['coverage_m2'] if x['price_unit']=='box' else x['price']
    matches=[x for x in offers if x['material']==material and (finish=='any' or x['finish']==finish) and low<=price(x)<=high]
    return {'status':'ok','offers':sorted(matches,key=price),'invalid_rows':invalid,'stock_verified':False}
