#!/usr/bin/env python3
"""H04 configuration checkpoint encrypted on H04 and verified on H03.
No raw backup or private key leaves the source in plaintext. H03 holds a
dedicated age recovery identity; this is not a full data/OS restore.
Default is a read-only plan. Existing services/backup schedules unchanged.
"""
import argparse, datetime, hashlib, io, json, os, re, shlex, socket, sqlite3, stat, subprocess, tarfile, tempfile
from pathlib import Path, PurePosixPath

H03="admins-MS-7D22"
H04="asa-ai-server"
DEST=Path("/var/backups/asa-ai-server")
KEYDIR=Path("/var/lib/asa-ai-recovery/h04")
KEY=KEYDIR/"recovery.agekey"
SSH=["ssh","-i","/root/.ssh/asa-ai-server_ed25519","-o","IdentitiesOnly=yes","-o","StrictHostKeyChecking=yes","-o","BatchMode=yes","-o","ConnectTimeout=5","asa@192.168.1.11"]
DBS=("agent.db","core.db","xpack.db","task.db","alert.db")
REQUIRED=("etc/netplan","etc/ufw","etc/server-settings","srv/asa-ai/config","srv/asa-ai-frp-h04","opt/1panel/docker/compose/asa-llama","opt/1panel/docker/compose/asa-comfyui")
H04_CODE=r'''
import datetime,io,json,os,socket,sqlite3,stat,subprocess,sys,tarfile
from pathlib import Path
assert os.geteuid()==0 and socket.gethostname()=="asa-ai-server"
recipient=sys.argv[1]
assert recipient.startswith("age1")
required=["etc/netplan","etc/ufw","etc/server-settings","srv/asa-ai/config","srv/asa-ai-frp-h04","opt/1panel/docker/compose/asa-llama","opt/1panel/docker/compose/asa-comfyui"]
optional=["etc/default/ufw","etc/ssh/sshd_config","etc/ssh/sshd_config.d","home/asa/.ssh/authorized_keys","var/lib/server-settings","var/lib/tailscale/tailscaled.state","srv/asa-frp-wan-h04-h03","opt/1panel/apps/openclaw/asa-openclaw/docker-compose.yml","opt/1panel/apps/openclaw/asa-openclaw/.env","opt/1panel/apps/openclaw/asa-openclaw/data.yml","opt/1panel/apps/openclaw/asa-openclaw/data/conf/openclaw.json","opt/1panel/apps/openclaw/asa-openclaw/data/conf/.env","opt/1panel/apps/openresty/openresty/conf","opt/1panel/apps/openresty/openresty/docker-compose.yml","opt/1panel/apps/openresty/openresty/.env","opt/1panel/apps/openresty/openresty/data.yml","opt/1panel/firewall"]
for p in Path("/etc/ssh").glob("ssh_host_*_key*"):
 if p.is_file() and not p.is_symlink(): optional.append(str(p).lstrip("/"))
for n in ("1panel-core.service","1panel-agent.service","asa-ai-mcp-oauth-gateway.service","server-settings-1panel-mcp.service"):
 optional.append("etc/systemd/system/"+n)
for n in ("1panel-core.service.d","1panel-agent.service.d","asa-ai-mcp-oauth-gateway.service.d","server-settings-1panel-mcp.service.d"):
 optional.append("etc/systemd/system/"+n)
for x in required: assert Path("/"+x).exists(), "required source absent"
present=required+[x for x in optional if Path("/"+x).exists()]
missing=[x for x in optional if not Path("/"+x).exists()]
# Back up active SQLite databases with the SQLite backup API, not raw WAL files.
dbs=["agent.db","core.db","xpack.db","task.db","alert.db"]
age=subprocess.Popen(["/usr/bin/age","-r",recipient],stdin=subprocess.PIPE,stdout=sys.stdout.buffer,stderr=subprocess.DEVNULL)
def filter_member(i):
 if not (i.isdir() or i.isreg() or i.issym() or i.islnk()): raise RuntimeError("unsupported config entry")
 if i.size>128*1024*1024: raise RuntimeError("config entry too large")
 return i
def add_bytes(t,name,b,mode=0o600,uid=0,gid=0):
 i=tarfile.TarInfo(name);i.mode=mode;i.uid=uid;i.gid=gid;i.size=len(b)
 t.addfile(i,io.BytesIO(b))
try:
 with tarfile.open(fileobj=age.stdin,mode="w|gz",dereference=False) as t:
  for name in present: t.add("/"+name,arcname=name,filter=filter_member)
  for name in dbs:
   p=Path("/opt/1panel/db")/name
   assert p.is_file() and not p.is_symlink()
   with sqlite3.connect(p.as_uri()+"?mode=ro",uri=True,timeout=10) as src, sqlite3.connect(":memory:") as dst:
    src.backup(dst,pages=128,sleep=0.1)
    assert dst.execute("PRAGMA integrity_check").fetchall()==[("ok",)]
    # Serialized online copy is verified again at the recovery destination.
    data=dst.serialize()
    s=p.stat()
    add_bytes(t,"opt/1panel/db/"+name,data,stat.S_IMODE(s.st_mode),s.st_uid,s.st_gid)
  add_bytes(t,"ASA-H04-MANIFEST.json",json.dumps({"host":"asa-ai-server","created":datetime.datetime.now(datetime.timezone.utc).isoformat(),"kind":"configuration-only","paths":present,"optional_missing":missing,"sqlite_online":dbs,"excludes":["models","Docker layers","OpenClaw workspace and session data","ComfyUI user output","OS image"]},ensure_ascii=False).encode())
 age.stdin.close()
 assert age.wait(timeout=45)==0
except BaseException:
 age.kill();age.wait()
 raise
'''
def need(ok,msg):
    if not ok: raise RuntimeError(msg)
