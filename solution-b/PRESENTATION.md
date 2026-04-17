# Ray Serve 多模型記憶體調度 — 測試方案簡報

> **日期**: 2026-03-14
> **方案**: Solution B — Ray Serve 統一調度
> **測試環境**: Windows 11 / Docker Desktop (WSL2) / 16GB RAM / CPU-only

---

## 1. 這個測試是否達成了最初的目標？

### 最初的目標

> **在 GPU VRAM 有限的情況下，自動管理多個 AI 模型的上下線。**
>
> 例如：一張 GPU 有 24GB VRAM，模型 A 需要 16GB、模型 B 需要 12GB，兩個放不下。
> 系統必須自動判斷「記憶體不夠 → 驅逐舊模型 → 載入新模型」。

### 達成狀況

| 目標項目 | 是否達成 | 說明 |
|:---|:---:|:---|
| 多模型動態載入/卸載 | ✅ | 模型按需載入，使用後保留在記憶體中 |
| 記憶體預算追蹤 | ✅ | 設定 10GB 總預算，兩模型合計 14GB 超標，觸發調度 |
| LRU 自動驅逐 | ✅ | 記憶體不足時自動驅逐最久沒用的模型 |
| 雙向模型切換 | ✅ | A→B 和 B→A 都驗證成功 |
| 閒置自動回收 | ✅ | 超過 5 分鐘未使用的模型自動卸載 |
| 真實 AI 推理 | ✅ | 使用 vLLM 引擎，真的載入模型權重並產生回覆 |
| Status API 監控 | ✅ | 即時查詢記憶體使用狀態和模型載入情況 |

**結論：所有目標測試項目全部達成。Solution A（自製方案）和 Solution B（Ray Serve）達成了完全一樣的功能效果。**

> 雖然目前跑在 CPU + RAM 上（模擬 GPU VRAM），但調度邏輯與真實 GPU 環境完全相同。
> 差別只在「模型跑在 CPU 上比較慢」，調度策略本身不受影響。

### 既然功能一樣，差異在哪？

兩個方案的差異不在「做到什麼」，而在「怎麼做到的」：

| 比較項目 | Solution A（自製） | Solution B（Ray Serve） |
|:---|:---|:---|
| **模型怎麼跑** | 每個模型一個獨立 Docker 容器 | 所有模型在同一個 process 裡載入/卸載 |
| **調度邏輯** | 自己寫 ~990 行程式碼 | Ray Serve 框架處理大部分，自寫 ~475 行 |
| **請求怎麼轉發** | Gateway 用 HTTP 轉發到模型容器 | Gateway 透過 Ray 內部通訊直接呼叫 |
| **請求排隊** | 自己用 asyncio.Queue 實現 | Ray Serve 內建（max_ongoing_requests） |
| **監控面板** | 無 | Ray Dashboard（Web UI） |

### 用了 Ray Serve 之後的好處

- **程式碼量減半**（990 行 → 475 行）— 排隊、健康檢查、HTTP 路由等不用自己寫
- **推理速度更快** — 不經過 HTTP 轉發，直接在 process 內呼叫，重複推理快 56%
- **模型切換更快** — 不用啟停 Docker 容器，直接 del/new Python 物件，切換快 45-70%
- **內建監控** — Ray Dashboard 提供 Web UI，可以看 Deployment 狀態和 Log
- **可擴展到多機** — Ray 原生支援分散式部署，未來擴展不需改架構

### 用了 Ray Serve 之後的壞處 / 需要考量的點

- **模型之間沒有隔離** — 所有模型跑在同一個 process，一個模型出錯可能導致全部掛掉。Solution A 用獨立容器，一個掛了不影響其他的
- **記憶體限制較粗糙** — 只能限制整個容器的 RAM，無法像 Solution A 那樣用 Docker mem_limit 限制每個模型的 RAM 上限
- **框架學習成本** — 團隊需要學 Ray Serve 的 Deployment、Actor、Handle 等概念
- **Ray 本身佔資源** — Ray Head Node、Dashboard、GCS 等背景服務額外佔用 ~1.5GB RAM
- **API 版本變動** — Ray 2.54.0 就改了多個 API 名稱（本次 POC 實際踩到 3 個 breaking change），需持續追蹤版本更新
- **除錯較困難** — 錯誤堆疊跨越 Ray Actor 邊界，比單純的 FastAPI 應用更難追蹤問題

### 選擇建議

| 情境 | 建議 | 原因 |
|:---|:---|:---|
| 團隊不熟 Ray、只需單機部署 | Solution A | 架構簡單，不依賴額外框架 |
| 需要模型之間嚴格隔離 | Solution A | 容器級隔離更安全 |
| 追求更快的模型切換和推理速度 | Solution B | 省掉容器和 HTTP 開銷 |
| 未來需要多機 GPU 叢集 | Solution B | Ray 原生支援分散式 |
| 需要 autoscaling、rolling update | Solution B | Ray Serve 內建這些功能 |

