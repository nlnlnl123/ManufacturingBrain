// ============================================================
// Neo4j 知识图谱初始化脚本
// 制造业智能决策助手 - 阶段1基础设施
// ============================================================
// 重要：每条语句必须自包含，不依赖跨语句变量引用
// 关系创建使用 MATCH + MERGE 模式，通过唯一键定位节点
// ============================================================

// ============================================================
// 1. 创建约束 (唯一性)
// ============================================================
CREATE CONSTRAINT equipment_id IF NOT EXISTS
    FOR (e:Equipment) REQUIRE e.equipment_id IS UNIQUE;

CREATE CONSTRAINT alarm_code_unique IF NOT EXISTS
    FOR (a:AlarmCode) REQUIRE a.code IS UNIQUE;

CREATE CONSTRAINT fault_pattern_id IF NOT EXISTS
    FOR (fp:FaultPattern) REQUIRE fp.pattern_id IS UNIQUE;

CREATE CONSTRAINT workorder_id_unique IF NOT EXISTS
    FOR (w:WorkOrder) REQUIRE w.workorder_id IS UNIQUE;

CREATE CONSTRAINT spare_part_id IF NOT EXISTS
    FOR (sp:SparePart) REQUIRE sp.part_id IS UNIQUE;

CREATE CONSTRAINT workshop_name IF NOT EXISTS
    FOR (ws:Workshop) REQUIRE ws.name IS UNIQUE;

CREATE CONSTRAINT production_line_code IF NOT EXISTS
    FOR (pl:ProductionLine) REQUIRE pl.line_code IS UNIQUE;

// ============================================================
// 2. 创建 Workshop 和 ProductionLine 节点
// ============================================================
MERGE (wsA:Workshop {name: 'A车间', code: 'WS-A'})
    SET wsA.area = '加工区', wsA.manager = '刘主任'

MERGE (wsB:Workshop {name: 'B车间', code: 'WS-B'})
    SET wsB.area = '注塑区', wsB.manager = '陈主任'

MERGE (plA03:ProductionLine {line_code: 'A-03', name: 'A车间3号产线'})
    SET plA03.capacity = 500, plA03.shift_count = 2

MERGE (plB01:ProductionLine {line_code: 'B-01', name: 'B车间1号产线'})
    SET plB01.capacity = 2000, plB01.shift_count = 3

// 建立关系（自包含 MATCH+MERGE）
MATCH (pl:ProductionLine {line_code: 'A-03'}), (ws:Workshop {code: 'WS-A'})
MERGE (pl)-[:LOCATED_IN]->(ws)

MATCH (pl:ProductionLine {line_code: 'B-01'}), (ws:Workshop {code: 'WS-B'})
MERGE (pl)-[:LOCATED_IN]->(ws)

// ============================================================
// 3. 创建设备节点
// ============================================================
MERGE (e1:Equipment {equipment_id: 'A-03-001'})
    SET e1.name = '3号数控机床',
        e1.model = 'VMC-850',
        e1.manufacturer = 'DMG MORI',
        e1.install_date = date('2022-03-15'),
        e1.location = 'A车间-3号产线',
        e1.status = 'running',
        e1.health_score = 87.5,
        e1.runtime_hours = 12480,
        e1.last_maintenance_date = date('2026-06-01'),
        e1.next_planned_maintenance = date('2026-07-01'),
        e1.critical_level = 1,
        e1.sensors = ['temperature', 'vibration', 'spindle_load', 'current']

MERGE (e2:Equipment {equipment_id: 'A-03-002'})
    SET e2.name = '4号数控机床',
        e2.model = 'VMC-850',
        e2.manufacturer = 'DMG MORI',
        e2.install_date = date('2022-03-15'),
        e2.location = 'A车间-3号产线',
        e2.status = 'running',
        e2.health_score = 92.0,
        e2.runtime_hours = 11800,
        e2.last_maintenance_date = date('2026-05-20'),
        e2.next_planned_maintenance = date('2026-06-20'),
        e2.critical_level = 1,
        e2.sensors = ['temperature', 'vibration', 'spindle_load']

