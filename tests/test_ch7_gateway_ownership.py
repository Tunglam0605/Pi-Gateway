"""Exercise real OTA ownership and router admission on temporary session files."""
import asyncio,tempfile,unittest
from pathlib import Path
from tools.ota_session import OtaSession,session_allows
from gateway.router import GatewayRouter
from gateway.config import load_gateway_config
from tools.laser_ota.laser_ota import l7

class Driver:
 name='simulated'
 def __init__(self):self.sent=[]
 async def write(self,data):self.sent.append(data)

class GatewayOwnership(unittest.IsolatedAsyncioTestCase):
 async def test_laser_owner_and_main_exclusion(self):
  with tempfile.TemporaryDirectory() as tmp:
   path=Path(tmp)/'.ota-session.json'
   session=OtaSession(path)
   driver=Driver()
   router=GatewayRouter(load_gateway_config('gateway.yaml'),driver)
   router.ota_session_path=path
   await router.scheduler.start()
   try:
    session.claim('laser')
    self.assertTrue(session_allows(path,'vda'))
    session.quiesce()
    self.assertTrue(session_allows(path,'service'))
    session.activate(image_hash='test',nodes=[1],targets=[(1,123)])
    self.assertTrue(session_allows(path,'laser_ota'))
    self.assertFalse(session_allows(path,'ota'))
    for ch in ('vda','watch','service','ota'):
     self.assertFalse(session_allows(path,ch))
    before=len(driver.sent)
    await router.handle_virtual_bytes('ota',b'#.INFO.@')
    await router.handle_virtual_bytes('vda',bytes.fromhex('fd0100010000000000fe'))
    self.assertEqual(len(driver.sent),before)
    session.fail('link lost')
    self.assertFalse(session_allows(path,'vda'))
    session.complete()
    self.assertTrue(session_allows(path,'vda'))
    self.assertFalse(session_allows(path,'laser_ota'))
   finally:
    session.close()
    await router.scheduler.stop()

if __name__=='__main__':unittest.main()
