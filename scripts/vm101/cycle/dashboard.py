"""Read-only VM101 operator view. Forward port 49100 over trusted SSH only."""
import base64
import hashlib
import json
import math
import os
import re
import shutil
import stat
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path('/var/lib/asa-cycle')
PORT = 49100
JOB = re.compile('[0-9a-f]{24}')
SHOT = re.compile(r'/shots/([0-9a-f]{24})/((?:desktop|mobile)\.jpg)')
DONE = ('passed', 'failed', 'interrupted', 'cancelled')
PHASES = ('init', 'source', 'compose', 'services', 'extract', 'dependencies',
          'build', 'test', 'start', 'http', 'browser', 'load', 'preview', 'migrate',
          'seed', 'api', 'cleanup', 'migrations', 'acceptance', 'vitest', 'wheels')
DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


def read_file(directory, name, limit):
    """Use only literals / full-matched names; refuse links and special files."""
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > limit:
            raise ValueError('not a regular artifact')
        with os.fdopen(fd, 'rb', closefd=False) as src:
            data = src.read(limit + 1)
        if len(data) > limit:
            raise ValueError('artifact too large')
        return data
    finally:
        os.close(fd)


def number(n):
    if type(n) in (float, int) and 0 <= n < 10**12 and math.isfinite(n):
        return round(n, 2)
    return None


def label(value):
    if (isinstance(value, str) and re.fullmatch('[a-zA-Z0-9][a-zA-Z0-9._-]{0,80}', value)
            and not re.search('[a-fA-F0-9]{40}|^gh[pousr]_|^github_pat_', value)):
        return value
    return '—'


def inspect_job(parent, jid, photo=None):
    if not JOB.fullmatch(jid):
        raise ValueError('bad id')
    fd = os.open(jid, DIR_FLAGS, dir_fd=parent)
    try:
        s = json.loads(read_file(fd, 'state.json', 131072))
        if not isinstance(s, dict) or s.get('id') != jid:
            raise ValueError('invalid state')
        if s.get('private') or s.get('client_sha') or s.get('snapshot'):
            raise PermissionError('operator dashboard only shows public jobs')
        screens = s.get('screens')
        screens = [f for f in ('desktop.jpg', 'mobile.jpg')
                   if isinstance(screens, list) and f in screens]
        if photo is not None:
            if photo not in screens:
                raise ValueError('missing screenshot')
            blob = read_file(fd, photo, 650000)
            if not blob.startswith(b'\xff\xd8\xff') or not blob.endswith(b'\xff\xd9'):
                raise ValueError('not JPEG')
            return blob
        # Fields not explicitly permitted here never leave the process.
        state = s.get('state')
        phase = s.get('phase')
        sha = s.get('sha') or s.get('client_sha')
        load = s.get('load')
        samples = s.get('http_ms')
        ms = [number(v) for v in samples[:100]] if isinstance(samples, list) else []
        ms = [v for v in ms if v is not None]
        return dict(id=jid, repo=label(s.get('repo')), owner=label(s.get('owner')),
                    state=state if state in DONE + ('running', 'queued', 'staging') else 'unknown',
                    phase=phase if phase in PHASES else None, clean=s.get('clean') is True,
                    queued=number(s.get('queued')), started=number(s.get('started')),
                    finished=number(s.get('finished')), expires=number(s.get('expires')),
                    sha=sha[:10] if isinstance(sha, str) and re.fullmatch('[0-9a-f]{40}', sha) else None,
                    snapshot=bool(s.get('snapshot') or s.get('client_sha')),
                    screens=screens, http=round(sum(ms)/len(ms), 2) if ms else None,
                    load={k: number(load.get(k)) for k in ('requests', 'errors', 'p95_ms', 'rps')}
                    if isinstance(load, dict) else {})
    finally:
        os.close(fd)


