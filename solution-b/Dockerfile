# Solution B - Ray Serve + vLLM CPU All-in-One 容器
#
# 架構:
#   一個 Docker 容器內包含:
#   ├── Ray Head Node (自動啟動)
#   │   ├── Ray Serve Controller
#   │   ├── HTTP Proxy (port 8000)
#   │   └── Ray Dashboard (port 8265)
#   ├── VLLMGateway Deployment (FastAPI 入口)
#   └── VLLMModelManager Deployment (vLLM 引擎管理)
#
# 基於已構建的 vLLM CPU 映像（solution-a/vllm-cpu/Dockerfile）
# 避免重複從源碼編譯 vLLM（需 30+ 分鐘）

FROM vllm-cpu:latest

# 重置 entrypoint（vllm-cpu 映像的 ENTRYPOINT 是 ["vllm", "serve"]）
ENTRYPOINT []

# 安裝 Ray Serve 和其他依賴
RUN pip install --no-cache-dir \
    "ray[serve]>=2.9.0" \
    pyyaml \
    fastapi \
    uvicorn

# 設定 Python 路徑（讓 src/ 下的模組可以互相 import）
ENV PYTHONPATH=/app/src
ENV PYTHONUNBUFFERED=1
# 讓 Ray Serve HTTP Proxy 綁定到 0.0.0.0（預設是 127.0.0.1，外部連不進來）
ENV RAY_SERVE_HTTP_HOST=0.0.0.0
# 禁用 Ray OOM Killer（Docker --memory 已提供硬限制，Ray 的 OOM 監控會誤殺 worker）
ENV RAY_memory_monitor_refresh_ms=0
# 限制 vLLM CPU KV Cache 大小為 1GB（預設會分配全部可用 RAM，導致 OOM）
ENV VLLM_CPU_KVCACHE_SPACE=1

# 複製 Solution B 程式碼
COPY config/ /app/config/
COPY src/ /app/src/
COPY start.sh /app/start.sh
RUN chmod +x /app/start.sh

WORKDIR /app

# Ray Serve HTTP 端口 + Ray Dashboard 端口
EXPOSE 8000 8265

# 透過 start.sh 啟動 Ray Head Node + 部署 Serve 應用
CMD ["/app/start.sh"]
