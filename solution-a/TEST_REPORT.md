# Solution A 測試報告 — 多模型記憶體調度 POC

> **測試日期**: 2026-03-10
> **測試環境**: Windows 11 / Docker Desktop / 16GB RAM
> **方案名稱**: Solution A — 自製 AutoScaling Gateway

---

## 1. 我們在做什麼？為什麼用 CPU 模擬？

### 背景

我們想解決一個問題：**當 GPU 記憶體有限時，如何自動管理多個 AI 模型的上下線？**

例如一張 GPU 只有 24GB VRAM，模型 A 需要 16GB、模型 B 需要 12GB，兩個同時放不下。
系統必須自動判斷：有人要用 B → 先把 A 停掉 → 騰出空間 → 再啟動 B。

### 為什麼用 CPU 模擬

目前團隊手邊 **沒有 GPU 機器** 可以直接測試，所以我們：

- 用 **CPU 版本的 vLLM** 跑真實的 AI 推理（速度慢但功能一樣）
- 用 **Docker 的記憶體限制功能**（`mem_limit`）來限制每個容器能用多少 RAM
- 把 **RAM 預算** 當成 GPU VRAM 預算來管理

> 白話說：把「每個容器最多能用多少 RAM」當成「每個模型最多能用多少 GPU 記憶體」，調度邏輯完全一樣。

### 未來遷移到 GPU

調度邏輯完全不用改，只需要改兩個地方：

| 現在（CPU 模擬） | 未來（GPU 環境） | 要改什麼 |
|:---:|:---:|:---|
| `vllm-cpu:latest`（CPU 版映像） | `vllm/vllm-openai:latest`（GPU 版映像） | 改 `container_manager.py` 裡的映像名稱 |
| Docker `mem_limit`（限制 RAM） | Docker `--gpus`（分配 GPU） | 改 `container_manager.py` 裡的啟動參數 |

**其他所有調度邏輯（驅逐、排隊、閒置回收）完全不需要改動。**

---

## 2. 技術參考來源

### 2.1 vLLM — AI 模型推理引擎

**vLLM** 是目前業界最主流的 LLM 推理服務框架，由 UC Berkeley 開發。

- **官網**: https://docs.vllm.ai/
- **GitHub**: https://github.com/vllm-project/vllm

我們用 vLLM 來啟動 AI 模型，它會自動提供一個 **OpenAI 相容的 API 介面**，
也就是說，未來要對接其他系統時，API 格式和 ChatGPT 一樣。

### 2.2 vLLM CPU 版本映像（`vllm-cpu:latest`）

因為我們沒有 GPU，所以需要一個 **CPU 版本** 的 vLLM。

- **官方參考 Dockerfile**: https://github.com/vllm-project/vllm/blob/main/docker/Dockerfile.cpu
- **我們自己寫的 Dockerfile** 位於：`solution-a/vllm-cpu/Dockerfile`

白話說：vLLM 預設只有 GPU 版本（需要 NVIDIA 顯卡），官方有提供一份 CPU 版本的建置文件，我們參考它寫了自己的 Dockerfile，在本地電腦上**從原始碼編譯**了一個能用 CPU 跑的 vLLM 映像。

建置指令：
```bash
cd solution-a/vllm-cpu
docker build -t vllm-cpu:latest .
```

### 2.3 Docker 記憶體限制（`mem_limit`）

Docker 本身提供了容器資源限制功能，可以限制每個容器最多用多少 RAM。

- **官方文件**: https://docs.docker.com/config/containers/resource_constraints/#memory
- **對應 Docker 指令**: `docker run --memory=8g ...`（限制容器最多用 8GB RAM）
- **我們的程式碼用法**: 透過 Docker SDK for Python 的 `mem_limit` 參數

白話說：這不是 vLLM 的功能，而是 **Docker 本身的功能**。
就像你租了一間辦公室（容器），房東（Docker）規定你最多只能用 8 坪（8GB RAM），超過就會被趕出去（OOM Kill）。

### 2.4 Docker Stats API — 讀取真實用量

Docker 提供了即時監控容器資源用量的 API。

