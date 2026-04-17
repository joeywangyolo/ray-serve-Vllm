# Solution B — Ray Serve 手動測試指南

> **目的**: 自己動手操作，觀察每一步的 log 和 Ray Dashboard 變化，理解 Ray Serve 調度流程。

---

## 一、Ray Serve 功能一覽表

本次 Solution B 用到的所有 Ray Serve 功能：

| # | Ray Serve 功能 | 角色 | 設定檔案 | 程式碼位置 | 對應 Solution A |
|:--|:---|:---|:---|:---|:---|
| 1 | **`ray.init()`** | 連接 Ray 叢集 | — | `serve_app.py` 第 42-45 行 | Solution A 不需要（沒用 Ray） |
| 2 | **`serve.start()`** | 啟動 HTTP Proxy | — | `serve_app.py` 第 49 行 | `main.py` 的 `uvicorn.run()` |
| 3 | **`@serve.deployment`** | 標記類別為 Deployment | — | `gateway.py` 第 38-40 行, `vllm_manager.py` 第 20-25 行 | 無對應（Solution A 是普通 Python 類別） |
| 4 | **`@serve.ingress(app)`** | 將 FastAPI 接上 HTTP Proxy | — | `gateway.py` 第 41 行 | `main.py` 的 `app = FastAPI()` |
| 5 | **`.bind()`** | 綁定參數 + 串連 Deployment | — | `serve_app.py` 第 57-64 行 | 直接用 `__init__()` 建立物件 |
| 6 | **`serve.run()`** | 真正部署 Application | — | `serve_app.py` 第 67-70 行 | `autoscaler.start()` |
| 7 | **`DeploymentHandle`** | Deployment 之間通訊 | — | `gateway.py` 第 53-55 行 | `httpx.post()` HTTP 轉發 |
| 8 | **`.remote()`** | 非同步呼叫另一個 Deployment | — | `gateway.py` 第 79-84 行 | `httpx.post()` HTTP 轉發 |
| 9 | **`ray_actor_options`** | 宣告 Actor 資源需求 | — | `vllm_manager.py` 第 21-23 行 | 無對應 |
| 10 | **`max_ongoing_requests`** | 限制同時請求數（排隊機制） | — | `gateway.py` 第 39 行, `vllm_manager.py` 第 24 行 | `asyncio.Queue` 自製排隊 |
| 11 | **Ray Dashboard** | Web UI 監控介面 | `start.sh` 第 8 行 `--dashboard-host=0.0.0.0` | — | 無對應 |
| 12 | **Ray Head Node** | 叢集管理核心 | `start.sh` 第 7 行 `ray start --head` | — | 無對應 |

### 檔案角色對照

| Solution B 檔案 | 角色 | 對應 Solution A 檔案 |
|:---|:---|:---|
| `config/models.yaml` | 模型設定 + 記憶體預算 | `config/models.yaml` |
| `src/serve_app.py` | 主程式入口（初始化 Ray + 部署） | `src/main.py` |
| `src/gateway.py` | HTTP API 入口 (Gateway) | `src/main.py` + `src/gateway.py` |
| `src/vllm_manager.py` | 模型管理 + 記帳 + LRU 驅逐 | `src/container_manager.py` + `src/resource_tracker.py` + `src/autoscaler.py` |
| `start.sh` | 啟動 Ray Head Node | 無（Solution A 直接跑 Python） |
| `Dockerfile` | 容器打包 | `Dockerfile`（但 A 有多個容器） |

---

## 二、環境準備

### 前提

- Docker Desktop 已啟動
- `vllm-cpu:latest` 映像已構建（Solution A 時已完成）

### 確認映像存在

```powershell
docker images vllm-cpu
```

**預期輸出**：看到 `vllm-cpu` 映像（如果沒有，需要先回 Solution A 構建）

---

## 三、步驟 1 — 構建 Solution B 映像

