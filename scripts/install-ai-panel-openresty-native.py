#!/usr/bin/env python3
"""Install the repository-pinned official OpenResty application via H04's native App Store.
No direct Docker start, network changes, new website or public AI API.
"""
import argparse, importlib.util, json, os, socket, sqlite3, subprocess, re, uuid

def need(ok,msg):
    if not ok: raise RuntimeError(msg)
def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply",action="store_true")
    args=parser.parse_args()
    need(socket.gethostname()=="asa-ai-server" and os.geteuid()==0,"wrong host")
    with sqlite3.connect("file:/opt/1panel/db/agent.db?mode=ro",uri=True) as db:
        rows=db.execute("select d.id,d.version,a.key from app_details d join apps a on a.id=d.app_id where a.key='openresty' and d.version='1.27.1.2-5-1-focal'").fetchall()
        need(rows==[(1431,"1.27.1.2-5-1-focal","openresty")],"catalog pin mismatch")
        need(db.execute("select count(*) from app_installs where app_id=214").fetchone()[0]==0,"OpenResty already registered; inspect")
    listeners=subprocess.check_output(["ss","-lnt"],text=True)
    need(not re.search(r":(?:80|443)\s",listeners),"HTTP/HTTPS ports occupied")
    spec=importlib.util.spec_from_file_location("panel","/srv/asa-ai/config/ai-server-1panel-compose.py")
    m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m); p=m.Panel()
    req={"appDetailId":1431,"name":"openresty","taskID":str(uuid.uuid4()),
         "params":{"WEBSITE_DIR":"/opt/1panel/www","PANEL_APP_PORT_HTTP":80,"PANEL_APP_PORT_HTTPS":443},
         "advanced":True,"allowPort":False,"specifyIP":"127.0.0.1",
         "pullImage":True,"editCompose":False,"restartPolicy":"unless-stopped"}
    print("NATIVE_OPENRESTY_PLAN",json.dumps(req,ensure_ascii=False),flush=True)
    if args.apply:
        p.post("/apps/install",req)
        print("NATIVE_OPENRESTY_INSTALL_SUBMITTED",req["taskID"],flush=True)
if __name__=="__main__":main()
