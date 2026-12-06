# -*- coding: utf-8 -*-
"""图谱问答评测：检索指标（三组扰动）+ 幻觉率双模式对照。

用法:
    python scripts/eval_graph.py build      # 构造测试集（规范 / 缺症状 / 加干扰）
    python scripts/eval_graph.py retrieve   # Recall@3 / MRR@10，三组对比
    python scripts/eval_graph.py halluc 15  # 双模式对照，统计图谱外实体提及率
    python scripts/eval_graph.py report     # 汇总成一张表

测试集构造规则（可复现，种子 20261206）：
- 规范组：每个疾病取图谱中 3 个症状
- 缺症状组：同上但去掉 1 个（只给 2 个），测部分信息下的召回
- 加干扰组：3 个症状外加 1 个图谱内高频泛症状，测排序稳定性
gold 均为原疾病，不做人工挑选。
"""
import csv
import json
import os
import random
import re
import sys
import io
import urllib.request

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load_env(path):
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_env(os.path.join(ROOT, ".env"))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

BASE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"
MODEL = os.getenv("QWEN_MODEL_NAME", "qwen-plus")

SETS = {
    "base": os.path.join(ROOT, "data_src", "eval_set.csv"),
    "missing": os.path.join(ROOT, "data_src", "eval_missing.csv"),
    "noisy": os.path.join(ROOT, "data_src", "eval_noisy.csv"),
    "single": os.path.join(ROOT, "data_src", "eval_single.csv"),
}
RESULT = os.path.join(ROOT, "data_src", "eval_result.json")
TABLE = os.path.join(ROOT, "data_src", "eval_table.md")


def read_graph():
    with open(os.path.join(ROOT, "data", "disease_entities.csv"), encoding="utf-8-sig") as f:
        ents = list(csv.DictReader(f))
    with open(os.path.join(ROOT, "data", "disease_relations.csv"), encoding="utf-8-sig") as f:
        rels = list(csv.DictReader(f))
    return ents, rels