```powershell
cd C:\Users\wits\Desktop\vllm-gpu-memory-scheduler-poc\solution-b
docker build -t ray-serve-vllm .
```

**預期等待時間**: 3-5 分鐘（安裝 Ray Serve 等依賴）

**預期輸出關鍵行**:
```
=> [2/6] RUN pip install --no-cache-dir "ray[serve]>=2.9.0" pyyaml fastapi uvicorn
=> [3/6] COPY config/ /app/config/
=> [4/6] COPY src/ /app/src/
=> [5/6] COPY start.sh /app/start.sh
Successfully tagged ray-serve-vllm:latest
```

**觀察重點**:
- `FROM vllm-cpu:latest` → 基於 Solution A 已構建的 vLLM CPU 映像
- `pip install "ray[serve]"` → 安裝 Ray Serve 框架
- `ENTRYPOINT []` → 清除 vllm-cpu 映像原本的 entrypoint

---

## 四、步驟 2 — 啟動容器

```powershell
docker run -d `
  --name ray-serve-vllm `
  -p 8000:8000 `
  -p 8265:8265 `
  --memory=12g `
  --shm-size=4g `
  -v vllm-hf-cache:/root/.cache/huggingface `
  ray-serve-vllm
```

**各參數意義**:

| 參數 | 意義 | 對應程式碼 |
|:---|:---|:---|
| `--name ray-serve-vllm` | 容器名稱 | — |
| `-p 8000:8000` | Ray Serve HTTP API 端口 | `serve_app.py:49` `serve.start(port=8000)` |
| `-p 8265:8265` | Ray Dashboard 端口 | `start.sh:8` `--dashboard-host=0.0.0.0` |
| `--memory=12g` | 容器 RAM 硬限制 | Docker 層級的真實限制 |
| `--shm-size=4g` | 共享記憶體（Ray 需要） | Ray 內部通訊用 |
| `-v vllm-hf-cache:...` | 模型快取（避免重複下載） | — |

**預期**: 容器啟動，沒有報錯。

---

## 五、步驟 3 — 觀察啟動 Log

```powershell
docker logs -f ray-serve-vllm
```

> ⚠️ **這是最重要的步驟！** 請仔細觀察以下 log 順序。

### 啟動 Log 階段說明

#### 階段 A：Ray Head Node 啟動（start.sh）

```
預期 log:
───────────────────────────────────────────────────
Local node IP: 172.17.x.x
...
Ray runtime started.
Ray Head Node 已啟動，等待就緒...
───────────────────────────────────────────────────

觸發這段 log 的程式碼:
  start.sh 第 7-9 行:
    ray start --head --dashboard-host=0.0.0.0 --port=6379

意義:
  Ray 叢集的「大腦」啟動了，包含：
  - GCS (Global Control Store) — 叢集元數據
  - Dashboard — Web 監控介面 (port 8265)
  - Raylet — 本地資源管理
```

#### 階段 B：serve_app.py 連接叢集 + 部署

```
預期 log:
───────────────────────────────────────────────────
============================================================
啟動 Solution B - Ray Serve vLLM Gateway
============================================================
已載入配置: /app/config/models.yaml
  模型: ['tinyllama', 'qwen']
  RAM 預算: 10000MB
Ray 初始化完成 (版本: 2.x.x)
───────────────────────────────────────────────────

觸發這段 log 的程式碼:
  serve_app.py 第 26-46 行:
    ray.init(address="auto", ignore_reinit_error=True)

意義:
  Python 程式連接到上一步啟動的 Ray 叢集
  讀取了 config/models.yaml 設定
```

#### 階段 C：Ray Serve Deployment 建立

```
預期 log:
───────────────────────────────────────────────────
Started <ray.serve._private.http_proxy.HTTPProxyActor ...>
Deploying new version of Deployment(name='VLLMModelManager', ...)
Deploying new version of Deployment(name='VLLMGateway', ...)

