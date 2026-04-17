# POC 問答筆記 — VRAM、資源調度、測試流程

> **日期**: 2026-03-13
> **相關專案**: vllm-gpu-memory-scheduler-poc (Solution A + Solution B)

---

## Q1: VRAM 是什麼？H100 的 95.3GB 就是 VRAM 嗎？

### VRAM = Video RAM = 顯示記憶體

VRAM 是 GPU 卡上**自帶的記憶體**，專門給 GPU 計算用的，跟主機的 RAM 是分開的。

```
一台伺服器的記憶體架構:

┌──────────────────────────────────────────────┐
│                  伺服器主機                   │
│                                              │
│  CPU ←→ RAM (主機記憶體, 例如 512GB)          │  ← 一般程式用的記憶體
│                                              │
│  GPU 卡 #1 (H100) ←→ VRAM (80GB)             │  ← GPU 專用記憶體
│  GPU 卡 #2 (H100) ←→ VRAM (80GB)             │
│  GPU 卡 #3 (H100) ←→ VRAM (80GB)             │
│  GPU 卡 #4 (H100) ←→ VRAM (80GB)             │
│                                              │
└──────────────────────────────────────────────┘
```

### H100 的 VRAM

| 型號 | VRAM | 說明 |
|:---|:---|:---|
| H100 SXM | **80GB** HBM3 | 資料中心版（最常見） |
| H100 NVL | **95.3GB** HBM3 | NVLink 版（你提到的數字） |
| H100 PCIe | **80GB** HBM3 | PCIe 插槽版 |

> **你提到的 `H100 (total 95.3GB) × 4 = 195.3GB`**
> 
> 這裡的 95.3GB 是**一張 H100 NVL 卡的 VRAM**。
> 4 張卡的話，VRAM 總量 = 95.3 × 4 = **381.2GB**（不是 195.3GB，你可能筆誤了？）。
> 
> 不過如果用了 NVLink 把兩張卡連起來（2 卡為一組），可能對外顯示為 95.3 × 2 = 190.6GB 的虛擬統一記憶體空間。

### VRAM 就是「GPU 的容量」嗎？

嚴格來說 VRAM 是 GPU 的**記憶體容量**，不是「運算能力」：

| 概念 | 比喻 | GPU 對應 |
|:---|:---|:---|
| **VRAM（記憶體）** | 桌子有多大 | 能放多大的模型 |
| **CUDA 核心（算力）** | 有幾個員工 | 算得多快 |
| **記憶體頻寬** | 走道有多寬 | 資料搬運多快 |

當大家說「這個模型需要 80GB GPU」時，通常是指**需要 80GB VRAM 來存放模型的權重和中間計算結果**。

### 為什麼 VRAM 是我們調度的重點？

因為 AI 模型載入後會**一直佔著 VRAM 不放**（就像放在桌上的東西不收就一直佔空間）。
如果 4 張 H100 的 VRAM 總共 381GB，而每個模型要佔 80GB，那最多只能同時跑 4 個模型。
第 5 個要上就必須把某個舊的踢下去 — **這就是我們整個 POC 在做的調度**。

---

## Q2: 哪段程式碼真實控制了資源的釋放跟調度？

### ⚠️ 重要澄清：我們調度的是「RAM」（模擬 VRAM），不是 CPU

CPU 是「用完就放」的資源（像員工的雙手，算完就空了），不需要調度。
**需要調度的是 RAM/VRAM**（像桌子空間，模型放上去就一直佔著，要手動清掉）。

### Solution A — 真實控制資源的程式碼

#### ① 真實限制 RAM — Docker `mem_limit`

📄 `solution-a/src/container_manager.py` **第 93-111 行**

```python
container = self.client.containers.run(
    image=vllm_cpu_image,
    ...
    mem_limit=mem_limit,   # ← 第 109 行：真實限制容器 RAM 上限
    ...
)
```

> **這行是 Solution A 裡唯一「真實控制資源」的地方。**
> `mem_limit=f"{mem_limit_mb}m"` 告訴 Docker：「這個容器最多只能用 X MB 的 RAM」。
> 超過就被 Docker OOM Kill（真的殺掉）。

#### ② 真實釋放 RAM — `docker stop`

📄 `solution-a/src/container_manager.py` **第 125-149 行**