MERGE (e3:Equipment {equipment_id: 'A-03-003'})
    SET e3.name = '5号加工中心',
        e3.model = 'HCN-5000',
        e3.manufacturer = 'Mazak',
        e3.install_date = date('2021-08-20'),
        e3.location = 'A车间-3号产线',
        e3.status = 'standby',
        e3.health_score = 95.0,
        e3.runtime_hours = 15600,
        e3.last_maintenance_date = date('2026-05-15'),
        e3.next_planned_maintenance = date('2026-07-15'),
        e3.critical_level = 2,
        e3.sensors = ['temperature', 'pressure', 'flow_rate']

MERGE (e4:Equipment {equipment_id: 'B-01-001'})
    SET e4.name = '1号注塑机',
        e4.model = 'JM-800',
        e4.manufacturer = '海天',
        e4.install_date = date('2020-05-10'),
        e4.location = 'B车间-1号产线',
        e4.status = 'running',
        e4.health_score = 78.0,
        e4.runtime_hours = 28500,
        e4.last_maintenance_date = date('2026-06-10'),
        e4.next_planned_maintenance = date('2026-07-10'),
        e4.critical_level = 1,
        e4.sensors = ['temperature', 'pressure', 'clamping_force']

MERGE (e5:Equipment {equipment_id: 'B-01-002'})
    SET e5.name = '2号注塑机',
        e5.model = 'JM-800',
        e5.manufacturer = '海天',
        e5.install_date = date('2020-05-10'),
        e5.location = 'B车间-1号产线',
        e5.status = 'maintenance',
        e5.health_score = 65.0,
        e5.runtime_hours = 27200,
        e5.last_maintenance_date = date('2026-06-14'),
        e5.next_planned_maintenance = date('2026-07-14'),
        e5.critical_level = 1,
        e5.sensors = ['temperature', 'pressure', 'clamping_force']

// 建立设备和产线关系（自包含）
MATCH (e:Equipment {equipment_id: 'A-03-001'}), (pl:ProductionLine {line_code: 'A-03'})
MERGE (e)-[:BELONGS_TO_LINE]->(pl)

MATCH (e:Equipment {equipment_id: 'A-03-002'}), (pl:ProductionLine {line_code: 'A-03'})
MERGE (e)-[:BELONGS_TO_LINE]->(pl)

MATCH (e:Equipment {equipment_id: 'A-03-003'}), (pl:ProductionLine {line_code: 'A-03'})
MERGE (e)-[:BELONGS_TO_LINE]->(pl)

MATCH (e:Equipment {equipment_id: 'B-01-001'}), (pl:ProductionLine {line_code: 'B-01'})
MERGE (e)-[:BELONGS_TO_LINE]->(pl)

MATCH (e:Equipment {equipment_id: 'B-01-002'}), (pl:ProductionLine {line_code: 'B-01'})
MERGE (e)-[:BELONGS_TO_LINE]->(pl)

// ============================================================
// 4. 创建报警代码节点
// ============================================================
MERGE (a1:AlarmCode {code: 'TEMP_HIGH_01'})
    SET a1.category = 'temperature',
        a1.level = 3,
        a1.description = '主轴温度超过80°C',
        a1.threshold_value = 80.0,
        a1.unit = '°C',
        a1.possible_causes = ['冷却液不足', '轴承磨损', '环境温度过高', '冷却液泵故障'],
        a1.standard_response = '立即停机检查冷却系统'

MERGE (a2:AlarmCode {code: 'VIB_WARN_01'})
    SET a2.category = 'vibration',
        a2.level = 2,
        a2.description = '振动值超过预警阈值',
        a2.threshold_value = 4.5,
        a2.unit = 'mm/s',
        a2.possible_causes = ['轴承磨损', '刀具不平衡', '地基松动', '联轴器损坏'],
        a2.standard_response = '检查轴承和刀具状态'

MERGE (a3:AlarmCode {code: 'PRES_LOW_01'})
    SET a3.category = 'pressure',
        a3.level = 3,
        a3.description = '注塑压力低于设定值',
        a3.threshold_value = 70.0,
        a3.unit = 'MPa',
        a3.possible_causes = ['液压泵故障', '密封件老化', '油路堵塞', '蓄能器失效'],
        a3.standard_response = '检查液压系统'