def collect(root):
    now = int(time.time())
    jobs, unreadable, heartbeat = [], 0, None
    directory = os.open(root, DIR_FLAGS)
    try:
        try:
            health = json.loads(read_file(directory, 'health.json', 16384))
            if isinstance(health, dict):
                heartbeat = number(health.get('heartbeat'))
        except (ValueError, RecursionError, OSError):
            pass
        parent = os.open('jobs', DIR_FLAGS, dir_fd=directory)
        try:
            for jid in os.listdir(parent):
                if JOB.fullmatch(jid):
                    try:
                        jobs.append(inspect_job(parent, jid))
                    except PermissionError:
                        continue
                    except (ValueError, RecursionError, OSError):
                        unreadable += 1
        finally:
            os.close(parent)
    finally:
        os.close(directory)
    jobs.sort(key=lambda j: (j['queued'] or 0, j['id']), reverse=True)
    total, _, free = shutil.disk_usage(root)
    memory = {}
    try:
        for line in Path('/proc/meminfo').read_text().splitlines():
            if line.startswith(('MemTotal:', 'MemAvailable:')):
                memory[line.split(':')[0]] = round(int(line.split()[1])/2**20, 1)
    except (OSError, ValueError, IndexError):
        pass
    alerts = []
    running = [j for j in jobs if j['state'] == 'running']
    preview = any((j['expires'] or 0) >= now and j['phase'] == 'preview' for j in running)
    age = now-heartbeat if heartbeat else None
    # Older workers update only at phase transitions during an active run.
    if age is None or (not preview and age > (600 if running else 60)):
        alerts.append('Нет свежего сигнала от обработчика очереди. Проверьте asa-cycle.service.')
    if free < 10*2**30:
        alerts.append('Свободно менее 10 ГиБ. Новые проекты могут не запуститься.')
    if unreadable:
        alerts.append(f'Записи без читаемого состояния — {unreadable}.')
    slow, cleanup, failed = [], [], []
    for j in jobs:
        state = j['state']
        since = j['started'] or j['queued'] or now
        if ((state == 'staging' and now-since > 90) or
                (state == 'queued' and now-since > 1200) or
                (state == 'running' and ((now-since > (3660 if j['repo']=='asa-lab' else 1260) and j['phase'] != 'preview') or
                                         (j['phase'] == 'preview' and now > (j['expires'] or since)+60)))):
            slow.append(j['id'][:8])
        if state in DONE and not j['clean']:
            cleanup.append(j['id'][:8])
        if state in ('failed', 'interrupted') and (j['finished'] or 0) >= now-86400:
            failed.append(j['id'][:8])
    for title, group in [('Требуют проверки по времени', slow), ('Очистка не подтверждена', cleanup),
                         ('С ошибкой или прерваны за сутки', failed)]:
        if group:
            alerts.append(f'{title} — {len(group)} · ' + ', '.join(group[:5]))
    return dict(jobs=jobs, time=now, heartbeat=age, alerts=alerts,
                disk=[round(free/2**30, 1), round(total/2**30, 1)],
                memory=[memory.get('MemAvailable'), memory.get('MemTotal')],
                cpu=[round(os.getloadavg()[0], 2), os.cpu_count()])


