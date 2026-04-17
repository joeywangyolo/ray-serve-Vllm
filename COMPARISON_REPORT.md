# Solution A vs Solution B 對比報告

> **日期**: 2026-03-12
> **測試環境**: Windows 11 / Docker Desktop (WSL2) / 16GB RAM

---

## 1. 一句話總結

| 方案 | 一句話 |
|:---|:---|
| **Solution A** | 自己寫調度邏輯，每個模型跑在獨立 Docker 容器裡 |
| **Solution B** | 用 Ray Serve 框架，所有模型跑在同一個容器的同一個 process 裡 |

---

## 2. 架構對比

### Solution A — 多容器架構

```
┌──────────────────────┐
│  Gateway 容器         │
│  (FastAPI + 調度邏輯)  │
│  ├ AutoScaler        │
│  ├ ResourceTracker   │
│  └ ContainerManager  │ ── docker.sock ──┐
└──────────────────────┘                  │
                                          ▼
                          ┌────────────────────────────┐
                          │ Docker Engine               │
                          │ ┌──────────┐ ┌──────────┐  │
                          │ │ vLLM     │ │ vLLM     │  │
                          │ │ tinyllama│ │ qwen     │  │
                          │ │ (8GB)    │ │ (6GB)    │  │
                          │ └──────────┘ └──────────┘  │
                          └────────────────────────────┘
```

### Solution B — 單容器架構

```
┌──────────────────────────────────┐
│  單一 Docker 容器 (12GB)          │
│  ┌────────────────────────────┐  │
│  │ Ray Head Node              │  │
│  │ ┌────────────────────────┐ │  │
│  │ │ VLLMGateway (Ingress)  │ │  │
│  │ │        │               │ │  │
│  │ │        ▼               │ │  │
│  │ │ VLLMModelManager       │ │  │
│  │ │ ├ vLLM TinyLlama      │ │  │
│  │ │ └ vLLM Qwen (輪流)    │ │  │
│  │ └────────────────────────┘ │  │
│  └────────────────────────────┘  │
└──────────────────────────────────┘
```

---

## 3. 功能對比

| 功能 | Solution A | Solution B | 備註 |
|:---|:---:|:---:|:---|
| 多模型動態載入/卸載 | ✅ | ✅ | 都能做到 |
| LRU 驅逐策略 | ✅ | ✅ | 邏輯一樣 |
| 記憶體預算追蹤 | ✅ | ✅ | 都是邏輯記帳 |
| 真實 AI 推理 | ✅ | ✅ | 都用 vLLM CPU |
| Status API | ✅ | ✅ | 都有 |
| 閒置自動回收 | ✅ | ✅ | A 用背景任務，B 在每次請求時檢查 |
| 真實記憶體限制 | ✅ Docker `mem_limit` | ⚠️ Docker `--memory` 整體限制 | A 限制每個模型，B 限制整個容器 |
| 模型間記憶體隔離 | ✅ 容器級隔離 | ❌ 同 process 共享 | A 更安全 |
| Ray Dashboard | ❌ | ✅ :8265 | B 有內建監控面板 |

---

## 4. 效能對比

| 指標 | Solution A | Solution B | 贏家 |
|:---|:---|:---|:---:|
| **首次載入模型** | ~260 秒 | ~204 秒 | **B** |
| **重複推理（模型已載入）** | ~15-17 秒 | ~6.6 秒 | **B** |
| **模型切換（驅逐+載入）** | ~212 秒 | ~116 秒 | **B** |
| **反向切換（第二次載入）** | ~200 秒 | ~60 秒 | **B** |

### 為什麼 Solution B 更快？

1. **沒有容器啟停開銷**：A 要 `docker stop`（~12秒）+ `docker run`（建容器開銷），B 直接 `del` + `new`
2. **沒有 HTTP 轉發**：A 要 Gateway → HTTP → vLLM 容器，B 直接在 process 內呼叫
3. **模型快取**：B 的 HF cache 在同一容器，模型檔案不需重新下載

---

## 5. 程式碼複雜度對比

### 自己寫的程式碼量

| 項目 | Solution A | Solution B |
|:---|:---|:---|
| 調度邏輯 | `autoscaler.py` (~300行) | 不需要（Ray Serve 管） |
| 記憶體追蹤 | `resource_tracker.py` (~170行) | `vllm_manager.py` 內 (~50行) |
| 容器管理 | `container_manager.py` (~200行) | 不需要 |
| 健康檢查 | `health_checker.py` (~70行) | 不需要（Ray Serve 內建） |
| HTTP Gateway | `gateway.py` (~120行) | `gateway.py` (~85行) |
| 模型管理 | 分散在多個檔案 | `vllm_manager.py` (~250行) |
| 啟動入口 | `main.py` (~130行) | `serve_app.py` (~90行) |
| **合計** | **~990行** | **~475行** |

> **Solution B 的自製程式碼量減少約 52%**

