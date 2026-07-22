-- ============================================================
-- TimescaleDB 策略与连续聚合 - 阶段2
-- 制造业智能决策助手
-- ============================================================

-- ============================================================
-- 1. 启用压缩策略
-- 将超过 7 天的 chunk 自动压缩（节省 ~90% 存储）
-- ============================================================

-- 传感器数据：高频写入，压缩阈值 7 天
ALTER TABLE scada_sensor_data SET (
    timescaledb.compress,
    timescaledb.compress_segmentby = 'equipment_id, sensor_id',
    timescaledb.compress_orderby = 'time DESC'
);

SELECT add_compression_policy('scada_sensor_data', INTERVAL '7 days');

-- 报警数据：保留更久的原始明细
ALTER TABLE scada_alarms SET (
    timescaledb.compress,
    timescaledb.compress_segmentby = 'equipment_id, alarm_code',
    timescaledb.compress_orderby = 'time DESC'
);

SELECT add_compression_policy('scada_alarms', INTERVAL '30 days');

-- 设备状态日志
ALTER TABLE equipment_status_log SET (
    timescaledb.compress,
    timescaledb.compress_segmentby = 'equipment_id',
    timescaledb.compress_orderby = 'time DESC'
);

SELECT add_compression_policy('equipment_status_log', INTERVAL '30 days');

-- ============================================================
-- 2. 启用保留策略
-- 自动清理过期数据
-- ============================================================

-- 传感器原始数据保留 90 天
SELECT add_retention_policy('scada_sensor_data', INTERVAL '90 days');

-- 报警记录保留 1 年
SELECT add_retention_policy('scada_alarms', INTERVAL '365 days');

-- 设备状态日志保留 180 天
SELECT add_retention_policy('equipment_status_log', INTERVAL '180 days');

-- ============================================================
-- 3. 连续聚合（Continuous Aggregates）
-- 自动预计算常用指标查询
-- ============================================================

-- 3.1 每小时传感器统计
DROP MATERIALIZED VIEW IF EXISTS sensor_hourly_stats CASCADE;
CREATE MATERIALIZED VIEW sensor_hourly_stats
WITH (timescaledb.continuous) AS
SELECT
    time_bucket('1 hour', time) AS bucket,
    equipment_id,
    sensor_type,
    sensor_id,
    AVG(value) AS avg_value,
    MIN(value) AS min_value,
    MAX(value) AS max_value,
    STDDEV(value) AS stddev_value,
    COUNT(*) AS sample_count
FROM scada_sensor_data
GROUP BY bucket, equipment_id, sensor_type, sensor_id
WITH NO DATA;

-- 自动刷新策略：每小时刷新一次最近 1 小时的数据
SELECT add_continuous_aggregate_policy('sensor_hourly_stats',
    start_offset => INTERVAL '2 hours',
    end_offset => INTERVAL '1 hour',
    schedule_interval => INTERVAL '1 hour');

-- 3.2 每小时 OEE 统计
DROP MATERIALIZED VIEW IF EXISTS oee_hourly_stats CASCADE;
CREATE MATERIALIZED VIEW oee_hourly_stats
WITH (timescaledb.continuous) AS
SELECT
    time_bucket('1 hour', time) AS bucket,
    equipment_id,
    AVG(oee_percent) AS avg_oee,
    AVG(availability_percent) AS avg_availability,
    AVG(performance_percent) AS avg_performance,
    AVG(quality_percent) AS avg_quality,
    COUNT(*) FILTER (WHERE status = 'running') AS running_count,
    COUNT(*) FILTER (WHERE status = 'alarm') AS alarm_count
FROM equipment_status_log
GROUP BY bucket, equipment_id
WITH NO DATA;

SELECT add_continuous_aggregate_policy('oee_hourly_stats',
    start_offset => INTERVAL '2 hours',
    end_offset => INTERVAL '1 hour',
    schedule_interval => INTERVAL '1 hour');

-- 3.3 每日传感器统计
DROP MATERIALIZED VIEW IF EXISTS sensor_daily_stats CASCADE;
CREATE MATERIALIZED VIEW sensor_daily_stats
WITH (timescaledb.continuous) AS
SELECT
    time_bucket('1 day', time) AS bucket,
    equipment_id,
    sensor_type,
    AVG(value) AS avg_value,
    MIN(value) AS min_value,
    MAX(value) AS max_value,
    PERCENTILE_CONT(0.95) WITHIN GROUP (ORDER BY value) AS p95_value,
    COUNT(*) AS sample_count
FROM scada_sensor_data
GROUP BY bucket, equipment_id, sensor_type
WITH NO DATA;

SELECT add_continuous_aggregate_policy('sensor_daily_stats',
    start_offset => INTERVAL '7 days',
    end_offset => INTERVAL '1 day',
    schedule_interval => INTERVAL '1 day');

-- 3.4 每日报警统计
DROP MATERIALIZED VIEW IF EXISTS alarm_daily_stats CASCADE;
CREATE MATERIALIZED VIEW alarm_daily_stats
WITH (timescaledb.continuous) AS
SELECT
    time_bucket('1 day', time) AS bucket,
    equipment_id,
    alarm_level,
    COUNT(*) AS alarm_count
FROM scada_alarms
GROUP BY bucket, equipment_id, alarm_level
WITH NO DATA;

SELECT add_continuous_aggregate_policy('alarm_daily_stats',
    start_offset => INTERVAL '7 days',
    end_offset => INTERVAL '1 day',
    schedule_interval => INTERVAL '1 day');

-- ============================================================
-- 4. 手动刷新连续聚合（首次填充历史数据）
-- ============================================================
CALL refresh_continuous_aggregate('sensor_hourly_stats', NOW() - INTERVAL '7 days', NOW());
CALL refresh_continuous_aggregate('oee_hourly_stats', NOW() - INTERVAL '7 days', NOW());
CALL refresh_continuous_aggregate('sensor_daily_stats', NOW() - INTERVAL '30 days', NOW());
CALL refresh_continuous_aggregate('alarm_daily_stats', NOW() - INTERVAL '30 days', NOW());

SELECT 'TimescaleDB policies and continuous aggregates initialized' AS status;