def secure_dir(p):
    if not p.exists():
        p.mkdir(mode=0o700,parents=True,exist_ok=False)
    s=p.lstat()
    need(stat.S_ISDIR(s.st_mode) and not p.is_symlink() and s.st_uid==0 and s.st_gid==0 and stat.S_IMODE(s.st_mode)==0o700,"untrusted recovery directory")
def run(argv,timeout=15):
    return subprocess.check_output(argv,stderr=subprocess.DEVNULL,timeout=timeout)
def preflight():
    need(socket.gethostname()==H03 and os.geteuid()==0,"wrong host/user")
    need(run(SSH+['test "$(hostname)" = asa-ai-server && sudo -n /usr/bin/age --version']).strip()==b"1.1.1","H04 identity or age mismatch")
    for p in (DEST,KEYDIR):
        if p.exists() or p.is_symlink():
            s=p.lstat()
            need(stat.S_ISDIR(s.st_mode) and not p.is_symlink() and s.st_uid==0 and s.st_gid==0 and stat.S_IMODE(s.st_mode)==0o700,"existing recovery directory drift")
    need(os.statvfs("/var/backups").f_bavail*os.statvfs("/var/backups").f_frsize>1024**3,"destination low space")
    print("PREFLIGHT_PASS: H04 source, H03 recovery destination, age")