### 依賴的外部框架

| 項目 | Solution A | Solution B |
|:---|:---|:---|
| 推理引擎 | vLLM（透過 Docker 容器） | vLLM（Python API 直接呼叫） |
| HTTP 框架 | FastAPI + Uvicorn | FastAPI（Ray Serve Ingress） |
| 容器管理 | Docker SDK for Python | 不需要 |
| 分散式框架 | 無 | Ray + Ray Serve |

---

## 6. 優缺點分析

### Solution A 優點

- **✅ 模型間完全隔離**：每個模型在獨立容器，一個掛了不影響另一個
- **✅ 記憶體限制更精確**：Docker `mem_limit` 限制每個模型的 RAM 上限
- **✅ 架構簡單直觀**：不需要學 Ray，容易理解和調試
- **✅ 無額外框架依賴**：不需要安裝 Ray（~1GB），Docker 環境即可

### Solution A 缺點

- **❌ 程式碼量大**：需要自己寫調度、驅逐、健康檢查等邏輯
- **❌ 模型切換慢**：容器啟停有額外開銷（~12秒停 + 容器初始化）
- **❌ 難以擴展到多機**：Docker-in-Docker 模式不適合跨機器調度
- **❌ 推理多了一層 HTTP 轉發**：Gateway → HTTP → vLLM 容器

### Solution B 優點

- **✅ 程式碼量少**：Ray Serve 處理了大量基礎設施邏輯
- **✅ 模型切換快**：直接 del/new Python 物件，不需要容器操作
- **✅ 推理更快**：直接呼叫 vLLM Python API，無 HTTP 轉發
- **✅ 可擴展到多機**：Ray 原生支援分散式部署
- **✅ 內建監控**：Ray Dashboard 提供即時監控和 metrics
- **✅ 生產級功能**：Ray Serve 提供 autoscaling、rolling update、canary deploy 等

### Solution B 缺點

- **❌ 模型間無隔離**：所有模型在同一 process，一個掛了全部掛
- **❌ 記憶體限制粗糙**：只能限制整個容器的 RAM，不能限制單一模型
- **❌ 框架學習成本**：需要學 Ray Serve 的 API 和概念
- **❌ 額外開銷大**：Ray 本身需要 ~1.5GB RAM（Dashboard、GCS、Raylet 等）
- **❌ 調試更難**：錯誤堆疊跨越 Ray Actor 邊界，不如單純 FastAPI 直觀
- **❌ API 變動頻繁**：Ray 2.54.0 就改了多個 API（本次遇到 3 個 breaking change）

---

## 7. 適用場景建議

| 場景 | 建議方案 | 原因 |
|:---|:---:|:---|
| **POC / 快速驗證** | A | 架構簡單，不需要學 Ray |
| **單機生產環境** | A 或 B | 看團隊是否熟悉 Ray |
| **需要模型隔離** | A | 容器級隔離更安全 |
| **需要快速模型切換** | B | 省掉容器啟停開銷 |
| **多機分散式部署** | B | Ray 原生支援多機 |
| **需要 autoscaling** | B | Ray Serve 內建 |
| **團隊不熟 Ray** | A | 學習成本低 |

---

## 8. 遷移到 GPU 的改動量

| 要改的東西 | Solution A | Solution B |
|:---|:---|:---|
| Docker 映像 | `vllm-cpu` → `vllm-openai` | 同左 |
| 記憶體配置 | `mem_limit` → `--gpus` | `cpu_kvcache` → `gpu_memory_utilization` |
| 資源宣告 | Docker 參數 | `ray_actor_options={"num_gpus": 1}` |
| **調度邏輯** | **完全不改** | **完全不改** |

> 兩個方案的核心調度邏輯（LRU 驅逐、記憶體預算追蹤）都不需要改動。

---

## 9. 總結

| 維度 | Solution A | Solution B |
|:---|:---:|:---:|
| 功能完整度 | ⭐⭐⭐⭐ | ⭐⭐⭐⭐ |
| 程式碼簡潔度 | ⭐⭐ | ⭐⭐⭐⭐ |
| 推理效能 | ⭐⭐ | ⭐⭐⭐⭐ |
| 隔離安全性 | ⭐⭐⭐⭐⭐ | ⭐⭐ |
| 可擴展性 | ⭐⭐ | ⭐⭐⭐⭐⭐ |
| 學習/調試門檻 | ⭐⭐⭐⭐ (低) | ⭐⭐ (高) |
| 框架穩定度 | ⭐⭐⭐⭐⭐ | ⭐⭐⭐ |

**如果團隊計劃最終用多機 GPU 叢集**：建議走 Solution B（Ray Serve），因為它原生支援分散式部署，且寫的程式碼更少。

**如果只是單機部署、或團隊不熟 Ray**：建議走 Solution A，架構更簡單直觀、模型隔離更安全，且不依賴 Ray 這個大型框架。
