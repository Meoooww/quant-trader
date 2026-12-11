"""Install/start, inspect, or unload this user's OKX demo LaunchAgent."""
import argparse
from datetime import datetime
from http.client import HTTPConnection, HTTPException
import json
import os
from pathlib import Path
import plistlib
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from quant_trader.runtime_paths import PATHS, ROOT

RUN = PATHS.basis_watch
LOG_DIR = PATHS.logs
LABEL = "local.quant-trader.okx-demo-watch"
DOMAIN = f"gui/{os.getuid()}"
PLIST = Path.home() / "Library/LaunchAgents" / (LABEL + ".plist")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("start","stop","status","plan","resume"))
    parser.add_argument("--days", type=float, default=7)
    parser.add_argument("--contract", default="BTC-USD_UM-261225")
    args = parser.parse_args()
    if args.action=="status":
        path=RUN/"status.json"
        if path.exists():
            state=json.loads(path.read_text())
            state.pop("uid",None)
            for k in ("until","heartbeat","last_success"):
                if k in state:
                    state[k]=datetime.fromtimestamp(state[k]).astimezone().isoformat(timespec="seconds")
            print(json.dumps(state,indent=2,ensure_ascii=False))
        result=subprocess.run(["launchctl","print",f"{DOMAIN}/{LABEL}"],capture_output=True,text=True)
        print("launchd:",next((line.strip() for line in result.stdout.splitlines() if "state =" in line),"未加载"))
        conn = HTTPConnection("127.0.0.1", 18765, timeout=2)
        try:
            conn.request("GET", "/")
            response = conn.getresponse()
            ok = response.status == 200 and "BTC 期现套利".encode() in response.read(65536)
            print("期现看板：", "可访问" if ok else f"页面异常 (HTTP {response.status})")
        except (OSError, HTTPException) as exc:
            print(f"期现看板：无法访问 ({exc})")
        finally:
            conn.close()
        return
    if args.action=="resume":
        old = json.loads((RUN/"status.json").read_text())
        if old.get("mode") != "paused" or not old.get("pause") or old["until"] <= time.time():
            sys.exit("仅支持恢复本轮仍在有效期内的已暂停策略")
        request = RUN/"resume.json"
        request.write_text(json.dumps({k:old[k] for k in ("uid","trade","until","pause")}))
        subprocess.run(["launchctl","kickstart","-k",f"{DOMAIN}/{LABEL}"],check=True)
        return
    if args.action=="stop":
        subprocess.run(["launchctl","bootout",f"{DOMAIN}/{LABEL}"],check=False)
        PLIST.unlink(missing_ok=True)
        return
    if not 0 < args.days <= 60:
        parser.error("--days 需大于零且不超过 60")
    RUN.mkdir(exist_ok=True,parents=True)
    LOG_DIR.mkdir(exist_ok=True, parents=True)
    until=int(time.time()+args.days*86400)
    spec=dict(Label=LABEL,ProgramArguments=["/usr/bin/caffeinate","-i",str(ROOT.parent/".venv/bin/python"),
              "-m","quant_trader.execution.basis_watch","--until",str(until),"--contract",args.contract],
              EnvironmentVariables={"PYTHONPATH":str(ROOT/"src"),"HTTPS_PROXY":"http://127.0.0.1:7890",
                                    "PYTHONUNBUFFERED":"1"},
              WorkingDirectory=str(ROOT),RunAtLoad=True,KeepAlive={"SuccessfulExit":False},
              ThrottleInterval=60,StandardOutPath=str(LOG_DIR/"okx-watch.stdout.log"),StandardErrorPath=str(LOG_DIR/"okx-watch.stderr.log"))
    preview=RUN/(LABEL+".plist")
    preview.write_bytes(plistlib.dumps(spec))
    if args.action=="plan":
        print(preview)
        return
    if subprocess.run(["launchctl","print",f"{DOMAIN}/{LABEL}"],capture_output=True).returncode==0:
        sys.exit("任务已加载，请查看 status")
    PLIST.parent.mkdir(parents=True,exist_ok=True)
    PLIST.write_bytes(preview.read_bytes())
    subprocess.run(["launchctl","bootstrap",DOMAIN,str(PLIST)],check=True)


if __name__=="__main__":
    main()
