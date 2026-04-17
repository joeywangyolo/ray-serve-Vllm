# Solution B 架構詳細說明

> **方案名稱**: Solution B — Ray Serve vLLM Gateway
> **核心技術**: Python + Ray Serve + vLLM (CPU) — 全部跑在單一 Docker 容器內

---

## 使用了什麼技術？

### 1. vLLM — AI 模型推理引擎（與 Solution A 共用同一個映像）

Solution B 直接複用 Solution A 構建的 `vllm-cpu:latest` 映像，不需要重新編譯。

差異在於：Solution A 是每個模型各跑一個 vLLM **容器**（`vllm serve` 指令），Solution B 是在程式碼裡用 `vllm.LLM()` 把模型載入到**同一個 Python process** 裡。

### 2. Ray Serve — 分散式服務框架

- **官網**: https://docs.ray.io/en/latest/serve/
- **安裝**: `pip install "ray[serve]"`

#### 我們用了哪些 Ray 技術？

| Ray 技術 | 白話解釋 | 我們怎麼用 | 解決什麼問題 |
|:---|:---|:---|:---|
| **Ray Serve Deployment** | 把一個 Python class 變成一個「可被管理的服務」。Ray 會幫你管它的啟動、關閉、重啟，你不用自己寫 process 管理的程式碼。 | `@serve.deployment` 裝飾 Gateway 和 ModelManager | 不用自己管 process 生命週期 |
| **Ray Actor** | 一個「有記憶的工人」。普通 function 跑完就忘了所有東西，但 Actor 會一直活著、記住狀態（例如現在載入了哪些模型、帳本餘額多少）。每次呼叫它，它還記得上次的狀態。 | ModelManager 是一個 Actor，記住 `loaded_models` 和 `allocated_memory` | 請求間狀態持久（模型不會每次重新載入） |
| **DeploymentHandle** | 兩個服務之間的「對講機」。Gateway 要叫 ModelManager 做事，不用發 HTTP 請求，直接用 `.remote()` 呼叫就好，像呼叫本地 function 一樣簡單，但其實是跨 Actor 通訊。 | Gateway 用 `self.manager.generate.remote(...)` 呼叫 ModelManager | 省掉 HTTP 轉發開銷（Solution A 用 httpx 發 HTTP） |
| **Serve Ingress (FastAPI)** | 讓 FastAPI 的路由（`/v1/completions`）自動接上 Ray Serve 的 HTTP 入口，不用自己啟一個 uvicorn 伺服器。 | `@serve.ingress(app)` 裝飾 Gateway | 不用自己啟 HTTP 伺服器 |
| **max_ongoing_requests** | 限制一個服務同時處理幾個請求，超過的自動排隊等。 | ModelManager 設為 1（CPU 推理一次只能處理一個） | 不用自己寫 queue |
| **ray_actor_options** | 宣告這個服務需要多少硬體資源。目前宣告 `num_cpus: 2`，未來換 GPU 改成 `num_gpus: 1` 就好。 | ModelManager 宣告需要 2 顆 CPU | Ray 自動分配資源，未來可改 GPU |
| **Ray Dashboard** | 內建的 Web 管理介面（port 8265），可以看所有服務的狀態、log、資源使用。 | 瀏覽器打開 `http://localhost:8265` | 不用自己寫監控頁面 |

### 3. Docker（單一容器）

整個 Ray 叢集跑在**一個 Docker 容器**裡，用 `--memory=12g --shm-size=4g` 限制總資源。

與 Solution A 的差異：

| | Solution A | Solution B |
|:---|:---|:---|
| 容器數量 | 1 個 Gateway + N 個 vLLM 容器 | 只有 1 個容器 |
| 記憶體限制 | 每個容器各有 mem_limit | 整個容器共用一個上限 |
| 模型隔離 | 各容器獨立，互不影響 | 同 process，共享記憶體 |

---

## 如何真實操控記憶體？

### 控制點 1：設定檔定義記憶體預算

📄 `config/models.yaml`

