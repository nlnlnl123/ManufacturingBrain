-- ============================================================
-- TimescaleDB 初始化脚本
-- 制造业智能决策助手 - 阶段1基础设施
-- ============================================================

-- 启用 TimescaleDB 扩展
CREATE EXTENSION IF NOT EXISTS timescaledb;

-- ============================================================
-- 1. SCADA 传感器时序数据表
-- ============================================================
CREATE TABLE IF NOT EXISTS scada_sensor_data (
    time TIMESTAMPTZ NOT NULL,
    equipment_id VARCHAR(50) NOT NULL,
    sensor_type VARCHAR(30) NOT NULL,  -- temperature, vibration, pressure, current, voltage
    sensor_id VARCHAR(50) NOT NULL,
    value DOUBLE PRECISION NOT NULL,
    unit VARCHAR(10),
    quality_code INT DEFAULT 0,  -- 0=good, 1=uncertain, 2=bad
    PRIMARY KEY (time, equipment_id, sensor_id)
);

-- 转换为超表 (按天分区)
SELECT create_hypertable('scada_sensor_data', 'time', chunk_time_interval => INTERVAL '1 day', if_not_exists => TRUE);

-- 创建常用索引
CREATE INDEX IF NOT EXISTS idx_sensor_equipment_time ON scada_sensor_data(equipment_id, sensor_type, time DESC);
CREATE INDEX IF NOT EXISTS idx_sensor_type_time ON scada_sensor_data(sensor_type, time DESC);

-- ============================================================
-- 2. 设备报警事件表
-- ============================================================
CREATE TABLE IF NOT EXISTS scada_alarms (
    alarm_id SERIAL,
    time TIMESTAMPTZ NOT NULL,
    equipment_id VARCHAR(50) NOT NULL,
    alarm_code VARCHAR(30) NOT NULL,
    alarm_level INT NOT NULL,  -- 1=info, 2=warning, 3=critical
    description TEXT,
    status VARCHAR(20) DEFAULT 'active',  -- active, acknowledged, cleared
    acknowledged_by VARCHAR(50),
    cleared_time TIMESTAMPTZ,
    duration_seconds INT,
    correlation_id VARCHAR(50)
);

-- 转换为超表
SELECT create_hypertable('scada_alarms', 'time', chunk_time_interval => INTERVAL '7 days', if_not_exists => TRUE);

-- 创建索引
CREATE INDEX IF NOT EXISTS idx_alarms_equipment_time ON scada_alarms(equipment_id, time DESC);
CREATE INDEX IF NOT EXISTS idx_alarms_status_level ON scada_alarms(status, alarm_level, time DESC);
CREATE INDEX IF NOT EXISTS idx_alarms_code ON scada_alarms(alarm_code, time DESC);
CREATE INDEX IF NOT EXISTS idx_alarms_correlation ON scada_alarms(correlation_id, time DESC);

-- ============================================================
-- 3. 设备运行状态表 (OEE计算用)
-- ============================================================
CREATE TABLE IF NOT EXISTS equipment_status_log (
    time TIMESTAMPTZ NOT NULL,
    equipment_id VARCHAR(50) NOT NULL,
    status VARCHAR(20) NOT NULL,  -- running, standby, maintenance, alarm, offline
    shift_id VARCHAR(20),
    product_code VARCHAR(50),
    workorder_id VARCHAR(50),
    operator_id VARCHAR(50),
    oee_percent DECIMAL(5,2),
    availability_percent DECIMAL(5,2),
    performance_percent DECIMAL(5,2),
    quality_percent DECIMAL(5,2)
);

SELECT create_hypertable('equipment_status_log', 'time', chunk_time_interval => INTERVAL '7 days', if_not_exists => TRUE);

CREATE INDEX IF NOT EXISTS idx_status_equipment_time ON equipment_status_log(equipment_id, time DESC);
CREATE INDEX IF NOT EXISTS idx_status_shift ON equipment_status_log(shift_id, time DESC);

