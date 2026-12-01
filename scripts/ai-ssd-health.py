#!/usr/bin/env python3
"""Read-only NVMe health sampling. Small local baseline; 1Panel retains bounded logs.
Thresholds are operator warnings, not manufacturer failure thresholds.
"""
import json, os, socket, subprocess, time, sys, tempfile
from pathlib import Path
if socket.gethostname() != "asa-ai-server" or os.geteuid()!=0:
    raise SystemExit("wrong host/user")
device="/dev/nvme0"
p=subprocess.run(["/usr/sbin/smartctl","-j","-a",device],capture_output=True,text=True,timeout=20)
d=json.loads(p.stdout)
assert d.get("model_name","").strip()=="KBG40ZNV512G KIOXIA","unexpected SSD"
x=d["nvme_smart_health_information_log"]
now=time.time()
written=x["data_units_written"]*512000
state=Path("/var/lib/asa-ai-host-baseline/ssd-health.json")
warnings=[]
if p.returncode or not d.get("smart_status",{}).get("passed"): warnings.append("SMART_STATUS")
if x.get("critical_warning",0):warnings.append("CRITICAL_WARNING")
if x["available_spare"]<=x["available_spare_threshold"]:warnings.append("SPARE_LOW")
if x["percentage_used"]>=80:warnings.append("WEAR_GE_80_PERCENT")
if x["temperature"]>=70:warnings.append("TEMP_GE_70C")
if x["media_errors"]>0:warnings.append("MEDIA_ERRORS")
rate=None;delta=None
if state.exists():
    prev=json.loads(state.read_text())
    dt=now-prev["timestamp"]
    if prev["model"]==d["model_name"] and dt>=900 and written>=prev["bytes_written"]:
        delta=round((written-prev["bytes_written"])/1e9,3)
        rate=round(delta/(dt/3600),3)
        if rate>=10:warnings.append("WRITE_RATE_GE_10_GB_H_CHECK_WORKLOAD")
        if x["unsafe_shutdowns"]>prev.get("unsafe_shutdowns",x["unsafe_shutdowns"]):warnings.append("NEW_UNSAFE_SHUTDOWN")
        if x["num_err_log_entries"]>prev.get("error_log_entries",x["num_err_log_entries"]):warnings.append("NEW_ERROR_LOG_ENTRY")
out={"timestamp":now,"model":d["model_name"],"bytes_written":written,"total_tb_written":round(written/1e12,4),
"temperature_c":x["temperature"],"wear_percent":x["percentage_used"],"spare_percent":x["available_spare"],
"media_errors":x["media_errors"],"unsafe_shutdowns":x["unsafe_shutdowns"],"error_log_entries":x["num_err_log_entries"],
"delta_gb":delta,"write_gb_per_hour":rate,"warnings":warnings}
# Keep sample baseline if an operator checks again too soon.
if not state.exists() or delta is not None or (state.exists() and now-json.loads(state.read_text())["timestamp"]>=900):
    os.umask(0o077)
    state.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    fd,tmp=tempfile.mkstemp(prefix=".ssd-health-",dir=state.parent)
    with os.fdopen(fd,"w") as f:json.dump(out,f);f.write("\n")
    os.replace(tmp,state)
print(json.dumps(out,ensure_ascii=False,indent=2))
sys.exit(1 if warnings else 0)
