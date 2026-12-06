# -*- coding: utf-8 -*-
"""离线复算两套排序，给简历提供真实基线对比：
A 组（基线）：按命中症状个数排序，不区分症状特异度
B 组（现有）：score = Σ 1/该症状指示的疾病数，再按 max 归一
数据直接读 CSV 关系表，算法与 neo4j_tools/retriever.py 一致。
"""
import csv
import io
import math
import os
import sys
from collections import defaultdict

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

d2s = defaultdict(set)
s2d = defaultdict(set)
with open(os.path.join(ROOT, 'data', 'disease_relations.csv'), encoding='utf-8-sig') as f:
    for r in csv.DictReader(f):
        if r['rel_type'] == 'HAS_SYMPTOM':
            d2s[r['from_name']].add(r['to_name'])
            s2d[r['to_name']].add(r['from_name'])


def rank(symptoms, mode):
    hits = defaultdict(int)
    for d, syms in d2s.items():
        n = len([s for s in symptoms if s in syms])
        if n:
            hits[d] = n
    if mode == 'baseline':
        return sorted(hits, key=lambda d: (-hits[d], d))
    # 特异度加权
    score = {}
    max_score = sum(1.0 / len(s2d.get(s, {1})) for s in symptoms) or 1.0
    for d in hits:
        matched = [s for s in symptoms if s in d2s[d]]
        score[d] = sum(1.0 / len(s2d[s]) for s in matched) / max_score
    return sorted(score, key=lambda d: (-score[d], -hits[d], d))


def run(name):
    path = os.path.join(ROOT, 'data_src', 'eval_set.csv' if name == 'base' else 'eval_%s.csv' % name)
    if not os.path.exists(path):
        return None
    with open(path, encoding='utf-8-sig') as f:
        rows = list(csv.DictReader(f))
    out = {}
    for mode in ('baseline', 'weighted'):
        rec3 = mrr = 0
        for r in rows:
            syms = r['symptoms'].split('|')
            order = rank(syms, mode)
            rank_pos = order.index(r['gold']) + 1 if r['gold'] in order else 0
            if rank_pos and rank_pos <= 3:
                rec3 += 1
            if rank_pos:
                mrr += 1.0 / rank_pos
        out[mode] = (rec3 / len(rows), mrr / len(rows))
    return out


for name in ('base', 'missing', 'noisy', 'single'):
    r = run(name)
    if not r:
        continue
    b, w = r['baseline'], r['weighted']
    print('%-8s 基线 命中数排序 Recall@3=%5.1f%% MRR=%.3f   |  特异度加权 Recall@3=%5.1f%% MRR=%.3f'
          % (name, b[0] * 100, b[1], w[0] * 100, w[1]))