STYLE = """
*{box-sizing:border-box}
:root{font:15px/1.5 system-ui,sans-serif;color:#142942;background:#f3f6fa;font-variant-numeric:tabular-nums}
body,h1,h2,p{margin:0}body{border-top:5px solid #197675}
main{width:min(1280px,96%);margin:26px auto 60px}h1{font-size:clamp(23px,3vw,34px);line-height:1.2}
h2{font-size:20px;margin:0 0 12px}.muted,small{color:#53677b;font-size:13px}
header,.row{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap}
header{margin-bottom:20px}.stamp{font-size:12px;color:#096660;letter-spacing:1.6px;font-weight:800}
button,select{background:white;border:1px solid #c5d3e0;border-radius:8px;font:inherit;color:inherit;padding:8px 12px;max-width:100%}
button{cursor:pointer}button:hover,select:hover{border-color:#197675}button:focus-visible,select:focus-visible{outline:3px solid #136f74}
.primary{background:#086a67;color:white;border:0;padding:10px 15px}
.grid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px}
.box,section{background:white;border:1px solid #dde5ef;border-radius:14px;padding:17px}
section{margin-top:16px}.box strong{font-size:25px;display:block}.box small{display:block}
#alerts:not(:empty){border-left:4px solid #b87200;padding:12px 16px;margin-top:16px;background:#fff2d6;color:#633f00}
#offline{background:#a12622;color:white;text-align:center;padding:12px}
.ok,.passed{color:#066249;background:#def6eb}.running,.queued,.staging{color:#154c88;background:#e3effd}
.failed,.interrupted,.warn{color:#982e22;background:#ffe8e5}.cancelled,.unknown{color:#50627a;background:#eef2f6}
.badge{white-space:nowrap;display:inline-block;font-size:13px;border-radius:6px;padding:3px 8px}
.scroll{overflow:auto;max-height:430px}table{border-collapse:collapse;width:100%;font-size:14px;text-align:left}
th,td{border-bottom:1px solid #e6ecf2;padding:10px;white-space:nowrap}th{position:sticky;top:0;background:#f3f6fa;color:#435976;font-weight:550}
td:first-child{max-width:220px;overflow:hidden;text-overflow:ellipsis}code{font:13px monospace}tr:hover{background:#f8fafc}
.filters{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:12px}.filters select{max-width:220px}
.pair{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:16px;margin:12px 0}
.pair label,.pair select{display:block;width:100%}.pair select{margin-top:4px}
#photos a,#photos .empty{display:flex;align-items:center;justify-content:center;min-height:110px;border:1px solid #dde5ef;background:#f2f5f8;border-radius:9px;overflow:hidden}
img{display:block;width:100%;object-fit:contain;max-height:590px}
#metrics table{font-size:14px}#metrics td:not(:first-child),#metrics th:not(:first-child){text-align:right}
#metrics td,#metrics th{width:25%}#metrics th{position:static}#metrics{overflow:auto}
.empty{padding:26px;color:#526579;text-align:center}.pair label{color:#455b70}
#compare{scroll-margin:12px}.choices{display:flex;gap:6px}.choices button{padding:3px 8px}
footer{margin-top:12px;color:#53677b}
@media(max-width:850px){.grid{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media(max-width:540px){main{width:94%;margin-top:14px}.pair{grid-template-columns:1fr}section,.box{padding:12px}.box strong{font-size:19px}.grid{gap:8px}#metrics table{font-size:12px}#metrics td,#metrics th{padding:6px}.filters select{max-width:100%}}
"""

