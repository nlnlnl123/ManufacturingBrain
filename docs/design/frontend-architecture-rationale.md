# 前端设计概述：选型理由与特殊技巧

> 适用系统：MfgBrain（MES 智能诊断前端）。文档聚焦「为什么这样选」「为什么不换别的」「用了哪些特殊技巧」，便于评审与交接。
> 源码位置：`frontend/`，构建产物经 nginx 托管（见 `Dockerfile.frontend` + `nginx.conf`）。

---

## 1. 技术栈一览

| 维度 | 选型 | 版本 |
|------|------|------|
| 框架 | React | 19.2.6 |
| 构建 | Vite（含 `@tailwindcss/vite`） | 8.x |
| 语言 | TypeScript | 5.9.3 |
| 样式 | Tailwind CSS v4（CSS-first，无 `tailwind.config.js`） | 4.1.x |
| 图表 | ECharts | 6.x |
| 图标 | lucide-react | 0.5xx |
| 路由 | react-router-dom（data router） | 7.x |
| 流式渲染 | react-markdown + remark-gfm | 9.x / 4.x |
| 宿主 | nginx:1.27-alpine（SPA + 反向代理） | — |

---

## 2. 为何这样选型（逐项）

**框架：React 19 而非 Vue / Svelte**
内部 MES 工具，团队以 React 栈为主，复用成本低。本项目有几个强 React 诉求：① LLM 流式回复需要精细的组件级状态与 effect 清理；② 全局聊天状态用 Context + `useReducer`，React 心智模型最顺；③ 19 的并发渲染对频繁 setState 的实时看板更稳。Vue 也能做，但本项目不值得换生态。

**构建：Vite 而非 Next.js / CRA**
这是**纯 SPA，部署在 nginx 之后、业务走反向代理**，不需要 SSR/RSC。Next.js 的 SSR、Server Component、流式 RSC 对本场景是过度设计，且 Docker 形态（Node 常驻）比「静态文件 + nginx」更重。CRA 已官方废弃。Vite 提供秒级 HMR、原生 ESM、最简单的「构建→nginx 静态托管」链路。

**样式：Tailwind v4 而非 v3 / CSS Modules / styled-components**
v4 是 CSS-first：设计令牌写在 `src/index.css` 的 `@theme` 里，不再有 `tailwind.config.js`；底层 Oxide 引擎 + Lightning CSS 编译更快。关键收益是**令牌即 CSS 变量**——`--color-accent` 等能直接喂给 ECharts 内联样式（图表与 UI 共享同一套配色），这是 CSS Modules / styled-components 很难低成本做到的。

**图表：ECharts 而非 Recharts / Chart.js / visx**
工业传感器是**异量纲多序列**（温度 °C、振动 mm/s、电流 A、压力 MPa 同屏）。需要：每路独立 Y 轴（多轴 `offset` 排布）、基线上下带、dataZoom 缩放、LTTB 降采样扛大体量时序。Recharts 多 Y 轴与 canvas 性能弱；Chart.js 交互定制有限；visx 太底层要自己画。ECharts 一次满足。

**通信：SSE（聊天）+ WebSocket（报警）分流**
聊天是「服务端流式吐 token」，用 `fetch` + `ReadableStream` 自解析 SSE，以便随时 `AbortController` 中止、可带自定义头。报警是「服务端单向推送」，用原生 `WebSocket`（经 nginx `wss` 升级），简单且能 `onmessage` 直接进 state。两者职责分离，互不拖累。

**部署：nginx 而非 Caddy / 后端框架吐静态**
nginx 在本项目同时承担四件事：静态托管、SPA fallback（`try_files` 回 `index.html`）、反向代理到后端 `/api`、安全头（CSP + 关闭缓冲以放行 SSE/WS），alpine 镜像极小且久经考验。

---

## 3. 为何不用其他方案（对照）

| 被否方案 | 否决原因 |
|----------|----------|
| Next.js | SSR/RSC 对本 SPA 过度，Docker 形态更重，收益为零 |
| CRA | 已废弃，构建慢 |
| Tailwind v3 | 需 `tailwind.config.js`；令牌无法即开即用于 ECharts 内联 |
| styled-components / CSS Modules | 运行时开销或无法与图表共享令牌 |
| Recharts | 多 Y 轴与大数据量 canvas 性能不足 |
| 单一 EventSource 做报警 | 报警需双向/重连可控，WS 更合适；且需 `wss` 升级 |
| 后端 Express 吐静态 | 不如 nginx 轻、不如其反向代理/安全头开箱即用 |

