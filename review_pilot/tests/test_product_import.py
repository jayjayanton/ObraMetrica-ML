import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import unittest,json,os,socket
from unittest.mock import patch
import product_import as I
from supplier_feed import FeedUnavailable
URL='https://supplier.example/products/tile'
O=dict(name='Synthetic tile',supplier='Test',sku='T1',material='porcelain',finish='marble',currency='USD',price=17.6,price_unit='box',coverage_m2=1.44,url=URL,observed_at='2026-11-30')
P={'@type':'Product','name':'Synthetic tile','sku':'T1','offers':{'@type':'Offer','price':17.6,'priceCurrency':'USD','unitText':'box'},'additionalProperty':[{'name':'Coverage per box','value':'1.44 m²'}]}
def html(p):return '<html><script type="application/ld+json">'+json.dumps(p)+'</script></html>'
ENV={'OBRA_PRODUCT_IMPORT_AUTHORIZED':'1','OBRA_PRODUCT_IMPORT_ORIGIN':'https://supplier.example','OBRA_PRODUCT_IMPORT_PATH_PREFIX':'/products/'}
class ImportTests(unittest.TestCase):
 def setUp(self):I._recent.clear()
 def test_disabled_default(self):
  with patch.dict(os.environ,{},clear=True),patch('product_import.fetch_html') as f:
   self.assertEqual(I.import_url(URL)['status'],'manual');f.assert_not_called()
 def test_exact_feed_match(self):
  with patch('product_import.authorized_offers',return_value=([O],0)),patch('product_import.fetch_html') as f:
   r=I.import_url(URL+'#details');self.assertEqual(r['source'],'authorized_feed');self.assertEqual(r['draft']['price'],17.6);f.assert_not_called()
 def test_variant_not_match(self):
  with patch.dict(os.environ,{},clear=True),patch('product_import.authorized_offers',return_value=([O],0)):
   self.assertEqual(I.import_url(URL+'?variant=2')['status'],'manual')
 def test_allowlist(self):
  with patch.dict(os.environ,ENV,clear=True):
   self.assertEqual(I.allowed_target(URL),('supplier.example','/products/tile'))
   for u in ['https://evil.example/products/tile','https://supplier.example/admin','https://supplier.example/products/../admin','https://supplier.example/products/%2e%2e/admin',URL+'?query=1','https://supplier.example.evil.example/products/tile']:
    self.assertIsNone(I.allowed_target(u))
 def test_private_ip(self):
  with patch('product_import.socket.getaddrinfo',return_value=[(socket.AF_INET,socket.SOCK_STREAM,6,'',('127.0.0.1',443))]):
   with self.assertRaises(ValueError):I.public_ip('supplier.example')
 def test_extract(self):
  r=I.extract(html(P),URL);self.assertEqual(r['price'],17.6);self.assertEqual(r['price_unit'],'box');self.assertEqual(r['coverage_m2'],1.44)
 def test_unambiguous_currency_and_unit(self):
  p={**P,'offers':{'@type':'Offer','price':12,'priceCurrency':'USD'}};r=I.extract(html(p),URL);self.assertNotIn('price_unit',r);self.assertEqual(r['price'],12)
  p['offers']['priceCurrency']='EUR';self.assertNotIn('price',I.extract(html(p),URL));self.assertIsNone(I.extract(html([P,P]),URL))
 def test_authorized_fetch(self):
  with patch.dict(os.environ,ENV,clear=True),patch('product_import.fetch_html',return_value=html(P)) as f:
   r=I.import_url(URL);self.assertEqual(r['source'],'authorized_page');self.assertEqual(r['draft']['price'],17.6);f.assert_called_once_with(('supplier.example','/products/tile'))
 def test_failed_fetch(self):
  with patch.dict(os.environ,ENV,clear=True),patch('product_import.fetch_html',side_effect=TimeoutError):self.assertEqual(I.import_url(URL)['status'],'manual')
 def test_invalid_url(self):
  for url in ('file:///etc/passwd','https://user:pass@supplier.example/products/tile','http://supplier.example/products/tile'):
   with self.assertRaises(ValueError):I.import_url(url)
if __name__=='__main__':unittest.main()