SCRIPT = """
'use strict';
const by=id=>document.getElementById(id);
const jobs=by('jobs'), project=by('project'), statusFilter=by('status'), left=by('left'), right=by('right');
const states={passed:'Успех',failed:'Ошибка',cancelled:'Отмена',interrupted:'Прервано',running:'В работе',queued:'Ожидает',staging:'Приём',unknown:'Неизвестно'};
const phases={init:'Подготовка',source:'Загрузка',compose:'Контейнеры',services:'Сервисы',extract:'Распаковка',dependencies:'Зависимости',build:'Сборка',test:'Тесты',start:'Запуск',http:'HTTP',browser:'Браузер',load:'Нагрузка',preview:'Просмотр',migrate:'Миграции',migrations:'Миграции',seed:'Данные',api:'API',cleanup:'Очистка'};
const done=j=>['passed','failed','interrupted','cancelled'].includes(j.state);
const fmt=new Intl.DateTimeFormat('ru-RU',{timeZone:'Europe/Moscow',day:'2-digit',month:'2-digit',hour:'2-digit',minute:'2-digit',second:'2-digit'});
const date=t=>t?fmt.format(t*1000):'—';
const txt=x=>x==null?'—':String(x);
const version=j=>(j.snapshot?'Снимок ':'')+(j.sha||'—');
const elapsed=j=>j.started!=null?(j.finished??data.time)-j.started:null;
const label=j=>j.id.slice(0,8)+' · '+date(j.queued)+' · '+version(j)+' · '+states[j.state];
let data, busy=false;
function node(tag,content,cls){
 const n=document.createElement(tag);
 if(cls)n.className=cls;
 if(content instanceof Node)n.append(content);
 else if(content!=null)n.textContent=txt(content);
 return n;
}
function row(values,head=false){
 const tr=node('tr');
 for(const v of values)tr.append(node(head?'th':'td',v??'—'));
 return tr;
}
function options(menu,values,prefer){
 const current=prefer??menu.value;
 menu.replaceChildren(...values.map(([id,text])=>new Option(text,id)));
 if(values.some(([id])=>id===current))menu.value=current;
}
function showSummary(){
 const all=data.jobs, passed=all.filter(j=>j.state==='passed').length;
 const count=st=>all.filter(j=>st.includes(j.state)).length;
 const cards=[
  ['В работе / очередь',count(['running'])+' / '+count(['queued','staging']),all.length+' запусков в истории'],
  ['Успешные / ошибки',passed+' / '+count(['failed']),'Прервано или отменено · '+count(['interrupted','cancelled'])],
  ['Свободно на диске',data.disk[0]+' ГиБ','Всего · '+data.disk[1]+' ГиБ'],
  ['Доступная память',txt(data.memory[0])+' ГиБ','Нагрузка за минуту · '+data.cpu[0]+' на '+data.cpu[1]+' CPU']
 ];
 by('cards').replaceChildren(...cards.map(([name,value,note])=>{
  const n=node('div',null,'box');n.append(node('span',name,'muted'),node('strong',value),node('small',note));return n;
 }));
 by('alerts').replaceChildren(...data.alerts.map(s=>node('p',s)));
 by('time').textContent=date(data.time)+' МСК · '+(data.heartbeat==null?'нет сигнала':'сигнал '+Math.max(0,data.heartbeat)+' с назад');
}
function table(){
 const filtered=data.jobs.filter(j=>(!project.value||j.repo===project.value)&&(!statusFilter.value||j.state===statusFilter.value));
 const pending=filtered.filter(j=>!done(j)).reverse().sort((a,b)=>Number(b.state==='running')-Number(a.state==='running'));
 const list=pending.concat(filtered.filter(done));
 by('count').textContent='Показано '+list.length+' из '+data.jobs.length;
 jobs.replaceChildren();
 for(const j of list){
  const cell=node('div',null,'choices');
  for(const [menu,letter] of [[left,'А'],[right,'Б']]){
   const b=node('button',letter);
   b.setAttribute('aria-label','Выбрать '+j.id.slice(0,8)+' как '+letter);
   b.onclick=()=>{project.value=j.repo;choose(j.id,menu);table();by('compare').scrollIntoView();};
   cell.append(b);
  }
  const clean=done(j)?node('span',j.clean?'Готово':'Проверить',j.clean?'badge ok':'badge warn'):'—';
  const timing=elapsed(j);
  jobs.append(row([j.repo,node('code',j.id.slice(0,8)),node('span',states[j.state],'badge '+j.state),phases[j.phase]||'—',version(j),j.owner,date(j.queued),timing==null?'—':timing+' с',j.load.p95_ms??'—',clean,cell]));
 }
 by('empty').hidden=!!list.length;
}
function choose(id,menu){
 const list=data.jobs.filter(j=>!project.value||j.repo===project.value);
 const vals=list.map(j=>[j.id,j.repo+' · '+label(j)]);
 const first=list.find(j=>j.screens.length)||list[0];
 const a=list.find(j=>j.id===(menu===left?id:left.value))||first;
 const b=list.find(j=>j.id===(menu===right?id:right.value))||list.find(j=>j.id!==a?.id && j.repo===a?.repo && j.screens.length)||list.find(j=>j.id!==a?.id && j.repo===a?.repo)||a;
 options(left,vals,a?.id);options(right,vals,b?.id);
 compare();
}
function compare(){
 const a=data.jobs.find(j=>j.id===left.value), b=data.jobs.find(j=>j.id===right.value);
 const metrics=by('metrics'), photos=by('photos');
 metrics.replaceChildren();photos.replaceChildren();
 if(!a||!b){metrics.append(node('p','Запусков пока нет.','empty'));return;}
 if(a.repo!==b.repo){metrics.append(node('p','Выберите два запуска одного проекта.','empty'));return;}
 const pair=[a,b];
 if(a===b)metrics.append(node('p','Выбран один запуск. Для сравнения выберите другой запуск этого же проекта.','muted'));
 const table=node('table');
 table.append(row(['Показатель','А','Б','Б − А'],true));
 for(const [name,get] of [['Время, с',elapsed],['HTTP, среднее, мс',j=>j.http],['Запросы',j=>j.load.requests],['Ошибки',j=>j.load.errors],['p95, мс',j=>j.load.p95_ms],['Запросов/с',j=>j.load.rps]]){
  const x=get(a),y=get(b);
  const delta=a!==b&&x!=null&&y!=null?(y>x?'+':'')+Number((y-x).toFixed(2)):'—';
  table.append(row([name,x,y,delta]));
 }
 metrics.append(table);
 const file=by('device').value;
 for(const j of a===b?[a]:pair){
  const side=node('div');
  side.append(node('p',j.repo+' · '+j.id.slice(0,8)+' · '+version(j)));
  const missing=node('p','Снимок недоступен','empty');
  if(j.screens.includes(file)){
   const link=node('a'),img=node('img');
   link.href='/shots/'+j.id+'/'+file;link.target='_blank';link.rel='noopener noreferrer';
   img.alt=j.repo+' · '+file;img.onerror=()=>link.replaceWith(missing);
   img.src=link.href;link.append(img);side.append(link);
  }else side.append(missing);
  photos.append(side);
 }
}
async function refresh(){
 if(busy)return;
 busy=true;
 try{
  const response=await fetch('/api',{cache:'no-store',signal:AbortSignal.timeout(9000)});
  if(!response.ok)throw Error();
  data=await response.json();
  by('offline').hidden=true;
  const repos=[...new Set(data.jobs.map(j=>j.repo))].sort();
  options(project,[['','Все проекты'],...repos.map(r=>[r,r])]);
  showSummary();table();choose();
 }catch{by('offline').hidden=false;}
 finally{busy=false;}
}
options(statusFilter,[['','Все статусы'],...Object.entries(states)]);
by('refresh').onclick=refresh;
project.onchange=()=>{if(data){table();choose();}};
statusFilter.onchange=()=>{if(data)table();};
for(const menu of [left,right,by('device')])menu.onchange=()=>{if(data)compare();};
refresh();
setInterval(()=>{if(!document.hidden&&!by('pause').checked&&document.activeElement?.tagName!=='SELECT')refresh();},12000);
"""