============================================================
VLLMModelManager 初始化完成
  RAM 預算: 10000MB
  已註冊模型: ['tinyllama', 'qwen']
  閒置超時: 300秒
============================================================

VLLMGateway 初始化完成

============================================================
✅ Ray Serve 部署完成
📡 API 端點: http://localhost:8000
📡 API 文件: http://localhost:8000/docs
📊 Ray Dashboard: http://localhost:8265
============================================================
───────────────────────────────────────────────────

觸發這段 log 的程式碼:
  serve_app.py 第 49 行:     serve.start(http_options={"host": "0.0.0.0", "port": 8000})
  serve_app.py 第 57-61 行:  manager = VLLMModelManager.bind(...)
  serve_app.py 第 64 行:     gateway = VLLMGateway.bind(model_manager_handle=manager)
  serve_app.py 第 67-70 行:  serve.run(gateway, name="vllm-gateway")

意義:
  Ray Serve 建立了兩個 Deployment:
  - VLLMModelManager (Ray Actor, num_cpus=2, max_ongoing_requests=1)
  - VLLMGateway (Ray Actor, max_ongoing_requests=10)
  HTTP Proxy 開始監聽 0.0.0.0:8000
```

### 看到「✅ Ray Serve 部署完成」後，按 Ctrl+C 離開 log（容器會繼續在背景跑）

---

## 六、步驟 4 — 打開 Ray Dashboard

在瀏覽器打開：**http://localhost:8265**

### 要觀察的頁面

| 頁面 | 看什麼 | 怎麼看 |
|:---|:---|:---|
| **Serve** | Application 列表 | 應該看到 `vllm-gateway` (RUNNING) |
| **Serve → vllm-gateway** | Deployment 列表 | 應該看到 `VLLMGateway` 和 `VLLMModelManager` |
| **Serve → Deployment 詳情** | Replica 狀態 | 每個 Deployment 有 1 個 Replica (RUNNING) |
| **Cluster** | 節點資源 | 看 CPU 和記憶體使用量 |

### Dashboard 截圖觀察清單

| 項目 | 預期值 | 對應設定 |
|:---|:---|:---|
| Application name | `vllm-gateway` | `serve_app.py:69` `name="vllm-gateway"` |
| VLLMGateway replicas | 1 | `@serve.deployment` 預設 1 |
| VLLMModelManager replicas | 1 | `@serve.deployment` 預設 1 |
| VLLMModelManager num_cpus | 2 | `vllm_manager.py:22` `"num_cpus": 2` |

---

## 七、步驟 5 — 測試 1：首次請求模型 A (TinyLlama)

### 打開另一個 PowerShell 視窗（保持 log 視窗不關）

先在 log 視窗重新打開 log：

```powershell
docker logs -f ray-serve-vllm
```

然後在另一個 PowerShell 發送請求：

```powershell
$body = @{
    model = "tinyllama"
    prompt = "Hello, who are you?"
    max_tokens = 30
} | ConvertTo-Json

Invoke-RestMethod -Uri "http://localhost:8000/v1/completions" -Method POST -Body $body -ContentType "application/json"
```

**預期等待時間**: 60-200 秒（首次需要載入模型）

### 預期 Log（按順序觀察）

```
預期 log:
───────────────────────────────────────────────────
收到請求: model=tinyllama, prompt=Hello, who are you?...     ← gateway.py:75

🚀 載入模型: tinyllama (TinyLlama/TinyLlama-1.1B-Chat-v1.0, 預算 8000MB)
                                                              ← vllm_manager.py:94-96
                                                              ← 此時 allocated_memory: 0 + 8000 ≤ 10000，不需驅逐

(EngineCore_DP0) Initializing a V1 LLM engine (v0.x.x)...   ← vLLM 引擎啟動
(EngineCore_DP0) Loading model weights...                     ← ⭐ 真實佔用 RAM（模型權重）
(EngineCore_DP0) Loading safetensors checkpoint shards...     ← ⭐ 真實佔用 RAM
(EngineCore_DP0) GPU KV cache size: 47,616 tokens             ← ⭐ 真實分配 KV Cache (1GB)

