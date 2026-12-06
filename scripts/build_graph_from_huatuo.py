# -*- coding: utf-8 -*-
"""从 Huatuo 百科问答（Apache-2.0）构建疾病知识图谱 CSV。

流程：候选主体抽取 → 大模型结构化抽取（带缓存）→ 规则清洗归一 → 合并原有条目 → 输出 CSV。

用法:
    python scripts/build_graph_from_huatuo.py --limit 160
"""
import argparse
import collections
import csv
import io
import json
import os
import re
import sys
import time

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load_env(path):
    """不依赖 python-dotenv 的极简 .env 读取。"""
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_env(os.path.join(ROOT, ".env"))
SRC = os.path.join(ROOT, "data_src", "huatuo_test.jsonl")
CACHE = os.path.join(ROOT, "data_src", "extracted.json")
OUT_ENT = os.path.join(ROOT, "data", "disease_entities.csv")
OUT_REL = os.path.join(ROOT, "data", "disease_relations.csv")

BASE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"
MODEL = os.getenv("QWEN_MODEL_NAME", "qwen-plus")

DEPARTMENTS = [
    "内分泌科", "心内科", "呼吸内科", "消化内科", "神经内科", "肾内科", "血液科",
    "风湿免疫科", "感染科", "皮肤科", "眼科", "耳鼻喉科", "口腔科", "骨科",
    "泌尿外科", "普外科", "妇产科", "儿科", "精神心理科", "肿瘤科",
]
DEPT_ALIAS = {
    "心血管内科": "心内科", "心脏内科": "心内科", "呼吸科": "呼吸内科",
    "消化科": "消化内科", "神经科": "神经内科", "肾脏内科": "肾内科",
    "免疫科": "风湿免疫科", "传染科": "感染科", "五官科": "耳鼻喉科",
    "皮肤性病科": "皮肤科", "心理科": "精神心理科", "精神科": "精神心理科",
    "外科": "普外科", "泌尿科": "泌尿外科", "妇科": "妇产科",
}
# 同义词归一：不同写法合并到规范词，避免同一症状被建成多个节点
SYNONYM = {
    "疲乏": "乏力", "疲倦": "乏力", "全身乏力": "乏力",
    "发烧": "发热", "高热": "发热", "体温升高": "发热",
    "肚子痛": "腹痛", "腹部疼痛": "腹痛", "胃痛": "上腹痛",
    "拉肚子": "腹泻", "稀便": "腹泻",
    "恶心呕吐": "恶心", "想吐": "恶心",
    "喘": "气促", "气喘": "气促", "呼吸困难": "气促", "气短": "气促",
    "咳痰": "咳嗽", "干咳": "咳嗽",
    "睡不着": "失眠", "睡眠障碍": "失眠",
    "心慌": "心悸", "心跳快": "心悸",
    "体重减轻": "体重下降", "消瘦": "体重下降",
    "皮肤瘙痒": "瘙痒", "瘙痒感": "瘙痒",
    "尿频尿急": "尿频", "排尿次数增多": "尿频",
    "视物模糊": "视力模糊", "看不清": "视力模糊",
    "头晕目眩": "头晕", "眩晕": "头晕",
}
DROP_SYMPTOM = {"不适", "症状", "疼痛", "异常", "难受", "并发症", "其他", "全身不适", "体征"}
DROP_SOLUTION = {"用药", "药物", "治疗", "对症治疗", "药物治疗", "手术", "住院治疗", "观察"}

COLS = ["label", "name", "alias1", "alias2", "type", "severity", "department",
        "description", "steps", "cost", "frequency"]
REL_COLS = ["from_label", "from_name", "rel_type", "to_label", "to_name"]

PROMPT = """你是医学知识图谱的数据抽取器。下面是从公开医学百科问答中截取的条目。
对每一条，判断主体是否为「疾病」（是症状、药品、植物、检查指标、器械等则 is_disease=false）。
若为疾病，按严格 JSON 输出，不要任何解释：

{"items":[{"name":"规范疾病名","is_disease":true,"aliases":["别名"],"category":"疾病类别如代谢性疾病","severity":"轻|中|重","department":"科室","summary":"40字内概述","symptoms":["症状"],"solutions":[{"name":"治疗方式或药名","kind":"药物治疗|生活方式|手术|其他"}],"preventions":["预防措施"],"causes":["病因或危险因素"]}]}

要求：symptoms 3-6 个且为常见症状词（不超过 6 字）；solutions 2-4 个；preventions 1-3 个；causes 1-2 个；
department 必须从下列选一个：%s；不确定的字段留空数组。只输出 JSON。

条目：
%s""" % ("、".join(DEPARTMENTS), "%s")