---

## 2. 測試結果

### 測試流程與數據

| 測試 | 操作 | 發生了什麼 | 耗時 |
|:---|:---|:---|:---|
| **測試 1** | 請求模型 A (TinyLlama 1.1B) | 首次載入，下載模型 + 初始化引擎 + 推理 | ~204 秒 |
| **測試 2** | 再次請求模型 A | 模型已在記憶體中，直接推理 | ~6.6 秒 |
| **測試 3** | 請求模型 B (Qwen 0.5B) | 記憶體不足 → 自動驅逐 A → 載入 B → 推理 | ~116 秒 |
| **測試 4** | 再次請求模型 A | 記憶體不足 → 自動驅逐 B → 載入 A → 推理 | ~60 秒 |

### 記憶體預算變化

```
測試 1 後:  [A=8000MB]         已用 8,000 / 10,000 MB (80%)
測試 2 後:  [A=8000MB]         已用 8,000 / 10,000 MB (80%)  ← 沒變，模型還在
測試 3 後:  [B=6000MB]         已用 6,000 / 10,000 MB (60%)  ← A 被驅逐，B 載入
測試 4 後:  [A=8000MB]         已用 8,000 / 10,000 MB (80%)  ← B 被驅逐，A 載入
```

### 與 Solution A（自製方案）的效能對比

| 指標 | Solution A（自製） | Solution B（Ray Serve） | 差異 |
|:---|---:|---:|:---|
| 首次載入 | ~260 秒 | ~204 秒 | **快 22%** |
| 重複推理 | ~15 秒 | ~6.6 秒 | **快 56%** |
| 模型切換 | ~212 秒 | ~116 秒 | **快 45%** |
| 反向切換 | ~200 秒 | ~60 秒 | **快 70%** |

> **Solution B 全面更快**，因為省掉了 Docker 容器啟停和 HTTP 轉發的開銷。

---

## 3. 方案流程

### 名詞解釋

| 名詞 | 意思 |
|:---|:---|
| **10,000MB 記憶體預算** | 我們在設定檔（models.yaml）中設定的一個「總額度」，用來模擬 GPU VRAM 的上限。系統用這個數字來判斷「還能不能再載入新模型」。本次測試故意設成 10,000MB，讓兩個模型（8,000 + 6,000 = 14,000MB）放不下，強制觸發驅逐邏輯。這個數字不是真實的硬體限制，而是一本帳本的額度上限。未來在 GPU 環境，這個數字會設成 GPU VRAM 的實際容量（如 H100 的 95,300MB）。 |
| **LRU（Least Recently Used）** | 「最近最少使用」驅逐策略。當記憶體預算不夠載入新模型時，系統會找出「最久沒被使用的那個模型」把它卸載掉，騰出空間。例如：A 在 10 分鐘前用過、B 在 2 分鐘前用過 → A 會被驅逐，因為 A 最久沒用。 |
| **Ray Head Node** | Ray 叢集的「大腦」。負責管理整個叢集的資源分配、任務調度、以及提供 Dashboard 監控介面（port 8265）。在我們的測試中，它跑在 Docker 容器裡，由 start.sh 啟動。所有 Deployment 都註冊在這個 Head Node 上。 |
| **VLLMGateway（Deployment）** | 「門口接待」。它是一個 Ray Serve Deployment，角色是接收用戶的 HTTP 請求（如 POST /v1/completions），然後把請求轉交給 VLLMModelManager 處理。它本身不做推理，只負責收發。 |
| **VLLMModelManager（Deployment）** | 「後廚總管」。它是另一個 Ray Serve Deployment，負責所有核心工作：管理記憶體帳本、決定要不要驅逐舊模型、載入新模型、執行 AI 推理、回傳結果。整個調度邏輯都在這裡。 |

### 記憶體預算邏輯

```
設定檔 models.yaml:
  模型 A (TinyLlama): 預算 8,000MB
  模型 B (Qwen):      預算 6,000MB
  總預算上限:          10,000MB

判斷邏輯:
  要載入新模型時 → 已用額度 + 新模型預算 > 總預算？
    → 沒超過 → 直接載入
    → 超過了 → 找最久沒用的模型（LRU）驅逐掉 → 再載入

範例:
  目前已載入 A (8000MB)，要載入 B (6000MB)
  8000 + 6000 = 14000 > 10000 → 超過了！
  → 驅逐 A（最久沒用）→ 已用額度歸 0
  → 載入 B → 已用額度變 6000
```

### 整體架構