✅ 模型載入完成: tinyllama (耗時 XXX秒)                        ← vllm_manager.py:112
📊 記憶體使用: 8000/10000MB (80%)                              ← vllm_manager.py:113-115
                                                              ← 帳本記錄（非真實值）

推理完成: tinyllama (耗時 XXXms)                               ← vllm_manager.py:206
───────────────────────────────────────────────────
```

### 預期回傳

```json
{
    "model": "tinyllama",
    "text": "... (模型生成的回覆) ...",
    "elapsed_ms": 60000-200000
}
```

### Dashboard 觀察（重新整理頁面）

- **Serve → vllm-gateway**: Total requests 增加 1
- **Serve → VLLMModelManager**: 可以看到處理了 1 個請求

---

## 八、步驟 6 — 測試 2：再次請求模型 A（已載入，不需重新載入）

```powershell
$body = @{
    model = "tinyllama"
    prompt = "What is machine learning?"
    max_tokens = 30
} | ConvertTo-Json

Invoke-RestMethod -Uri "http://localhost:8000/v1/completions" -Method POST -Body $body -ContentType "application/json"
```

**預期等待時間**: 5-15 秒（模型已在記憶體中，直接推理）

### 預期 Log

```
預期 log:
───────────────────────────────────────────────────
收到請求: model=tinyllama, prompt=What is machine learning?...  ← gateway.py:75

（注意：沒有 🚀 載入模型 的 log！因為模型已經載入了）           ← vllm_manager.py:179
                                                                ← self.loaded_models 裡已有 tinyllama

推理完成: tinyllama (耗時 XXXms)                                 ← 應該快很多（幾秒）
───────────────────────────────────────────────────
```

### 觀察重點

- **沒有** `🚀 載入模型` 的 log → 證明模型還在記憶體裡
- **沒有** `Loading safetensors` 的 log → 沒有重新載入
- 回應時間**大幅縮短**

---

## 九、步驟 7 — 查看系統狀態

```powershell
Invoke-RestMethod -Uri "http://localhost:8000/status" -Method GET
```

### 預期回傳

```json
{
    "total_memory_mb": 10000,
    "allocated_memory_mb": 8000,
    "available_memory_mb": 2000,
    "utilization_percent": 80.0,
    "models": {
        "tinyllama": {
            "status": "loaded",
            "idle_seconds": 5.2,
            "memory_mb": 8000
        },
        "qwen": {
            "status": "unloaded",
            "memory_mb": 6000
        }
    },
    "loaded_models": ["tinyllama"],
    "idle_timeout_seconds": 300
}
```

### 對應程式碼

- 整個回傳由 `vllm_manager.py` 第 214-245 行 `get_status()` 生成
- `allocated_memory_mb: 8000` → `vllm_manager.py:237` 帳本值
- `"tinyllama": { "status": "loaded" }` → `vllm_manager.py:222` 因為在 `self.loaded_models` 裡
- `"qwen": { "status": "unloaded" }` → `vllm_manager.py:230` 因為不在 `self.loaded_models` 裡

---

## 十、步驟 8 — ⭐ 核心測試：請求模型 B（觸發 LRU 驅逐）

> **這是最重要的測試步驟！** 觀察 log 中的驅逐和重新載入過程。

```powershell
$body = @{
    model = "qwen"
    prompt = "Tell me a joke"
    max_tokens = 30
} | ConvertTo-Json

Invoke-RestMethod -Uri "http://localhost:8000/v1/completions" -Method POST -Body $body -ContentType "application/json"
```

**預期等待時間**: 60-120 秒（驅逐 A + 載入 B）

### 預期 Log（最重要！仔細觀察順序）

```
預期 log:
───────────────────────────────────────────────────
收到請求: model=qwen, prompt=Tell me a joke...                ← gateway.py:75
                                                               ← Gateway 收到請求，透過 .remote() 呼叫 Manager

