# vLLM 多模型記憶體調度 POC 簡報

> **日期**: 2026-03-14
> **測試環境**: Windows 11 / Docker Desktop (WSL2) / 16GB RAM / CPU-only

---

## 這個 POC 在解決什麼問題？

> **在 GPU VRAM 有限的情況下，自動管理多個 AI 模型的上下線。**

一張 GPU 的 VRAM（顯示記憶體）是有限的，例如 24GB。
如果模型 A 需要 16GB、模型 B 需要 12GB，兩個放不下。

系統必須自動做到：

1. 有人要用 A → 載入 A
2. 有人要用 B → 發現放不下 → 自動把 A 卸載 → 載入 B
3. B 太久沒人用 → 自動回收，釋放資源

**我們用兩種不同的技術方案各做了一次，驗證這個調度邏輯。**

---

## 測試怎麼做的？

### 為什麼用 CPU 模擬 GPU

目前手邊沒有 GPU 機器，所以：

- 用 **CPU 版 vLLM** 跑真實 AI 推理（速度慢但邏輯完全一樣）
- 用 **RAM** 模擬 GPU VRAM
- 調度邏輯與真實 GPU 環境完全相同，差別只在速度

### 測試設計

刻意讓兩個模型「放不下」，強制觸發調度：

| 項目 | 設定 |
|:---|:---|
| 模型 A（TinyLlama 1.1B） | 預算 8,000 MB |
| 模型 B（Qwen 0.5B） | 預算 6,000 MB |
| 總記憶體預算上限 | 10,000 MB |
| 兩模型合計 | 14,000 MB > 10,000 MB → **放不下，必須輪流** |
| 閒置超時 | 5 分鐘無請求自動卸載 |

### 測試流程（兩個方案都跑了一樣的流程）

| 步驟 | 操作 | 預期 |
|:---|:---|:---|
| **測試 1** | 發送請求給模型 A | 首次載入模型 A，推理成功 |
| **測試 2** | 再次請求模型 A | 模型 A 還在記憶體中，直接推理 |
| **測試 3** | 發送請求給模型 B | 記憶體不足 → 自動驅逐 A → 載入 B → 推理 |
| **測試 4** | 再次請求模型 A | 記憶體不足 → 自動驅逐 B → 載入 A → 推理 |
| **測試 5** | 等 5 分鐘不操作 | 系統自動卸載閒置模型，釋放全部資源 |

---

## 兩個方案分別怎麼做的？

### Solution A — 自製方案

**核心思路**：每個模型跑在各自獨立的 Docker 容器裡，由我們自己寫的程式來管理容器的啟停。

```
用戶 HTTP 請求
    │
    ▼
Gateway（自己寫的 FastAPI）
    │
    ▼
AutoScaler（自己寫的調度器）
    │
    ├── 記憶體夠 → 啟動新 Docker 容器 → 容器內跑 vLLM → HTTP 轉發請求到容器
    │
    └── 記憶體不夠 → docker stop 停掉舊容器 → 啟動新容器
```

**關鍵特點**：

- 每個模型 = 一個獨立 Docker 容器
- 用 Docker `mem_limit` 硬性限制每個容器的 RAM 上限
- Gateway 透過 HTTP 轉發請求到模型容器
- 排隊、健康檢查、驅逐、監控全部自己寫

### Solution B — Ray Serve 方案

**核心思路**：所有模型在同一個程式內管理，用 Ray Serve 框架處理服務部署和通訊。

```
用戶 HTTP 請求
    │
    ▼
Ray Serve HTTP Proxy（Ray 提供）
    │
    ▼
VLLMGateway（Ray Serve Deployment，接收請求）
    │
    ▼
VLLMModelManager（Ray Serve Deployment，管理模型）
    │
    ├── 記憶體夠 → 在 process 內載入模型物件 → 直接推理
    │
    └── 記憶體不夠 → del 卸載舊模型物件 → 載入新模型
```

**關鍵特點**：

