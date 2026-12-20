"""Offline CH7 integration with real coordinator/journal and simulated Main."""
import json,struct,tempfile,unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from tools.laser_ota import session as coordinator
from tools.laser_ota import laser_ota as local
from tools.ota_session import OtaSession,read_session,session_allows

def image():
 data=bytearray((i*11)%256 for i in range(8000))
 struct.pack_into('<II',data,0,0x20001000,0x08002221)
 struct.pack_into('<IIII',data,0x200,0x41505032,0x08002000,0x1c800,2)
 return bytes(data)

class FakeMain:
 fault=None
 last=None
 def __init__(self,port,token):
  self.token=token;self.cursor=0;self.data=bytearray();self.replayed=False;self.ops=[];FakeMain.last=self
 def ping_if_due(self):pass
 def close(self):self.ops.append('CLIENT_CLOSE')
 def status(self,phase=1,code=0):
  done=3 if phase==4 else 0
  failed=1 if self.fault=='node_fail' and phase==3 else 0
  payload=struct.pack('<BBBBIIHH',code,phase,2,0,self.cursor,self.cursor,done,failed)
  payload+=struct.pack('<10I',*([self.cursor]*10))+bytes([20]*10)
  return ('L8',128,self.token,0,payload)
 def ask(self,name,kind,offset=0,data=b'',timeout=3):
  self.ops.append((name,kind,offset,len(data)))
  if name=='L7':
   if kind==4 and data==b'?':return ('L7',128,self.token,0,b'\0B3O1\2\x40\x08')
   if kind==3 and self.fault=='close_fail':return ('L7',128,self.token,0,b'\x01')
   return ('L7',128,self.token,0,b'\0')
  if kind==5:return ('L8',128,self.token,0,bytes([0,2])+struct.pack('<BIBI',1,111,11,222))
  if kind in (1,6):return self.status(1)
  if kind==2:
   if self.fault=='cursor' and not self.replayed:
    self.cursor=offset+3;self.replayed=True;raise TimeoutError()
   if offset!=self.cursor:raise AssertionError((offset,self.cursor))
   self.data.extend(data);self.cursor+=len(data)
   if self.fault=='lost_ack' and not self.replayed:
    self.replayed=True;raise TimeoutError()
   return self.status(3)
  if kind==3:
   phase=4 if self.cursor==8000 else 3
   return self.status(phase)
  raise AssertionError((name,kind))

class EndToEnd(unittest.TestCase):
 def run_session(self,fault):
  with tempfile.TemporaryDirectory() as tmp:
   root=Path(tmp);(root/'laser-canopen-ota').mkdir()
   incomplete=root/'laser-canopen-ota/incomplete.json'
   args=SimpleNamespace(report=root/'report.json',progress_file=root/'progress.json',port=root/'fake',recover_incomplete=False,firmware_name='test.bin')
   FakeMain.fault=fault
   factory=lambda path:OtaSession(root/'.ota-session.json')
   with patch.object(local,'ROOT',root),patch.object(local,'INCOMPLETE',incomplete),patch.object(local,'LOCK',root/'laser-canopen-ota/lock'),patch.object(local,'Stream',FakeMain),patch.object(local,'preflight_vehicle',return_value={}),patch.object(coordinator,'OtaSession',side_effect=factory),patch.object(coordinator,'otad_status',return_value={'ota_session_protocol':1,'connected':True,'phase':'IDLE','device':{'mode':'APP','firmware':0x10003}}),patch.object(coordinator,'await_uart_idle'),patch.object(coordinator,'await_session_gate'),patch.object(coordinator.LaserLibrary,'archive'):
    if fault in ('node_fail','close_fail','cursor'):
     with self.assertRaises((RuntimeError,TimeoutError)):
      coordinator.run_main_session(args,image())
     record=read_session(root/'.ota-session.json')
     self.assertEqual(record['phase'],'recovery_required')
     self.assertTrue(incomplete.exists())
     self.assertFalse(session_allows(root/'.ota-session.json','vda'))
    else:
     coordinator.run_main_session(args,image())
     self.assertIsNone(read_session(root/'.ota-session.json'))
     self.assertFalse(incomplete.exists())
     self.assertEqual(bytes(FakeMain.last.data),image())
     self.assertEqual(json.loads(args.report.read_text())['final_status']['done'],3)
     self.assertIn(('L7',3,0,0),FakeMain.last.ops)
 def test_success(self):self.run_session(None)
 def test_lost_ack(self):self.run_session('lost_ack')
 def test_node_fail(self):self.run_session('node_fail')
 def test_close_fail(self):self.run_session('close_fail')
 def test_cursor_diverged(self):self.run_session('cursor')

if __name__=='__main__':unittest.main()
