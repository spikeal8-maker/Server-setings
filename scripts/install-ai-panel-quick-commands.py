#!/usr/bin/env python3
"""Add owner-requested diagnostic shortcuts in native 1Panel. No secret output.
Existing shortcuts/groups are not overwritten. Commands are saved, not executed.
"""
import argparse, importlib.util, json, os, socket
GROUPS=json.loads(r'''{"ASA · 01 GPU и температура":[["01 · GPU — сводка","nvidia-smi"],["02 · GPU — онлайн (Ctrl+C)","nvidia-smi --query-gpu=index,name,temperature.gpu,fan.speed,utilization.gpu,memory.used,memory.total,power.draw,power.limit --format=csv -l 2"],["03 · CPU / NVMe — температура","for f in /sys/class/hwmon/hwmon*/name; do test -r \"$f\" || continue; printf '%s: ' \"$(cat \"$f\")\"; for t in \"$(dirname \"$f\")\"/temp*_input; do test -r \"$t\" && awk '{printf \"%.1f C \",$1/1000}' \"$t\"; done; echo; done"]],"ASA · 02 llama.cpp":[["01 · Qwen — состояние API","curl -fsS --max-time 10 http://127.0.0.1:8080/health; echo"],["02 · Qwen — модель и контекст","curl -fsS --max-time 10 http://127.0.0.1:8080/props | python3 -c 'import json,sys; p=json.load(sys.stdin); print(json.dumps({\"model\":p.get(\"model_alias\"),\"slots\":p.get(\"total_slots\"),\"context\":p.get(\"default_generation_settings\",{}).get(\"n_ctx\"),\"reasoning\":p.get(\"chat_template_caps\",{}).get(\"reasoning_effort_levels\")},ensure_ascii=False,indent=2))'"],["03 · Qwen — занятые слоты","curl -fsS --max-time 10 http://127.0.0.1:8080/slots | python3 -c 'import json,sys; print(json.dumps([{k:x.get(k) for k in (\"id\",\"is_processing\",\"n_ctx\")} for x in json.load(sys.stdin)],indent=2))'"],["04 · Qwen — скорость по журналу","sudo -n docker logs --tail 300 asa-llama-llama-1 2>&1 | grep -Ei 'tokens per second|tokens / second|eval time|prompt eval time|draft acceptance' | tail -24"]],"ASA · 03 ComfyUI и FLUX":[["01 · ComfyUI — GPU и версия","curl -fsS --max-time 10 http://127.0.0.1:8188/system_stats | python3 -c 'import json,sys; d=json.load(sys.stdin); print(json.dumps({\"version\":d.get(\"system\",{}).get(\"comfyui_version\"),\"devices\":d.get(\"devices\",[])},ensure_ascii=False,indent=2))'"],["02 · FLUX — наличие весов","for k in diffusion_models text_encoders vae; do printf '%s: ' \"$k\"; curl -fsS --max-time 10 \"http://127.0.0.1:8188/models/$k\"; echo; done"],["03 · ComfyUI — очередь","curl -fsS --max-time 10 http://127.0.0.1:8188/queue | python3 -c 'import json,sys; d=json.load(sys.stdin); print(\"Running:\",len(d[\"queue_running\"]),\"Pending:\",len(d[\"queue_pending\"]))'"]],"ASA · 04 Система и 1Panel":[["01 · Диск и RAM","df -h /; free -h; sudo -n docker system df"],["02 · Контейнеры — состояние","sudo -n docker ps -a --format 'table {{.Names}}\\t{{.Status}}\\t{{.Image}}'"],["03 · Управление и сеть","systemctl is-active docker 1panel-core 1panel-agent tailscaled server-settings-1panel-mcp asa-ai-mcp-oauth-gateway; tailscale status --self"],["04 · Каталоги конфигурации","ls -lh /srv/asa-ai/config; sudo -n ls -l /opt/1panel/docker/compose"],["05 · Текущие AI Compose YAML","for p in asa-llama asa-comfyui; do f=\"/opt/1panel/docker/compose/$p/docker-compose.yml\"; if sudo -n test -f \"$f\"; then printf '\\n=== %s ===\\n' \"$p\"; sudo -n cat \"$f\"; else printf '%s: native App Store migration may have changed the path\\n' \"$p\"; fi; done"]]}''')
def need(ok,msg):
    if not ok: raise RuntimeError(msg)
def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply",action="store_true")
    args=parser.parse_args()
    need(socket.gethostname()=="asa-ai-server" and os.geteuid()==0,"wrong host")
    spec=importlib.util.spec_from_file_location("panel","/srv/asa-ai/config/ai-server-1panel-compose.py")
    m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m); p=m.Panel()
    groups={x["name"]:x for x in (p.post("/core/groups/search",{"type":"command"}) or [])}
    commands={x["name"]:x for x in (p.post("/core/commands/list",{"type":"command"}) or [])}
    for group,items in GROUPS.items():
        g=groups.get(group)
        if g is None:
            print("GROUP_CREATE",group)
            if args.apply:
                p.post("/core/groups",{"id":0,"name":group,"type":"command"})
                rows=[x for x in (p.post("/core/groups/search",{"type":"command"}) or []) if x["name"]==group]
                need(len(rows)==1,"group not unique");g=rows[0]
        for name,cmd in items:
            full=group.split(" · ")[1].split(" ")[0]+" / "+name
            old=commands.get(full)
            if old:
                need(old["command"]==cmd and g and old["groupID"]==g["id"],"existing command differs: "+full)
                continue
            print("COMMAND_CREATE",full)
            if args.apply:
                p.post("/core/commands",{"id":0,"type":"command","groupID":g["id"],"name":full,"command":cmd})
    if args.apply:
        tree=p.post("/core/commands/tree",{"type":"command"}) or []
        got={x["label"]:len(x.get("children") or []) for x in tree if x["label"] in GROUPS}
        need(got=={k:len(v) for k,v in GROUPS.items()},"native tree readback mismatch")
        print("NATIVE_QUICK_COMMANDS_PASS",json.dumps(got,ensure_ascii=False))
if __name__=="__main__":main()