---

## 4. 特殊前端技巧

1. **全局聊天状态（Context + `useReducer`）** — `stores/ChatContext.tsx` 把 `messages / isLoading / input` 提升为全局，解决早期「路由切换组件卸载导致对话丢失」的 bug（原先用本地 `useState`）。`main.tsx` 包一层 Provider，所有页面共享。

2. **流式 SSE + `AbortController` 清理** — `ChatPage.tsx` 用 `fetch` 读 `response.body` 的 `ReadableStream`，逐 chunk 解析 `data:` 累加到消息；`useEffect` 的 cleanup 里 `abort()` 并取消，避免组件卸载后 setState（内存泄漏 + React 警告）。

3. **ECharts 多 Y 轴 / 异量纲叠加** — `TrendsPage.tsx` 为每个传感器动态生成一条 `yAxis`，用 `offset`（`(i-1)*64`）横向排开、`position` 左右交替，彻底解决「不同量纲被压扁到一条轴」的问题；基线带复用第 0 路量纲。

4. **`echarts.YAXisOption` 的 `any[]` 绕过** — v6 中 `YAXisOption` 是 `declare type` 不可 import，用 `any[]` 声明 `yAxes` 绕过 tsc 类型检查（见 `TrendsPage.tsx` 注释），保留类型检查严格性的同时不卡构建。

5. **`sampling: 'lttb'` + canvas 渲染** — 大体量时序用 LTTB 降采样，canvas renderer，`resize` 监听自适应，避免卡顿。

6. **主题系统（`.dark` + CSS 变量）** — `hooks/useTheme.ts` 切 `document.documentElement.classList('dark')` 并 localStorage 持久化；`index.css` 的 `@theme` 令牌在 `.dark` 下覆盖，实现亮/暗双主题，且同一套变量驱动 ECharts 配色。

7. **WebSocket 报警：指数退避重连 + 优雅降级** — `hooks/useAlarms.ts` 上限 5 次重连、延迟随次数倍增（`2s * attempt`）；`isMountedRef` 防卸载后误 setState；按 `window.location.protocol` 自动选 `wss/ws`；构造失败静默降级不崩溃。

8. **`react-markdown` 自定义组件映射** — `components/MarkdownContent.tsx` 把 LLM 返回的 Markdown 逐一映射到设计令牌（表格 `.panel`、行内 code、blockquote、列表 marker），并启用 GFM，使 AI 回复排版与看板风格统一。

9. **设计令牌工具类（terminal/brutalist 风）** — `index.css` 在 `@layer utilities` 里固化 `.panel / .label-terminal / .status-strip / .readout / .btn-brutal / .scrollbar-thin` 等，配合 `font-variant-numeric: tabular-nums` 让数字等宽对齐，形成统一的「暖灰单色 + 赤陶强调」工业终端视觉。

10. **防抖拉取 + 轮询自刷新** — `TrendsPage.tsx` 用 300ms `setTimeout` 去抖请求，并以 15s `setInterval` 自动刷新曲线与 KPI（兼顾实时性与后端压力），可一键暂停。

11. **nginx 关键头** — `nginx.conf` 设 `X-Accel-Buffering: no` + `proxy_buffering off` + `proxy_read_timeout 3600s` 放行 SSE/WS；`Content-Security-Policy` 收敛外链；`HEALTHCHECK` 探活；`location /` 用 `try_files` 做 SPA fallback。

---

## 5. 部署与热更新流程

多阶段 Docker：`builder` 阶段 `npm ci` + `npm run build`（依赖层缓存命中），`nginx` 阶段只拷 `dist/`。

前端改代码**无需重建镜像**（见运维记忆）：
1. 宿主 `cd frontend && npm run build`；
2. `docker cp` 把 `dist/index.html` 与 `dist/assets/*` 复制到 `frontend-dev` 容器 `/usr/share/nginx/html/`（文件名带 hash，按实际名复制）；
3. `docker exec frontend-dev nginx -s reload`；
4. 浏览器 `Ctrl+Shift+R` 强刷（或 URL 加 `?nocache=时间戳`）。

> 构建/部署 < 30 秒，适合高频迭代。注意 `tsc` 类型检查在 `build` 阶段强制通过，所以 `any[]` 绕过法必须保证编译无错。
