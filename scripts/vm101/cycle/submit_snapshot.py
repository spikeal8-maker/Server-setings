#!/usr/bin/python3 -I
"""Plan a reviewed text module from a local clone. No upload unless --apply.

Run with python3 -I from a trusted tools directory. Review all selected files
and options before sending. Pattern checks cannot identify arbitrary secrets.
Use --commit and --expect-sha256 to pin the reviewed plan when applying it.
"""
import argparse
import base64
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import tempfile

LIMIT = 750000
CLIENT = '/usr/local/sbin/asa-cycle-client'
ORIGIN = re.compile(r'(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)'
                    r'spikeal8-maker/([A-Za-z0-9][A-Za-z0-9_.-]{0,80}?)(?:\.git)?')
SENSITIVE = re.compile(
    r'(?i)(?:^|[./_-])(?:env|git|ssh|aws|netrc|npmrc|pypirc|dockerconfigjson|'
    r'id_(?:rsa|dsa|ecdsa|ed25519)|secrets?|passwords?|credentials?|tokens?|'
    r'keys?|keystore|kubeconfig|pem|der|p12|pfx|ppk|jks|crt|cert|kdbx|gitconfig|git-credentials|auth)(?:$|[./_-])')
SECRET = re.compile(
    r"""(?ix)-----BEGIN\s+[^\n]*PRIVATE\s+KEY|://[^\s/@]+@|
    \b(?:github_pat_|gh[pousr]_|xox[baprs]-|sk-|AKIA|ASIA)[\w-]{12,}|
    \b(?:Bearer|Basic)\s+[\w./+=-]{8,}|
    (?:password|passwd|secret|token|api[_-]?key|private[_-]?key|agent_key|job_handle)
    ["']?\s*[:=]\s*["']?[^\s"'`,;}]+""")
TEXT = {'profile','mode','test','build','start','probe','selector','expect','click','after'}
BOOL = {'npm_ci','pnpm','wheels','full_tests'}
NUMBER = {'timeout','port','clients','requests'}


def check(ok, message='invalid input'):
    if not ok:
        raise ValueError(message)


def screen(text):
    check('\x00' not in text and not SECRET.search(text), 'binary data or possible credential')


def settings(path):
    if path is None:
        return {'preset': True}
    check(path.is_file() and path.stat().st_size <= 24000)
    opts = json.loads(path.read_text(encoding='utf8'))
    check(isinstance(opts, dict) and 'profile' in opts, 'expected project settings')
    for key, val in opts.items():
        if key in TEXT:
            check(type(val) is str)
            screen(val)
        elif key in BOOL:
            check(type(val) is bool)
        elif key in NUMBER:
            check(type(val) is int)
        else:
            check(key == 'services' and isinstance(val, list) and
                  all(v in ('postgres','redis','minio') for v in val), 'unsupported option')
    return opts


def git(root, *args, objects=None):
    env = dict(PATH=os.defpath, GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull,
               GIT_NO_LAZY_FETCH='1', GIT_ALLOW_PROTOCOL='', GIT_NO_REPLACE_OBJECTS='1',
               GIT_LITERAL_PATHSPECS='1', GIT_TERMINAL_PROMPT='0', LC_ALL='C')
    if objects:
        env['GIT_OBJECT_DIRECTORY'] = str(objects)
    return subprocess.run(['git','-c','core.hooksPath=/dev/null',*args], cwd=root, env=env,
                          stdin=subprocess.DEVNULL, capture_output=True, check=True, timeout=45).stdout


def safe_name(name):
    screen(name)
    check(name and all(p not in ('','.','..') and not p.startswith('-')
          for p in name.split('/')) and '\\' not in name and ':' not in name
          and name.isprintable() and not SENSITIVE.search(name), 'unsafe or sensitive filename')