```python
def stop_vllm(self, model_name: str) -> bool:
    ...
    vllm_container.container.stop(timeout=10)   # ← 第 143 行：真實停止容器
    del self.containers[model_name]              # ← 第 144 行：清除引用
```

> 容器被 `stop()` 後，它佔用的所有 RAM 都會被系統收回。這是**真實釋放**。

#### ③ 調度決策 — 記帳 + 驅逐

📄 `solution-a/src/autoscaler.py` **第 100 行**（檢查記帳）

```python
if not self.resource_tracker.can_allocate(model_name, required_memory):
    # 帳本說不夠 → 觸發驅逐
```

📄 `solution-a/src/autoscaler.py` **第 160-161 行**（執行驅逐）

```python
self.container_manager.stop_vllm(victim)    # ← 真實停止容器（釋放 RAM）
self.resource_tracker.release(victim)        # ← 更新帳本
```

#### ④ 讀取真實 RAM 用量

📄 `solution-a/src/container_manager.py` **第 171-196 行**

```python
def get_container_stats(self, model_name: str) -> dict:
    stats = container.stats(stream=False)
    memory_usage_bytes = memory_stats.get("usage", 0)     # ← 真實 RAM 用量
    memory_limit_bytes = memory_stats.get("limit", 0)     # ← Docker 限制上限
```

> 這是 Solution A 獨有的 — 可以透過 Docker API 讀到每個容器**真實用了多少 RAM**。

### Solution B — 真實控制資源的程式碼

#### ① 真實佔用 RAM — vLLM 載入模型

📄 `solution-b/src/vllm_manager.py` **第 100-105 行**

```python
from vllm import LLM
self.loaded_models[model_name] = LLM(       # ← 真實佔用 RAM（模型權重 + KV cache）
    model=config["hf_model"],
    max_model_len=config["max_model_len"],
    dtype="auto",
)
```

> `LLM(...)` 執行時，vLLM 會把模型權重載入 RAM，並分配 KV Cache。這是**真實佔用 RAM**。

#### ② 真實釋放 RAM — `del` + `gc.collect()`

📄 `solution-b/src/vllm_manager.py` **第 128-134 行**

```python
del self.loaded_models[model_name]    # ← 第 129 行：刪除 vLLM 物件
del self.last_used[model_name]        # ← 第 130 行：清除時間記錄
self.allocated_memory -= freed_mb     # ← 第 131 行：更新帳本
gc.collect()                          # ← 第 134 行：強制垃圾回收，真實釋放 RAM
```

> `del` 刪除 Python 物件後，`gc.collect()` 強制 Python 回收記憶體。這是**真實釋放 RAM**。

#### ③ 調度決策 — 記帳 + 驅逐

📄 `solution-b/src/vllm_manager.py` **第 85 行**（檢查記帳）

```python
if self.allocated_memory + needed_mb > self.total_memory_mb:
    # 帳本說不夠 → 觸發驅逐
```

📄 `solution-b/src/vllm_manager.py` **第 60-69 行**（執行驅逐）

```python
lru_model = min(self.last_used, key=self.last_used.get)  # 找最久沒用的
self._unload_model(lru_model)                              # 卸載（真實釋放 RAM）
```

### 總整理

| 動作 | Solution A 程式碼 | Solution B 程式碼 | 是真實控制嗎？ |
|:---|:---|:---|:---:|
| **限制 RAM 上限** | `container_manager.py:109` `mem_limit=` | Docker `--memory=12g`（指令層級） | ✅ 真實 |
| **佔用 RAM** | Docker 啟動容器時自動佔用 | `vllm_manager.py:101` `LLM(...)` | ✅ 真實 |
| **釋放 RAM** | `container_manager.py:143` `container.stop()` | `vllm_manager.py:129-134` `del + gc.collect()` | ✅ 真實 |
| **記帳預算** | `resource_tracker.py:68` `allocations[name]=...` | `vllm_manager.py:108` `allocated_memory +=` | ❌ 純記帳 |
| **調度決策** | `autoscaler.py:100` `can_allocate()` | `vllm_manager.py:85` `if allocated + needed > total` | ❌ 純邏輯 |
| **讀取真實用量** | `container_manager.py:182` `container.stats()` | ❌ 沒有 | A 有、B 沒有 |

---

## Q3: 測試流程圖（精簡版）

