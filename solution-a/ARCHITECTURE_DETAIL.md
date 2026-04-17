# Solution A 架構詳細說明

> **方案名稱**: Solution A — 自製 AutoScaling Gateway
> **核心技術**: Python + FastAPI + Docker SDK + vLLM (CPU)

---

## 使用了什麼技術？

### 1. vLLM — AI 模型推理引擎

**vLLM** 是目前業界主流的 LLM 推理框架，由 UC Berkeley 開發。

- **官網**: https://docs.vllm.ai/
- **GitHub**: https://github.com/vllm-project/vllm

vLLM 預設只有 GPU 版本（需要 NVIDIA 顯卡）。因為我們手邊沒有 GPU，所以**參考官方 CPU 版 Dockerfile 自己構建了一個 CPU 版本的映像**。

**參考資源**: https://github.com/vllm-project/vllm/blob/main/docker/Dockerfile.cpu

構建過程（`solution-a/vllm-cpu/Dockerfile`）：

```dockerfile
# 關鍵步驟：
# 1. 用 CPU 版 PyTorch（~200MB，而非 GPU 版的 ~2GB）
ENV PIP_EXTRA_INDEX_URL=https://download.pytorch.org/whl/cpu
RUN pip install torch torchvision torchaudio --index-url https://download.pytorch.org/whl/cpu

# 2. 從 vLLM 源碼構建 CPU 版本
ENV VLLM_TARGET_DEVICE=cpu
RUN cd /tmp/vllm && python3 setup.py bdist_wheel --dist-dir=dist

# 3. 構建完成後，vLLM 就能用 CPU 跑真實的 AI 推理
ENTRYPOINT ["vllm", "serve"]
```

> **為什麼不能直接 `pip install vllm`？** 因為 PyPI 上的 vllm 是 GPU 版本，會下載 2GB+ 的 CUDA 套件且無法在 CPU 上運行。CPU 版本必須從源碼構建。

### 2. Docker 記憶體限制（`mem_limit`）

Docker 本身提供容器資源限制功能，可以**硬性限制**每個容器最多能用多少 RAM。

- **官方文件**: https://docs.docker.com/config/containers/resource_constraints/#memory
- **對應指令**: `docker run --memory=8000m ...`

**這樣做的意義**：

在真實 GPU 環境中，每張 GPU 有固定的 VRAM 容量（例如 H100 有 95.3GB），模型只能用那麼多記憶體。我們在 CPU 環境中用 Docker `mem_limit` 來**模擬這個硬體限制**：

| 真實 GPU 環境 | 我們的 CPU 模擬 |
|:---|:---|
| GPU VRAM 容量上限（如 24GB） | Docker `mem_limit`（如 8000MB） |
| 模型載入超過 VRAM → GPU OOM | 模型載入超過 mem_limit → Docker OOM Kill |
| 硬體層面的強制限制 | Docker 層面的強制限制 |

> **白話說**：Docker `mem_limit` 就像給容器租了一間固定大小的房間。你最多只能放這麼多東西進去，放不下就會被趕出去（OOM Kill）。這個限制是**真實的**，我們曾測試故意把上限設太小，容器真的被 Docker 殺掉了。

### 3. Docker SDK for Python

用 Python 程式碼操控 Docker 容器（啟動、停止、查詢狀態）。

- **官方文件**: https://docker-py.readthedocs.io/
- **安裝**: `pip install docker`

### 4. FastAPI

Python 的高效能 Web 框架，用來建立 HTTP API 端點。

### 5. httpx

Python 的非同步 HTTP 客戶端，用來將請求轉發到 vLLM 容器。

---

## 如何真實操控 CPU 資源？

在 Solution A 中，**CPU 不做限制，RAM 才是被控制的資源**。原因是：

- **GPU 環境**：模型推理吃的是 GPU 計算力和 VRAM → VRAM 是瓶頸
- **CPU 環境**：模型推理吃的是 CPU 計算力和 RAM → RAM 是瓶頸（CPU 算完就釋放）

所以我們控制的是 RAM，不是 CPU。以下是**真實**控制 RAM 的方式：

### 控制點 1：設定檔定義每個模型的預算

📄 `config/models.yaml`

