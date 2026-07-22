# MfgBrain 前端

## 技术栈

- React 19 + TypeScript
- Vite 8
- Tailwind CSS 4
- React Router DOM
- ECharts
- Lucide React Icons

## 开发

```bash
npm install
npm run dev
```

开发服务器运行在 http://localhost:5173/

## 构建

```bash
npm run build
```

构建产物输出到 `dist/` 目录。

## 页面

| 路由 | 页面 | 说明 |
|------|------|------|
| `/` | 智能诊断 | Hermes Agent 对话界面，SSE 流式输出 |
| `/equipment` | 设备状态 | 设备列表、状态筛选、OEE/MTBF/MTTR 指标 |
| `/knowledge-graph` | 知识图谱 | Canvas 可视化，支持缩放/拖拽 |
| `/workorders` | 工单管理 | 工单表格，状态/优先级筛选 |
| `/trends` | 趋势分析 | ECharts 传感器趋势图，阈值告警 |

## 代理配置

Vite 开发服务器代理：
- `/api/mfgbrain` → `http://localhost:8080` (MfgBrain API)
- `/api/hermes` → `http://localhost:8650` (Hermes Web Adapter)
