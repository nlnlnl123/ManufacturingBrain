# =============================================================================
# Hermes Agent Web Adapter — Docker Image
# =============================================================================
# 包含: Hermes Agent CLI + Web Adapter (FastAPI)
# 用法:
#   docker build -t hermes-mfg-adapter -f hermes-integration/Dockerfile .
#   docker run -p 8650:8650 -p 8001:8001 --env-file .env hermes-mfg-adapter
# =============================================================================

FROM python:3.11-slim AS base

ENV DEBIAN_FRONTEND=noninteractive
ENV TZ=Asia/Shanghai
# 设置运行用户 HOME，避免 uv 等工具尝试写入 /nonexistent
ENV HOME=/home/appuser
# 设置 pip 默认使用清华 PyPI 镜像，避免后续 pip install 访问 pypi.org 超时
ENV PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple
ENV PIP_TRUSTED_HOST=pypi.tuna.tsinghua.edu.cn

# 使用清华 Debian 源加速（trixie 版）
RUN sed -i 's|http://deb.debian.org/debian|https://mirrors.tuna.tsinghua.edu.cn/debian|g' /etc/apt/sources.list.d/debian.sources && \
    sed -i 's|http://deb.debian.org/debian-security|https://mirrors.tuna.tsinghua.edu.cn/debian-security|g' /etc/apt/sources.list.d/debian.sources && \
    apt-get update && apt-get install -y --no-install-recommends \
    curl \
    git \
    ripgrep \
    ffmpeg \
    && rm -rf /var/lib/apt/lists/*

# 安装 uv（可选加速工具，失败不影响主流程）
RUN pip install --no-cache-dir uv || true

WORKDIR /app

# =============================================================================
# 阶段1: 安装 Python 依赖
# =============================================================================
FROM base AS deps

COPY requirements-base.txt requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# =============================================================================
# 阶段2: 安装 Hermes Agent
# =============================================================================
FROM deps AS hermes

ENV HERMES_HOME=/home/appuser/.hermes
ENV PATH="/home/appuser/.local/bin:${PATH}"

# 安装 Hermes Agent：优先使用 PyPI，失败再回退到官方 install.sh
RUN pip install --no-cache-dir hermes-agent || \
    (echo "PyPI install failed, trying official install.sh" && \
     curl -fsSL --connect-timeout 30 --max-time 120 \
       https://raw.githubusercontent.com/NousResearch/hermes-agent/main/scripts/install.sh | bash)

# =============================================================================
# 阶段3: 复制应用代码
# =============================================================================
FROM hermes AS app

# 复制 Hermes 集成配置
COPY hermes-integration/SOUL.md /home/appuser/.hermes/SOUL.md
COPY hermes-integration/USER.md /home/appuser/.hermes/memories/USER.md
COPY hermes-integration/MEMORY.md /home/appuser/.hermes/memories/MEMORY.md
COPY hermes-integration/config.yaml /home/appuser/.hermes/config.yaml
COPY hermes-integration/auth.json /home/appuser/.hermes/auth.json
COPY hermes-integration/skills/ /home/appuser/.hermes/skills/
COPY hermes-integration/AGENTS.md /home/appuser/.hermes/AGENTS.md

# 复制应用代码
COPY hermes/ ./hermes/
COPY mcp_server/ ./mcp_server/
COPY mfgbrain/ ./mfgbrain/
COPY adapters/ ./adapters/
COPY backend/ ./backend/

# MCP Server 配置
ENV MCP_SERVER_HOST=0.0.0.0
ENV MCP_SERVER_PORT=8001
ENV HERMES_WEB_HOST=0.0.0.0
ENV HERMES_WEB_PORT=8650

# 健康检查
HEALTHCHECK --interval=30s --timeout=10s --retries=3 \
    CMD curl -sf http://localhost:8650/health || exit 1

EXPOSE 8650

# 创建 non-root 用户
RUN addgroup --system --gid 1001 appgroup && \
    adduser --system --uid 1001 --gid 1001 appuser && \
    mkdir -p /home/appuser/.hermes /home/appuser/.cache && \
    chown -R appuser:appgroup /app /home/appuser

# 显式安装 Anthropic provider 依赖，避免 Hermes 运行时动态安装失败
RUN pip install --no-cache-dir anthropic>=0.39.0

USER appuser

# 启动 Web Adapter
CMD ["python", "-m", "uvicorn", "hermes.web_adapter:app", \
     "--host", "0.0.0.0", "--port", "8650"]