def snapshot(root, commit, paths):
    check(git(root,'rev-parse','--show-prefix') == b'\n', 'select the clone root')
    raw = git(root,'config','--local','--null','--get-all','remote.origin.url')
    match = ORIGIN.fullmatch(raw[:-1].decode())
    check(match and raw == match[0].encode()+b'\0' and
          git(root,'remote','get-url','--all','origin') == raw[:-1]+b'\n', 'untrusted origin')
    screen(match[1])
    check(git(root,'remote','get-url','--push','--all','origin') == raw[:-1]+b'\n',
          'unexpected push origin')
    check(commit == 'HEAD' or re.fullmatch('[0-9a-f]{40}',commit), 'expected full commit SHA')
    sha = git(root,'rev-parse','--verify',commit+'^{commit}').decode().strip()
    check(re.fullmatch('[0-9a-f]{40}',sha) and commit in ('HEAD',sha), 'commit mismatch')
    for name in paths:
        safe_name(name)
    objects = Path(git(root,'rev-parse','--path-format=absolute','--git-path','objects').decode().rstrip('\n'))
    # A bare view avoids clone-local hooks, archive filters and working tree files.
    with tempfile.TemporaryDirectory() as temp:
        git(temp,'init','--quiet','--bare','--template=')
        entries = git(temp,'ls-tree','-rlz',sha,'--',*paths,objects=objects)
        expected = {}
        total = 0
        for item in entries.split(b'\0')[:-1]:
            meta, name = item.decode().split('\t',1)
            mode, kind, blob, size = meta.split()
            check(mode in ('100644','100755') and kind == 'blob', 'link or submodule')
            safe_name(name)
            total += int(size)
            check(total <= 16777216 and len(expected)<5000, 'select a smaller module')
            expected['repo/'+name] = blob
        check(expected and all(any(n == 'repo/'+p or n.startswith('repo/'+p+'/')
                                   for n in expected) for p in paths), 'missing tracked path')
        data = git(temp,'archive','--format=tar','--prefix=repo/',sha,'--',*paths,objects=objects)
    with tarfile.open(fileobj=io.BytesIO(data),mode='r:') as archive:
        check(archive.pax_headers.get('comment') == sha)
        for entry in archive:
            if entry.isdir():
                safe_name(entry.name)
                continue
            check(entry.isfile() and entry.name in expected, 'unexpected archive member')
            content = archive.extractfile(entry).read()
            check(hashlib.sha1(b'blob %d\0'%len(content)+content).hexdigest()==expected.pop(entry.name),
                  'transformed Git blob')
            screen(content.decode('utf8'))
    check(not expected, 'archive omitted tracked files')
    payload = gzip.compress(data,mtime=0)
    check(len(payload)<=LIMIT, 'archive exceeds 750000 bytes')
    return dict(repo=match[1],ref=sha,snapshot_sha256=hashlib.sha256(payload).hexdigest(),
                snapshot_b64=base64.b64encode(payload).decode()), len(payload)


def send(args, bot, local, result):
    check(re.fullmatch('[a-z][a-z0-9_-]{1,39}',bot), 'invalid bot')
    folder = result.parent.resolve(strict=True)
    check('.git' not in folder.parts and not any((p/'.git').exists() or ((p/'HEAD').is_file() and (p/'objects').is_dir())
                  for p in [folder,*folder.parents]), 'save outside Git')
    cmd = [] if local else ['/usr/bin/ssh','-T','-oBatchMode=yes','-oStrictHostKeyChecking=yes',
                            '-oForwardAgent=no','-oClearAllForwardings=yes','vm101-lan','sudo','-n']
    msg = dict(jsonrpc='2.0',id=1,method='tools/call',
               params=dict(name='project_submit',arguments=args))
    fd = os.open(folder/result.name,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    with os.fdopen(fd,'w') as out:
        os.fchmod(fd,0o600)
        reply = subprocess.run(cmd+[CLIENT,bot],input=(json.dumps(msg)+'\n').encode(),
                               cwd=folder,capture_output=True,timeout=90,check=True)
        rpc = json.loads(reply.stdout)
        check(rpc['id']==1 and not rpc['result']['isError'], 'submission rejected')
        job = json.loads(rpc['result']['content'][0]['text'])
        handle = job['job_handle']
        check(re.fullmatch('[0-9a-f]{48}',handle) and job['state']=='queued'
              and hashlib.sha256(handle.encode()).hexdigest()[:24]==job['id'], 'invalid job response')
        json.dump(dict(id=job['id'],job_handle=handle,ref=args['ref'],repo=args['repo'],
                       snapshot_sha256=args['snapshot_sha256']),out)
        out.flush()
        os.fsync(fd)
    return job['id']


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__,allow_abbrev=False)
    parser.add_argument('clone',type=Path)
    parser.add_argument('--path',action='append',default=[],help='literal tracked file or directory, repeatable')
    parser.add_argument('--commit',default='HEAD')
    parser.add_argument('--expect-sha256')
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument('--preset',action='store_true')
    group.add_argument('--options',type=Path)
    parser.add_argument('--apply',action='store_true')
    parser.add_argument('--local',action='store_true',help='already running on VM101')
    parser.add_argument('--bot')
    parser.add_argument('--result',type=Path,help='new private file outside Git')
    a = parser.parse_args(argv)
    opts = settings(a.options)
    args, size = snapshot(a.clone.resolve(),a.commit,a.path)
    check(a.expect_sha256 is None or args['snapshot_sha256']==a.expect_sha256,'plan changed')
    if not a.apply:
        print(json.dumps(dict(repo=args['repo'],ref=args['ref'],snapshot_sha256=args['snapshot_sha256'],
                              bytes=size,apply=False)))
        return
    check(a.bot and a.result,'--apply requires --bot and --result')
    print(send({**args,**opts},a.bot,a.local,a.result))


if __name__=='__main__':
    try:
        main()
    except (OSError,ValueError,KeyError,IndexError,TypeError,subprocess.SubprocessError,tarfile.TarError) as exc:
        # Do not print untrusted errors, credentials, RPC results or raw Git commands.
        sys.exit(str(exc) if type(exc) is ValueError else 'Snapshot failed. Check inputs and queue before retrying.')