MERGE (a4:AlarmCode {code: 'CUR_HIGH_01'})
    SET a4.category = 'current',
        a4.level = 2,
        a4.description = '主轴电流异常升高',
        a4.threshold_value = 20.0,
        a4.unit = 'A',
        a4.possible_causes = ['负载过大', '轴承卡死', '电机故障', '变频器异常'],
        a4.standard_response = '检查负载和电机状态'

// 建立设备和报警关系（自包含）
MATCH (e:Equipment {equipment_id: 'A-03-001'}), (a:AlarmCode {code: 'TEMP_HIGH_01'})
MERGE (e)-[:HAS_ALARM {frequency_30d: 3, last_triggered: datetime('2026-06-16T08:30:00')}]->(a)

MATCH (e:Equipment {equipment_id: 'A-03-001'}), (a:AlarmCode {code: 'VIB_WARN_01'})
MERGE (e)-[:HAS_ALARM {frequency_30d: 5, last_triggered: datetime('2026-06-16T06:00:00')}]->(a)

MATCH (e:Equipment {equipment_id: 'B-01-002'}), (a:AlarmCode {code: 'PRES_LOW_01'})
MERGE (e)-[:HAS_ALARM {frequency_30d: 1, last_triggered: datetime('2026-06-15T14:00:00')}]->(a)

MATCH (e:Equipment {equipment_id: 'A-03-002'}), (a:AlarmCode {code: 'TEMP_HIGH_01'})
MERGE (e)-[:HAS_ALARM {frequency_30d: 2, last_triggered: datetime('2026-06-14T10:00:00')}]->(a)

// ============================================================
// 5. 创建故障模式节点
// ============================================================
MERGE (fp1:FaultPattern {pattern_id: 'FP-2024-001'})
    SET fp1.name = '主轴高温导致精度下降',
        fp1.symptoms = ['温度异常升高', '加工精度超差', '异响'],
        fp1.root_causes = ['冷却液泵故障', '主轴轴承磨损', '冷却管路堵塞'],
        fp1.solutions = ['更换冷却液泵', '更换主轴轴承', '清洗冷却管路'],
        fp1.estimated_repair_time_minutes = 120,
        fp1.required_skills = ['机械维修', '电气维修'],
        fp1.frequency_30d = 3,
        fp1.success_rate = 0.92,
        fp1.last_occurrence = date('2026-05-20'),
        fp1.source = 'historical_data'

MERGE (fp2:FaultPattern {pattern_id: 'FP-2024-002'})
    SET fp2.name = '振动异常导致表面粗糙度不良',
        fp2.symptoms = ['振动值升高', '加工表面粗糙', '刀具寿命缩短'],
        fp2.root_causes = ['主轴轴承磨损', '刀具不平衡', '联轴器松动'],
        fp2.solutions = ['更换主轴轴承', '重新平衡刀具', '紧固联轴器'],
        fp2.estimated_repair_time_minutes = 90,
        fp2.required_skills = ['机械维修'],
        fp2.frequency_30d = 5,
        fp2.success_rate = 0.88,
        fp2.last_occurrence = date('2026-06-10'),
        fp2.source = 'historical_data'

MERGE (fp3:FaultPattern {pattern_id: 'FP-2024-003'})
    SET fp3.name = '液压系统压力不足',
        fp3.symptoms = ['压力低于设定值', '产品填充不足', '成型周期延长'],
        fp3.root_causes = ['液压泵磨损', '密封件老化', '油路泄漏'],
        fp3.solutions = ['更换液压泵', '更换密封件', '检修油路'],
        fp3.estimated_repair_time_minutes = 180,
        fp3.required_skills = ['液压维修', '电气维修'],
        fp3.frequency_30d = 2,
        fp3.success_rate = 0.95,
        fp3.last_occurrence = date('2026-06-14'),
        fp3.source = 'historical_data'

