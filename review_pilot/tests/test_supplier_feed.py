import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import unittest,os
from unittest.mock import patch
from supplier_feed import normalize, search, FeedUnavailable
O=dict(name='Synthetic tile',supplier='Test',sku='T1',material='porcelain',finish='marble',currency='USD',price=17.6,price_unit='box',coverage_m2=1.44,url='https://example.com/product',observed_at='2026-11-30')
class TestFeed(unittest.TestCase):
 def test_default_off(self):
  with patch.dict(os.environ,{},clear=True):self.assertEqual(search('porcelain','any',0,30)['status'],'not_configured')
 def test_filter(self):
  with patch.dict(os.environ,{'OBRA_SUPPLIER_FEED_AUTHORIZED':'1','OBRA_SUPPLIER_FEED_URL':'https://example.com/feed'},clear=True),patch('supplier_feed.read_feed',return_value=([normalize(O)],0)):
   self.assertEqual(len(search('porcelain','marble',10,15)['offers']),1);self.assertEqual(len(search('marble','any',0,30)['offers']),0)
 def test_no_implicit_package(self):
  with self.assertRaises(ValueError):normalize(dict(O,coverage_m2=None))
 def test_url(self):
  with self.assertRaises(ValueError):normalize(dict(O,url='javascript:alert(1)'))
 def test_bounds(self):
  with self.assertRaises(ValueError):search('porcelain','any',30,10)
 def test_errors(self):
  with patch.dict(os.environ,{'OBRA_SUPPLIER_FEED_AUTHORIZED':'1','OBRA_SUPPLIER_FEED_URL':'https://example.com/feed'},clear=True),patch('supplier_feed.read_feed',side_effect=ValueError('secret')):
   with self.assertRaises(FeedUnavailable):search('porcelain','any',0,30)
if __name__=='__main__':unittest.main()