### 情境設定

```
模型 A (TinyLlama): 需要 8,000MB RAM
模型 B (Qwen):      需要 6,000MB RAM
系統總預算:          10,000MB
                     A + B = 14,000MB > 10,000MB → 不能同時跑
```

### 測試流程圖

```
時間 ──────────────────────────────────────────────────────────────→

【測試 1】請求模型 A
│
├─ 帳本檢查: 已用 0MB + 需要 8000MB ≤ 10000MB → ✅ 夠
├─ 載入模型 A → 真實佔用 RAM
├─ 推理 → 回傳結果
│  帳本: [A=8000MB] 已用 8000/10000MB (80%)
│
│
【測試 2】再次請求模型 A（模型已載入）
│
├─ 模型 A 還在記憶體裡 → 不需重新載入
├─ 直接推理 → 回傳結果（速度快很多）
│
│
【測試 3】請求模型 B（觸發 LRU 驅逐） ⭐ 核心測試
│
├─ 帳本檢查: 已用 8000MB + 需要 6000MB = 14000MB > 10000MB → ❌ 不夠
├─ LRU 驅逐: 找到最久沒用的 → 模型 A
├─ 卸載模型 A → 真實釋放 RAM
│  帳本: [] 已用 0/10000MB
├─ 載入模型 B → 真實佔用 RAM
├─ 推理 → 回傳結果
│  帳本: [B=6000MB] 已用 6000/10000MB (60%)
│
│
【測試 4】請求模型 A（反向切換，驗證雙向驅逐）
│
├─ 帳本檢查: 已用 6000MB + 需要 8000MB = 14000MB > 10000MB → ❌ 不夠
├─ LRU 驅逐: 卸載模型 B → 真實釋放 RAM
├─ 載入模型 A → 推理 → 回傳結果
│  帳本: [A=8000MB] 已用 8000/10000MB (80%)
│
│
【測試 5】等待 5 分鐘（閒置自動回收）
│
├─ 系統偵測: 模型 A 閒置超過 300 秒
├─ 自動卸載模型 A → 真實釋放 RAM
│  帳本: [] 已用 0/10000MB (0%)
│
```

### 效能數據

| 測試 | Solution A | Solution B |
|:---|:---|:---|
| 測試 1: 首次載入 A | ~260 秒 | ~204 秒 |
| 測試 2: A 已載入再推理 | ~15 秒 | ~6.6 秒 |
| 測試 3: 驅逐 A + 載入 B | ~212 秒 | ~116 秒 |
| 測試 4: 驅逐 B + 載入 A | ~200 秒 | ~60 秒 |

---

## Q4: 4 張 H100 的情況下，記憶體預算可以展延嗎？

### 可以！這正是我們架構設計的彈性所在。

目前測試的設定：

```
總預算: 10,000MB
模型 A: 8,000MB
模型 B: 6,000MB
A + B = 14,000MB > 10,000MB → 不能同時跑 → 強制驅逐
```

如果你有 4 張 H100 NVL（每張 95.3GB VRAM）：

```
總預算: 381,200MB (95,300MB × 4)
模型 A: 假設需要 80,000MB
模型 B: 假設需要 60,000MB
A + B = 140,000MB < 381,200MB → ✅ 可以同時跑！
```

### 在程式碼裡怎麼改？

**只需要改一個數字 — `models.yaml` 的 `total_memory_mb`：**

```yaml
# 現在（CPU 模擬，故意設小，強制觸發驅逐）
resource_management:
  total_memory_mb: 10000     # 10GB 預算

# 未來（4 × H100 NVL）
resource_management:
  total_memory_mb: 381200    # 381GB VRAM 預算
```

### 不同預算下的行為

| 總預算 | A (8GB) + B (6GB) | 行為 |
|:---|:---|:---|
| **10 GB** | 14 GB > 10 GB | ❌ 不能同時跑，必須驅逐 |
| **14 GB** | 14 GB = 14 GB | ⚠️ 剛好夠，但沒有餘量 |
| **20 GB** | 14 GB < 20 GB | ✅ 可以同時跑，還剩 6 GB |
| **381 GB** (4×H100) | 14 GB << 381 GB | ✅ 輕鬆同時跑，還能再加很多模型 |

### 程式碼流程圖（預算夠 vs 不夠）