PAGE = ("""<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>VM101 · Тестовые проекты</title><link rel="icon" href="data:,">
<style>""" + STYLE + """</style></head>
<body><p id="offline" role="alert" hidden>Связь с панелью потеряна. Данные могут устареть.</p>
<main><header><div><div class="stamp">ASA LAB · VM101</div><h1>Тестовые проекты</h1>
<p id="time" class="muted" aria-live="polite">Загрузка…</p></div>
<div class="row"><label><input id="pause" type="checkbox"> Пауза</label><button id="refresh" class="primary">Обновить</button></div></header>
<div id="cards" class="grid"></div><div id="alerts" role="status"></div>
<section><div class="row"><h2>Очередь и история</h2><div class="filters">
<select id="project" aria-label="Проект"></select><select id="status" aria-label="Статус"></select>
</div></div><div class="scroll"><table><thead><tr>
<th>Проект</th><th>Запуск</th><th>Статус</th><th>Этап</th><th>Версия</th><th>Бот</th><th>Поступило, МСК</th><th>Время</th><th>p95, мс</th><th>Очистка</th><th>Сравнить</th>
</tr></thead><tbody id="jobs"></tbody></table><p id="empty" class="empty" hidden>Подходящих запусков нет.</p></div><small id="count"></small></section>
<section id="compare"><div class="row"><h2>Сравнение запусков</h2>
<select id="device" aria-label="Экран"><option value="desktop.jpg">Компьютер</option><option value="mobile.jpg">Телефон</option></select></div>
<div class="pair"><label>Запуск А<select id="left"></select></label><label>Запуск Б<select id="right"></select></label></div>
<div id="metrics"></div><div class="pair" id="photos"></div>
<small>Выберите снимок, чтобы открыть его в полном размере. Версию снимка исходников сообщает клиент.</small></section>
<footer>Локальная панель оператора · Только чтение · Обновление каждые 12 секунд</footer></main>
<script>""" + SCRIPT + """</script></body></html>""").encode()


