# -*- coding: utf-8 -*-
"""test_pure.py —— 纯模型版（agent_pure.py）回归测试。

为什么单独建这个文件：
    2026-12-01 接手时全库搜索 `import agent_pure` 只命中 server.py 自己。
    交接文档里那 12 个"全绿"的测试全部针对 rule 版（agent.py）写的，
    主线 agent_pure.py 一直在裸奔。任何一处 extract/gather 改动都没人拦。

覆盖的都是**数据层**（纯函数，不调模型），秒级跑完，可以每次改完就跑。
不测模型的措辞——那归 check_pure_quality.py 和 run_eval.py。
"""
import io
import os
import sys

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, r"E:\电脑涨价分析\tools\agent")
os.chdir(r"E:\电脑涨价分析\tools\agent")

import agent_pure as AP

AP.build_index()

OK = 0
BAD = []


def ck(name, cond, detail=""):
    global OK
    if cond:
        OK += 1
    else:
        BAD.append("%s  %s" % (name, detail))
        print("  ✗ %s  %s" % (name, detail))


def cl_of(q, known=None):
    cl = AP.extract(q, known or {})
    cl["_text"] = q
    return cl


print("=" * 80)
print("一、extract：这轮说了什么")
print("=" * 80)

# 预算
ck("预算 9000", cl_of("预算9000元")["budget"] == 9000)
ck("预算 1万", cl_of("一万以内")["budget"] == 10000)
ck("预算 7k5 不误读", cl_of("预算7000")["budget"] == 7000)
# RTX5060 的 5060 不能被当成预算
ck("RTX5060 不当预算", cl_of("RTX5060的机器有几台")["budget"] is None,
   "budget=%s" % cl_of("RTX5060的机器有几台")["budget"])

# 品类：2026-12-01 新加，原来看不出「笔记本」
ck("「笔记本」= laptop", cl_of("笔记本")["cat"] == "laptop",
   "cat=%s" % cl_of("笔记本")["cat"])
ck("台式机 = desktop", cl_of("台式机")["cat"] == "desktop")
ck("游戏本用途 = gaming", cl_of("打游戏")["cat"] == "gaming")
ck("轻薄本用途 = thin", cl_of("要能带着走")["cat"] == "thin")
ck("「笔记本+显卡」品类是 laptop",
   cl_of("列举出笔记本配置里，所有的显卡配置有哪些")["cat"] == "laptop")

# 品牌 / 配件
ck("品牌 联想", cl_of("查看全部的联想电脑")["brand"] == "联想")
ck("配件 gpu", cl_of("列出所有显卡")["part"] == "gpu")
ck("配件 cpu", cl_of("有哪些cpu")["part"] == "cpu")

# 排除
ck("不要amd", "amd" in cl_of("不要amd")["exclude"])
ck("不要联想", "联想" in cl_of("不要联想")["exclude"])

# 清单意图：2026-12-01 加了「详细数据」
ck("「详细数据」算要清单", cl_of("我要看他们的详细数据")["want_list"],
   "want_list=%s" % cl_of("我要看他们的详细数据")["want_list"])
ck("「所有」算要清单", cl_of("列出所有显卡")["want_list"])
ck("推荐语气不算清单", not cl_of("推荐一台打游戏的")["want_list"])

print()
print("=" * 80)
print("二、多轮继承：指代能接上，但没说过的条件不能塞")
print("=" * 80)

# 该继承：有指代词 → 接上一轮
ck("「他们的」继承 brand",
   cl_of("我要看他们的详细数据", {"brand": "联想"})["brand"] == "联想")
ck("「他们的」继承 part",
   cl_of("我要看他们的详细数据", {"part": "gpu"})["part"] == "gpu")
ck("继承来的配件要打标记",
   cl_of("我要看他们的详细数据", {"part": "gpu"}).get("_partInh") is True)

# 不该继承：新一轮需求，不能把上一轮品牌硬塞进去
ck("「推荐一台打游戏的」不继承 brand",
   cl_of("推荐一台打游戏的", {"brand": "联想"})["brand"] is None,
   "brand=%s" % cl_of("推荐一台打游戏的", {"brand": "联想"})["brand"])
ck("无指代词不继承 part",
   cl_of("推荐一台打游戏的", {"part": "gpu"}).get("_partInh") is None)

print()
print("=" * 80)
print("三、gather：数据层查得对，且不互相抢分支")
print("=" * 80)

# 联想清单
cl = cl_of("查看全部的联想电脑，详细数据也列出来")
blocks, pure_list, rows = AP.gather(cl)
ck("联想 → 有数据块", len(blocks) > 3, "blocks=%d" % len(blocks))
ck("联想 → 纯清单直出", pure_list is True)
ck("联想 → 表头是「联想」", "联想" in blocks[0], blocks[0][:40])

# 「他们的详细数据」接着联想：不能退回库概况
cl = cl_of("我要看他们的详细数据", {"brand": "联想"})
blocks, _, _ = AP.gather(cl)
ck("联想+他们的 → 仍是联想数据", "联想" in blocks[0], blocks[0][:50])
ck("联想+他们的 → 不是库概况", "库概况" not in blocks[0])

# 显卡分布不能被泛称品类抢走（2026-12-01 实测回归）
cl = cl_of("列举出笔记本配置里，所有的显卡配置有哪些")
blocks, _, _ = AP.gather(cl)
ck("笔记本+显卡 → 给分布", "分布" in blocks[0], blocks[0][:50])

# 继承配件 + 详细数据 → 落到机型行
cl = cl_of("我要看他们的详细数据", {"part": "gpu", "cat": "laptop"})
blocks, _, _ = AP.gather(cl)
ck("继承gpu+详细数据 → 有机型数据", len(blocks) > 3, "blocks=%d" % len(blocks))
ck("继承gpu+详细数据 → 不是库概况", "库概况" not in blocks[0], blocks[0][:50])

# 配件清单直出
cl = cl_of("我要库内所有显卡的链接")
blocks, pure_list, rows = AP.gather(cl)
ck("显卡链接 → 直出", pure_list is True)
ck("显卡链接 → 38 个左右", 30 <= len(rows) <= 50, "rows=%d" % len(rows))

# 每个机型都得有链接（用户最恨点不了）
cl = cl_of("列出库里所有联想品牌的电脑，附带链接")
blocks, pure_list, rows = AP.gather(cl)
ck("联想链接清单 → 每行都带链接",
   all("http" in r for r in rows), "%d/%d" % (sum(1 for r in rows if "http" in r), len(rows)))

print()
print("=" * 80)
print("四、槽位回写：下一轮还能接着聊")
print("=" * 80)

# 用纯清单分支验证（不调模型，秒回）
r = AP.answer("查看全部的联想电脑，详细数据也列出来")
nk = r.get("known") or {}
ck("清单分支回写 brand", nk.get("brand") == "联想", "known=%s" % nk)

# 截断残链必须剪掉（生成上限会正好卡在 URL 中间）
_t = "推荐 [小新 Air 14](https://item.jd.com/100389788454.html) 好"
ck("完整链接不动", AP._clean_urls(_t) == _t)
ck("残链被剪掉", AP._clean_urls("清单 [名字](https://item.jd.com/100")
   == "清单")
ck("裸残链被剪掉", AP._clean_urls("清单 https://item.jd.com/100") == "清单")

print()
print("=" * 80)
if BAD:
    print("失败 %d 项 / 通过 %d 项" % (len(BAD), OK))
    for b in BAD:
        print("  ✗ %s" % b)
    sys.exit(1)
print("全部通过：%d 项" % OK)