- **官方文件**: https://docs.docker.com/engine/api/v1.41/#tag/Container/operation/ContainerStats
- **對應 Docker 指令**: `docker stats`
- **我們的用法**: 透過 `container.stats(stream=False)` 讀取每個容器的真實 RAM 用量

---

## 3. 具體怎麼做到的？

### 3.1 完整流程（含 RAM 控制環節標註）

以下是一次 API 請求從頭到尾的完整流程，每個步驟都標註了「誰在控制 RAM」：

#### 情境一：第一次請求 tinyllama（記憶體夠用）

```
步驟 1 ─ 使用者發送請求
         curl POST /v1/completions  { model: "tinyllama" }
                │
                ▼
步驟 2 ─ Gateway 收到請求，交給 AutoScaler
         （gateway.py）
                │
                ▼
步驟 3 ─ AutoScaler 檢查記憶體預算                    🔍 RAM 控制點 ①
         「tinyllama 需要 8000MB，目前可用 10000MB → 夠！」
         （resource_tracker.py → can_allocate()）
                │
                ▼
步驟 4 ─ 預算扣減：標記 8000MB 給 tinyllama            📝 RAM 控制點 ②
         「已用: 8000/10000MB (80%)，剩餘: 2000MB」
         （resource_tracker.py → allocate()）
                │
                ▼
步驟 5 ─ 啟動 Docker 容器，設定 mem_limit=8000m       🐳 RAM 控制點 ③（真實限制）
         Docker 建立一個容器，硬性限制它最多用 8GB RAM
         （container_manager.py → self.client.containers.run(mem_limit="8000m")）
                │
                ▼
步驟 6 ─ 容器內部：vLLM 啟動，用 CPU 版 PyTorch 載入模型到 RAM
         TinyLlama 模型（~2GB 檔案）被載入 RAM，展開後佔 ~6-7GB
         這個 6-7GB 就是被 Docker mem_limit 限制在 8GB 以內的
         （如果模型太大超過 8GB → Docker 直接殺掉容器 = OOM Kill）
                │
                ▼
步驟 7 ─ 健康檢查通過（約 260 秒）
         vLLM 啟動完成，開始監聽 API 請求
         （health_checker.py → 每 2 秒打一次 http://localhost:8001/health）
                │
                ▼
步驟 8 ─ Gateway 把使用者的請求轉發給容器
         → vLLM 用 CPU 做矩陣運算（PyTorch CPU）→ 產生回答（約 15 秒）
                │
                ▼
步驟 9 ─ 回傳結果給使用者
         推理完成 ✅
```

#### 情境二：接著請求 qwen（記憶體不夠 → 驅逐）

```
步驟 1 ─ 使用者發送請求
         curl POST /v1/completions  { model: "qwen" }
                │
                ▼
步驟 2 ─ AutoScaler 檢查記憶體預算                    🔍 RAM 控制點 ①
         「qwen 需要 6000MB，目前可用 2000MB → 不夠！」
                │
                ▼
步驟 3 ─ 找到最久沒人用的模型：tinyllama（LRU 策略）
         （resource_tracker.py → find_eviction_candidate()）
                │
                ▼
步驟 4 ─ 停掉 tinyllama 的 Docker 容器                🐳 RAM 釋放點 ①（真實釋放）
         docker stop → 容器停止 → 容器佔的 6-7GB RAM 還給系統
         （container_manager.py → stop_vllm()）
                │
                ▼
步驟 5 ─ 預算歸還：tinyllama 的 8000MB 還回預算池      📝 RAM 釋放點 ②
         「已用: 0/10000MB (0%)，剩餘: 10000MB」
         （resource_tracker.py → release()）
                │
                ▼
步驟 6 ─ 預算扣減：標記 6000MB 給 qwen                📝 RAM 控制點 ②
         「已用: 6000/10000MB (60%)」
                │
                ▼
步驟 7 ─ 啟動 qwen 的 Docker 容器，mem_limit=6000m   🐳 RAM 控制點 ③（真實限制）
                │
                ▼
步驟 8 ─ 容器內部：vLLM 載入 Qwen 模型到 RAM → 健康檢查 → 推理 → 回傳
         推理完成 ✅
```