def pin(source):
    digest = hashlib.sha256(source.encode()).digest()
    return "'sha256-" + base64.b64encode(digest).decode() + "'"


CSP = ("default-src 'none'; script-src " + pin(SCRIPT) + "; style-src " + pin(STYLE)
       + "; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; "
       + "base-uri 'none'; form-action 'none'; object-src 'none'")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send_error(self, code, *args, **kwargs):
        self.close_connection = True
        self.respond(code, 'text/plain', b'Unavailable')

    def respond(self, code, mime, body):
        self.send_response_only(code)
        for key, value in {
            'Content-Type': mime,
            'Content-Length': str(len(body)),
            'Cache-Control': 'no-store',
            'Content-Security-Policy': CSP,
            'X-Frame-Options': 'DENY',
            'Referrer-Policy': 'no-referrer',
            'X-Content-Type-Options': 'nosniff',
            'Cross-Origin-Resource-Policy': 'same-origin',
            'Cross-Origin-Opener-Policy': 'same-origin',
            'Permissions-Policy': 'camera=(), microphone=(), geolocation=()',
            'Connection': 'close',
        }.items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(body)

    def do_GET(self):
        port = self.server.server_port
        host = self.headers.get('Host')
        if (len(self.headers.get_all('Host', [])) != 1
                or host not in (f'127.0.0.1:{port}', f'localhost:{port}')
                or self.headers.get('Sec-Fetch-Site', 'none') not in ('same-origin', 'none')
                or self.headers.get('Origin', 'http://' + host) != 'http://' + host):
            return self.send_error(403)
        if self.path == '/':
            return self.respond(200, 'text/html; charset=utf-8', PAGE)
        if self.path == '/api':
            try:
                payload = json.dumps(collect(self.server.root), allow_nan=False).encode()
            except (OSError, ValueError):
                return self.send_error(503)
            return self.respond(200, 'application/json', payload)
        match = SHOT.fullmatch(self.path)
        if match:
            try:
                fd = os.open(self.server.root / 'jobs', DIR_FLAGS)
                try:
                    blob = inspect_job(fd, *match.groups())
                finally:
                    os.close(fd)
            except (OSError, ValueError, RecursionError):
                return self.send_error(404)
            return self.respond(200, 'image/jpeg', blob)
        self.send_error(404)

    do_HEAD = do_GET


class Server(ThreadingHTTPServer):
    def __init__(self, root=ROOT, port=PORT):
        self.root = root
        super().__init__(('127.0.0.1', port), Handler)

    def get_request(self):
        conn, addr = super().get_request()
        conn.settimeout(8)
        return conn, addr

    def handle_error(self, request, client_address):
        pass


if __name__ == '__main__':
    with Server() as server:
        server.serve_forever()
