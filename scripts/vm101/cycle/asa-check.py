#!/usr/bin/env python3
"""VM101 ASA Lab acceptance. Run inside an offline, disposable job, from its source directory."""
import argparse
import http.client
from http.cookies import SimpleCookie
import json
import os
from pathlib import Path
import re
import secrets
import socket
import subprocess as sp
import sys
import tempfile
import time
import traceback
from urllib.parse import urlsplit
from uuid import uuid4

PORT = 4611
HOST = '127.0.0.1'
ORIGIN = f'http://{HOST}:{PORT}'


class Failed(Exception):
    pass


def require(condition, reason):
    if not condition:
        raise Failed(reason)


def event(stage, **properties):
    print(json.dumps(dict(asa=stage, **properties), ensure_ascii=False), flush=True)


def isolated_target(url):
    # This profile is deliberately narrower than a normal local development script.
    require(os.geteuid() != 0, 'non-root container required')
    interfaces = {line.split(':', 1)[0].strip() for line in Path('/proc/net/dev').read_text().splitlines() if ':' in line}
    require(interfaces == {'lo'}, 'offline namespace required')
    require(os.environ.get('NODE_ENV') in (None, '', 'test'), 'NODE_ENV must be test')
    u = urlsplit(url)
    require(u.scheme in ('postgresql', 'postgres') and u.hostname == HOST and u.port == 5432
            and u.username == 'test' and u.path == '/test' and u.password
            and not u.query and not u.fragment, 'VM101 ephemeral PostgreSQL URL required')
    require(Path('apps/api/dist/main.js').is_file(), 'missing API build')
    with socket.socket() as test:
        test.bind((HOST, PORT))


def failure_class(output):
    # Never print a child process log: it could contain DB URLs or a synthetic session.
    diagnostic = re.search(
        rb'ERR_[A-Z_]{3,48}|MODULE_NOT_FOUND|EADDRINUSE|ECONNREFUSED|ENOSPC|'
        rb'out of memory|No space left on device|[a-zA-Z]+Error:|permission denied|'
        rb'not exist|already exists|authentication failed|checksum|syntax error', output)
    return diagnostic.group(0).decode('ascii') if diagnostic else 'child error'


def node(env, *args):
    r = sp.run(['node', *args], env=env, stdin=sp.DEVNULL, stdout=sp.PIPE,
               stderr=sp.STDOUT, timeout=220)
    if r.returncode:
        raise Failed(f'{args[0]} exit={r.returncode} {failure_class(r.stdout)}')
    return r.stdout


def bootstrap(admin, work, login):
    # No inherited mail, proxy, model or storage credentials, no .env files sourced.
    base = dict(PATH=os.environ['PATH'], HOME=work, LOCALAPPDATA=work, NODE_ENV='test',
                API_PORT=str(PORT), API_HOST=HOST, ASA_HTTP_LOG='0')
    dbname = 'vm101_' + secrets.token_hex(6) + '_test'
    target = admin.rsplit('/', 1)[0] + '/' + dbname
    password = secrets.token_hex(24)
    db = dict(base, DATABASE_URL=admin, TEST_DATABASE_URL=target,
              ASA_APP_DB_PASSWORD=password, MIGRATION_DATABASE_URL=target)
    applied = node(db, 'tools/provision-test-db.mjs')
    count = re.search(rb'Applied (\d+) migration', applied)
    require(count and int(count[1]) > 0, 'no new migrations')
    rerun = node(db, 'tools/migrate.mjs', '--smoke')
    require(b'Applied 0 migration' in rerun and b'Idempotency verified' in rerun,
            'migration replay was not idempotent')
    event('migrations', applied=int(count[1]), replay=0)
    node(dict(db, ASA_SEED_WORKSPACE=login['workspace'], ASA_SEED_TEACHER_EMAIL=login['email'],
              ASA_SEED_TEACHER_PASSWORD=login['password']), 'tools/seed-dev.mjs')
    return dict(base, APP_DATABASE_URL=f'postgres://asalab_app:{password}@{HOST}:5432/{dbname}',
                CLASSROOM_CODE_SECRET=secrets.token_hex(32))


def request_id():
    return str(uuid4())


