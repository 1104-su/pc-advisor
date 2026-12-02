# -*- coding: utf-8 -*-
"""网络恢复后自动推送。

GitHub 在国内经常连不上（不是配置问题，是网络）。手动重试很烦，
这个脚本每 60 秒试一次，成功就退出。

用法：
    E:\\ai2026\\Scripts\\python.exe push_when_online.py
    （Ctrl+C 停止）
"""
import subprocess
import sys
import time

REPO = r"E:\电脑涨价分析"
MAX_TRIES = 120          # 60 秒 × 120 = 2 小时


def try_push():
    r = subprocess.run(["git", "push", "origin", "main"],
                       cwd=REPO, capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    return r.returncode == 0, (r.stdout or "") + (r.stderr or "")


if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

print("开始等待网络（每 60 秒试一次，最多 2 小时）")
print("仓库: %s" % REPO)
print()

for i in range(1, MAX_TRIES + 1):
    ok, out = try_push()
    ts = time.strftime("%H:%M:%S")
    if ok:
        print("[%s] ✅ 推送成功（第 %d 次）" % (ts, i))
        print(out.strip()[-300:])
        sys.exit(0)
    # 只在失败原因变化时打印，避免刷屏
    brief = "连不上" if "Could not connect" in out else out.strip()[:80]
    print("[%s] 第 %d 次失败：%s" % (ts, i, brief))
    time.sleep(60)

print("超过最大重试次数，放弃。请手动 git push。")
sys.exit(1)