```
請求模型 B，模型 A 已載入

帳本檢查: 已用(A) + 需要(B) ≤ 總預算？
    │
    ├─ YES（預算夠）→ 直接載入 B → A 和 B 同時在記憶體裡
    │                  不需要驅逐任何模型
    │
    └─ NO（預算不夠）→ LRU 驅逐最舊的 → 卸載 A → 載入 B
                       同一時間只有一個模型在記憶體裡
```

> **白話說**：我們 POC 故意把預算設小（10GB），是為了**觸發驅逐邏輯**來驗證調度功能。
> 實際上線如果預算夠大，多個模型可以同時存在，完全不需要驅逐。

---

## Q5: A 正在跑時 B 進來，流程是什麼？

### 你的理解大致正確，但有一個小差異。完整流程如下：

```
情境: 模型 A 正在推理中（還沒回傳結果），B 的請求進來了

┌─────────────────────────────────────────────────────────┐
│ 時間線                                                   │
│                                                         │
│ T=0s    用戶請求 A → Manager 開始推理 A                   │
│                                                         │
│ T=3s    用戶請求 B → Manager 正在忙（max_ongoing=1）      │
│         │                                               │
│         └→ B 被放進 Ray Serve 等待佇列 ⏳                │
│            （不會去檢查記憶體，因為還沒輪到它）             │
│                                                         │
│ T=7s    A 推理完成 → 回傳結果給用戶                       │
│                                                         │
│ T=7s    輪到 B → Manager 開始處理 B 的請求                │
│         ├→ 檢查記帳: 8000(A) + 6000(B) = 14000 > 10000  │
│         ├→ 記憶體不夠 → LRU 驅逐 A                       │
│         ├→ 卸載 A（del + gc.collect → 真實釋放 RAM）      │
│         ├→ 載入 B（LLM(...) → 真實佔用 RAM）             │
│         └→ 推理 B → 回傳結果                              │
│                                                         │
└─────────────────────────────────────────────────────────┘
```

### 重點澄清

| 問題 | 答案 |
|:---|:---|
| B 進來時會先檢查記憶體嗎？ | **不會**。因為 `max_ongoing_requests=1`，B 會先排隊，輪到它才檢查。 |
| A 正在推理時會被中斷嗎？ | **不會**。A 會完整推理完才處理 B。 |
| A 推理完後會自動釋放嗎？ | **不會自動釋放**。A 推理完後模型還在記憶體裡（等著被再次使用）。 |
| 那 A 什麼時候被釋放？ | **B 要載入時才被驅逐**。因為帳本說空間不夠，才觸發 LRU 把 A 踢掉。 |
| 如果記憶體夠呢？ | 如果預算夠（例如預算 20GB），A 和 B 可以**同時在記憶體裡**，B 直接載入不用驅逐。 |

### 兩種情境對比

```
情境 A：記憶體不夠（預算 10GB）
  B 排隊 → A 推理完 → 輪到 B → 檢查帳本 → 不夠 → 驅逐 A → 載入 B → 推理 B

情境 B：記憶體夠（預算 20GB）
  B 排隊 → A 推理完 → 輪到 B → 檢查帳本 → 夠 → 直接載入 B → 推理 B
  （A 還在記憶體裡，下次請求 A 可以直接用，不用重新載入）
```

> **你說的「我們調整了邏輯讓他會釋放」是對的** —
> 正常情況下模型不會自動釋放（推理完還留在記憶體），
> 我們寫的 LRU 驅逐邏輯會在「新模型要進來但空間不夠」時，主動把舊模型踢掉。
> 另外還有「閒置超時」機制（5 分鐘沒人用就自動卸載）。

---

## Q6: Log 中哪段顯示真的有調度/釋放資源？

### Solution A 的關鍵 Log