- 所有模型 = 同一個 process 裡的 Python 物件
- 用 Ray Serve 的 Deployment 定義服務單元
- Gateway 透過 Ray 內部通訊（DeploymentHandle）呼叫 ModelManager，不走 HTTP
- 排隊、HTTP 路由、健康檢查由 Ray Serve 框架提供

---

## 測試結果

### 兩個方案都完成了所有目標

| 目標項目 | Solution A | Solution B |
|:---|:---:|:---:|
| 多模型動態載入/卸載 | ✅ | ✅ |
| 記憶體預算追蹤 | ✅ | ✅ |
| LRU 自動驅逐（記憶體不足時卸載最久沒用的模型） | ✅ | ✅ |
| 雙向模型切換（A→B、B→A） | ✅ | ✅ |
| 閒置 5 分鐘自動回收 | ✅ | ✅ |
| 真實 AI 推理（vLLM 引擎） | ✅ | ✅ |
| Status API 即時監控 | ✅ | ✅ |

### 效能對比

| 場景 | Solution A | Solution B | 差異 |
|:---|---:|---:|:---|
| 首次載入模型 A | ~260 秒 | ~204 秒 | B 快 22% |
| 模型 A 已載入，重複推理 | ~15 秒 | ~6.6 秒 | B 快 56% |
| 模型切換（A→B） | ~212 秒 | ~116 秒 | B 快 45% |
| 反向切換（B→A） | ~200 秒 | ~60 秒 | B 快 70% |

> Solution B 全面更快，主要原因：不用啟停 Docker 容器、不用 HTTP 轉發。

---

## 兩個方案的差異

### 做法比較

| 比較項目 | Solution A（自製） | Solution B（Ray Serve） |
|:---|:---|:---|
| **模型怎麼隔離** | 每個模型一個獨立 Docker 容器 | 所有模型在同一個 process 裡 |
| **模型怎麼啟停** | docker start / docker stop | Python 物件 new / del |
| **請求怎麼到模型** | Gateway 用 HTTP 轉發到容器 | Ray 內部通訊，不走 HTTP |
| **請求排隊** | 自己用 asyncio.Queue | Ray Serve 內建 |
| **健康檢查** | 自己寫輪詢邏輯 | Ray Serve 內建 |
| **監控面板** | 無 | Ray Dashboard（Web UI） |
| **自寫程式碼量** | ~990 行 | ~475 行 |

### 記憶體控制方式的差異

| | Solution A | Solution B |
|:---|:---|:---|
| **記帳** | ResourceTracker 追蹤預算 | VLLMModelManager 追蹤預算 |
| **真實限制** | Docker `mem_limit` 限制每個容器 RAM 上限 | 只有整個容器的 Docker `--memory` |
| **粒度** | 每個模型有獨立的 RAM 上限 | 所有模型共用一個 RAM 池 |
| **真實用量** | 可透過 Docker Stats 查每個容器的實際用量 | 只能看整個 process 的用量 |

---

## 優缺點分析

### Solution A（自製）

| 優點 | 缺點 |
|:---|:---|
| 容器級隔離 — 一個模型掛了不影響其他 | 模型切換慢（需啟停 Docker 容器） |
| 每個模型有獨立 RAM 上限（Docker mem_limit） | 程式碼量多（~990 行），排隊、健康檢查全要自己寫 |
| 架構簡單，不依賴額外框架 | 沒有內建監控面板 |
| 團隊容易理解和維護 | HTTP 轉發增加延遲 |

### Solution B（Ray Serve）

| 優點 | 缺點 |
|:---|:---|
| 模型切換快（不用啟停容器，快 45-70%） | 模型之間沒有隔離（一個掛全部掛） |
| 程式碼量減半（~475 行） | 記憶體限制粒度較粗（無法限制單一模型） |
| 內建排隊、健康檢查、監控面板 | Ray 框架本身佔 ~1.5GB RAM |
| 原生支援多機分散式部署 | 需學習 Ray Serve 概念（Deployment、Actor、Handle） |
| 未來可用 Ray 的 autoscaling、rolling update | Ray API 跨版本有 breaking change（本次踩到 3 個） |
| 推理延遲更低（少了 HTTP 轉發） | 除錯較困難（錯誤跨 Actor 邊界） |

