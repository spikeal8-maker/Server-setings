"""Offline regression checks for the loopback dashboard."""
import http.client
import importlib.util
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest


script = Path(__file__).with_name('dashboard.py')
if not script.exists():
    script = Path(__file__).resolve().parents[1] / 'scripts/vm101/cycle/dashboard.py'
spec = importlib.util.spec_from_file_location('vm101_dashboard', script)
dash = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dash)


class DashboardTests(unittest.TestCase):
    def test_confidential(self):
        for flag in ['client_sha','private','snapshot']:
            p=self.root/'jobs'/self.jid/'state.json'
            p.write_text(json.dumps({'id':self.jid,flag:True}))
            self.assertEqual(dash.collect(self.root)['jobs'],[])

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.jid = '1' * 24
        self.job = self.root / 'jobs' / self.jid
        self.job.mkdir(parents=True)
        now = int(time.time())
        self.state = dict(id=self.jid, owner='demo', repo='demo', state='passed',
                          queued=now-80, started=now-78, finished=now-20, clean=True,
                          sha='a'*40, screens=['desktop.jpg', 'mobile.jpg'],
                          http_ms=[10, 30], load=dict(requests=32, errors=0, p95_ms=37.6,
                                                      rps=21.5, note='CONFIDENTIAL'),
                          job_handle='a'*48, reason='CONFIDENTIAL', secret='CONFIDENTIAL')
        self.image = b'\xff\xd8\xff\xe0fake\xff\xd9'
        (self.job/'desktop.jpg').write_bytes(self.image)
        (self.job/'log.txt').write_text('CONFIDENTIAL')
        self.write()
        (self.root/'health.json').write_text(json.dumps(dict(heartbeat=now)))
        self.server = dash.Server(self.root, 0)
        self.addCleanup(self.server.server_close)
        thread = threading.Thread(target=self.server.serve_forever, args=(.03,), daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(self.server.shutdown)

    def write(self):
        (self.job/'state.json').write_text(json.dumps(self.state))

    def get(self, route, want=200, method='GET', **headers):
        conn = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=5)
        try:
            conn.request(method, route, headers=headers)
            res = conn.getresponse()
            body = res.read()
            self.assertEqual(res.status, want)
            self.assertEqual(res.getheader('Cache-Control'), 'no-store')
            self.assertEqual(res.getheader('X-Content-Type-Options'), 'nosniff')
            self.assertEqual(res.getheader('Content-Security-Policy'), dash.CSP)
            self.assertNotIn(b'CONFIDENTIAL', body)
            self.assertNotIn(b'a'*48, body)
            return body
        finally:
            conn.close()

    def test_api_metrics(self):
        self.assertIn('Тестовые проекты', self.get('/').decode())
        self.assertNotIn('unsafe-inline', dash.CSP)
        self.assertIn(dash.pin(dash.SCRIPT), dash.CSP)
        self.assertEqual(self.get('/api', method='HEAD'), b'')
        j = json.loads(self.get('/api'))['jobs'][0]
        self.assertEqual(j['sha'], 'a'*10)
        self.assertEqual(j['http'], 20)
        self.assertEqual(j['load']['p95_ms'], 37.6)
        self.assertNotIn('reason', j)
        self.assertNotIn('job_handle', j)
        self.assertIn('textContent', dash.SCRIPT)
        self.assertNotIn('innerHTML', dash.SCRIPT)

    def test_requests(self):
        self.assertEqual(self.server.server_address[0], '127.0.0.1')
        self.get('/api', 403, Host='example.invalid')
        self.get('/api', 403, Origin='http://example.invalid')
        self.get('/api', 403, **{'Sec-Fetch-Site': 'cross-site'})
        self.get('/api', 501, method='POST')
        self.get('/api?key=CONFIDENTIAL', 404)
        self.get('/log.txt', 404)

    def test_jpeg_and_paths(self):
        route = f'/shots/{self.jid}/'
        self.assertEqual(self.get(route+'desktop.jpg'), self.image)
        for key in ['../log.txt', 'log.txt', '%2e%2e/desktop.jpg', 'desktop.jpg/..',
                    'desktop.jpg?x', 'config.json', 'state.json']:
            self.get(route+key, 404)
        self.get('/shots/1/desktop.jpg', 404)
        (self.job/'mobile.jpg').write_bytes(b'<html>CONFIDENTIAL')
        self.get(route+'mobile.jpg', 404)
        (self.job/'mobile.jpg').write_bytes(b'\xff\xd8\xff'+b'0'*650000+b'\xff\xd9')
        self.get(route+'mobile.jpg', 404)
        self.state['screens'] = []
        self.write()
        self.get(route+'desktop.jpg', 404)

    def test_symlinks(self):
        (self.job/'mobile.jpg').symlink_to(self.job/'desktop.jpg')
        self.get(f'/shots/{self.jid}/mobile.jpg', 404)
        (self.job.parent/('a'*24)).symlink_to(self.job)
        self.get('/shots/'+'a'*24+'/desktop.jpg', 404)
        (self.job/'state.json').unlink()
        (self.job/'state.json').symlink_to(self.job/'log.txt')
        self.assertFalse(json.loads(self.get('/api'))['jobs'])
        self.get(f'/shots/{self.jid}/desktop.jpg', 404)

    def test_alerts_and_bad_inputs(self):
        self.state.update(state='failed', clean=False, repo='<b>CONFIDENTIAL</b>',
                          owner='b'*48, http_ms=[float('nan'), {}, 'demo'], phase='CONFIDENTIAL')
        self.write()
        (self.root/'health.json').unlink()
        result = json.loads(self.get('/api'))
        self.assertGreaterEqual(len(result['alerts']), 3)
        self.assertIsNone(result['jobs'][0]['http'])
        self.assertEqual(result['jobs'][0]['owner'], '—')
        self.state.update(state='running', started=time.time()-1300)
        self.write()
        self.assertIn('по времени', str(json.loads(self.get('/api'))['alerts']))
        (self.job/'state.json').write_text('not JSON')
        self.assertFalse(json.loads(self.get('/api'))['jobs'])


