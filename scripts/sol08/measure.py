"""Reuse SOL-03 Linux process-tree RSS probe for the generic renderer."""
import json
import subprocess
import sys
import time
from pathlib import Path
from scripts.sol03.measure import descendants_rss

out=Path(sys.argv[1])
start=time.monotonic()
p=subprocess.Popen(["node","scripts/sol08/render.mjs",str(out)])
peak=0;samples=0
while p.poll() is None:
    peak=max(peak,descendants_rss(p.pid));samples+=1
    time.sleep(.1)
(out/"render-performance.json").write_text(json.dumps({"wall_seconds":time.monotonic()-start,
    "sampled_peak_tree_rss_mib":peak/1024**2,"samples":samples,"interval_seconds":.1,
    "method":"Linux sampled RSS sum across node process tree, shared pages may be counted twice",
    "exit_code":p.returncode},indent=2)+"\n")
raise SystemExit(p.returncode)