---

## 從這次 POC 學到什麼？

### 1. 調度邏輯驗證成功

- 記憶體預算追蹤、LRU 驅逐、閒置回收 — 兩種方案都穩定運作
- 核心調度邏輯**與硬體無關**，CPU 上驗證通過的邏輯搬到 GPU 上完全不用改

### 2. POC 階段踩過的坑

| 問題 | 方案 | 解法 |
|:---|:---|:---|
| Ray Serve 預設只聽 localhost | B | 設定 HTTP host 為 0.0.0.0 |
| Ray OOM Killer 誤殺 Worker | B | 禁用 Ray OOM，依賴 Docker 限制 |
| vLLM KV Cache 吃滿記憶體 | B | 設定 VLLM_CPU_KVCACHE_SPACE 限制 |
| Ray 2.54.0 改了 API 名稱 | B | 3 個 breaking change，需追蹤版本 |
| WSL2 記憶體上限 ~7.6GB | A & B | Docker --memory 設太高無效，需配合調整 |

> 這些坑在 POC 踩過了，正式部署時不會再踩。

### 3. 方案選擇建議

| 情境 | 建議 | 原因 |
|:---|:---|:---|
| 團隊不熟 Ray、只需單機 | Solution A | 架構簡單，不依賴額外框架 |
| 需要模型之間嚴格隔離 | Solution A | 容器級隔離更安全 |
| 追求更快的切換和推理速度 | Solution B | 省掉容器和 HTTP 開銷 |
| 未來需要多機 GPU 叢集 | Solution B | Ray 原生支援分散式 |
| 需要 autoscaling、rolling update | Solution B | Ray Serve 內建這些功能 |

---

## 未來：搬到 GPU 環境要改什麼？

### 要改的（設定層面）

| 項目 | 現在（CPU 測試） | 未來（GPU） |
|:---|:---|:---|
| 推理硬體 | CPU | GPU |
| 記憶體類型 | RAM | GPU VRAM |
| Docker 參數 | `--memory=12g` | `--gpus all` |
| 模型精度 | float32（CPU） | float16 / bfloat16（GPU） |
| 預算數值 | 10,000 MB（測試用） | 依 GPU 卡調整（如 H100: 95,300 MB） |

### 不用改的（邏輯層面）

- 記憶體預算追蹤邏輯
- LRU 驅逐策略
- 閒置自動回收
- API 端點格式
- 整體架構

### 預期效能提升

| 場景 | CPU 測試 | GPU 預估 |
|:---|:---|:---|
| 模型載入 | 60-260 秒 | 5-30 秒 |
| 推理回應 | 6-15 秒 | 0.1-0.5 秒 |
| 模型切換 | 60-212 秒 | 10-30 秒 |

---

## 附錄：專案結構（備查）

```
vllm-gpu-memory-scheduler-poc/
├── solution-a/                          ← 自製方案
│   ├── src/
│   │   ├── main.py                      ← 主入口、API 路由
│   │   ├── autoscaler.py                ← 調度器、LRU 驅逐
│   │   ├── container_manager.py         ← Docker 容器管理
│   │   ├── resource_tracker.py          ← 記憶體預算追蹤
│   │   ├── gateway.py                   ← HTTP 請求轉發
│   │   └── health_checker.py            ← 容器健康檢查
│   └── config/models.yaml               ← 模型設定
│
├── solution-b/                          ← Ray Serve 方案
│   ├── src/
│   │   ├── serve_app.py                 ← 主入口、Ray 部署
│   │   ├── gateway.py                   ← API 閘道（Deployment）
│   │   └── vllm_manager.py             ← 模型管理（Deployment）
│   ├── config/models.yaml               ← 模型設定
│   ├── Dockerfile                       ← 容器定義
│   └── start.sh                         ← 啟動腳本
│
├── COMPARISON_REPORT.md                 ← 方案對比報告（詳細版）
└── QA_NOTES.md                          ← 技術 Q&A 記錄
```