MERGE (fp4:FaultPattern {pattern_id: 'FP-2024-004'})
    SET fp4.name = '电流异常升高导致停机',
        fp4.symptoms = ['电流异常', '电机发热', '变频器报警'],
        fp4.root_causes = ['轴承卡死', '负载突变', '电机绕组短路'],
        fp4.solutions = ['更换轴承', '检查负载', '维修电机'],
        fp4.estimated_repair_time_minutes = 240,
        fp4.required_skills = ['电气维修', '机械维修'],
        fp4.frequency_30d = 1,
        fp4.success_rate = 0.85,
        fp4.last_occurrence = date('2026-05-28'),
        fp4.source = 'expert_input'

// 建立报警和故障模式匹配关系（自包含）
MATCH (a:AlarmCode {code: 'TEMP_HIGH_01'}), (fp:FaultPattern {pattern_id: 'FP-2024-001'})
MERGE (a)-[:MATCHES_PATTERN {confidence: 0.92, match_type: 'direct'}]->(fp)

MATCH (a:AlarmCode {code: 'TEMP_HIGH_01'}), (fp:FaultPattern {pattern_id: 'FP-2024-004'})
MERGE (a)-[:MATCHES_PATTERN {confidence: 0.75, match_type: 'indirect'}]->(fp)

MATCH (a:AlarmCode {code: 'VIB_WARN_01'}), (fp:FaultPattern {pattern_id: 'FP-2024-002'})
MERGE (a)-[:MATCHES_PATTERN {confidence: 0.88, match_type: 'direct'}]->(fp)

MATCH (a:AlarmCode {code: 'PRES_LOW_01'}), (fp:FaultPattern {pattern_id: 'FP-2024-003'})
MERGE (a)-[:MATCHES_PATTERN {confidence: 0.95, match_type: 'direct'}]->(fp)

MATCH (a:AlarmCode {code: 'CUR_HIGH_01'}), (fp:FaultPattern {pattern_id: 'FP-2024-004'})
MERGE (a)-[:MATCHES_PATTERN {confidence: 0.85, match_type: 'direct'}]->(fp)

// ── 直接设备-故障模式关系 ─────────────────────────────
// 确保 subgraph 查询在 depth=1 即可返回故障模式
// 关系映射基于各设备已关联报警码→MATCHES_PATTERN 的链条
MATCH (e:Equipment {equipment_id: 'A-03-001'}), (fp:FaultPattern {pattern_id: 'FP-2024-001'})
MERGE (e)-[:HAS_FAULT_PATTERN {confidence: 0.92, match_type: 'alarm_derived'}]->(fp)

MATCH (e:Equipment {equipment_id: 'A-03-001'}), (fp:FaultPattern {pattern_id: 'FP-2024-002'})
MERGE (e)-[:HAS_FAULT_PATTERN {confidence: 0.88, match_type: 'alarm_derived'}]->(fp)

MATCH (e:Equipment {equipment_id: 'A-03-001'}), (fp:FaultPattern {pattern_id: 'FP-2024-004'})
MERGE (e)-[:HAS_FAULT_PATTERN {confidence: 0.75, match_type: 'alarm_derived'}]->(fp)

MATCH (e:Equipment {equipment_id: 'A-03-002'}), (fp:FaultPattern {pattern_id: 'FP-2024-001'})
MERGE (e)-[:HAS_FAULT_PATTERN {confidence: 0.85, match_type: 'alarm_derived'}]->(fp)

MATCH (e:Equipment {equipment_id: 'B-01-002'}), (fp:FaultPattern {pattern_id: 'FP-2024-003'})
MERGE (e)-[:HAS_FAULT_PATTERN {confidence: 0.95, match_type: 'alarm_derived'}]->(fp)

// ============================================================
// 6. 创建备件节点
// ============================================================
MERGE (sp1:SparePart {part_id: 'SP-BEARING-001'})
    SET sp1.name = '主轴轴承 7208AC',
        sp1.category = '轴承',
        sp1.specification = '40×80×18mm',
        sp1.manufacturer = 'SKF',
        sp1.unit_price = 450.00,
        sp1.stock_quantity = 12,
        sp1.safety_stock = 5,
        sp1.warehouse_location = 'A库-B区-03架',
        sp1.lead_time_days = 7