```yaml
models:
  tinyllama:
    hf_model: "TinyLlama/TinyLlama-1.1B-Chat-v1.0"
    memory_mb: 8000       # ← 帳面預算（非真實限制）

  qwen:
    hf_model: "Qwen/Qwen2-0.5B-Instruct"
    memory_mb: 6000

resource_management:
  total_memory_mb: 10000  # ← 總預算上限
  idle_timeout_seconds: 300
```

### 控制點 2：載入模型 = Python 物件進 RAM

📄 `vllm_manager.py` 第 100-105 行

```python
from vllm import LLM
self.loaded_models[model_name] = LLM(
    model=config["hf_model"],
    max_model_len=config["max_model_len"],
    dtype="auto",
)
```

> 這行之後，模型權重就真的載入到這個 process 的 RAM 裡了。沒有 Docker `mem_limit` 限制個別模型，只有整個容器的 `--memory=12g` 總上限。

### 控制點 3：卸載模型 = del + gc.collect()

📄 `vllm_manager.py` 第 128-134 行

```python
del self.loaded_models[model_name]       # 刪除 Python 物件
del self.last_used[model_name]
self.allocated_memory -= freed_mb        # 帳本記帳

gc.collect()                             # 強制垃圾回收，歸還 RAM 給系統
```

### 控制點 4：記憶體追蹤 — 純帳本（無真實限制）

📄 `vllm_manager.py` 第 44, 108, 131 行

```python
self.allocated_memory = 0                      # 初始化帳本
self.allocated_memory += needed_mb             # 載入時 +
self.allocated_memory -= freed_mb              # 卸載時 -
```

> **重要差異**：Solution A 的 `mem_limit` 是 Docker 真實硬限制，模型超用會被 OOM Kill。Solution B 的 `allocated_memory` 只是帳面加減，實際用量可能比帳面多或少，沒有硬限制。

---

## 核心判斷卸載邏輯在哪裡？

所有邏輯都集中在 `VLLMModelManager` 這一個 class 裡（Solution A 分散在 3 個檔案）。

### 觸發時機 1：新模型要載入，預算不夠 → LRU 驅逐

📄 `vllm_manager.py` 第 84-91 行 — `_load_model()` 方法

```python
if self.allocated_memory + needed_mb > self.total_memory_mb:
    # 預算不夠 → 觸發 LRU 驅逐
    self._evict_lru(needed_mb)
```

LRU 驅逐邏輯：

📄 `vllm_manager.py` 第 53-69 行

```python
def _evict_lru(self, needed_mb: int):
    while (self.allocated_memory + needed_mb > self.total_memory_mb
           and self.loaded_models):
        # 找出最久沒用的模型
        lru_model = min(self.last_used, key=self.last_used.get)
        # 卸載它（del + gc.collect）
        self._unload_model(lru_model)
```

### 觸發時機 2：每次請求時順便檢查閒置

📄 `vllm_manager.py` 第 142-159 行

```python
def _cleanup_idle_models(self):
    now = time.time()
    for name, last_time in self.last_used.items():
        if now - last_time > self.idle_timeout:    # 預設 300 秒
            self._unload_model(name)
```

> **與 Solution A 的差異**：Solution A 用背景定時任務每 60 秒巡檢一次。Solution B 是「懶惰清理」— 每次收到新請求時順便檢查有沒有過期的模型。

---

## 整體架構圖

> 📎 **請用 draw.io 開啟**: [`architecture-diagram.drawio`](./architecture-diagram.drawio)

---

## 各元件角色和對應檔案

| 元件 | 檔案 | 行數 | 角色 | 對應 Solution A |
|:---|:---|---:|:---|:---|
| **serve_app.py** | `src/serve_app.py` | 93 行 | 主入口，啟動 Ray、部署 Deployment | `main.py` |
| **VLLMGateway** | `src/gateway.py` | 98 行 | HTTP 入口，透過 DeploymentHandle 轉發 | `gateway.py` |
| **VLLMModelManager** | `src/vllm_manager.py` | 246 行 | 模型管理、記憶體追蹤、LRU 驅逐、推理 | `autoscaler.py` + `container_manager.py` + `resource_tracker.py` |
| **models.yaml** | `config/models.yaml` | 21 行 | 設定檔 | `config/models.yaml` |
| **start.sh** | `start.sh` | 16 行 | 啟動 Ray Head Node | 無（Solution A 用 uvicorn） |
| **Dockerfile** | `Dockerfile` | 50 行 | 容器定義（基於 vllm-cpu） | `vllm-cpu/Dockerfile` |
| **合計** | | **~520 行** | | Solution A: ~990 行 |

