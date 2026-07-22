-- 修复 L2 工具结果缓存（semantic_cache_tool_results）的维度与幂等问题。
--
-- 背景：embedder 输出 1024 维，但建表时 params_embedding 为 vector(384)，
-- 导致 set/get_tool_result 抛「vector dimensionality 1024 does not match 384」
-- 错误被 store.py 的 except 吞掉，L2 工具缓存完全失效（写不进、读不出）；
-- 同时缺少 (tool_name, params_hash) 唯一键，无法保证写入幂等、会产生重复行。
--
-- 该表此前因写入失败长期为空，可直接 ALTER；若已有数据，请先评估
-- （ALTER COLUMN TYPE 对非空向量会按 pgvector 规则重投影，可能失真）。
--
-- 本脚本幂等，可重复执行。对全新通过 03-pgvector.sql 建出的 1024 维表，
-- 各 ALTER/DROP/CREATE 均为 no-op 或已存在跳过。

-- 1) 移除依赖 params_embedding 的 HNSW 索引（ALTER 列前必须剔除）
DROP INDEX IF EXISTS idx_semantic_cache_tool_results_vec_hnsw;

-- 2) 维度 384 -> 1024，与 embedder / semantic_cache_answers 对齐
ALTER TABLE semantic_cache_tool_results
    ALTER COLUMN params_embedding TYPE vector(1024);

-- 3) 重建 HNSW 索引
CREATE INDEX IF NOT EXISTS idx_semantic_cache_tool_results_vec_hnsw
    ON semantic_cache_tool_results
    USING hnsw (params_embedding vector_cosine_ops)
    WITH (m = 16, ef_construction = 64);

-- 4) 幂等写入所需的 params_hash 列 + 唯一索引
ALTER TABLE semantic_cache_tool_results
    ADD COLUMN IF NOT EXISTS params_hash VARCHAR(64);

CREATE UNIQUE INDEX IF NOT EXISTS idx_sem_tool_results_unique
    ON semantic_cache_tool_results (tool_name, params_hash);