MERGE (sp2:SparePart {part_id: 'SP-PUMP-001'})
    SET sp2.name = '冷却液泵 CP-25',
        sp2.category = '泵类',
        sp2.specification = '25L/min',
        sp2.manufacturer = '格兰富',
        sp2.unit_price = 1200.00,
        sp2.stock_quantity = 3,
        sp2.safety_stock = 2,
        sp2.warehouse_location = 'A库-C区-01架',
        sp2.lead_time_days = 14

MERGE (sp3:SparePart {part_id: 'SP-BELT-001'})
    SET sp3.name = '同步带 HTD-8M',
        sp3.category = '传动件',
        sp3.specification = '8M-1200-30mm',
        sp3.manufacturer = '盖茨',
        sp3.unit_price = 180.00,
        sp3.stock_quantity = 20,
        sp3.safety_stock = 10,
        sp3.warehouse_location = 'A库-A区-05架',
        sp3.lead_time_days = 5

MERGE (sp4:SparePart {part_id: 'SP-HEATER-001'})
    SET sp4.name = '加热圈 220V-2KW',
        sp4.category = '加热元件',
        sp4.specification = 'φ50×80mm',
        sp4.manufacturer = '国产',
        sp4.unit_price = 350.00,
        sp4.stock_quantity = 8,
        sp4.safety_stock = 4,
        sp4.warehouse_location = 'B库-A区-02架',
        sp4.lead_time_days = 3

// 建立故障模式需要备件关系（自包含）
MATCH (fp:FaultPattern {pattern_id: 'FP-2024-001'}), (sp:SparePart {part_id: 'SP-PUMP-001'})
MERGE (fp)-[:NEEDS_PART {quantity: 1, priority: 1}]->(sp)

MATCH (fp:FaultPattern {pattern_id: 'FP-2024-001'}), (sp:SparePart {part_id: 'SP-BEARING-001'})
MERGE (fp)-[:NEEDS_PART {quantity: 2, priority: 2}]->(sp)

MATCH (fp:FaultPattern {pattern_id: 'FP-2024-002'}), (sp:SparePart {part_id: 'SP-BEARING-001'})
MERGE (fp)-[:NEEDS_PART {quantity: 2, priority: 1}]->(sp)

MATCH (fp:FaultPattern {pattern_id: 'FP-2024-002'}), (sp:SparePart {part_id: 'SP-BELT-001'})
MERGE (fp)-[:NEEDS_PART {quantity: 1, priority: 2}]->(sp)

MATCH (fp:FaultPattern {pattern_id: 'FP-2024-003'}), (sp:SparePart {part_id: 'SP-PUMP-001'})
MERGE (fp)-[:NEEDS_PART {quantity: 1, priority: 1}]->(sp)

MATCH (fp:FaultPattern {pattern_id: 'FP-2024-004'}), (sp:SparePart {part_id: 'SP-BEARING-001'})
MERGE (fp)-[:NEEDS_PART {quantity: 2, priority: 1}]->(sp)

// 建立设备使用备件关系（自包含）
MATCH (e:Equipment {equipment_id: 'A-03-001'}), (sp:SparePart {part_id: 'SP-BEARING-001'})
MERGE (e)-[:USES_PART {position: '主轴'}]->(sp)

MATCH (e:Equipment {equipment_id: 'A-03-001'}), (sp:SparePart {part_id: 'SP-PUMP-001'})
MERGE (e)-[:USES_PART {position: '冷却系统'}]->(sp)

MATCH (e:Equipment {equipment_id: 'A-03-002'}), (sp:SparePart {part_id: 'SP-BEARING-001'})
MERGE (e)-[:USES_PART {position: '主轴'}]->(sp)

MATCH (e:Equipment {equipment_id: 'B-01-001'}), (sp:SparePart {part_id: 'SP-HEATER-001'})
MERGE (e)-[:USES_PART {position: '加热系统'}]->(sp)

MATCH (e:Equipment {equipment_id: 'B-01-002'}), (sp:SparePart {part_id: 'SP-HEATER-001'})
MERGE (e)-[:USES_PART {position: '加热系统'}]->(sp)