def verify(archive):
    seen=set(); db_ok=set(); manifest=None
    proc=subprocess.Popen(["age","-d","-i",str(KEY),str(archive)],stdout=subprocess.PIPE,stderr=subprocess.DEVNULL)
    try:
        with tarfile.open(fileobj=proc.stdout,mode="r|gz") as t:
            for m in t:
                p=PurePosixPath(m.name)
                need(not p.is_absolute() and ".." not in p.parts and m.name not in seen,"unsafe or duplicate archive name")
                seen.add(m.name)
                if m.name=="ASA-H04-MANIFEST.json":
                    need(m.isreg() and m.size<1024*1024,"manifest invalid")
                    manifest=json.loads(t.extractfile(m).read())
                elif m.name in {"opt/1panel/db/"+n for n in DBS}:
                    need(m.isreg() and m.size<128*1024*1024,"DB member invalid")
                    data=t.extractfile(m).read()
                    # A serialized online backup of a WAL database may retain
                    # the WAL header; deserialize into :memory: then fails.
                    # Verify the exact bytes in a private tmpfs directory,
                    # immutable and read-only, without touching live SQLite.
                    need(run(["findmnt","-n","-o","FSTYPE","/dev/shm"]).strip()==b"tmpfs","recovery scratch is not tmpfs")
                    with tempfile.TemporaryDirectory(prefix="asa-h04-verify-",dir="/dev/shm") as d:
                        path=Path(d)/"restore.db"
                        path.write_bytes(data);path.chmod(0o600)
                        with sqlite3.connect(path.as_uri()+"?mode=ro&immutable=1",uri=True) as db:
                            need(db.execute("PRAGMA integrity_check").fetchall()==[("ok",)],"recovery SQLite integrity failure")
                    db_ok.add(m.name.rsplit("/",1)[1])
        while proc.stdout.read(65536): pass
        need(proc.wait(timeout=20)==0,"age authenticated decrypt failed")
    finally:
        if proc.poll() is None: proc.kill();proc.wait()
    need(manifest and manifest["host"]==H04 and set(manifest["sqlite_online"])==set(DBS),"missing/wrong manifest")
    need(db_ok==set(DBS) and all(x in seen for x in REQUIRED),"required members missing")
    return len(seen),len(db_ok),len(manifest["optional_missing"])
def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply",action="store_true")
    args=parser.parse_args()
    preflight()
    if not args.apply:
        print("PLAN_ONLY: dedicated recovery identity, source-encrypted config stream, isolated authenticated decrypt")
        return
    os.umask(0o077)
    secure_dir(DEST);secure_dir(KEYDIR)
    if not KEY.exists():
        need(not KEY.is_symlink(),"identity path symlink")
        subprocess.run(["age-keygen","-o",str(KEY)],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,check=True)
    s=KEY.lstat()
    need(stat.S_ISREG(s.st_mode) and not KEY.is_symlink() and s.st_uid==0 and s.st_gid==0 and stat.S_IMODE(s.st_mode)==0o600,"unsafe identity")
    recipient=run(["age-keygen","-y",str(KEY)]).decode().strip()
    need(re.fullmatch(r"age1[0-9a-z]+",recipient) is not None,"recipient invalid")
    stamp=datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    archive=DEST/("h04-config-"+stamp+".tar.gz.age")
    pending=DEST/(archive.name+".partial")
    need(not archive.exists() and not pending.exists(),"archive collision")
    try:
        with pending.open("xb") as out:
            p=subprocess.Popen(SSH+['test "$(hostname)" = asa-ai-server && sudo -n python3 - '+shlex.quote(recipient)],stdin=subprocess.PIPE,stdout=out,stderr=subprocess.PIPE)
            try:
                p.communicate(H04_CODE.encode(),timeout=120)
            except BaseException:
                p.kill();p.wait();raise
            need(p.returncode==0,"encrypted source stream failed")
            out.flush();os.fsync(out.fileno())
        need(0<pending.stat().st_size<256*1024**2,"archive size out of bounds")
        members,dbs,missing=verify(pending)
        with pending.open("rb") as f: digest=hashlib.file_digest(f,"sha256").hexdigest()
        pending.rename(archive)
        result={"status":"CONFIG_CHECKPOINT_PASS","archive":archive.name,"encrypted_bytes":archive.stat().st_size,"cipher_sha256":digest,"archive_members":members,"sqlite_integrity_pass":dbs,"optional_missing_count":missing,"recovery_identity":"separate root-only H03 key; not offline custody","restore":"authenticated decrypt and SQLite validation in private tmpfs; no live restore"}
        with (DEST/(archive.name+".receipt.json")).open("x") as f:json.dump(result,f,ensure_ascii=False,indent=2);f.write("\n")
        print(json.dumps(result,ensure_ascii=False))
    finally:
        if pending.exists(): pending.unlink()
if __name__=="__main__":
    main()
