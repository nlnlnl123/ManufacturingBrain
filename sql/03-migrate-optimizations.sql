-- ============================================================
-- PostgreSQL 优化迁移脚本
-- 在已运行的 TimescaleDB 容器上应用以下变更：
-- 1. pgvector 索引升级为 HNSW 并增加统计索引
-- 2. JSONB 数组字段增加 GIN 索引
-- 3. updated_at 触发器增加 WHEN 条件避免空更新
--
-- 执行方式（PowerShell）：
--   docker compose -p 6 -f docker-compose.dev.yml cp sql/03-migrate-optimizations.sql timescaledb:/tmp/03-migrate-optimizations.sql
--   docker compose -p 6 -f docker-compose.dev.yml exec -T timescaledb psql -U postgres -d manufacturing -f /tmp/03-migrate-optimizations.sql
--
-- 注意：partial vector index 的 predicate 要求 IMMUTABLE 函数，NOW() 是 STABLE，
--       因此不过期向量索引的 partial 过滤需在应用层 WHERE expires_at > NOW() 完成。
-- ============================================================

-- ------------------------------------------------------------------
-- 1. pgvector 索引优化
-- ------------------------------------------------------------------

-- 语义缓存答案表
DROP INDEX IF EXISTS idx_semantic_cache_answers_vec;
CREATE INDEX IF NOT EXISTS idx_semantic_cache_answers_vec_hnsw
    ON semantic_cache_answers
    USING hnsw (question_embedding vector_cosine_ops)
    WITH (m = 16, ef_construction = 64);

CREATE INDEX IF NOT EXISTS idx_semantic_cache_answers_last_hit
    ON semantic_cache_answers (last_hit_at)
    WHERE last_hit_at IS NOT NULL;

-- 语义缓存工具结果表
DROP INDEX IF EXISTS idx_semantic_cache_tool_results_vec;
CREATE INDEX IF NOT EXISTS idx_semantic_cache_tool_results_vec_hnsw
    ON semantic_cache_tool_results
    USING hnsw (params_embedding vector_cosine_ops)
    WITH (m = 16, ef_construction = 64);

CREATE INDEX IF NOT EXISTS idx_semantic_cache_tool_results_last_hit
    ON semantic_cache_tool_results (last_hit_at)
    WHERE last_hit_at IS NOT NULL;

-- 从 params JSONB 中提取 equipment_id，避免向量搜索后再在应用层过滤
ALTER TABLE semantic_cache_tool_results
ADD COLUMN IF NOT EXISTS equipment_id VARCHAR(50)
    GENERATED ALWAYS AS (params->>'equipment_id') STORED;

CREATE INDEX IF NOT EXISTS idx_sem_tool_results_equipment
    ON semantic_cache_tool_results (equipment_id, tool_name, expires_at);

-- ------------------------------------------------------------------
-- 2. JSONB 数组字段 GIN 索引
-- ------------------------------------------------------------------
CREATE INDEX IF NOT EXISTS idx_eq_sensors_gin
    ON equipment_master USING gin(sensors);

CREATE INDEX IF NOT EXISTS idx_sp_compatible_gin
    ON spare_parts USING gin(compatible_equipments);

CREATE INDEX IF NOT EXISTS idx_mr_alarm_codes_gin
    ON maintenance_records USING gin(alarm_codes);

CREATE INDEX IF NOT EXISTS idx_mr_parts_used_gin
    ON maintenance_records USING gin(parts_used);

-- ------------------------------------------------------------------
-- 3. updated_at 触发器优化（只在行真正变化时触发）
-- ------------------------------------------------------------------
CREATE OR REPLACE FUNCTION update_updated_at_column()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = CURRENT_TIMESTAMP;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS update_equipment_master_updated_at ON equipment_master;
CREATE TRIGGER update_equipment_master_updated_at
    BEFORE UPDATE ON equipment_master
    FOR EACH ROW
    WHEN (OLD.* IS DISTINCT FROM NEW.*)
    EXECUTE FUNCTION update_updated_at_column();

DROP TRIGGER IF EXISTS update_spare_parts_updated_at ON spare_parts;
CREATE TRIGGER update_spare_parts_updated_at
    BEFORE UPDATE ON spare_parts
    FOR EACH ROW
    WHEN (OLD.* IS DISTINCT FROM NEW.*)
    EXECUTE FUNCTION update_updated_at_column();

DROP TRIGGER IF EXISTS update_workorders_updated_at ON mes_workorders;
CREATE TRIGGER update_workorders_updated_at
    BEFORE UPDATE ON mes_workorders
    FOR EACH ROW
    WHEN (OLD.* IS DISTINCT FROM NEW.*)
    EXECUTE FUNCTION update_updated_at_column();

DROP TRIGGER IF EXISTS update_incidents_updated_at ON incidents;
CREATE TRIGGER update_incidents_updated_at
    BEFORE UPDATE ON incidents
    FOR EACH ROW
    WHEN (OLD.* IS DISTINCT FROM NEW.*)
    EXECUTE FUNCTION update_updated_at_column();

SELECT 'PostgreSQL optimizations migrated successfully' AS status;