⚠️ 記憶體不足: 需要 6000MB, 可用 2000MB, 觸發 LRU 驅逐       ← vllm_manager.py:87-90
                                                               ← 帳本檢查: 8000(已用) + 6000(需要) = 14000 > 10000

🔄 記憶體不足，驅逐模型: tinyllama (閒置 XX秒, 釋放 8000MB)    ← vllm_manager.py:65-68
                                                               ← LRU 找到最久沒用的 = tinyllama

🗑️ 已卸載模型: tinyllama (釋放 8000MB)                         ← vllm_manager.py:136
📊 記憶體使用: 0/10000MB (0%)                                   ← vllm_manager.py:137-139
                                                               ← ⭐ del + gc.collect() 真實釋放了 RAM

🚀 載入模型: qwen (Qwen/Qwen2-0.5B-Instruct, 預算 6000MB)    ← vllm_manager.py:94-96

(EngineCore_DP0) Initializing a V1 LLM engine...              ← vLLM 開始載入新模型
(EngineCore_DP0) Loading safetensors checkpoint shards...      ← ⭐ 真實佔用 RAM
(EngineCore_DP0) GPU KV cache size: 47,616 tokens              ← ⭐ KV Cache 分配

✅ 模型載入完成: qwen (耗時 XX秒)                               ← vllm_manager.py:112
📊 記憶體使用: 6000/10000MB (60%)                               ← vllm_manager.py:113-115

推理完成: qwen (耗時 XXXms)                                     ← vllm_manager.py:206
───────────────────────────────────────────────────
```

### Log 關鍵行 vs 程式碼對照

| Log 行 | 意義 | 真實操作？ | 程式碼位置 |
|:---|:---|:---:|:---|
| `⚠️ 記憶體不足` | 帳本說空間不夠 | ❌ 記帳判斷 | `vllm_manager.py:85-90` |
| `🔄 驅逐模型: tinyllama` | 決定驅逐誰 | ❌ 調度決策 | `vllm_manager.py:63-68` |
| `🗑️ 已卸載模型` | 執行卸載 | ✅ 真實釋放 RAM | `vllm_manager.py:129-136` |
| `📊 記憶體使用: 0/10000` | 帳本歸零 | ❌ 記帳更新 | `vllm_manager.py:137-139` |
| `🚀 載入模型: qwen` | 開始載入新模型 | — | `vllm_manager.py:94-96` |
| `Loading safetensors` | 模型權重進 RAM | ✅ 真實佔用 RAM | vLLM 引擎內部 |
| `KV cache size: 47,616` | KV Cache 分配 | ✅ 真實佔用 RAM | vLLM 引擎內部 |
| `✅ 模型載入完成` | 載入完成 | ✅ | `vllm_manager.py:112` |
| `📊 記憶體使用: 6000/10000` | 帳本更新 | ❌ 記帳 | `vllm_manager.py:113-115` |

---

## 十一、步驟 9 — 再次查看狀態（確認切換成功）

```powershell
Invoke-RestMethod -Uri "http://localhost:8000/status" -Method GET
```

### 預期回傳

```json
{
    "total_memory_mb": 10000,
    "allocated_memory_mb": 6000,
    "available_memory_mb": 4000,
    "utilization_percent": 60.0,
    "models": {
        "tinyllama": {
            "status": "unloaded",
            "memory_mb": 8000
        },
        "qwen": {
            "status": "loaded",
            "idle_seconds": 3.1,
            "memory_mb": 6000
        }
    },
    "loaded_models": ["qwen"],
    "idle_timeout_seconds": 300
}
```

### 對比步驟 7 的結果

| 欄位 | 步驟 7 (A 載入後) | 步驟 9 (B 載入後) | 變化 |
|:---|:---|:---|:---|
| `allocated_memory_mb` | 8000 | 6000 | A 被驅逐，B 佔用 |
| `tinyllama.status` | loaded | **unloaded** | 被 LRU 驅逐了 |
| `qwen.status` | unloaded | **loaded** | 新載入 |
| `loaded_models` | ["tinyllama"] | ["qwen"] | 切換了 |

---

## 十二、步驟 10 — 反向切換：再請求模型 A

```powershell
$body = @{
    model = "tinyllama"
    prompt = "What is Python?"
    max_tokens = 30
} | ConvertTo-Json