```yaml
models:
  tinyllama:
    hf_model: "TinyLlama/TinyLlama-1.1B-Chat-v1.0"
    gpu_memory_mb: 8000   # ← 這個數字同時用於「記帳」和「Docker 真實限制」
    port: 8001

  qwen:
    hf_model: "Qwen/Qwen2-0.5B-Instruct"
    gpu_memory_mb: 6000   # ← 同上
    port: 8002

autoscaling:
  total_gpu_memory_mb: 10000   # ← 總預算上限
```

### 控制點 2：啟動容器時，Docker 真實限制 RAM

📄 `container_manager.py` 第 93-111 行

```python
container = self.client.containers.run(
    image="vllm-cpu:latest",                    # 用 CPU 版 vLLM 映像
    command=[
        "--model", hf_model,                    # 告訴 vLLM 載入哪個模型
        "--served-model-name", model_name,
        "--max-model-len", str(max_model_len),
        "--host", "0.0.0.0",
        "--port", "8000",
    ],
    detach=True,
    ports={"8000/tcp": port},                   # 映射端口到主機
    volumes={
        "vllm-hf-cache": {"bind": "/root/.cache/huggingface", "mode": "rw"},
    },
    mem_limit=f"{mem_limit_mb}m",               # ← 關鍵：Docker 真實限制容器 RAM
)
```

> `mem_limit=f"{mem_limit_mb}m"` 就是整個方案裡**真實控制資源**的核心行。
> 這等同於 `docker run --memory=8000m`，Docker 會硬性限制容器的 RAM 用量。

### 控制點 3：讀取容器的真實 RAM 用量

📄 `container_manager.py` 第 171-196 行

```python
def get_container_stats(self, model_name: str) -> dict:
    stats = container.stats(stream=False)
    memory_usage_bytes = stats["memory_stats"]["usage"]
    memory_limit_bytes = stats["memory_stats"]["limit"]

    return {
        "memory_usage_mb": round(memory_usage_bytes / (1024 * 1024), 1),
        "memory_limit_mb": round(memory_limit_bytes / (1024 * 1024), 1),
        "memory_percent": round(
            memory_usage_bytes / memory_limit_bytes * 100, 1
        ),
    }
```

> 透過 Docker Stats API，可以即時查到每個容器**實際**用了多少 RAM，不是假數字。

### 控制點 4：停止容器 = 真實釋放 RAM

📄 `container_manager.py` 第 125-149 行

```python
def stop_vllm(self, model_name: str) -> bool:
    vllm_container = self.containers[model_name]
    vllm_container.container.stop(timeout=10)   # ← Docker 真實停止容器
    del self.containers[model_name]             # ← 從管理列表移除
    return True
```

> `container.stop()` 之後，該容器佔用的所有 RAM 都會被系統回收。這是真實的記憶體釋放。

---

## 核心判斷卸載邏輯在哪裡？

卸載邏輯分成**兩個觸發時機**：

### 觸發時機 1：新模型要載入，記憶體不夠 → 主動驅逐

📄 `autoscaler.py` 第 96-127 行 — `ensure_running()` 方法

```python
async with self._scheduling_lock:       # 防止多個請求同時調度
    # === 記憶體調度策略 ===
    if not self.resource_tracker.can_allocate(model_name, required_memory):
        # 記憶體不夠 → 驅逐舊模型
        evicted = await self._evict_for_memory(model_name, required_memory)
        if not evicted:
            return None   # 驅逐失敗

    # 記帳：分配記憶體
    self.resource_tracker.allocate(model_name, required_memory)

    # 真實啟動容器
    container = await self._start_and_wait(model_name, config)
```

驅逐的具體邏輯 — `_evict_for_memory()` 方法：

📄 `autoscaler.py` 第 129-169 行

```python
async def _evict_for_memory(self, requesting_model, required_memory_mb):
    while not self.resource_tracker.can_allocate(requesting_model, required_memory_mb):
        # 找到最久沒用的模型（LRU 策略）
        victim = self.resource_tracker.find_eviction_candidate(exclude=requesting_model)

        if victim is None:
            return False   # 沒有可驅逐的模型

        # 1. 真實停止 Docker 容器（釋放 RAM）
        self.container_manager.stop_vllm(victim)
        # 2. 記帳：歸還記憶體預算
        self.resource_tracker.release(victim)

    return True
```

LRU 候選人選擇邏輯：

📄 `resource_tracker.py` 第 116-136 行