---

## 請求處理完整流程

### 情境一：首次請求模型 A（記憶體夠用）

```
步驟 1 → 用戶發送 HTTP POST /v1/completions { model: "tinyllama" }
步驟 2 → Ray Serve HTTP Proxy 收到，路由到 VLLMGateway
步驟 3 → VLLMGateway 用 DeploymentHandle.remote() 呼叫 VLLMModelManager.generate()
步驟 4 → VLLMModelManager 檢查 loaded_models → tinyllama 不在 → 需要載入
步驟 5 → 帳本檢查：需要 8000MB，可用 10000MB → 夠！
步驟 6 → vllm.LLM() 載入模型到 process 記憶體（真實佔 RAM）
步驟 7 → 帳本記帳：allocated_memory = 8000MB
步驟 8 → llm.generate() 直接推理（不需要 HTTP 轉發）
步驟 9 → 回傳結果
```

### 情境二：請求模型 B（記憶體不夠 → 驅逐 A）

```
步驟 1 → 用戶發送 POST { model: "qwen" }
步驟 2 → VLLMModelManager 帳本檢查：需要 6000MB，可用 2000MB → 不夠！
步驟 3 → _evict_lru()：tinyllama 是最久沒用的 → 選它
步驟 4 → del self.loaded_models["tinyllama"] + gc.collect() → 真實釋放 RAM
步驟 5 → 帳本：allocated_memory = 0MB，可用 10000MB
步驟 6 → vllm.LLM() 載入 qwen → 帳本：allocated_memory = 6000MB
步驟 7 → 推理 → 回傳
```

### 情境三：閒置清理（懶惰模式）

```
步驟 1 → 用戶 5 分鐘沒有任何請求
步驟 2 → 第 6 分鐘用戶發了一個新請求
步驟 3 → generate() 方法首先呼叫 _cleanup_idle_models()
步驟 4 → 發現上一個模型已閒置 > 300 秒 → 自動卸載
步驟 5 → 然後繼續處理新請求
```

---

## 關鍵架構差異：隔離性

### Solution A — 容器級隔離（套房）

每個模型住自己的「套房」（Docker 容器），有自己的門、自己的水電表（mem_limit）。隔壁房間著火（crash）不會影響你。

### Solution B — 同 Process 共享（開放式辦公室）

所有模型坐在同一間「開放式辦公室」（Python process）裡。效率高（不用走出門溝通），但一個人打翻咖啡（crash），大家的文件都會被潑到。

**具體影響**：
- 模型 A 記憶體洩漏 → 整個 process 的 RAM 都被吃掉，模型 B 也受影響
- 模型 A 的 vLLM 引擎 segfault → 整個 Python process 死掉，模型 B 也沒了
- 無法用 Docker stats 看「單個模型」的 RAM 用量，只能看整個容器的總用量

---

## 除錯方面的差異

### Solution A — 直覺好找

```
問題出在 TinyLlama?
→ docker logs vllm-tinyllama-xxxx
→ 看到完整 Python traceback
→ 直接定位問題
```

### Solution B — 需要多挖幾層

```
問題出在推理?
→ Gateway 收到 RayTaskError（被 Ray 包過一層）
→ 需要去 Ray Dashboard → Logs 頁面
→ 或者去容器裡 /tmp/ray/session_latest/logs/ 找原始 log
→ 錯誤可能跨 VLLMGateway → VLLMModelManager 兩個 Actor
```

### Solution B 的 log 優勢

雖然除錯較困難，但 log **天然集中**：
- 只有一個容器，`docker logs` 就能看到所有 log
- Ray Dashboard 的 Logs 頁面可以按 Actor 篩選
- 不需要像 Solution A 去找「到底是哪個容器的 log」

---

## 如果改成真實 GPU 環境，要改哪裡？

Solution B 因為用了 Ray，遷移到 GPU 的改動更少，而且 Ray 能幫你自動管理 GPU 分配。