def load_pairs():
    """从 jsonl 抽取 (主体, 答案文本) 对，按主体去重。"""
    pairs, seen = [], set()
    with open(SRC, encoding="utf-8") as f:
        for line in f:
            obj = json.loads(line)
            ans = (obj.get("answers") or [""])[0]
            for qa in obj.get("questions", []):
                q = qa[0].strip()
                subj = re.sub(r"^(什么是|请描述|请解释|请问|简述)", "", q)
                subj = re.sub(r"(的症状|的治疗方案|的治疗方法|的病因|的原因|的预防|的检查|"
                              r"怎么治疗|如何治疗|怎么办|是什么|有哪些|严重吗|能治好吗|"
                              r"会传染吗|的饮食|的护理|的临床表现|的诊断).*$", "", subj)
                subj = subj.strip(" ：:，,")
                if 2 <= len(subj) <= 16 and subj not in seen:
                    seen.add(subj)
                    pairs.append((subj, ans[:700]))
                break
    return pairs


def call_llm(batch, api_key):
    """直接用标准库调 DashScope 的 OpenAI 兼容接口，不引入额外依赖。"""
    import urllib.request

    payload = "\n".join(
        f"{i + 1}. 主体：{s}\n   资料：{a}" for i, (s, a) in enumerate(batch)
    )
    body = json.dumps({
        "model": MODEL,
        "temperature": 0,
        "response_format": {"type": "json_object"},
        "messages": [{"role": "user", "content": PROMPT % payload}],
    }).encode("utf-8")
    req = urllib.request.Request(
        BASE_URL.rstrip("/") + "/chat/completions",
        data=body,
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=120) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return json.loads(data["choices"][0]["message"]["content"])


def norm_dept(d):
    d = (d or "").strip()
    if d in DEPARTMENTS:
        return d
    return DEPT_ALIAS.get(d, "")