```log
# ① 帳本檢查：記憶體不夠
autoscaler - WARNING - ⚠️ GPU記憶體不足: 需要 6000MB, 可用 2000MB

# ② 決定驅逐哪個模型
autoscaler - INFO - 🔄 開始驅逐調度: 需為 qwen 釋放記憶體
autoscaler - INFO - 🔻 驅逐模型: tinyllama (釋放 8000MB)

# ③ 真實停止容器（RAM 被系統回收）
container_manager - INFO - 容器已停止: tinyllama           ← ⭐ 真實釋放

# ④ 更新帳本
resource_tracker - INFO - 🔓 記憶體釋放: tinyllama = 8000MB | 已用: 0/10000MB (0.0%)

# ⑤ 分配預算給新模型
resource_tracker - INFO - ✅ 記憶體分配: qwen = 6000MB | 已用: 6000/10000MB (60.0%)

# ⑥ 真實啟動新容器（RAM 被佔用）
container_manager - INFO - 正在啟動 vLLM 容器 (RAM限制: 6000MB)  ← ⭐ 真實佔用
autoscaler - INFO - ✅ 容器啟動成功: qwen
```

### Solution B 的關鍵 Log

```log
# ① 帳本檢查：記憶體不夠
VLLMModelManager - ⚠️ 記憶體不足: 需要 6000MB, 可用 2000MB, 觸發 LRU 驅逐

# ② 驅逐模型（真實釋放 RAM）
VLLMModelManager - 🔄 記憶體不足，驅逐模型: tinyllama (閒置 XX秒, 釋放 8000MB)
VLLMModelManager - 🗑️ 已卸載模型: tinyllama (釋放 8000MB)       ← ⭐ 真實釋放（del + gc.collect）
VLLMModelManager - 📊 記憶體使用: 0/10000MB (0%)

# ③ 載入新模型（真實佔用 RAM）
VLLMModelManager - 🚀 載入模型: qwen (Qwen/Qwen2-0.5B-Instruct, 預算 6000MB)
(EngineCore_DP0) - Initializing a V1 LLM engine...           ← ⭐ vLLM 真的在載入模型
(EngineCore_DP0) - Loading safetensors checkpoint shards...   ← ⭐ 模型權重載入 RAM
(EngineCore_DP0) - GPU KV cache size: 47,616 tokens           ← ⭐ KV Cache 分配 RAM
VLLMModelManager - ✅ 模型載入完成: qwen (耗時 XX秒)
VLLMModelManager - 📊 記憶體使用: 6000/10000MB (60%)
```

### 怎麼看懂 Log

| Log 標記 | 意思 | 是真實操作嗎？ |
|:---|:---|:---:|
| ⚠️ 記憶體不足 | 帳本說空間不夠 | ❌ 純記帳判斷 |
| 🔻 驅逐模型 / 🗑️ 已卸載 | 正在卸載舊模型 | ✅ 真實釋放 RAM |
| 🔓 記憶體釋放 | 帳本更新 | ❌ 純記帳 |
| 📊 記憶體使用 | 帳本狀態 | ❌ 純記帳 |
| 🚀 載入模型 | 正在載入新模型 | ✅ 真實佔用 RAM |
| `Loading safetensors...` | vLLM 正在把模型權重從硬碟讀進 RAM | ✅ **最真實的 RAM 佔用證據** |
| `GPU KV cache size: 47,616` | vLLM 分配了 KV Cache | ✅ **真實分配 RAM** |
| ✅ 容器啟動成功 / 模型載入完成 | 完成 | ✅ |

> **重點**：
> - 帶 emoji 的 log（⚠️ 🔻 🔓 📊 🚀）是我們自己寫的調度邏輯
> - 不帶 emoji 的 log（`Loading safetensors`、`KV cache size`）是 **vLLM 引擎** 印出來的
> - vLLM 的 log 才是「真實操作」的最直接證據

---

## 附錄：名詞對照表

| 術語 | 白話解釋 | 在我們 POC 裡的對應 |
|:---|:---|:---|
| VRAM | GPU 卡上的記憶體 | 用主機 RAM 模擬 |
| mem_limit | Docker 容器 RAM 上限 | Solution A 用這個限制每個模型 |
| LRU | Least Recently Used（最久沒用的先踢掉） | 兩個方案都用 |
| KV Cache | 模型推理時存放中間結果的快取 | `VLLM_CPU_KVCACHE_SPACE=1` 限制為 1GB |
| Ray Actor | 有狀態的 Python 物件，跑在獨立 process | Solution B 的 VLLMModelManager |
| DeploymentHandle | Ray Serve 裡 Actor 之間的通訊管道 | Gateway → Manager |
| OOM Kill | Out Of Memory Kill（記憶體超標被殺） | Docker 或 Ray 在記憶體超標時殺 process |
