import os,json,http.server,socket,secrets,threading
from pathlib import Path
token='Bearer '+(Path(os.environ['CREDENTIALS_DIRECTORY'])/'internal').read_text().strip()
slots=threading.BoundedSemaphore(6)
runtime=dict(type='string',enum=['python','node','browser'])
script=dict(type='string',description='POSIX sh in /tmp. Supply project files via quoted heredocs. No network except loopback. Browser runtime includes Node and Playwright Chromium.',maxLength=1048576)
timeout=dict(type='integer',minimum=1,maximum=300,default=60)
handle=dict(type='string',pattern='^[a-f0-9]{48}$',description='Private job capability returned by lab_create. Never share it.')
def tool(name,desc,req,**props):
 return dict(name=name,description=desc,inputSchema=dict(type='object',properties=props,required=req,additionalProperties=False),annotations=dict(readOnlyHint=name=='lab_status',openWorldHint=False,destructiveHint=name=='lab_finish'))
tools=[tool('lab_status','Check available offline V101 test runtimes, limits and capacity.',[]),
 tool('lab_run','Run one isolated test and remove all temporary files even on failure. Prefer this tool. Return exit code and up to 64 KiB output.',['runtime','script'],runtime=runtime,script=script,timeout=timeout),
 tool('lab_create','Create isolated temporary workspace for multiple calls. Always call lab_finish after tests.',['runtime'],runtime=runtime,lifetime=dict(type='integer',minimum=1,maximum=14400,default=14400)),
 tool('lab_exec','Execute test in existing workspace. Files persist under /tmp until finish or expiry.',['handle','script'],handle=handle,script=script,timeout=timeout),
 tool('lab_finish','Permanently remove only the specified workspace and all its temporary files.',['handle'],handle=handle)]
import sys
sys.path.insert(0, str(Path(__file__).resolve().parent))
import vm101_panel as panel
from definitions import register,extended
tools.extend(register(tool))
tools.extend(extended(tool))
base_count=len(tools)
try:
    tools.extend(panel.catalog())
except Exception:
    print('Panel catalog unavailable, lab tools remain online', flush=True)
def call(m,p):
 if m=='initialize':
  version=p.get('protocolVersion')
  return dict(protocolVersion=version if version in ('2024-11-05','2025-03-26','2025-06-18','2025-11-25') else '2025-06-18',capabilities={'tools':{}},serverInfo={'name':'ASA Test Server VM101','version':'1.4.0'})
 if m in ('ping','notifications/initialized'):return {}
 if m=='tools/list':
  if len(tools)==base_count:
   try:return {'tools':tools+panel.catalog()}
   except panel.OpsError:pass
  return {'tools':tools}
 if m in ('resources/list','prompts/list','resources/templates/list'):return {m.split('/')[0] if m!='resources/templates/list' else 'resourceTemplates':[]}
 if m!='tools/call':raise LookupError()
 toolname=p['name'];args=p.get('arguments',{})
 spec=next(x['inputSchema'] for x in call('tools/list',{})['tools'] if x['name']==toolname)
 if not isinstance(args,dict) or set(args)-set(spec.get('properties') or {}) or set(spec.get('required') or [])-set(args):raise ValueError()
 if toolname in ('lab_create','lab_run'):
  with socket.socket(socket.AF_UNIX) as guard:
   guard.settimeout(4);guard.connect('/run/asa-cycle.sock')
   guard.sendall(b'{"method":"project_capacity","args":{}}\n')
   status=json.loads(guard.makefile('rb').readline(32768))
   if status.get('exclusive_busy',True):
    return dict(content=[dict(type='text',text='ASA Lab has exclusive capacity. Retry after cleanup.')],isError=True)
 if toolname in panel.FIELDS:
  return panel.metadata(toolname,args)
 with socket.socket(socket.AF_UNIX) as s:
  s.settimeout(345);s.connect('/run/asa-cycle.sock' if toolname.startswith('project_') else '/run/asa101.sock')
  s.sendall(json.dumps(dict(method=toolname,args=args)).encode()+b'\n')
  data=json.loads(s.makefile('rb').readline(1100000))
 if toolname=='project_artifact' and 'jpeg' in data:
  return dict(content=[dict(type='image',mimeType='image/jpeg',data=data['jpeg'])],isError=False)
 return dict(content=[dict(type='text',text=json.dumps(data,ensure_ascii=False))],isError='error' in data)
class Handler(http.server.BaseHTTPRequestHandler):
 def log_message(self,*a):pass
 def reply(self,status,payload=None):
  out=json.dumps(payload).encode() if payload is not None else b''
  self.send_response(status);self.send_header('Content-Type','application/json');self.send_header('Cache-Control','no-store');self.send_header('Content-Length',str(len(out)));self.end_headers();self.wfile.write(out)
 def do_GET(self):self.reply(405)
 def do_POST(self):
  if self.path.split('?')[0] not in ('/mcp','/mcp/','/'):return self.reply(404)
  if not secrets.compare_digest(self.headers.get('Authorization','').encode(),token.encode()):return self.reply(401)
  if self.headers.get('Origin') not in (None,'https://test-mcp.asa-lab.ru','https://chatgpt.com'):return self.reply(403)
  if not slots.acquire(False):return self.reply(429)
  try:
   self.connection.settimeout(20);n=int(self.headers.get('Content-Length',0))
   if not 0<n<=1400000:return self.reply(413)
   r=json.loads(self.rfile.read(n))
   if r.get('jsonrpc')!='2.0':return self.reply(400)
   if 'id' not in r:return self.reply(202)
   obj={'jsonrpc':'2.0','id':r['id']}
   try:obj['result']=call(r['method'],r.get('params') or {})
   except (ValueError,KeyError,StopIteration,TypeError):obj['error']=dict(code=-32602,message='Invalid parameters')
   except LookupError:obj['error']=dict(code=-32601,message='Unknown method')
   except Exception:obj['error']=dict(code=-32603,message='Runner unavailable')
   self.reply(200,obj)
  except Exception:self.reply(400)
  finally:slots.release()
http.server.ThreadingHTTPServer(('127.0.0.1',39481),Handler).serve_forever()