def build(limit: int = 80):
    _, rels = read_graph()
    sym_of = {}
    for r in rels:
        if r["rel_type"] == "HAS_SYMPTOM":
            sym_of.setdefault(r["from_name"], []).append(r["to_name"])

    diseases = sorted(n for n, s in sym_of.items() if len(s) >= 3)
    if len(diseases) > limit:
        step = len(diseases) / limit
        diseases = [diseases[int(i * step)] for i in range(limit)]

    rnd = random.Random(20261206)
    base, missing, noisy, single = [], [], [], []
    freq = sorted({s for v in sym_of.values() for s in v},
                  key=lambda s: -sum(1 for v in sym_of.values() if s in v))
    for d in diseases:
        picked = rnd.sample(sorted(sym_of[d]), 3)
        base.append({"question": "最近出现%s，可能是什么病？" % "、".join(picked),
                     "gold": d, "symptoms": "|".join(picked)})
        m = picked[:2]
        missing.append({"question": "我最近老是%s，可能是什么病？" % "、".join(m),
                        "gold": d, "symptoms": "|".join(m)})
        distractor = next((s for s in freq[:40] if s not in picked), "乏力")
        n4 = picked + [distractor]
        noisy.append({"question": "最近出现%s，可能是什么病？" % "、".join(n4),
                      "gold": d, "symptoms": "|".join(n4)})
        single.append({"question": "我最近总是%s，可能是什么病？" % picked[0],
                       "gold": d, "symptoms": picked[0]})

    for key, rows in (("base", base), ("missing", missing), ("noisy", noisy), ("single", single)):
        with open(SETS[key], "w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=["question", "gold", "symptoms"])
            w.writeheader()
            w.writerows(rows)
        print("%s: %d 条 -> %s" % (key, len(rows), SETS[key]))
    print("示例:", base[0]["question"], "| gold:", base[0]["gold"])


def retrieve(k: int = 10):
    from neo4j_tools.retriever import graph_retrieve

    def run_one(rows):
        rec3, mrr, miss = 0, 0.0, []
        for r in rows:
            syms = r["symptoms"].split("|")
            res = graph_retrieve({"entities": {"symptom": syms}, "raw": r["question"]})
            cands = [c["name"] for c in (res.get("candidates") or [])][:k]
            rank = cands.index(r["gold"]) + 1 if r["gold"] in cands else 0
            if rank and rank <= 3:
                rec3 += 1
            if rank:
                mrr += 1.0 / rank
            else:
                miss.append(r["gold"])
        n = len(rows)
        return {"n": n, "recall_at_3": round(rec3 / n, 4),
                "mrr_at_10": round(mrr / n, 4), "missed_count": len(miss),
                "missed": miss[:10]}

    out = {}
    for key in ("base", "missing", "noisy", "single"):
        if not os.path.exists(SETS[key]):
            continue
        with open(SETS[key], encoding="utf-8-sig") as f:
            rows = list(csv.DictReader(f))
        r = run_one(rows)
        out[key] = r
        print("[%s] n=%d Recall@3=%.1f%% MRR@10=%.3f 未命中 %d"
              % (key, r["n"], r["recall_at_3"] * 100, r["mrr_at_10"], r["missed_count"]))
    _merge(out)


def llm(messages, temperature=0.3, max_tokens=500):
    body = json.dumps({"model": MODEL, "messages": messages,
                       "temperature": temperature, "max_tokens": max_tokens}).encode("utf-8")
    req = urllib.request.Request(
        BASE_URL.rstrip("/") + "/chat/completions", data=body,
        headers={"Content-Type": "application/json",
                 "Authorization": "Bearer " + (os.getenv("DASHSCOPE_API_KEY") or "")},
        method="POST")
    with urllib.request.urlopen(req, timeout=120) as resp:
        return json.loads(resp.read().decode())["choices"][0]["message"]["content"]


def _whitelist():
    ents, _ = read_graph()
    names = set()
    for e in ents:
        if e["label"] in ("Disease", "Symptom", "Solution"):
            names.add(e["name"])
            for a in (e.get("alias1"), e.get("alias2")):
                if a:
                    names.add(a)
    return names


def halluc(sample: int = 15):
    """A 组：纯大模型自由回答；B 组：给图谱疾病清单约束后回答。
    用模型抽取回答中的医学实体，统计不在图谱白名单里的比例（图谱外实体提及率）。
    """
    with open(SETS["base"], encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    if len(rows) > sample:
        step = len(rows) / sample
        rows = [rows[int(i * step)] for i in range(sample)]

    ents, _ = read_graph()
    white = _whitelist()
    diseases = [e["name"] for e in ents if e["label"] == "Disease"]
    brief = "、".join(diseases)

    def extract(text):
        prompt = ("从下面回答里抽取出现的疾病名、药品名、症状名，只输出 JSON 数组，不要解释：\n"
                  + text[:1200])
        try:
            raw = llm([{"role": "user", "content": prompt}], temperature=0, max_tokens=300)
            m = re.search(r"\[[\s\S]*\]", raw)
            items = json.loads(m.group(0)) if m else []
        except Exception:
            items = []
        return [str(x).strip() for x in items if isinstance(x, str) and 1 < len(str(x)) < 20]

    stats = {"A": [0, 0], "B": [0, 0], "samples": []}
    for r in rows:
        for group in ("A", "B"):
            if group == "A":
                sys_p = "你是医学科普助手，根据常见医学知识回答，给出可能疾病、建议用药与检查，300 字以内。"
            else:
                sys_p = ("你是医学科普助手。只能依据下面疾病清单回答，不得引入清单外的疾病或药品。"
                         "清单：" + brief + "。300 字以内。")
            try:
                ans = llm([{"role": "system", "content": sys_p},
                           {"role": "user", "content": r["question"]}],
                          temperature=0.3, max_tokens=600)
            except Exception as exc:
                print("  调用失败:", exc)
                continue
            found = extract(ans)
            off = [e for e in found if e not in white]
            stats[group][0] += len(found)
            stats[group][1] += len(off)
            if len(stats["samples"]) < 6:
                stats["samples"].append({"group": group, "q": r["question"],
                                         "answer": ans[:200], "off": off[:5]})
            print("  %s %s: 实体 %d / 越界 %d" % (group, r["gold"][:10], len(found), len(off)))

    out = {"n_questions": len(rows), "samples": stats["samples"]}
    for g in ("A", "B"):
        total, off = stats[g]
        out[g] = {"entities": total, "off_graph": off,
                  "rate": round(off / total, 4) if total else None}
    _merge({"hallucination": out})
    for g in ("A", "B"):
        d = out[g]
        if d["rate"] is not None:
            print("%s 组：%d/%d = %.1f%%" % (g, d["off_graph"], d["entities"], d["rate"] * 100))


def _merge(data):
    cur = {}
    if os.path.exists(RESULT):
        cur = json.load(open(RESULT, encoding="utf-8"))
    cur.update(data)
    json.dump(cur, open(RESULT, "w", encoding="utf-8"), ensure_ascii=False, indent=1)


def report():
    if not os.path.exists(RESULT):
        print("还没有评测结果")
        return
    cur = json.load(open(RESULT, encoding="utf-8"))
    names = {"base": "规范症状（3 个）", "missing": "缺症状（2 个）",
             "noisy": "加干扰症状（4 个）", "single": "单症状（1 个）"}
    lines = ["| 测试组 | 样本数 | Recall@3 | MRR@10 | 未命中 |", "|---|---|---|---|---|"]
    for key in ("base", "missing", "noisy", "single"):
        r = cur.get(key)
        if not r:
            continue
        lines.append("| %s | %d | %.1f%% | %.3f | %d |"
                     % (names[key], r["n"], r["recall_at_3"] * 100, r["mrr_at_10"],
                        r["missed_count"]))
    h = cur.get("hallucination") or {}
    if h:
        for g, label in (("A", "纯大模型自由回答"), ("B", "图谱清单约束")):
            d = h.get(g) or {}
            if d.get("rate") is not None:
                lines.append("| 图谱外实体提及率｜%s | %d 问 | %.1f%%（%d/%d） | - | - |"
                             % (label, h.get("n_questions", 0), d["rate"] * 100,
                                d["off_graph"], d["entities"]))
    table = "\n".join(lines)
    print(table)
    open(TABLE, "w", encoding="utf-8").write(table + "\n")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "report"
    if cmd == "build":
        build(int(sys.argv[2]) if len(sys.argv) > 2 else 80)
    elif cmd == "retrieve":
        retrieve()
    elif cmd == "halluc":
        halluc(int(sys.argv[2]) if len(sys.argv) > 2 else 15)
    else:
        report()