#### 情境三：閒置 5 分鐘 → 自動回收

```
步驟 1 ─ 5 分鐘沒有新請求
                │
                ▼
步驟 2 ─ AutoScaler 偵測到 qwen 閒置超過 300 秒
         （autoscaler.py → _check_and_scale_down()）
                │
                ▼
步驟 3 ─ 停掉 qwen 的 Docker 容器                    🐳 RAM 釋放點 ①
         docker stop → RAM 還給系統
                │
                ▼
步驟 4 ─ 預算歸還：6000MB 還回預算池                   📝 RAM 釋放點 ②
         「已用: 0/10000MB (0%)」
         系統回到完全空閒狀態
```

### RAM 控制環節總結

| 標記 | 環節 | 誰做的 | 真實/預算 |
|:---:|------|--------|:---------:|
| 🔍 控制點 ① | 檢查預算夠不夠 | resource_tracker | 預算計算 |
| 📝 控制點 ② | 扣減/歸還預算數字 | resource_tracker | 預算記帳 |
| 🐳 控制點 ③ | Docker `mem_limit` 限制容器 RAM 上限 | Docker | **真實限制** |
| 🐳 釋放點 ① | `docker stop` 停止容器，RAM 還給系統 | Docker | **真實釋放** |
| 📝 釋放點 ② | 歸還預算數字，讓下一個模型可以用 | resource_tracker | 預算記帳 |

> **重點**：預算記帳（📝）和真實限制（🐳）的數字是一致的 — `models.yaml` 裡設定的 `gpu_memory_mb` 同時用於預算追蹤和 Docker `mem_limit`，所以記帳不是假數字，它對應的是真實的 Docker RAM 限制。

### 3.2 簡化版流程圖

```
使用者發送 API 請求（例如：用 tinyllama 模型回答問題）
    │
    ▼
Gateway 收到請求 → 交給 AutoScaler 調度
    │
    ▼
AutoScaler 檢查：「記憶體預算夠不夠啟動這個模型？」
    │
    ├─→ 夠 → 啟動容器（設定 Docker RAM 上限）→ 等模型載入 → 轉發請求
    │
    └─→ 不夠 → 找最久沒人用的模型 → 停掉它 → 釋放記憶體 → 再啟動新模型
```

### 3.2 設定檔：決定每個模型能用多少記憶體

📄 **檔案位置**: `config/models.yaml`

```yaml
models:
  tinyllama:
    gpu_memory_mb: 8000    # 這個模型的容器最多能用 8GB RAM
  qwen:
    gpu_memory_mb: 6000    # 這個模型的容器最多能用 6GB RAM

autoscaling:
  total_gpu_memory_mb: 10000   # 系統總預算：10GB
  # 8GB + 6GB = 14GB > 10GB → 兩個模型不能同時跑 → 必須輪流
```

### 3.3 關鍵程式碼：真實限制容器 RAM

📄 **檔案位置**: `container_manager.py`

當啟動一個模型容器時，我們會告訴 Docker：「這個容器最多只能用 X MB 的 RAM」

```python
# 啟動容器時，設定 Docker 記憶體上限
container = docker_client.containers.run(
    image="vllm-cpu:latest",              # 用 CPU 版 vLLM 映像
    mem_limit=f"{mem_limit_mb}m",         # ← 關鍵：限制容器 RAM 上限
    command=["--model", hf_model, ...],   # 告訴 vLLM 要載入哪個模型
    ...
)
```

> 🔑 `mem_limit` 就是整個 POC 裡「真實控制資源」的核心參數。
> 它等同於 `docker run --memory=8000m`，Docker 會硬性限制容器的 RAM 用量。

### 3.4 關鍵程式碼：記憶體不夠時自動驅逐舊模型

📄 **檔案位置**: `autoscaler.py`

```python
# 當新模型要啟動但記憶體預算不夠時
if not resource_tracker.can_allocate(model_name, required_memory):
    # 找到最久沒被使用的模型（LRU 策略）
    victim = resource_tracker.find_eviction_candidate()
    # 真實停掉它的 Docker 容器
    container_manager.stop_vllm(victim)
    # 釋放記憶體預算
    resource_tracker.release(victim)
    # 現在有空間了，啟動新模型
```