# Opt-in in the VM101 Playwright image. No live job state or external requests.
SMOKE = """
const {chromium} = require('playwright');
const assert = require('node:assert/strict');
(async()=>{
 const browser=await chromium.launch({headless:true});
 try {
  for(const [width,height] of [[1366,800],[390,844]]){
   const page=await browser.newPage({viewport:{width,height}});
   const errors=[];
   page.on('pageerror', e=>errors.push(e.name));
   page.on('console', m=>{if(m.type()==='error')errors.push('console')});
   page.setDefaultTimeout(5000);
   await page.goto(process.argv[2]);
   await page.waitForSelector('#jobs tr');
   assert.equal(await page.locator('#jobs tr').count(),3);
   await page.waitForFunction(()=>document.querySelectorAll('#photos img').length===2 &&
     [...document.querySelectorAll('#photos img')].every(i=>i.naturalWidth===16));
   assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
   await page.selectOption('#device','mobile.jpg');
   assert((await page.locator('#photos img').first().getAttribute('src')).endsWith('mobile.jpg'));
   await page.selectOption('#project','demo');
   assert.equal(await page.locator('#jobs tr').count(),1);
   await page.selectOption('#status','failed');
   assert.equal(await page.locator('#jobs tr').count(),0);
   await page.selectOption('#project','asa-lab');
   await page.locator('#jobs button').first().click();
   assert.equal(await page.locator('#left').inputValue(),'3'.repeat(24));
   assert.deepEqual(errors,[]);
   console.log(width+'x'+height+' OK');
   await page.close();
  }
 }finally{await browser.close()}
})().catch(err=>{console.error(err.message);process.exit(1)});
"""


def browser_smoke():
    import base64
    import subprocess
    fixture = DashboardTests()
    fixture.setUp()
    try:
        jpg = base64.b64decode('/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRofHh0aHBwgJC4nICIsIxwcKDcpLDAxNDQ0Hyc5PTgyPC4zNDL/2wBDAQkJCQwLDBgNDRgyIRwhMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjL/wAARCAAKABADASIAAhEBAxEB/8QAFQABAQAAAAAAAAAAAAAAAAAAAAb/xAAUEAEAAAAAAAAAAAAAAAAAAAAA/8QAFQEBAQAAAAAAAAAAAAAAAAAABQb/xAAUEQEAAAAAAAAAAAAAAAAAAAAA/9oADAMBAAIRAxEAPwCVAIpN/9k=')
        for i in [1, 2, 3]:
            jid = str(i)*24
            path = fixture.job.parent/jid
            path.mkdir(exist_ok=True)
            data = dict(fixture.state, id=jid, queued=fixture.state['queued']+i,
                        repo='demo' if i == 1 else 'asa-lab', state='failed' if i == 3 else 'passed')
            (path/'state.json').write_text(json.dumps(data))
            for screen in ['desktop.jpg', 'mobile.jpg']:
                (path/screen).write_bytes(jpg)
        subprocess.run(['node', '-', f'http://127.0.0.1:{fixture.server.server_port}/'],
                       input=SMOKE, text=True, timeout=60, check=True)
    finally:
        fixture.doCleanups()


if __name__ == '__main__':
    import sys
    if sys.argv[1:] == ['--browser']:
        browser_smoke()
    else:
        unittest.main()