### 改動 1：Docker 映像改成 GPU 版

📄 `Dockerfile` — 基底映像從 CPU 版換成 GPU 版

```dockerfile
# 現在（CPU）
FROM vllm-cpu:latest

# 改成（GPU）
FROM vllm/vllm-openai:latest    # vLLM 官方 GPU 映像
```

**為什麼改這裡？** 跟 Solution A 一樣，CPU 版是自己編譯的，GPU 版官方直接提供。

### 改動 2：vLLM 載入模型時自動用 GPU

📄 `vllm_manager.py` — `LLM()` 這行**幾乎不用改**

```python
# 現在（CPU 環境）
self.loaded_models[model_name] = LLM(
    model=config["hf_model"],
    max_model_len=config["max_model_len"],
    dtype="auto",
)

# GPU 環境 — 同樣的程式碼，vLLM 自動偵測到 GPU 就會用 GPU
# 唯一可能加的參數：
self.loaded_models[model_name] = LLM(
    model=config["hf_model"],
    max_model_len=config["max_model_len"],
    dtype="auto",
    gpu_memory_utilization=0.9,   # ← 可選：限制最多用 90% 的 GPU VRAM
)
```

**為什麼幾乎不用改？** vLLM 的 `LLM()` 會自動偵測系統有沒有 GPU。有 GPU 就用 GPU，沒有就用 CPU。所以同一段程式碼，換了 GPU 映像就自動切換了。

### 改動 3：Ray Actor 宣告改成要 GPU

📄 `vllm_manager.py` — 改 `ray_actor_options`

```python
# 現在（CPU）
@serve.deployment(
    ray_actor_options={"num_cpus": 2},
)

# 改成（GPU）
@serve.deployment(
    ray_actor_options={"num_gpus": 1},    # ← 宣告需要 1 張 GPU
)
```

**為什麼改這裡？** 這行是告訴 Ray「這個服務需要什麼硬體資源」。改成 `num_gpus: 1` 後，Ray 會自動找一張空閒的 GPU 分配給這個 Actor。**你不需要自己指定是哪張 GPU**，Ray 幫你管。

這是 Solution B 比 Solution A 方便的地方 — Solution A 要自己在 `container_manager.py` 裡寫 `device_ids=["0"]` 指定 GPU 編號。

### 改動 4：設定檔數字改成真實 VRAM

📄 `config/models.yaml`

```yaml
# 現在（CPU 模擬）
models:
  tinyllama:
    memory_mb: 8000
resource_management:
  total_memory_mb: 10000

# 改成（真實 GPU，假設 H100 80GB）
models:
  llama-70b:
    memory_mb: 75000
resource_management:
  total_memory_mb: 80000
```

### 改動 5：拿掉 CPU 專用的環境變數

📄 `Dockerfile` — 刪掉 CPU 專用設定

```dockerfile
# 這兩行在 GPU 環境不需要，可以刪掉
ENV VLLM_CPU_KVCACHE_SPACE=1    # ← 刪掉（這是 CPU 版才有的參數）
ENV RAY_memory_monitor_refresh_ms=0  # ← 可以考慮保留或刪掉
```

### 總結：要改的檔案

| 改動 | 檔案 | 改什麼 | 改動量 |
|:---|:---|:---|:---|
| 基底映像 | `Dockerfile` | `vllm-cpu` → `vllm/vllm-openai` | 1 行 |
| GPU 資源宣告 | `vllm_manager.py` | `num_cpus: 2` → `num_gpus: 1` | 1 行 |
| 設定檔數字 | `config/models.yaml` | 改成真實 VRAM 大小 | 改數字 |
| 清理 CPU 設定 | `Dockerfile` | 刪掉 `VLLM_CPU_KVCACHE_SPACE` | 刪 1 行 |

> **核心邏輯（VLLMGateway、VLLMModelManager 的 LRU 驅逐、記帳、推理）完全不用改。**
>
> 跟 Solution A 相比，Solution B 不需要自己指定「用哪張 GPU」，只要改一個數字 `num_gpus: 1`，Ray 就會自動分配。如果未來有多台機器、多張 GPU，Ray 也會自動跨機器尋找可用的 GPU。
