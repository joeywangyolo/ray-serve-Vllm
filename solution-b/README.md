# Solution B - Ray Serve vLLM Gateway

## 架構

```
Docker 容器 (ray-serve-vllm)
│
├── Ray Head Node
│   ├── Ray Serve Controller（自動管理 Deployment 生命週期）
│   ├── HTTP Proxy (port 8000)（接收外部 HTTP 請求）
│   └── Dashboard (port 8265)（監控介面）
│
├── VLLMGateway Deployment（FastAPI 入口）
│   ├── POST /v1/completions  → 轉發到 VLLMModelManager
│   ├── GET  /status          → 查詢系統狀態
│   └── GET  /docs            → Swagger 文件
│
└── VLLMModelManager Deployment（模型管理）
    ├── 動態載入/卸載 vLLM 引擎（in-process）
    ├── LRU 驅逐策略
    └── RAM 預算追蹤
```

## 與 Solution A 的對比

| 元件 | Solution A（自製） | Solution B（Ray Serve） |
|------|-------------------|------------------------|
| HTTP 入口 | FastAPI + uvicorn | Ray Serve HTTP Proxy + FastAPI Ingress |
| 模型隔離 | 每個模型 = 一個 Docker 容器 | 每個模型 = process 內的 Python 物件 |
| 記憶體限制 | Docker `mem_limit`（硬限制） | RAM 預算追蹤（軟限制） |
| 啟動模型 | `docker run` | `vllm.LLM()` in-process |
| 停止模型 | `docker stop` | `del` + `gc.collect()` |
| 請求轉發 | `httpx.post()` 到容器 | `DeploymentHandle.remote()` |
| 自動縮放 | 自寫 AutoScaler | Ray Serve 內建 |
| 健康檢查 | 自寫 HealthChecker | Ray Serve 內建 |
| LRU 驅逐 | 自寫驅逐邏輯 | 自寫（在 VLLMModelManager 內） |

## 快速開始

### 1. 構建 Docker 映像

```bash
# 確保已構建 vllm-cpu:latest（Solution A 的基礎映像）
cd solution-b
docker build -t ray-serve-vllm:latest .
```

### 2. 啟動容器

```bash
docker run -d \
  --name ray-serve-vllm \
  -p 8000:8000 \
  -p 8265:8265 \
  -v vllm-hf-cache:/root/.cache/huggingface \
  --memory=12g \
  ray-serve-vllm:latest
```

### 3. 測試

```bash
# 查看狀態
curl http://localhost:8000/status

# 推理請求（首次會自動載入模型）
curl -X POST http://localhost:8000/v1/completions \
  -H "Content-Type: application/json" \
  -d '{"model": "tinyllama", "prompt": "Hello!", "max_tokens": 50}'

# 切換模型（觸發 LRU 驅逐）
curl -X POST http://localhost:8000/v1/completions \
  -H "Content-Type: application/json" \
  -d '{"model": "qwen", "prompt": "你好！", "max_tokens": 50}'
```

### 4. 查看 Ray Dashboard

瀏覽器打開 http://localhost:8265 可以看到:
- Serve 頁面: Deployment 狀態、請求數、延遲
- Cluster 頁面: 節點資源使用情況

## 檔案結構

```
solution-b/
├── Dockerfile              # All-in-one Docker 映像（基於 vllm-cpu:latest）
├── requirements.txt        # Python 依賴
├── config/
│   └── models.yaml         # 模型配置（格式與 Solution A 相同）
├── src/
│   ├── serve_app.py        # 入口：啟動 Ray + 部署 Serve 應用
│   ├── vllm_manager.py     # VLLMModelManager Deployment
│   └── gateway.py          # VLLMGateway Deployment (FastAPI Ingress)
└── README.md
```