class Client:
    """Separate teacher/learner cookies. Direct loopback only, no proxy or redirects."""
    def __init__(self):
        self.cookies = {}
        self.calls = 0

    def send(self, path, body=None, method=None, status=(200, 201)):
        connection = http.client.HTTPConnection(HOST, PORT, timeout=15)
        headers = {'Origin': ORIGIN, 'User-Agent': 'ASA-VM101-Test/1', 'Accept': 'application/json'}
        if self.cookies:
            headers['Cookie'] = '; '.join(k + '=' + v for k, v in self.cookies.items())
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers.update({'Content-Type': 'application/json', 'Idempotency-Key': request_id()})
        try:
            connection.request(method or ('POST' if data else 'GET'), path, data, headers)
            response = connection.getresponse()
            payload = response.read(2_000_000)
            for name, value in response.getheaders():
                if name.lower() == 'set-cookie':
                    for key, morsel in SimpleCookie(value).items():
                        if morsel.value:
                            self.cookies[key] = morsel.value
                        else:
                            self.cookies.pop(key, None)
            self.calls += 1
            if response.status not in status:
                code = re.search(rb'"code"\s*:\s*"([a-zA-Z0-9_]{2,64})"', payload)
                error = code[1].decode() if code else 'unexpected response'
                # Route IDs, payloads and headers never go to logs.
                route = re.sub(r'[0-9a-f-]{36}', ':id', path)
                raise Failed(f'{route} HTTP {response.status} {error}')
            return json.loads(payload) if payload else {}
        finally:
            connection.close()


def wait_api(proc, log):
    deadline = time.monotonic() + 55
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            log.seek(0)
            raise Failed(f'API exit={proc.returncode} {failure_class(log.read(64000))}')
        try:
            ready = Client().send('/health/ready', status=(200, 503))
            if ready.get('status') == 'ready' and ready['dependencies']['database'] == 'up':
                version = ready['deployment']['schemaVersion']
                planned = max(int(p.name.split('_')[0]) for p in Path('migrations').glob('[0-9]*_*.sql'))
                require(version == planned, 'runtime schema mismatch')
                require(Client().send('/health/live')['status'] == 'live', 'liveness mismatch')
                event('api-ready', schema=version)
                return
        except (ConnectionError, http.client.RemoteDisconnected):
            pass
        time.sleep(0.35)
    raise Failed('API readiness timed out')


