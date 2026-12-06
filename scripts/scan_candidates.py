# -*- coding: utf-8 -*-
"""从公开数据集筛出候选疾病名（仅统计，不写文件）。"""
import json, re, sys, io, collections
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')

SRC = r'C:/Users/86181/CodeBuddy/20260515101840/disease-diagnosis-agent/data_src/huatuo_test.jsonl'

PATTERNS = [
    r'^(.{2,20}?)(?:的治疗方案|的治疗方法|怎么治疗|如何治疗|怎样治疗|的治疗)',
    r'^(.{2,20}?)(?:是什么病|是什么|的病因|的原因|是怎么引起的)',
    r'^(.{2,20}?)(?:有哪些症状|的症状|有什么症状|的临床表现)',
    r'^(.{2,20}?)(?:怎么预防|如何预防|的预防|的检查|需要做什么检查)',
    r'^(.{2,20}?)(?:严重吗|能治好吗|会传染吗|的饮食|的护理)',
]
SUFFIX = ('病', '炎', '症', '癌', '瘤', '综合征', '感染', '衰竭', '不全', '障碍',
          '硬化', '结石', '溃疡', '哮喘', '高血压', '糖尿病', '贫血', '疝', '瘘',
          '囊肿', '息肉', '梗死', '出血', '中毒', '畸形', '脱位', '骨折', '湿疹',
          '皮炎', '癣', '疣', '疱疹', '麻痹', '癫痫', '痴呆', '抑郁', '焦虑')

cnt = collections.Counter()
raw = []
with open(SRC, encoding='utf-8') as f:
    for line in f:
        obj = json.loads(line)
        for qa in obj.get('questions', []):
            for q in qa:
                q = q.strip()
                raw.append(q)
                for p in PATTERNS:
                    m = re.match(p, q)
                    if m:
                        name = m.group(1).strip('：: ，,')
                        cnt[name] += 1
                        break

print('问题总数', len(raw), '| 候选', len(cnt))
cand = [(n, c) for n, c in cnt.items() if 2 <= len(n) <= 18]
print('长度过滤后', len(cand))
suf = [(n, c) for n, c in cand if n.endswith(SUFFIX)]
print('带疾病后缀', len(suf))
print('\n--- 后缀样本 40 ---')
for n, c in sorted(suf, key=lambda x: -x[1])[:40]:
    print(f'  {n} x{c}')
print('\n--- 无后缀高频 30 ---')
for n, c in sorted([x for x in cand if not x[0].endswith(SUFFIX)], key=lambda x: -x[1])[:30]:
    print(f'  {n} x{c}')
