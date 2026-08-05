# 检索评估集 (`var/eval/`)

`scripts/eval_hybrid_retrieval.py` 读取的评估集文件。

## 文件清单

| 文件 | 用途 |
|---|---|
| `hybrid_sample.json` | 示例评估集(占位 UUID,**需要替换成真实 chunk_id**)。作为 CLI 的格式示例 + 冒烟入口;真要算 recall@10 必须用真实 UUID 覆盖。 |

## JSON 格式

每条样例:

```json
{
  "query": "检索查询字符串",
  "expected_chunk_ids": ["uuid1", "uuid2", ...],
  "scope": null   // 可选,默认 null=全库;否则是 ScopeFilter JSON
}
```

`scope` 字段(可选,默认全库):

```json
{
  "material_ids": ["uuid", ...],   // null/absent = 全库;[] = 强制空;非空 = 白名单
  "exclude_material_ids": ["uuid", ...],
  "directory_ids": ["uuid", ...],
  "tags": ["..."],
  "memory_types": ["..."],
  "code_symbols": ["..."]
}
```

## 编写流程

1. 在 craftInk 中上传若干素材(覆盖目标查询主题)
2. 跑 `alembic upgrade head` 确保 `material_embeddings.embedding_v1024` / `bm25_terms` 表已建
3. 在 pgAdmin / `psql` 中查询 chunk_id:

   ```sql
   SELECT mc.id, mc.material_id, mc.ordinal, mc.content_md
   FROM material_chunks mc
   WHERE mc.content_md LIKE '%关键词%'
   ORDER BY mc.material_id, mc.ordinal;
   ```

4. 把 `(query, chunk_ids)` 对写到 `hybrid_sample.json`(或新文件)
5. 跑:

   ```bash
   python scripts/eval_hybrid_retrieval.py \
       --eval-set var/eval/hybrid_sample.json \
       --top-k 10 \
       --threshold 0.80
   ```

## 注意

- 评估集必须**人工策划**,不能从 chunk 内容自动挖 — 否则就是"用检索器自己评估自己"(circular)
- recall@10 ≥ 0.80 是项目硬门槛(选型文档 §6.11)。低于此值说明 bge-m3+bge-reranker 选型或 chunking 边界需要调
- 单次评估集 ≥ 30 个样例才有统计意义;示例文件只有 3 条用于 CLI 格式演示