-- ============================================================
-- 4. 业务数据表 (非时序，标准PostgreSQL表)
-- ============================================================

-- 4.1 工单主表
CREATE TABLE IF NOT EXISTS mes_workorders (
    workorder_id VARCHAR(50) PRIMARY KEY,
    equipment_id VARCHAR(50) NOT NULL,
    product_code VARCHAR(50) NOT NULL,
    planned_start_time TIMESTAMPTZ,
    planned_end_time TIMESTAMPTZ,
    actual_start_time TIMESTAMPTZ,
    actual_end_time TIMESTAMPTZ,
    status VARCHAR(20) NOT NULL DEFAULT 'planned',  -- planned, in_progress, completed, delayed, cancelled
    priority INT DEFAULT 3,  -- 1=highest, 5=lowest
    assigned_to VARCHAR(50),
    description TEXT,
    correlation_id VARCHAR(50),
    created_at TIMESTAMPTZ DEFAULT NOW(),
    updated_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_wo_equipment_status ON mes_workorders(equipment_id, status);
CREATE INDEX IF NOT EXISTS idx_wo_status_time ON mes_workorders(status, planned_start_time);
CREATE INDEX IF NOT EXISTS idx_wo_created_at ON mes_workorders(created_at);
CREATE INDEX IF NOT EXISTS idx_wo_priority ON mes_workorders(priority, status);
CREATE INDEX IF NOT EXISTS idx_wo_correlation ON mes_workorders(correlation_id);

-- 4.2 生产记录表
CREATE TABLE IF NOT EXISTS mes_production_records (
    record_id SERIAL PRIMARY KEY,
    workorder_id VARCHAR(50) REFERENCES mes_workorders(workorder_id),
    equipment_id VARCHAR(50) NOT NULL,
    shift_id VARCHAR(20) NOT NULL,
    planned_quantity INT NOT NULL DEFAULT 0,
    actual_quantity INT DEFAULT 0,
    defect_quantity INT DEFAULT 0,
    oee_percent DECIMAL(5,2),
    record_time TIMESTAMPTZ DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_pr_equipment_time ON mes_production_records(equipment_id, record_time DESC);
CREATE INDEX IF NOT EXISTS idx_pr_workorder ON mes_production_records(workorder_id);

-- 4.3 设备主数据表
CREATE TABLE IF NOT EXISTS equipment_master (
    equipment_id VARCHAR(50) PRIMARY KEY,
    name VARCHAR(100) NOT NULL,
    model VARCHAR(50),
    manufacturer VARCHAR(50),
    install_date DATE,
    location VARCHAR(100),
    line_code VARCHAR(20),
    workshop VARCHAR(50),
    status VARCHAR(20) DEFAULT 'running',
    health_score DECIMAL(5,2) DEFAULT 100.0,
    runtime_hours INT DEFAULT 0,
    last_maintenance_date DATE,
    next_planned_maintenance DATE,
    critical_level INT DEFAULT 2,  -- 1=A级, 2=B级, 3=C级
    sensors JSONB DEFAULT '[]',
    created_at TIMESTAMPTZ DEFAULT NOW(),
    updated_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_eq_line ON equipment_master(line_code);
CREATE INDEX IF NOT EXISTS idx_eq_status ON equipment_master(status);
CREATE INDEX IF NOT EXISTS idx_eq_critical ON equipment_master(critical_level);
CREATE INDEX IF NOT EXISTS idx_eq_sensors_gin ON equipment_master USING gin(sensors);

-- 4.4 备件库存表
CREATE TABLE IF NOT EXISTS spare_parts (
    part_id VARCHAR(50) PRIMARY KEY,
    name VARCHAR(100) NOT NULL,
    category VARCHAR(50),
    specification VARCHAR(100),
    manufacturer VARCHAR(50),
    unit_price DECIMAL(10,2),
    stock_quantity INT DEFAULT 0,
    safety_stock INT DEFAULT 0,
    warehouse_location VARCHAR(100),
    lead_time_days INT DEFAULT 7,
    compatible_equipments JSONB DEFAULT '[]',
    created_at TIMESTAMPTZ DEFAULT NOW(),
    updated_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_sp_category ON spare_parts(category);
CREATE INDEX IF NOT EXISTS idx_sp_stock ON spare_parts(stock_quantity);
CREATE INDEX IF NOT EXISTS idx_sp_compatible_gin ON spare_parts USING gin(compatible_equipments);

-- 4.5 维修记录表
CREATE TABLE IF NOT EXISTS maintenance_records (
    record_id VARCHAR(50) PRIMARY KEY,
    workorder_id VARCHAR(50),
    equipment_id VARCHAR(50) NOT NULL,
    maintenance_type VARCHAR(30) NOT NULL,  -- preventive, corrective, emergency
    fault_pattern_id VARCHAR(50),
    alarm_codes JSONB DEFAULT '[]',
    description TEXT,
    root_cause TEXT,
    solution TEXT,
    started_at TIMESTAMPTZ,
    completed_at TIMESTAMPTZ,
    technician_id VARCHAR(50),
    parts_used JSONB DEFAULT '[]',
    status VARCHAR(20) DEFAULT 'completed',
    correlation_id VARCHAR(50),
    created_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_mr_equipment ON maintenance_records(equipment_id, started_at DESC);
CREATE INDEX IF NOT EXISTS idx_mr_fault_pattern ON maintenance_records(fault_pattern_id);
CREATE INDEX IF NOT EXISTS idx_mr_type ON maintenance_records(maintenance_type, started_at DESC);
CREATE INDEX IF NOT EXISTS idx_mr_correlation ON maintenance_records(correlation_id);
CREATE INDEX IF NOT EXISTS idx_mr_alarm_codes_gin ON maintenance_records USING gin(alarm_codes);
CREATE INDEX IF NOT EXISTS idx_mr_parts_used_gin ON maintenance_records USING gin(parts_used);

-- 4.6 质量检测记录表
CREATE TABLE IF NOT EXISTS quality_records (
    record_id TEXT,
    workorder_id TEXT,
    equipment_id TEXT NOT NULL,
    inspection_type TEXT,
    result TEXT,
    defect_type TEXT,
    inspector_id TEXT,
    record_time TIMESTAMPTZ,
    PRIMARY KEY (record_id, record_time)
);
CREATE INDEX IF NOT EXISTS idx_qr_equipment_time ON quality_records(equipment_id, record_time DESC);
CREATE INDEX IF NOT EXISTS idx_qr_workorder ON quality_records(workorder_id);

-- 4.7 能耗数据表
CREATE TABLE IF NOT EXISTS energy_consumption (
    record_id TEXT,
    equipment_id TEXT NOT NULL,
    record_time TIMESTAMPTZ NOT NULL,
    power_kwh DOUBLE PRECISION,
    compressed_air_m3 DOUBLE PRECISION,
    cooling_water_l DOUBLE PRECISION,
    status TEXT,
    PRIMARY KEY (record_id, record_time)
);
SELECT create_hypertable('energy_consumption', 'record_time',
       chunk_time_interval => INTERVAL '1 day', if_not_exists => TRUE);
CREATE INDEX IF NOT EXISTS idx_ec_equipment_time ON energy_consumption(equipment_id, record_time DESC);

-- ============================================================
-- 5. 创建更新触发器
-- ============================================================
CREATE OR REPLACE FUNCTION update_updated_at_column()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = CURRENT_TIMESTAMP;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER update_equipment_master_updated_at
    BEFORE UPDATE ON equipment_master
    FOR EACH ROW
    WHEN (OLD.* IS DISTINCT FROM NEW.*)
    EXECUTE FUNCTION update_updated_at_column();

CREATE TRIGGER update_spare_parts_updated_at
    BEFORE UPDATE ON spare_parts
    FOR EACH ROW
    WHEN (OLD.* IS DISTINCT FROM NEW.*)
    EXECUTE FUNCTION update_updated_at_column();

CREATE TRIGGER update_workorders_updated_at
    BEFORE UPDATE ON mes_workorders
    FOR EACH ROW
    WHEN (OLD.* IS DISTINCT FROM NEW.*)
    EXECUTE FUNCTION update_updated_at_column();

-- ============================================================
-- 6. 插入种子数据 (开发测试用)
-- ============================================================

-- 设备主数据
INSERT INTO equipment_master (equipment_id, name, model, manufacturer, install_date, location, line_code, workshop, status, critical_level, sensors)
VALUES
    ('A-03-001', '3号数控机床', 'VMC-850', 'DMG MORI', '2022-03-15', 'A车间-3号产线', 'A-03', 'A车间', 'running', 1, '["temperature", "vibration", "spindle_load", "current"]'),
    ('A-03-002', '4号数控机床', 'VMC-850', 'DMG MORI', '2022-03-15', 'A车间-3号产线', 'A-03', 'A车间', 'running', 1, '["temperature", "vibration", "spindle_load"]'),
    ('A-03-003', '5号加工中心', 'HCN-5000', 'Mazak', '2021-08-20', 'A车间-3号产线', 'A-03', 'A车间', 'standby', 2, '["temperature", "pressure", "flow_rate"]'),
    ('B-01-001', '1号注塑机', 'JM-800', '海天', '2020-05-10', 'B车间-1号产线', 'B-01', 'B车间', 'running', 1, '["temperature", "pressure", "clamping_force"]'),
    ('B-01-002', '2号注塑机', 'JM-800', '海天', '2020-05-10', 'B车间-1号产线', 'B-01', 'B车间', 'maintenance', 1, '["temperature", "pressure", "clamping_force"]')
ON CONFLICT (equipment_id) DO NOTHING;

-- 备件数据
INSERT INTO spare_parts (part_id, name, category, specification, manufacturer, unit_price, stock_quantity, safety_stock, warehouse_location, lead_time_days, compatible_equipments)
VALUES
    ('SP-BEARING-001', '主轴轴承 7208AC', '轴承', '40×80×18mm', 'SKF', 450.00, 12, 5, 'A库-B区-03架', 7, '["A-03-001", "A-03-002"]'),
    ('SP-PUMP-001', '冷却液泵 CP-25', '泵类', '25L/min', '格兰富', 1200.00, 3, 2, 'A库-C区-01架', 14, '["A-03-001", "A-03-002", "A-03-003"]'),
    ('SP-BELT-001', '同步带 HTD-8M', '传动件', '8M-1200-30mm', '盖茨', 180.00, 20, 10, 'A库-A区-05架', 5, '["A-03-001", "A-03-002"]'),
    ('SP-HEATER-001', '加热圈 220V-2KW', '加热元件', 'φ50×80mm', '国产', 350.00, 8, 4, 'B库-A区-02架', 3, '["B-01-001", "B-01-002"]')
ON CONFLICT (part_id) DO NOTHING;

-- 初始工单数据
INSERT INTO mes_workorders (workorder_id, equipment_id, product_code, planned_start_time, planned_end_time, status, priority, assigned_to, description)
VALUES
    ('WO-2024-0616-001', 'A-03-001', 'P-2024-A001', '2026-06-16 08:00:00+08', '2026-06-16 16:00:00+08', 'in_progress', 2, '张师傅', 'A产品批量加工-500件'),
    ('WO-2024-0616-002', 'A-03-002', 'P-2024-A002', '2026-06-16 08:00:00+08', '2026-06-16 16:00:00+08', 'in_progress', 3, '李师傅', 'B产品试制-50件'),
    ('WO-2024-0616-003', 'B-01-001', 'P-2024-B001', '2026-06-16 08:00:00+08', '2026-06-16 20:00:00+08', 'in_progress', 1, '王师傅', 'C产品注塑-2000件')
ON CONFLICT (workorder_id) DO NOTHING;

-- 插入一些历史传感器数据 (最近24小时)
INSERT INTO scada_sensor_data (time, equipment_id, sensor_type, sensor_id, value, unit, quality_code)
SELECT
    time,
    equipment_id,
    sensor_type,
    sensor_id,
    value,
    unit,
    0 as quality_code
FROM generate_series(
    NOW() - INTERVAL '24 hours',
    NOW(),
    INTERVAL '5 minutes'
) AS time
CROSS JOIN (
    VALUES
        ('A-03-001', 'temperature', 'TEMP-001', 65.0 + random() * 15, '°C'),
        ('A-03-001', 'vibration', 'VIB-001', 2.0 + random() * 3, 'mm/s'),
        ('A-03-001', 'spindle_load', 'LOAD-001', 40.0 + random() * 30, '%'),
        ('A-03-001', 'current', 'CUR-001', 15.0 + random() * 5, 'A'),
        ('A-03-002', 'temperature', 'TEMP-002', 60.0 + random() * 10, '°C'),
        ('A-03-002', 'vibration', 'VIB-002', 1.5 + random() * 2, 'mm/s'),
        ('B-01-001', 'temperature', 'TEMP-003', 180.0 + random() * 20, '°C'),
        ('B-01-001', 'pressure', 'PRES-001', 80.0 + random() * 10, 'MPa')
) AS t(equipment_id, sensor_type, sensor_id, base_value, unit)
CROSS JOIN LATERAL (
    SELECT base_value + random() * 5 - 2.5 AS value
) AS v;

-- 插入一些报警数据
INSERT INTO scada_alarms (time, equipment_id, alarm_code, alarm_level, description, status)
VALUES
    (NOW() - INTERVAL '2 hours', 'A-03-001', 'TEMP_HIGH_01', 3, '主轴温度超过80°C', 'active'),
    (NOW() - INTERVAL '4 hours', 'A-03-001', 'VIB_WARN_01', 2, '振动值超过预警阈值', 'acknowledged'),
    (NOW() - INTERVAL '1 day', 'B-01-002', 'PRES_LOW_01', 3, '注塑压力低于设定值', 'cleared'),
    (NOW() - INTERVAL '2 days', 'A-03-002', 'TEMP_HIGH_01', 2, '主轴温度超过75°C', 'cleared')
ON CONFLICT DO NOTHING;

-- ============================================================
-- 5.5 异常事件表
-- ============================================================
CREATE TABLE IF NOT EXISTS incidents (
    incident_id VARCHAR(50) PRIMARY KEY,
    correlation_id VARCHAR(50),
    equipment_id VARCHAR(50) NOT NULL,
    title VARCHAR(200) NOT NULL,
    scenario VARCHAR(50),
    status VARCHAR(20) NOT NULL CHECK (status IN ('open', 'in_progress', 'resolved')),
    started_at TIMESTAMPTZ NOT NULL,
    resolved_at TIMESTAMPTZ,
    alarm_count INT NOT NULL DEFAULT 0,
    workorder_id VARCHAR(50),
    maintenance_id VARCHAR(50),
    pattern_id VARCHAR(50),
    created_at TIMESTAMPTZ DEFAULT NOW(),
    updated_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_incidents_equipment_status ON incidents(equipment_id, status, started_at DESC);
CREATE INDEX IF NOT EXISTS idx_incidents_correlation ON incidents(correlation_id);
CREATE INDEX IF NOT EXISTS idx_incidents_started_at ON incidents(started_at DESC);

CREATE TRIGGER update_incidents_updated_at
    BEFORE UPDATE ON incidents
    FOR EACH ROW
    WHEN (OLD.* IS DISTINCT FROM NEW.*)
    EXECUTE FUNCTION update_updated_at_column();

-- ============================================================
-- 完成
-- ============================================================
SELECT 'TimescaleDB schema initialized successfully' AS status;