def norm_word(w, drop, maxlen):
    w = (w or "").strip().strip("。，、；; ")
    # 去掉括号补充说明，避免「药物治疗（GnRH-a等）」这类长尾命名
    w = re.sub(r"（[^）]*）|\([^)]*\)", "", w).strip()
    w = SYNONYM.get(w, w)
    if not w or w in drop or len(w) > maxlen:
        return ""
    return w


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=160, help="参与抽取的主体条数")
    ap.add_argument("--batch", type=int, default=8)
    args = ap.parse_args()

    api_key = os.getenv("DASHSCOPE_API_KEY")
    pairs = load_pairs()
    print(f"候选主体 {len(pairs)} 条，本次处理前 {args.limit} 条")

    cache = {}
    if os.path.exists(CACHE):
        cache = json.load(open(CACHE, encoding="utf-8"))

    todo = [p for p in pairs[: args.limit] if p[0] not in cache]
    for i in range(0, len(todo), args.batch):
        batch = todo[i: i + args.batch]
        for attempt in range(2):
            try:
                data = call_llm(batch, api_key)
                items = data if isinstance(data, list) else data.get("items", [])
                for item in items:
                    if isinstance(item, dict) and item.get("name"):
                        cache[item["name"]] = item
                print(f"  批次 {i // args.batch + 1}/{(len(todo) + args.batch - 1) // args.batch}"
                      f" 解析 {len(items)} 条")
                break
            except Exception as exc:
                print(f"  批次失败({attempt + 1}): {exc}")
                time.sleep(2)
        json.dump(cache, open(CACHE, "w", encoding="utf-8"), ensure_ascii=False, indent=1)

    diseases = [v for v in cache.values() if v.get("is_disease") and v.get("name")]
    print(f"缓存中疾病 {len(diseases)} 条")

    # ---- 规则清洗 ----
    ent_rows, rel_rows, dept_used = [], [], set()
    seen_sym, seen_sol, seen_prev, seen_cause = set(), set(), set(), set()

    with open(OUT_ENT, encoding="utf-8-sig") as f:
        old_ent = [{k: (r.get(k) or "") for k in COLS} for r in csv.DictReader(f)]
    with open(OUT_REL, encoding="utf-8-sig") as f:
        old_rel = [{k: (r.get(k) or "") for k in REL_COLS} for r in csv.DictReader(f)]
    old_diseases = {r["name"] for r in old_ent if r["label"] == "Disease"}
    print(f"原有疾病 {len(old_diseases)} 个，保留并合并")

    ent_rows.extend(old_ent)
    rel_rows.extend(old_rel)

    for d in diseases:
        name = d["name"].strip()[:20]
        if name in old_diseases:
            continue
        dept = norm_dept(d.get("department"))
        sev = d.get("severity") if d.get("severity") in ("轻", "中", "重") else "中"
        alias = [a.strip() for a in (d.get("aliases") or []) if 2 <= len(a.strip()) <= 12][:2]
        ent_rows.append({
            "label": "Disease", "name": name,
            "alias1": alias[0] if alias else "", "alias2": alias[1] if len(alias) > 1 else "",
            "type": (d.get("category") or "其他").strip()[:12], "severity": sev, "department": dept,
            "description": (d.get("summary") or "").strip()[:80],
            "steps": "", "cost": "", "frequency": "",
        })
        for s in (d.get("symptoms") or [])[:6]:
            s = norm_word(s, DROP_SYMPTOM, 6)
            if not s:
                continue
            if s not in seen_sym:
                ent_rows.append({"label": "Symptom", "name": s, "alias1": "", "alias2": "",
                                 "type": "典型症状", "severity": "", "department": "",
                                 "description": "", "steps": "", "cost": "", "frequency": ""})
                seen_sym.add(s)
            rel_rows.append({"from_label": "Disease", "from_name": name,
                             "rel_type": "HAS_SYMPTOM", "to_label": "Symptom", "to_name": s})
            rel_rows.append({"from_label": "Symptom", "from_name": s,
                             "rel_type": "INDICATES", "to_label": "Disease", "to_name": name})
        for sol in (d.get("solutions") or [])[:4]:
            sn = norm_word(sol.get("name") if isinstance(sol, dict) else sol, DROP_SOLUTION, 14)
            if not sn:
                continue
            kind = (sol.get("kind") if isinstance(sol, dict) else "") or "其他"
            if sn not in seen_sol:
                ent_rows.append({"label": "Solution", "name": sn, "alias1": "", "alias2": "",
                                 "type": kind, "severity": "", "department": "",
                                 "description": "", "steps": "", "cost": "", "frequency": ""})
                seen_sol.add(sn)
            rel_rows.append({"from_label": "Disease", "from_name": name,
                             "rel_type": "TREATED_BY", "to_label": "Solution", "to_name": sn})
        for p in (d.get("preventions") or [])[:3]:
            p = norm_word(p, set(), 14)
            if not p:
                continue
            if p not in seen_prev:
                ent_rows.append({"label": "Prevention", "name": p, "alias1": "", "alias2": "",
                                 "type": "一级预防", "severity": "", "department": "",
                                 "description": "", "steps": "", "cost": "", "frequency": ""})
                seen_prev.add(p)
            rel_rows.append({"from_label": "Disease", "from_name": name,
                             "rel_type": "PREVENTED_BY", "to_label": "Prevention", "to_name": p})
        for c in (d.get("causes") or [])[:2]:
            c = norm_word(c, set(), 14)
            if not c:
                continue
            if c not in seen_cause:
                ent_rows.append({"label": "Cause", "name": c, "alias1": "", "alias2": "",
                                 "type": "危险因素", "severity": "", "department": "",
                                 "description": "", "steps": "", "cost": "", "frequency": ""})
                seen_cause.add(c)
            rel_rows.append({"from_label": "Disease", "from_name": name,
                             "rel_type": "CAUSED_BY", "to_label": "Cause", "to_name": c})
        if dept:
            if dept not in dept_used:
                ent_rows.append({"label": "Department", "name": dept, "alias1": "", "alias2": "",
                                 "type": "", "severity": "", "department": "",
                                 "description": "", "steps": "", "cost": "", "frequency": ""})
                dept_used.add(dept)
            rel_rows.append({"from_label": "Disease", "from_name": name,
                             "rel_type": "BELONGS_TO", "to_label": "Department", "to_name": dept})

    # ---- 去重（同一 label+name 只留一行）----
    dedup, seen_key = [], set()
    for r in ent_rows:
        key = (r["label"], r["name"])
        if key in seen_key:
            continue
        seen_key.add(key)
        dedup.append(r)
    rel_dedup, seen_rel = [], set()
    for r in rel_rows:
        key = tuple(r.values())
        if key in seen_rel:
            continue
        seen_rel.add(key)
        rel_dedup.append(r)

    with open(OUT_ENT, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=COLS)
        w.writeheader()
        w.writerows(dedup)
    with open(OUT_REL, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=REL_COLS)
        w.writeheader()
        w.writerows(rel_dedup)

    cnt = collections.Counter(r["label"] for r in dedup)
    rc = collections.Counter(r["rel_type"] for r in rel_dedup)
    print("\n=== 输出统计 ===")
    print(f"节点合计 {len(dedup)}：" + "、".join(f"{k} {v}" for k, v in cnt.most_common()))
    print(f"关系合计 {len(rel_dedup)}：" + "、".join(f"{k} {v}" for k, v in rc.most_common()))


if __name__ == "__main__":
    main()