```
┌──────────────────────────────────────────────────────┐
│              單一 Docker 容器                         │
│                                                      │
│   ┌──────────────────────────────────────────────┐   │
│   │            Ray Head Node                     │   │
│   │                                              │   │
│   │   HTTP Proxy (:8000)    Dashboard (:8265)    │   │
│   │        │                                     │   │
│   │        ▼                                     │   │
│   │   ┌──────────────┐                           │   │
│   │   │ VLLMGateway  │   接收 HTTP 請求           │   │
│   │   │  (API 入口)   │   路由到 ModelManager     │   │
│   │   └──────┬───────┘                           │   │
│   │          │                                   │   │
│   │          ▼                                   │   │
│   │   ┌─────────────────────┐                    │   │
│   │   │ VLLMModelManager    │                    │   │
│   │   │  ├ 記憶體預算追蹤     │  管理模型生命週期   │   │
│   │   │  ├ LRU 驅逐策略      │  (載入/卸載/推理)   │   │
│   │   │  └ vLLM 推理引擎     │                    │   
│   │   └─────────────────────┘                    │   │
│   └──────────────────────────────────────────────┘   │
└──────────────────────────────────────────────────────┘
```

### 請求處理流程

```
用戶發送 HTTP 請求（指定模型名稱 + prompt）
  │
  ▼
Ray Serve HTTP Proxy 接收請求
  │
  ▼
VLLMGateway 解析請求，轉發給 VLLMModelManager
  │
  ▼
VLLMModelManager 檢查模型狀態
  │
  ├── 模型已載入 → 直接推理 → 回傳結果
  │
  └── 模型未載入
       │
       ├── 記憶體足夠 → 載入模型 → 推理 → 回傳
       │
       └── 記憶體不足
            │
            ├── 找出最久沒用的模型（LRU）
            ├── 驅逐該模型，釋放記憶體
            ├── 載入新模型
            └── 推理 → 回傳
```

---

## 4. 使用了哪些 Ray 技術？

| Ray 技術 | 我們怎麼用 | 解決什麼問題 |
|:---|:---|:---|
| **Ray Serve Deployment** | 將模型管理器和 API 閘道定義為可部署的服務單元 | 不需要自己管理 process 生命週期 |
| **Ray Actor** | VLLMModelManager 是一個有狀態的 Actor，持續追蹤模型狀態和記憶體帳本 | 模型狀態在請求之間保持不變（不會每次重建） |
| **DeploymentHandle** | Gateway 透過 Handle 呼叫 ModelManager，不走 HTTP | 省掉 HTTP 轉發開銷，效能更好 |
| **Serve Ingress (FastAPI)** | 將 FastAPI 路由自動接上 Ray Serve 的 HTTP Proxy | 不需要自己啟動 HTTP 伺服器 |
| **max_ongoing_requests** | 限制 ModelManager 同時只處理 1 個推理請求，多的自動排隊 | 避免 CPU 推理互搶資源，不需自己寫排隊邏輯 |
| **ray_actor_options** | 宣告 ModelManager 需要 2 個 CPU | Ray 自動分配資源，未來可改成 `num_gpus` |
| **Ray Dashboard** | 透過 :8265 Web UI 監控服務狀態、Replica 數量、Log | 不需要自己寫監控介面 |

### 與 Solution A 自製邏輯的對比

| 功能 | Solution A（自己寫） | Solution B（Ray 提供） |
|:---|:---|:---|
| HTTP 入口 | 自己寫 FastAPI + uvicorn | Ray Serve HTTP Proxy + Ingress |
| 請求轉發 | 自己用 httpx 發 HTTP 到容器 | DeploymentHandle 直接呼叫 |
| 請求排隊 | 自己用 asyncio.Queue | max_ongoing_requests 自動排隊 |
| 容器/程式管理 | 自己用 Docker SDK 啟停容器 | Ray 管理 Actor 生命週期 |
| 健康檢查 | 自己寫輪詢邏輯 | Ray Serve 內建 health check |
| 監控面板 | 無 | Ray Dashboard |

> **白話說**：Solution A 的很多基礎設施程式碼（約 500 行），在 Solution B 被 Ray Serve 框架取代了，自製程式碼減少 52%。

---

## 5. 從這個測試中得到什麼？

### 5.1 驗證了調度邏輯的可行性

- LRU 驅逐策略在「記憶體不足」情境下正確觸發
- 雙向模型切換（A→B、B→A）都穩定運作
- 記憶體預算追蹤帳本數字全程正確

### 5.2 驗證了 Ray Serve 作為服務框架的能力

- Ray Serve 能正確管理有狀態的模型服務（Actor 模式）
- DeploymentHandle 取代 HTTP 轉發，效能提升明顯
- 內建的請求排隊機制（max_ongoing_requests）穩定可靠

### 5.3 取得了效能基準數據

