# =============================================================================
# 统一多阶段 Dockerfile（业务 Python 服务）
# 各服务作为独立 target，共享 base 依赖层。
#   docker compose 通过 build.target 选择具体服务。
# frontend (Node/Nginx) 与 hermes-integration 因技术栈/目录不同，保留独立 Dockerfile。
# =============================================================================

# ============ 公共基础层 ============
FROM python:3.11-slim AS base

ENV DEBIAN_FRONTEND=noninteractive
ENV TZ=Asia/Shanghai

# 使用清华 Debian 源加速
RUN sed -i 's|http://deb.debian.org/debian|https://mirrors.tuna.tsinghua.edu.cn/debian|g' /etc/apt/sources.list.d/debian.sources && \
    sed -i 's|http://deb.debian.org/debian-security|https://mirrors.tuna.tsinghua.edu.cn/debian-security|g' /etc/apt/sources.list.d/debian.sources && \
    rm -f /etc/apt/apt.conf.d/docker-clean && \
    echo 'Binary::apt::APT::Keep-Downloaded-Packages "true";' > /etc/apt/apt.conf.d/keep-cache

WORKDIR /app

# 安装公共系统依赖（psycopg2 需要 libpq，curl 用于 healthcheck）
RUN apt-get update && \
    apt-get install -y --no-install-recommends curl libpq5 && \
    rm -rf /var/lib/apt/lists/*

# 安装公共基础依赖（各业务服务在此基础上叠加特有依赖）
COPY requirements-base.txt .
RUN pip install --no-cache-dir -r requirements-base.txt

# 创建 non-root 用户
RUN addgroup --system --gid 1001 appgroup && \
    adduser --system --uid 1001 --gid 1001 appgroup && \
    chown -R appuser:appgroup /app

# ============ Backend (MES REST API) ============
FROM base AS backend

USER appuser

COPY backend/ backend/
COPY adapters/ adapters/
COPY common/ common/

EXPOSE 8002

HEALTHCHECK --interval=30s --timeout=10s --retries=3 --start-period=20s \
    CMD curl -sf http://localhost:8002/health || exit 1

CMD ["uvicorn", "backend.api:app", "--host", "0.0.0.0", "--port", "8002"]

# ============ MCP Server ============
FROM base AS mcp

USER appuser

# 安装 MCP 特有依赖（fastmcp）
RUN pip install --no-cache-dir "fastmcp>=2.0,<3.0"

COPY mcp_server/ mcp_server/
COPY mfgbrain/ mfgbrain/
COPY adapters/ adapters/
COPY backend/ backend/
COPY config/ config/
COPY mock_gen/_utils.py mock_gen/_utils.py

EXPOSE 8001

CMD ["python", "-m", "mcp_server.server"]

# ============ MfgBrain ============
FROM base AS mfgbrain

USER appuser

# 安装 MfgBrain 特有依赖（jieba 分词）
RUN pip install --no-cache-dir "jieba>=0.42"

COPY mfgbrain/ mfgbrain/
COPY adapters/ adapters/
COPY config/ config/
COPY common/ common/

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=10s --retries=3 --start-period=30s \
    CMD curl -sf http://localhost:8080/health || exit 1

CMD ["python", "-m", "mfgbrain.api"]

# ============ Data Producer ============
FROM base AS producer

# 安装 procps 供健康检查 pgrep 使用（需 root 权限，装完切回 appuser）
USER root
RUN apt-get update && apt-get install -y --no-install-recommends procps && rm -rf /var/lib/apt/lists/*

USER appuser

COPY mock_gen/ mock_gen/
COPY adapters/ adapters/

CMD ["python", "-m", "mock_gen.producer", "--daemon", "--interval", "60", "--delta", "300"]

# ============ Embedding (多阶段剥离编译工具) ============
# BUGFIX 2026-06-30:
#   1) 从预编译 wheel 改为源码编译：abetlen 预编译 wheel 是 musl 链接的，slim (glibc) 缺少 libc.musl
#   2) 从 0.2.90 升级到 0.3.31：0.2.90 的 llama.cpp 不支持 Qwen3 架构
#      错误: "unknown model architecture: 'qwen3'"
# 编译工具 (cmake/gcc/g++) 仅在 builder 阶段使用，运行时镜像保持纯净 slim。
FROM python:3.11-slim AS embedding-builder
RUN apt-get update && \
    apt-get install -y --no-install-recommends cmake gcc g++ && \
    rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir --user \
    -i https://pypi.tuna.tsinghua.edu.cn/simple \
    --trusted-host pypi.tuna.tsinghua.edu.cn \
    llama-cpp-python[server]==0.3.31

FROM python:3.11-slim AS embedding
ENV PATH=/root/.local/bin:$PATH
ENV MODEL_PATH=/models/qwen_embedding_06/Qwen3-Embedding-0.6B-Q8_0.gguf
ENV PORT=8651
COPY --from=embedding-builder /root/.local /root/.local
EXPOSE 8651
CMD ["sh", "-c", "python -m llama_cpp.server --model ${MODEL_PATH} --embedding True --host 0.0.0.0 --port ${PORT}"]
