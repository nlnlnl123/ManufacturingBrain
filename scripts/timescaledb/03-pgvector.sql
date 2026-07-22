CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS semantic_cache_answers (
    id SERIAL PRIMARY KEY,
    question TEXT NOT NULL,
    question_embedding vector(1024),
    answer TEXT NOT NULL,
    equipment_id VARCHAR(50),
    scenario VARCHAR(50),
    source VARCHAR(50) DEFAULT 'agent',
    similarity_threshold FLOAT DEFAULT 0.85,
    hit_count INT DEFAULT 0,
    created_at TIMESTAMPTZ DEFAULT NOW(),
    expires_at TIMESTAMPTZ,
    last_hit_at TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_semantic_cache_answers_vec_hnsw
    ON semantic_cache_answers
    USING hnsw (question_embedding vector_cosine_ops)
    WITH (m = 16, ef_construction = 64);

-- 注意：partial vector index 的 predicate 必须使用 IMMUTABLE 函数，
-- NOW()/CURRENT_TIMESTAMP 是 STABLE 函数，无法用于 partial index。
-- 过期记录清理依赖应用层 WHERE expires_at > NOW() 过滤 + 定时 VACUUM/DELETE。
CREATE INDEX IF NOT EXISTS idx_semantic_cache_answers_meta
    ON semantic_cache_answers (equipment_id, scenario, expires_at);

-- 用于 LRU/统计类查询
CREATE INDEX IF NOT EXISTS idx_semantic_cache_answers_last_hit
    ON semantic_cache_answers (last_hit_at)
    WHERE last_hit_at IS NOT NULL;

CREATE TABLE IF NOT EXISTS semantic_cache_tool_results (
    id SERIAL PRIMARY KEY,
    tool_name VARCHAR(100) NOT NULL,
    params JSONB NOT NULL,
    params_embedding vector(1024),
    result JSONB NOT NULL,
    ttl_seconds INT DEFAULT 120,
    hit_count INT DEFAULT 0,
    created_at TIMESTAMPTZ DEFAULT NOW(),
    expires_at TIMESTAMPTZ,
    last_hit_at TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_semantic_cache_tool_results_vec_hnsw
    ON semantic_cache_tool_results
    USING hnsw (params_embedding vector_cosine_ops)
    WITH (m = 16, ef_construction = 64);

-- 注意：partial vector index 的 predicate 必须使用 IMMUTABLE 函数，
-- NOW()/CURRENT_TIMESTAMP 是 STABLE 函数，无法用于 partial index。
CREATE INDEX IF NOT EXISTS idx_semantic_cache_tool_results_meta
    ON semantic_cache_tool_results (tool_name, expires_at);

-- 用于 LRU/统计类查询
CREATE INDEX IF NOT EXISTS idx_semantic_cache_tool_results_last_hit
    ON semantic_cache_tool_results (last_hit_at)
    WHERE last_hit_at IS NOT NULL;

-- 幂等写入：相同 (tool_name, params_hash) 只保留一行，
-- 由 store.set_tool_result 的 ON CONFLICT 复用，避免重复行 / 双写。
CREATE UNIQUE INDEX IF NOT EXISTS idx_sem_tool_results_unique
    ON semantic_cache_tool_results (tool_name, params_hash);

-- 从 params JSONB 中提取 equipment_id，避免向量搜索后再在应用层过滤
ALTER TABLE semantic_cache_tool_results
ADD COLUMN IF NOT EXISTS equipment_id VARCHAR(50)
    GENERATED ALWAYS AS (params->>'equipment_id') STORED;

CREATE INDEX IF NOT EXISTS idx_sem_tool_results_equipment
    ON semantic_cache_tool_results (equipment_id, tool_name, expires_at);