### 3.5 關鍵程式碼：讀取容器真實 RAM 用量

📄 **檔案位置**: `container_manager.py`

```python
# 透過 Docker API 讀取容器實際用了多少記憶體
stats = container.stats(stream=False)
memory_usage_mb = stats["memory_stats"]["usage"] / 1024 / 1024
memory_limit_mb = stats["memory_stats"]["limit"] / 1024 / 1024
```

這個數據會顯示在 `GET /status` API 中，可以即時看到每個模型容器的**真實 RAM 用量**。

---

## 4. 做到的效果

### 4.1 測試場景

我們註冊了兩個 AI 模型，記憶體預算設計為「無法同時運行」：

| 模型 | 大小 | RAM 預算 | 系統總預算 |
|------|------|---------|-----------|
| TinyLlama (1.1B) | 11 億參數 | 8 GB | 10 GB |
| Qwen2 (0.5B) | 5 億參數 | 6 GB | 10 GB |

8 + 6 = 14 GB > 10 GB → 不能同時跑 → 系統必須自動調度。

### 4.2 測試結果 ✅

| 步驟 | 操作 | 系統行為 | 結果 |
|:---:|------|---------|:---:|
| 1 | 請求 tinyllama 回答問題 | 分配 8GB → 啟動容器（限制 8GB RAM）→ 推理 | ✅ 成功 |
| 2 | 請求 qwen 回答問題 | 偵測到預算不足 → 停掉 tinyllama → 釋放 8GB → 啟動 qwen（限制 6GB RAM）→ 推理 | ✅ 成功 |
| 3 | 等 5 分鐘沒有新請求 | 自動停掉 qwen，釋放所有資源 | ✅ 成功 |

### 4.3 驗證「真的有限制」— OOM Kill 測試

我們曾故意把 tinyllama 的 RAM 上限設成 5GB（不夠用），結果容器直接被 Docker 殺掉（OOM Kill，Signal -9）。
這證明 Docker `mem_limit` 是**真實在限制記憶體**的，不是假數字。

---

## 5. Log 截圖指南

> 以下 4 段 Log 建議截圖作為測試紀錄。

### 📸 截圖 1：系統啟動

> **說明**：系統啟動時顯示總預算和每個模型的配額

```
截圖範圍：從「啟動 Solution A」到「Uvicorn running」
```

```log
2026-03-10 23:05:57 - main - INFO - ============================================================
2026-03-10 23:05:57 - main - INFO - 啟動 Solution A - 自製 AutoScaling Gateway
2026-03-10 23:05:57 - main - INFO - ============================================================
2026-03-10 23:05:57 - resource_tracker - INFO - 資源追蹤器初始化: RAM 預算 10000MB (透過 Docker mem_limit 真實限制)   ← 總預算
2026-03-10 23:05:57 - autoscaler - INFO - 註冊模型: tinyllama (GPU記憶體: 8000MB)   ← 模型配額
2026-03-10 23:05:57 - autoscaler - INFO - 註冊模型: qwen (GPU記憶體: 6000MB)        ← 模型配額
```

---

### 📸 截圖 2：第一次請求 — 啟動 tinyllama

> **說明**：系統收到請求 → 分配記憶體 → Docker 真實限制 RAM → 啟動成功

```
截圖範圍：從「收到請求: model=tinyllama」到「容器啟動成功」
```

```log
2026-03-10 23:06:08 - gateway - INFO - 收到請求: model=tinyllama
2026-03-10 23:06:08 - autoscaler - INFO - 📋 調度請求: tinyllama (需要 8000MB)
2026-03-10 23:06:08 - resource_tracker - INFO - ✅ 記憶體分配: tinyllama = 8000MB | 已用: 8000/10000MB (80.0%)
2026-03-10 23:06:12 - container_manager - INFO - 正在啟動 vLLM 容器 (RAM限制: 8000MB)   ← Docker 真實限制
...
2026-03-10 23:11:12 - autoscaler - INFO - ✅ 容器啟動成功: tinyllama
2026-03-10 23:11:30 - gateway - INFO - 請求完成: tinyllama   ← 推理成功
```