```python
def find_eviction_candidate(self, exclude=None):
    candidates = [
        (name, info) for name, info in self.allocations.items()
        if name != exclude            # 排除正在請求的模型
    ]

    if not candidates:
        return None

    # LRU: 按分配時間排序，最早分配的優先驅逐
    candidates.sort(key=lambda x: x[1]["allocated_at"])
    return candidates[0][0]           # 回傳最久沒用的模型名稱
```

### 觸發時機 2：模型閒置太久 → 自動回收

📄 `autoscaler.py` 第 229-261 行 — `_check_and_scale_down()` 方法

```python
async def _check_and_scale_down(self):
    running_models = self.container_manager.list_running()

    for model_name in running_models:
        container = self.container_manager.get_container(model_name)

        # 跳過還在啟動中的容器
        if not container.is_ready:
            continue

        idle_seconds = container.get_idle_seconds()

        if idle_seconds > self.idle_timeout:       # 預設 300 秒（5 分鐘）
            # 1. 真實停止容器
            self.container_manager.stop_vllm(model_name)
            # 2. 記帳：歸還預算
            self.resource_tracker.release(model_name)
```

> 這個方法由 `scale_down_loop()` 每 60 秒自動執行一次。

---

## 整體架構圖

> 📎 **請用 draw.io 開啟**: [`architecture-diagram.drawio`](./architecture-diagram.drawio)

---

## 各元件角色和對應檔案

| 元件 | 檔案 | 行數 | 角色 |
|:---|:---|---:|:---|
| **main.py** | `src/main.py` | 132 行 | 主入口，初始化所有元件，定義 API 端點 |
| **Gateway** | `src/gateway.py` | 118 行 | HTTP 請求入口，收到請求後交給 AutoScaler，再用 httpx 轉發到 vLLM 容器 |
| **AutoScaler** | `src/autoscaler.py` | 298 行 | 核心調度器：記憶體檢查 → LRU 驅逐 → 啟動容器 → 健康檢查 → 閒置回收 |
| **ContainerManager** | `src/container_manager.py` | 203 行 | Docker 容器操作：啟動（含 mem_limit）、停止、查狀態、讀 docker stats |
| **ResourceTracker** | `src/resource_tracker.py` | 169 行 | 記憶體帳本：分配、釋放、查餘額、找 LRU 候選人 |
| **HealthChecker** | `src/health_checker.py` | 72 行 | 健康檢查：每 5 秒打一次 `/health`，等容器就緒 |
| **models.yaml** | `config/models.yaml` | 24 行 | 設定檔：模型清單、記憶體預算、超時參數 |
| **合計** | | **~990 行** | |

---

## 請求處理完整流程

### 情境一：首次請求模型 A（記憶體夠用）

```
步驟 1 → 用戶發送 HTTP 請求 POST /v1/completions { model: "tinyllama" }
步驟 2 → Gateway 收到，交給 AutoScaler.ensure_running("tinyllama")
步驟 3 → ResourceTracker.can_allocate() → 需要 8000MB，可用 10000MB → 夠！
步驟 4 → ResourceTracker.allocate() → 帳本扣 8000MB，剩餘 2000MB
步驟 5 → ContainerManager.start_vllm(mem_limit=8000m) → Docker 啟動容器，RAM 上限 8GB
步驟 6 → 容器內 vLLM 載入模型到 RAM（實際佔 ~6-7GB）
步驟 7 → HealthChecker 每 5 秒檢查 /health → 約 260 秒後通過
步驟 8 → Gateway 用 httpx 轉發請求到 http://localhost:8001/v1/chat/completions
步驟 9 → vLLM 推理完成 → 回傳結果給用戶
```

### 情境二：請求模型 B（記憶體不夠 → 驅逐 A）

```
步驟 1 → 用戶發送 POST /v1/completions { model: "qwen" }
步驟 2 → ResourceTracker.can_allocate() → 需要 6000MB，可用 2000MB → 不夠！
步驟 3 → _evict_for_memory() 啟動
步驟 4 → find_eviction_candidate() → tinyllama 是最久沒用的 → 選它
步驟 5 → ContainerManager.stop_vllm("tinyllama") → Docker 停止容器 → RAM 歸還系統
步驟 6 → ResourceTracker.release("tinyllama") → 帳本加回 8000MB，可用 10000MB
步驟 7 → ResourceTracker.allocate("qwen", 6000) → 帳本扣 6000MB，剩餘 4000MB
步驟 8 → ContainerManager.start_vllm("qwen", mem_limit=6000m) → Docker 啟動新容器
步驟 9 → 健康檢查通過 → 轉發請求 → 推理完成 → 回傳
```

