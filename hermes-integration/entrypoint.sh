#!/bin/sh
# Hermes Agent entrypoint: register API credentials before starting server

# 强制设置模型和 provider，防止 Hermes 内部状态覆盖 config.yaml
export HERMES_MODEL=mimo-v2.5
export HERMES_PROVIDER=xiaomi

# 仅注册 xiaomi (MiMo) API key，避免注册多个 provider 导致默认 provider 被覆盖
if [ -n "$XIAOMI_API_KEY" ]; then
    hermes auth add xiaomi --type api-key --api-key "$XIAOMI_API_KEY" --label XIAOMI_API_KEY 2>/dev/null || true
fi

# Start the web adapter
exec python -m uvicorn hermes.web_adapter:app --host 0.0.0.0 --port 8650
