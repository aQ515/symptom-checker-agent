# 数据来源与清洗规则

本目录下的 `disease_entities.csv` / `disease_relations.csv` 是知识图谱的唯一数据源，
由公开数据集经「模型结构化抽取 + 规则清洗」生成，可完整复现。

## 1. 来源

| 项 | 内容 |
|---|---|
| 数据集 | `FreedomIntelligence/huatuo_encyclopedia_qa`（华佗百科问答） |
| 许可 | Apache-2.0 |
| 使用分片 | `test_datasets.jsonl`，1000 条疾病导向问答（问题 + 百科式回答） |
| 落地文件 | `data_src/huatuo_test.jsonl`（经 hf-mirror 镜像下载） |
| 原始精编条目 | 原有的 3 个病种（2 型糖尿病、原发性高血压、流行性感冒）为手工精编，保留不动 |

## 2. 抽取流程

```
huatuo_test.jsonl
  → 主体抽取：从「什么是X / X的治疗方案 / X的症状…」等问句模板截取疾病主体，按主体去重（969 条候选）
  → 结构化抽取：qwen-plus，temperature=0，每批 10 条，输出 JSON
      字段：name / is_disease / aliases / category / severity / department
            / summary / symptoms / solutions[{name,kind}] / preventions / causes
      结果缓存到 data_src/extracted.json，重跑不重复消耗额度
  → 规则清洗（见下）
  → data/disease_entities.csv + data/disease_relations.csv
  → python -m neo4j_tools.import_disease 导入 Neo4j（domain=disease 隔离）
```

复现命令：

```bash
python scripts/build_graph_from_huatuo.py --limit 200 --batch 10
python -m neo4j_tools.import_disease
```

## 3. 清洗规则

| 规则 | 说明 |
|---|---|
| 主体过滤 | 主体长度 2–16 字；`is_disease=false` 的条目（症状、药品、植物、检查指标等）整条丢弃 |
| 症状名 | ≤ 6 字；丢弃泛词（不适 / 症状 / 疼痛 / 异常 / 并发症 等） |
| 治疗与预防 | ≤ 14 字；先去掉括号补充说明（如「药物治疗（GnRH-a等）」→「药物治疗」），命中黑名单则丢弃 |
| 同义词归一 | 「疲乏 / 疲倦 → 乏力」「发烧 / 高热 → 发热」「肚子痛 → 腹痛」等 23 组，避免同一症状被建成多个节点 |
| 科室白名单 | 只保留 20 个标准科室；「心血管内科 → 心内科」等 14 条别名映射，未命中则留空 |
| 去重 | 节点按 `label + name` 唯一；关系按五元组去重 |
| 关系生成 | `HAS_SYMPTOM` 及其反向 `INDICATES`、`TREATED_BY`、`PREVENTED_BY`、`CAUSED_BY`、`BELONGS_TO` |

## 4. 当前规模（导入 Neo4j 后实测）

| 标签 | 数量 |
|---|---|
| Disease | 114 |
| Symptom | 347 |
| Solution | 353 |
| Prevention | 186 |
| Cause | 158 |
| Department | 19 |
| **节点合计** | **1177** |
| **关系合计** | **2279** |

## 5. 局限与待办

- 抽取由大模型完成，**未做循证医学审核**，仅用于检索与问答演示，不构成诊疗依据。
- 原始分片只有 1000 条问答，疾病覆盖偏常见病，罕见病字段可能为空。
- 人工抽检：`data_src/spot_check.csv` 随机抽样 30 条关系供核对，正确率一项待人工填写后回填本节。