// ============================================================
// 7. 创建工单节点
// ============================================================
MERGE (w1:WorkOrder {workorder_id: 'WO-2024-0616-001'})
    SET w1.type = 'production',
        w1.status = 'in_progress',
        w1.priority = 2,
        w1.equipment_id = 'A-03-001',
        w1.description = 'A产品批量加工-500件',
        w1.planned_start = datetime('2026-06-16T08:00:00'),
        w1.planned_end = datetime('2026-06-16T16:00:00'),
        w1.assigned_to = '张师傅'

MERGE (w2:WorkOrder {workorder_id: 'WO-2024-0616-002'})
    SET w2.type = 'production',
        w2.status = 'in_progress',
        w2.priority = 3,
        w2.equipment_id = 'A-03-002',
        w2.description = 'B产品试制-50件',
        w2.planned_start = datetime('2026-06-16T08:00:00'),
        w2.planned_end = datetime('2026-06-16T16:00:00'),
        w2.assigned_to = '李师傅'

MERGE (w3:WorkOrder {workorder_id: 'WO-2024-0616-003'})
    SET w3.type = 'production',
        w3.status = 'in_progress',
        w3.priority = 1,
        w3.equipment_id = 'B-01-001',
        w3.description = 'C产品注塑-2000件',
        w3.planned_start = datetime('2026-06-16T08:00:00'),
        w3.planned_end = datetime('2026-06-16T20:00:00'),
        w3.assigned_to = '王师傅'

MERGE (w4:WorkOrder {workorder_id: 'WO-REPAIR-2024-001'})
    SET w4.type = 'emergency_repair',
        w4.status = 'completed',
        w4.priority = 1,
        w4.equipment_id = 'A-03-001',
        w4.description = '主轴温度异常维修',
        w4.planned_start = datetime('2026-05-20T09:00:00'),
        w4.planned_end = datetime('2026-05-20T12:00:00'),
        w4.actual_start = datetime('2026-05-20T09:15:00'),
        w4.actual_end = datetime('2026-05-20T11:30:00'),
        w4.assigned_to = '赵师傅',
        w4.root_cause = '冷却液泵故障',
        w4.solution = '更换冷却液泵'

// 建立设备和工单关系（自包含）
MATCH (e:Equipment {equipment_id: 'A-03-001'}), (w:WorkOrder {workorder_id: 'WO-2024-0616-001'})
MERGE (e)-[:HAS_WORKORDER {current: true}]->(w)

MATCH (e:Equipment {equipment_id: 'A-03-002'}), (w:WorkOrder {workorder_id: 'WO-2024-0616-002'})
MERGE (e)-[:HAS_WORKORDER {current: true}]->(w)

MATCH (e:Equipment {equipment_id: 'B-01-001'}), (w:WorkOrder {workorder_id: 'WO-2024-0616-003'})
MERGE (e)-[:HAS_WORKORDER {current: true}]->(w)

MATCH (e:Equipment {equipment_id: 'A-03-001'}), (w:WorkOrder {workorder_id: 'WO-REPAIR-2024-001'})
MERGE (e)-[:HAS_WORKORDER {current: false}]->(w)

// 建立工单解决故障模式关系（自包含）
MATCH (w:WorkOrder {workorder_id: 'WO-REPAIR-2024-001'}), (fp:FaultPattern {pattern_id: 'FP-2024-001'})
MERGE (w)-[:SOLVED_BY {confirmed: true, actual_root_cause: '冷却液泵故障', repair_time_minutes: 135}]->(fp)

// ============================================================
// 8. 创建相似设备关系（自包含）
// ============================================================
MATCH (e1:Equipment {equipment_id: 'A-03-001'}), (e2:Equipment {equipment_id: 'A-03-002'})
MERGE (e1)-[:SIMILAR_TO {similarity_type: 'same_model', score: 1.0}]->(e2)

MATCH (e4:Equipment {equipment_id: 'B-01-001'}), (e5:Equipment {equipment_id: 'B-01-002'})
MERGE (e4)-[:SIMILAR_TO {similarity_type: 'same_model', score: 1.0}]->(e5)
