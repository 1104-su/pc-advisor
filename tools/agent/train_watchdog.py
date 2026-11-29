# -*- coding: utf-8 -*-
"""train_watchdog.py —— 训练卡死告警（独立模块，不改训练脚本结构）

## 事故（2026-11-29，v10 训练）

跑到 564/722 步卡死：
    单步耗时 11 秒 → 8590 秒（780 倍）
    日志停滞 477 分钟
    GPU 显示 60% 利用率（误导 —— 在等磁盘 I/O，不是在算）

根因：物理内存仅剩 1.9GB，系统疯狂换页。
**代价：8 小时才发现。**

## 为什么单独成模块

我第一次把 callback 类直接插进 train_route_lora.py 的 main() 里，
结果破坏了整个函数的缩进（类定义 4 空格 + main 内 6 空格），
`return 0` 变成 'outside function'。

单独成文件后，train_route_lora.py 只需加一行 import + 一个参数，
风险最小。

## 用���

    from train_watchdog import StallWatchdog
    trainer = Trainer(..., callbacks=[StallWatchdog()])

## 告警内容

  ① 单步耗时 > 60 秒（正常 11 秒）→ 打印告警 + 当前内存
  ② 物理内存 < 2GB → 提前预警（不用等卡死）
  ③ 连续 3 步异常 → 明确建议中断 + 给出 --resume 命令

只告警，不自动中断 —— 自动杀可能丢进度，且有时只是临时换页
（比如 checkpoint 保存那一刻）。
"""
import time


def _phys_gb():
    """物理内存可用量（GB）。取不到返回 -1。"""
    try:
        import ctypes

        class _MS(ctypes.Structure):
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

        m = _MS()
        m.dwLength = ctypes.sizeof(_MS)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
        return m.ullAvailPhys / (1024 ** 3)
    except Exception:
        return -1.0


try:
    from transformers import TrainerCallback as _TCB
except Exception:                       # 没装 transformers 时不崩
    class _TCB:                         # type: ignore
        pass


class StallWatchdog(_TCB):
    """单步耗时 / 内存异常告警。只提醒，不自动杀训练。"""

    def __init__(self, slow_sec=60.0, phys_floor_gb=2.0, streak_alert=3):
        try:
            super().__init__()
        except Exception:
            pass
        self.slow_sec = slow_sec
        self.phys_floor_gb = phys_floor_gb
        self.streak_alert = streak_alert
        self.prev_t = None
        self.slow_streak = 0
        self.warned_mem = False
        self.max_gap = 0.0

    def on_step_end(self, args_, state, control, **kw):
        now = time.time()
        phys = _phys_gb()

        if self.prev_t is not None:
            dt = now - self.prev_t
            self.max_gap = max(self.max_gap, dt)
            if dt > self.slow_sec:
                self.slow_streak += 1
                print()
                print("  ⚠️ **单步耗时异常：%.1f 秒**"
                      "（正常约 11 秒，第 %d 步）"
                      % (dt, state.global_step), flush=True)
                if phys >= 0:
                    print("     物理内存剩余 %.1f GB" % phys, flush=True)
                if phys >= 0 and phys < self.phys_floor_gb:
                    print("     🔴 内存见底 —— 系统在换页，继续跑会极慢",
                          flush=True)
                    print("     建议：Ctrl+C 中断，关掉浏览器/微信/Office "
                          "后 --resume 续训", flush=True)
                if self.slow_streak >= self.streak_alert:
                    print("     🔴 连续 %d 步异常，强烈建议中断后 --resume"
                          % self.slow_streak, flush=True)
                    print("       python train_route_lora.py --epochs %s "
                          "--out %s --resume"
                          % (args_.num_train_epochs, args_.output_dir),
                          flush=True)
            else:
                self.slow_streak = 0

        # 内存预警（不等卡死就先提醒）
        if phys >= 0 and phys < self.phys_floor_gb and not self.warned_mem:
            self.warned_mem = True
            print()
            print("  ⚠️ 物理内存剩余 %.1f GB（低于 %.1fGB）—— "
                  "建议现在关掉不需要的程序"
                  % (phys, self.phys_floor_gb), flush=True)
        elif phys >= 0 and phys > self.phys_floor_gb * 1.5:
            self.warned_mem = False

        self.prev_t = now

    def on_train_end(self, args_, state, control, **kw):
        print()
        print("  训练 watchdog 统计：最大单步耗时 %.1f 秒" % self.max_gap)
        if self.max_gap > self.slow_sec:
            print("  （有异常慢步，若结果正常可忽略）")


if __name__ == "__main__":
    # 自测：模拟卡死
    class _S:
        global_step = 10

    class _A:
        num_train_epochs = 3
        output_dir = "lora_out_test"

    w = StallWatchdog(slow_sec=0.5)
    w.prev_t = time.time() - 5      # 假装上一步是 5 秒前
    print("物理内存: %.1f GB" % _phys_gb())
    print("模拟一个慢步：")
    w.on_step_end(_A(), _S(), None)
    print()
    print("✓ 自测完成")