Invoke-RestMethod -Uri "http://localhost:8000/v1/completions" -Method POST -Body $body -ContentType "application/json"
```

### 預期 Log

跟步驟 8 類似，但方向相反：

```
⚠️ 記憶體不足: 需要 8000MB, 可用 4000MB, 觸發 LRU 驅逐
🔄 記憶體不足，驅逐模型: qwen (閒置 XX秒, 釋放 6000MB)
🗑️ 已卸載模型: qwen (釋放 6000MB)
📊 記憶體使用: 0/10000MB (0%)
🚀 載入模型: tinyllama ...
...
✅ 模型載入完成: tinyllama
📊 記憶體使用: 8000/10000MB (80%)
```

---

## 十三、步驟 11 — 清理

```powershell
docker stop ray-serve-vllm
docker rm ray-serve-vllm
```

---

## 十四、完整調度流程圖

```
用戶請求
  │
  ▼
Ray Serve HTTP Proxy (port 8000)          ← serve_app.py:49 啟動
  │
  ▼
VLLMGateway.create_completion()           ← gateway.py:68-88
  │
  │  self.manager.generate.remote(...)    ← gateway.py:79-84  使用 DeploymentHandle + .remote()
  ▼
VLLMModelManager.generate()               ← vllm_manager.py:161-212
  │
  ├─ _cleanup_idle_models()               ← vllm_manager.py:176  清理閒置超時的模型
  │
  ├─ 模型已載入？
  │    ├─ YES → 直接推理 (快)
  │    └─ NO  → _load_model()             ← vllm_manager.py:180
  │              │
  │              ├─ 帳本檢查: 空間夠嗎？   ← vllm_manager.py:85
  │              │   ├─ 夠 → 直接載入
  │              │   └─ 不夠 → _evict_lru() ← vllm_manager.py:91
  │              │              │
  │              │              ├─ 找最久沒用的模型  ← vllm_manager.py:63
  │              │              └─ _unload_model()   ← vllm_manager.py:69
  │              │                   │
  │              │                   ├─ del model     ← vllm_manager.py:129  ⭐真實釋放
  │              │                   └─ gc.collect()  ← vllm_manager.py:134  ⭐真實釋放
  │              │
  │              └─ LLM(model=...)         ← vllm_manager.py:101  ⭐真實佔用 RAM
  │
  ├─ 更新 last_used 時間                   ← vllm_manager.py:183
  │
  └─ llm.generate(prompt)                 ← vllm_manager.py:202  CPU 推理
      │
      ▼
  回傳結果給用戶
```

---

## 十五、Dockerfile 環境變數一覽

| 環境變數 | 值 | 設定位置 | 用途 |
|:---|:---|:---|:---|
| `PYTHONPATH` | `/app/src` | `Dockerfile:28` | 讓 Python 模組可以互相 import |
| `PYTHONUNBUFFERED` | `1` | `Dockerfile:29` | 讓 print/log 立即輸出（不緩衝） |
| `RAY_SERVE_HTTP_HOST` | `0.0.0.0` | `Dockerfile:31` | Ray Serve HTTP Proxy 綁定所有網卡 |
| `RAY_memory_monitor_refresh_ms` | `0` | `Dockerfile:33` | 禁用 Ray OOM Killer（Docker --memory 已限制） |
| `VLLM_CPU_KVCACHE_SPACE` | `1` | `Dockerfile:35` | 限制 vLLM KV Cache 為 1GB（防止 OOM） |