| 場景 | 數據 | 意義 |
|:---|:---|:---|
| 已載入模型推理 | ~6.6 秒 | 正常服務的回應時間基線（CPU 環境） |
| 模型切換 | ~60-116 秒 | 驅逐+載入的代價（CPU 環境，GPU 會快很多） |
| 程式碼量 | ~475 行 | 比 Solution A（~990 行）少 52% |

### 5.4 發現了實際部署需要注意的問題

| 問題 | 原因 | 解法 |
|:---|:---|:---|
| Ray Serve 預設只聽 127.0.0.1 | 預設安全設定 | 設定 HTTP host 為 0.0.0.0 |
| Ray OOM Killer 誤殺 Worker | 模型載入時短暫記憶體飆高 | 禁用 Ray OOM，依賴 Docker 限制 |
| vLLM KV Cache 吃滿記憶體 | CPU 模式預設不限制 | 設定 KV Cache 上限 |
| Ray API 跨版本不相容 | Ray 2.54.0 改了 API 名稱 | 需追蹤版本變更 |

> **這些坑在 POC 階段踩過了，未來正式部署時不會再踩。**

### 5.5 確認了調度邏輯與硬體無關

核心調度邏輯（LRU 驅逐、記憶體預算追蹤、閒置回收）不依賴 CPU 或 GPU。
在 CPU 上驗證通過的邏輯，搬到 GPU 上**完全不需要修改**。

---

## 6. 未來在 GPU 環境中如何應用？

### 需要改什麼？

| 項目 | 現在（CPU 測試） | 未來（GPU 環境） |
|:---|:---|:---|
| **模型推理硬體** | CPU（慢，用於驗證邏輯） | GPU（快，用於正式服務） |
| **記憶體類型** | RAM | GPU VRAM |
| **Docker 參數** | `--memory=12g` | `--gpus all` 或 `--gpus '"device=0,1"'` |
| **Ray 資源宣告** | `"num_cpus": 2` | `"num_gpus": 1` |
| **KV Cache 設定** | `VLLM_CPU_KVCACHE_SPACE=1` | `gpu_memory_utilization=0.9` |
| **模型設定** | `dtype="auto"` (CPU float32) | `dtype="auto"` (GPU float16/bfloat16) |
| **預算數值** | `total_memory_mb: 10000` | 依 GPU 卡數調整（如 H100: 95300 × 卡數） |

### 不需要改什麼？

- **LRU 驅逐策略** — 完全不改
- **記憶體預算追蹤邏輯** — 完全不改
- **閒置自動回收** — 完全不改
- **API 端點格式** — 完全不改
- **Gateway ↔ ModelManager 通訊** — 完全不改
- **Ray Serve Deployment 架構** — 完全不改

### 多 GPU 擴展範例

```
單卡 H100 NVL (95.3GB VRAM):
  預算: 95,300MB
  可同時載入: 5-10 個中型模型

4 卡 H100 NVL:
  預算: 381,200MB
  可同時載入: 20-40 個中型模型
  只需改 models.yaml 的 total_memory_mb 數字
```

### 預期效能提升

| 場景 | CPU 測試結果 | GPU 預估 | 原因 |
|:---|:---|:---|:---|
| 模型載入 | ~60-200 秒 | ~5-15 秒 | GPU 載入速度快 10-20 倍 |
| 推理回應 | ~6.6 秒 | ~0.1-0.5 秒 | GPU 推理快 10-60 倍 |
| 模型切換 | ~60-116 秒 | ~10-30 秒 | 主要瓶頸是 weights loading |

---

## 附錄：如果有人問到程式碼

### 檔案結構（6 個檔案）

```
solution-b/
├── Dockerfile              → 容器定義 + 環境變數設定
├── start.sh                → 啟動 Ray Head Node + 部署 Serve
├── config/
│   └── models.yaml         → 模型設定 + 記憶體預算數值
└── src/
    ├── serve_app.py         → 主入口：連接 Ray、部署 Deployment
    ├── gateway.py           → API 閘道：接收 HTTP 請求、轉發
    └── vllm_manager.py      → 核心：模型載入/卸載、記帳、LRU 驅逐、推理
```

### 各檔案的關鍵行數（快速定位用）

| 要找的功能 | 檔案 | 行數 |
|:---|:---|:---|
| Ray 連接與部署啟動 | `serve_app.py` | 42-70 |
| HTTP API 定義（POST /v1/completions） | `gateway.py` | 67-88 |
| 記憶體預算檢查 | `vllm_manager.py` | 85-91 |
| LRU 驅逐邏輯 | `vllm_manager.py` | 53-69 |
| 真正載入模型的地方 | `vllm_manager.py` | 100-105 |
| 真正卸載模型的地方 | `vllm_manager.py` | 128-134 |
| 記憶體預算數值設定 | `config/models.yaml` | 17-19 |
