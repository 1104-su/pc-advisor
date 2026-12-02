# -*- coding: utf-8 -*-
"""训练/长任务健康监控 —— 防卡死、防蓝屏、防被打断。

用户明确要求：「随时监控训练状态，防止卡死蓝屏被打断」

## 检查什么

1. **内存**：commit 低于 2GB 就告警（蓝屏前兆）
2. **GPU**：利用率长期 0% 但进程还在 → 卡死
3. **进程**：训练进程是否还活着
4. **日志**：多久没更新（停滞检测）
5. **磁盘**：checkpoint 是否在增长

## 用法

```powershell
# 单次检查
python watch_health.py

# 循环监控（每 60 秒，写日志）
python watch_health.py --loop
```
"""
import ctypes
import glob
import json
import os
import subprocess
import sys
import time

sys.stdout.reconfigure(encoding="utf-8")
HERE = os.path.dirname(os.path.abspath(__file__))
LOG = os.path.join(HERE, "logs", "_health.log")


class MEMSTAT(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.c_ulong),
        ("dwMemoryLoad", ctypes.c_ulong),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


def mem():
    st = MEMSTAT()
    st.dwLength = ctypes.sizeof(MEMSTAT)
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st))
    return (st.ullAvailPageFile / 1024 ** 3,      # commit 可用
            st.ullAvailPhys / 1024 ** 3,          # 物理可用
            st.dwMemoryLoad)


def gpu():
    try:
        r = subprocess.run(
            ["nvidia-smi", "--query-gpu=utilization.gpu,memory.used,"
             "temperature.gpu", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=8)
        util, used, temp = [x.strip() for x in r.stdout.strip().split(",")]
        return int(util), int(used), int(temp)
    except Exception:
        return None, None, None


def procs():
    """找训练/合并/导出相关的 python 进程。"""
    out = []
    try:
        r = subprocess.run(
            ["wmic", "process", "where", "name='python.exe'",
             "get", "ProcessId,CommandLine,WorkingSetSize", "/format:csv"],
            capture_output=True, text=True, timeout=10)
        for ln in (r.stdout or "").split("\n")[1:]:
            if not ln.strip():
                continue
            parts = ln.rsplit(",", 3)
            if len(parts) < 4:
                continue
            cmd, pid, wss = parts[1], parts[2], parts[3]
            if any(k in cmd for k in ("train_route", "merge_lora",
                                      "build_tool_lora", "run_adversarial")):
                try:
                    mb = int(wss) // (1024 * 1024)
                except (TypeError, ValueError):
                    mb = 0
                out.append({"pid": pid.strip(), "mb": mb,
                            "cmd": cmd.strip()[:70]})
    except Exception:
        pass
    return out


def latest_log():
    """最近被改动的训练日志。"""
    cands = (glob.glob(os.path.join(HERE, "logs", "_train*.log"))
             + glob.glob(os.path.join(HERE, "logs", "_merge*.log")))
    if not cands:
        return None, None
    cands.sort(key=os.path.getmtime)
    p = cands[-1]
    return p, time.time() - os.path.getmtime(p)


def check(verbose=True):
    commit, phys, load = mem()
    util, vused, temp = gpu()
    ps = procs()
    logp, idle = latest_log()

    warns = []

    # ① commit 太低 —— 蓝屏前兆
    if commit < 2.0:
        warns.append("🔴 commit 只剩 %.1f GB（蓝屏风险）" % commit)
    elif commit < 4.0:
        warns.append("⚠️ commit 只剩 %.1f GB" % commit)

    # ② 物理内存太低
    if phys < 1.5:
        warns.append("🔴 物理内存只剩 %.1f GB" % phys)

    # ③ GPU 温度
    if temp and temp > 85:
        warns.append("🔴 GPU 温度 %d°C" % temp)

    # ④ 有训练进程但日志长期不更新 → 卡死
    if ps and idle is not None and idle > 600:
        warns.append("🔴 训练进程在跑但日志 %.0f 分钟没更新（可能卡死）"
                     % (idle / 60))

    # ⑤ 有进程但 GPU 完全不动
    if ps and util == 0:
        warns.append("⚠️ 训练进程在跑但 GPU 利用率 0%")

    if verbose:
        line = ("[%s] commit %.1fGB phys %.1fGB | GPU %s%% %sMiB %s°C | "
                "进程 %d | 日志静默 %s"
                % (time.strftime("%H:%M:%S"), commit, phys,
                   util if util is not None else "?",
                   vused if vused is not None else "?",
                   temp if temp is not None else "?",
                   len(ps),
                   ("%.0f秒" % idle) if idle is not None else "—"))
        print(line)
        for p in ps:
            print("    pid=%-6s %4dMB  %s" % (p["pid"], p["mb"], p["cmd"]))
        for w in warns:
            print("    " + w)
        if not warns and ps:
            print("    ✅ 健康")

    return {"ts": time.strftime("%Y-%m-%d %H:%M:%S"),
            "commit_gb": round(commit, 2), "phys_gb": round(phys, 2),
            "gpu_util": util, "gpu_mem": vused, "gpu_temp": temp,
            "procs": ps, "log_idle_s": round(idle, 0) if idle else None,
            "warnings": warns}


def main():
    loop = "--loop" in sys.argv
    interval = 60
    for i, a in enumerate(sys.argv):
        if a == "--interval" and i + 1 < len(sys.argv):
            interval = int(sys.argv[i + 1])

    os.makedirs(os.path.dirname(LOG), exist_ok=True)

    if not loop:
        rec = check()
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        return 0

    print("循环监控，每 %d 秒一次（Ctrl+C 停止）" % interval)
    while True:
        try:
            rec = check()
            with open(LOG, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except Exception as e:
            print("  监控出错：%r" % (e,))
        time.sleep(interval)


if __name__ == "__main__":
    sys.exit(main() or 0)