def exercise(login):
    teacher, pupil = Client(), Client()
    teacher.send('/api/auth/login', login)
    require('asa_session' in teacher.cookies, 'teacher session missing')
    teacher.send('/api/auth/me')
    room = teacher.send('/api/classrooms', {'title': 'Лаборатория VM101'})['classroom']
    path = '/api/classrooms/' + room['id']
    seat = teacher.send(path + '/seats', {'displayLabel': 'Ученик VM101', 'safeMode': True})['student']
    pupil.send('/api/class-join/studentseat',
               {'code': room['joinCode'], 'studentCode': seat['studentCode']})
    require('asa_student_session' in pupil.cookies, 'pupil session missing')
    pupil.send('/api/class-join/me')
    event('accounts', teacher=1, classroom=1, pupil=1)

    material = teacher.send(path + '/study-material', {
        'title': 'Наблюдение VM101', 'instructions': 'Рассмотрите замкнутую цепь.',
        'timeZone': 'Europe/Moscow', 'requestKey': request_id()})
    run = next(r for r in pupil.send('/api/class-join/me/course-runs')['items']
               if r['id'] == material['runId'])
    lesson = run['sections'][0]['lessons'][0]
    course_path = '/course-runs/' + run['id']
    lesson_path = '/api/class-join/me' + course_path + '/lessons/' + lesson['id']
    pupil.send(lesson_path + '/study', dict(session=request_id(), seq=0, seconds=0, videos=[]))
    require(pupil.send(lesson_path + '/progress', {'completed': True})['completedAt'],
            'lesson not completed')
    rows = teacher.send(path + course_path + '/study')['items']
    require(any(x['seatId'] == seat['id'] and x['lessonId'] == lesson['id']
                and x['firstOpened'] and x['completedAt'] for x in rows), 'lesson report missing')
    event('reading', teacher_report=True)

    draft = teacher.send('/api/learning/activities', {
        'scope': 'school', 'visibility': 'private', 'kind': 'essay', 'requestId': request_id(),
        'title': 'Тест VM101', 'instructions': 'Что необходимо для протекания тока?',
        'resultMode': 'graded', 'maxPoints': 10, 'policies': {
            'attemptPolicy': {'maxAttempts': 1}, 'resultSelectionPolicy': {'mode': 'latest_accepted'},
            'completionPolicy': {'mode': 'accepted'}, 'latePolicy': {'mode': 'allow_mark_late'},
            'assessmentPolicy': {'mode': 'manual'}, 'feedbackReleasePolicy': {'mode': 'after_review'}}})
    version = teacher.send('/api/learning/activities/' + draft['id'] + '/publish',
                           dict(expectedRevision=draft['draftRevision'], requestId=request_id()))
    handout = teacher.send(path + '/learning/activity-runs', dict(
        activityVersionId=version['id'], audienceType='whole_class', seatIds=[], requestId=request_id()))
    require(handout['assignedCount'] == 1, 'audience mismatch')
    visible = pupil.send('/api/class-join/me/assignments')['items']
    require(any(x['id'] == handout['assignmentId'] and x.get('activityRunId') == handout['activityRunId']
                for x in visible), 'task not visible to learner')
    event('assignment', created=True, published=True, received=True)

    work = '/api/learning/essay/runs/' + handout['activityRunId']
    Client().send(work, status=(401, 403, 404))
    attempt = pupil.send(work + '/start', dict(requestId=request_id()))['attempt']
    answer = 'Замкнутая цепь и источник напряжения.'
    saved = pupil.send(work + '/draft', dict(attemptId=attempt['id'], text=answer,
                       expectedRevision=attempt['revision'], requestId=request_id()), method='PUT')['attempt']
    require(saved['revision'] > attempt['revision'] and saved['text'] == answer, 'draft mismatch')
    pupil.send(work + '/submit', dict(attemptId=attempt['id'], expectedRevision=saved['revision'],
                                     requestId=request_id()))
    final = pupil.send(work)['attempt']
    require(final['state'] == 'submitted' and final.get('submissionId') and final['text'] == answer,
            'submission mismatch')
    progress = teacher.send(path + '/assignments')['items']
    require(any(x['id'] == handout['assignmentId'] and x['submittedCount'] == 1 for x in progress),
            'teacher does not see submission')
    event('submission', submitted=True, teacher_confirmed=True, anonymous_denied=True,
          authenticated_calls=teacher.calls + pupil.calls)


def main():
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument('--apply', action='store_true')
    args.add_argument('--keep-api', action='store_true')
    options = args.parse_args()
    if not options.apply:
        print('Plan: isolated database, migrations twice, seed, API, synthetic class, reading, essay.')
        return
    os.umask(0o077)
    admin = os.environ.get('DATABASE_URL', '')
    isolated_target(admin)
    login = dict(workspace='vm101-lab', email='teacher@vm101.test',
                 password=secrets.token_urlsafe(27))
    with tempfile.TemporaryDirectory(prefix='asa-seed-', dir='/tmp') as tmp:
        env = bootstrap(admin, tmp, login)
    env.update(HOME='/tmp', LOCALAPPDATA='/tmp')
    with tempfile.TemporaryFile(dir='/tmp') as log:
        proc = sp.Popen(['node', 'apps/api/dist/main.js'], env=env, stdin=sp.DEVNULL,
                        stdout=log, stderr=sp.STDOUT, start_new_session=True)
        passed = False
        try:
            wait_api(proc, log)
            exercise(login)
            passed = True
        finally:
            if not (passed and options.keep_api):
                proc.terminate()
                try:
                    proc.wait(6)
                except sp.TimeoutExpired:
                    proc.kill()
                    proc.wait()
    event('passed', api_port=PORT if options.keep_api else None)


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        # Restrict the single-line report to recognized, non-sensitive error codes.
        code = str(exc) if isinstance(exc, Failed) else type(exc).__name__
        event('failed', reason=code, line=traceback.extract_tb(exc.__traceback__)[-1].lineno)
        sys.exit(1)