### 情境三：閒置 5 分鐘 → 自動回收

```
步驟 1 → scale_down_loop() 每 60 秒執行 _check_and_scale_down()
步驟 2 → 發現 qwen 閒置 306 秒 > 300 秒門檻
步驟 3 → ContainerManager.stop_vllm("qwen") → Docker 停止容器
步驟 4 → ResourceTracker.release("qwen") → 帳本歸零
步驟 5 → 系統回到完全空閒狀態
```

---

## 如果改成真實 GPU 環境，要改哪裡？

Solution A 的設計從一開始就考慮了 GPU 遷移，改動量不大。以下逐項說明：

### 改動 1：Docker 映像換成 GPU 版 vLLM

📄 `container_manager.py` — 把 image 從 CPU 版換成 GPU 版

```python
# 現在（CPU）
image="vllm-cpu:latest"

# 改成（GPU）
image="vllm/vllm-openai:latest"   # vLLM 官方 GPU 映像，直接 pull 就好
```

**為什麼改這裡？** 因為 `vllm-cpu:latest` 是我們自己花 30 分鐘從原始碼編譯的 CPU 版。GPU 環境不需要自己編譯，vLLM 官方提供現成的 GPU 映像。

### 改動 2：Docker run 加上 GPU 參數

📄 `container_manager.py` — 啟動容器時加上 `--gpus` 參數

```python
# 現在（CPU）
container = self.client.containers.run(
    image="vllm-cpu:latest",
    mem_limit=f"{mem_limit_mb}m",       # RAM 限制
    ...
)

# 改成（GPU）
container = self.client.containers.run(
    image="vllm/vllm-openai:latest",
    mem_limit=f"{mem_limit_mb}m",       # 仍然可以限制 RAM
    device_requests=[                    # ← 新增：指定用哪張 GPU
        docker.types.DeviceRequest(
            device_ids=["0"],            # GPU 0，或 ["1"] 指定 GPU 1
            capabilities=[["gpu"]],
        )
    ],
    ...
)
```

**為什麼改這裡？** Docker 預設不會把 GPU 給容器用。加上 `device_requests` 等同於 `docker run --gpus '"device=0"'`，告訴 Docker 把哪張 GPU 分配給這個容器。

### 改動 3：設定檔的數字改成真實 VRAM 大小

📄 `config/models.yaml`

```yaml
# 現在（CPU 模擬）
models:
  tinyllama:
    gpu_memory_mb: 8000      # 模擬值
autoscaling:
  total_gpu_memory_mb: 10000  # 模擬值

# 改成（真實 GPU，假設 H100 80GB）
models:
  llama-70b:
    gpu_memory_mb: 75000     # 70B 模型大約需要 75GB VRAM
autoscaling:
  total_gpu_memory_mb: 80000  # H100 的真實 VRAM 容量
```

**為什麼改這裡？** 數字要對應真實的 VRAM 大小，調度器才能正確判斷「還放不放得下」。

### 改動 4：mem_limit 改成 VRAM 限制（或拿掉）

在 GPU 環境中，模型佔的是 GPU VRAM，不是系統 RAM。Docker 的 `mem_limit` 限制的是系統 RAM，**管不到 GPU VRAM**。

有兩種做法：
- **方案 A**：用 vLLM 的 `--gpu-memory-utilization 0.9` 參數限制每個模型最多用 90% 的 GPU VRAM
- **方案 B**：用 NVIDIA MIG 把一張 GPU 切成多個小 GPU，每個容器各佔一塊

### 總結：要改的檔案

| 改動 | 檔案 | 改什麼 | 改動量 |
|:---|:---|:---|:---|
| Docker 映像 | `container_manager.py` | `vllm-cpu` → `vllm/vllm-openai` | 1 行 |
| GPU 分配 | `container_manager.py` | 加 `device_requests` 參數 | ~5 行 |
| 設定檔數字 | `config/models.yaml` | 改成真實 VRAM 大小 | 改數字 |
| VRAM 限制 | `container_manager.py` | 加 `--gpu-memory-utilization` | 1 行 |

> **核心邏輯（AutoScaler、ResourceTracker、Gateway、HealthChecker）完全不用改。** 因為它們只看帳本數字，不關心底層是 CPU 還是 GPU。