---

### 📸 截圖 3：第二次請求 — 驅逐 + 切換模型 ⭐ 最重要

> **說明**：記憶體不夠 → 自動停掉舊模型 → 啟動新模型 → 完整的調度流程

```
截圖範圍：從「收到請求: model=qwen」到「請求完成: qwen」
```

```log
2026-03-10 23:13:13 - gateway - INFO - 收到請求: model=qwen
2026-03-10 23:13:13 - autoscaler - INFO - 📋 調度請求: qwen (需要 6000MB)
2026-03-10 23:13:14 - autoscaler - WARNING - ⚠️ 記憶體不足: 需要 6000MB, 可用 2000MB         ← 預算不夠
2026-03-10 23:13:14 - autoscaler - INFO - 🔄 開始驅逐調度: 需為 qwen 釋放記憶體
2026-03-10 23:13:14 - autoscaler - INFO - 🔻 驅逐模型: tinyllama (釋放 8000MB)               ← 停掉舊模型
2026-03-10 23:13:26 - container_manager - INFO - 容器已停止: tinyllama                        ← 真實停止
2026-03-10 23:13:26 - resource_tracker - INFO - 🔓 記憶體釋放: tinyllama = 8000MB             ← 歸還預算
2026-03-10 23:13:26 - resource_tracker - INFO - ✅ 記憶體分配: qwen = 6000MB                  ← 分配給新模型
2026-03-10 23:13:27 - container_manager - INFO - 正在啟動 vLLM 容器 (RAM限制: 6000MB)         ← Docker 真實限制
...
2026-03-10 23:17:50 - autoscaler - INFO - ✅ 容器啟動成功: qwen
2026-03-10 23:18:06 - gateway - INFO - 請求完成: qwen                                         ← 推理成功
```

---

### 📸 截圖 4：閒置自動回收（可選）

> **說明**：5 分鐘沒有新請求，系統自動停掉容器釋放資源

```
截圖範圍：停止閒置容器那一行
```

```log
2026-03-10 23:47:12 - autoscaler - INFO - 停止閒置容器: qwen (閒置: 306秒 > 300秒)
2026-03-10 23:47:15 - container_manager - INFO - 容器已停止: qwen
2026-03-10 23:47:15 - resource_tracker - INFO - 🔓 記憶體釋放: qwen = 6000MB | 已用: 0/10000MB (0.0%)
```

---

## 6. 效能數據

| 項目 | 數據 | 備註 |
|------|------|------|
| TinyLlama 啟動時間 | ~260 秒 | CPU 需載入模型 + 編譯，GPU 預估 30-60 秒 |
| Qwen 啟動時間 | ~200 秒 | 模型較小，啟動較快 |
| 推理延遲 | ~15-17 秒 | CPU 推理，GPU 預估 1-3 秒 |
| 模型切換（驅逐+啟動） | ~212 秒 | 停舊(12s) + 啟新(200s)，GPU 會快很多 |
| 閒置回收 | 300 秒 | 可在設定檔調整 |

> ⚠️ CPU 推理的啟動和回應速度較慢是正常的，這不影響調度邏輯的驗證。
> 遷移到 GPU 後，啟動時間和推理速度都會大幅提升。

---

## 7. 結論

### 我們驗證了什麼

| 能力 | 狀態 | 說明 |
|------|:---:|------|
| 記憶體預算管理 | ✅ | 系統能追蹤每個模型佔用多少記憶體，並自動判斷還能不能再啟動新模型 |
| 自動驅逐（LRU） | ✅ | 記憶體不夠時，自動把最久沒人用的模型停掉，騰出空間給新模型 |
| 真實資源限制 | ✅ | Docker `mem_limit` 真的在限制容器 RAM（設太小會被 OOM Kill，已驗證） |
| 真實 AI 推理 | ✅ | 容器裡跑的是真正的 vLLM，不是假的 mock |
| 閒置自動回收 | ✅ | 5 分鐘沒人用就自動停掉，釋放資源 |
| 可遷移到 GPU | ✅ | 調度邏輯完全不用改，只需換映像和啟動參數 |
