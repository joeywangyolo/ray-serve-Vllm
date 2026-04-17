# POC 方案分析與測試重點釐清

## 📌 本 POC 要解決的核心問題

### 真實生產環境的痛點

**問題現象**：
```
GPU-0 (80GB 顯存)
├─ vLLM 啟動 llama-7b → 占用 24GB (gpu-memory-utilization=0.9)
└─ 剩餘 56GB，但實際上已經被 KV cache 預留，無法再啟動其他模型

結果：
- 一張 GPU 只能跑一個模型
- 想切換模型？必須手動停容器、重啟
- 資源利用率低，管理成本高
```

**要解決的問題**：
1. ❌ **無彈性**：模型無法按需啟動/停止
2. ❌ **資源浪費**：閒置模型仍占用顯存
3. ❌ **難管理**：需手動操作容器、GPU、Port
4. ❌ **無治理**：資源不足時沒有自動驅逐機制

---

## 🔍 GPU vs CPU 的根本差異

### 為何不能用 Ray Serve 控制 CPU 來模擬 GPU？

#### 1. 資源管理模型完全不同

| 維度 | CPU 資源 | GPU 顯存資源 |
|-----|---------|------------|
| **分配方式** | 動態共享 (時間切片) | **靜態預分配** (空間獨占) |
| **釋放時機** | 程序結束自動釋放 | **程序結束才釋放** |
| **超額分配** | ✅ 可以 (Overcommit) | ❌ **絕對不行** (會 OOM) |
| **粒度** | 可細分 (0.1 core) | **大塊分配** (幾 GB 起跳) |
| **調度者** | OS 內核調度 | **應用程式自己預留** (vLLM) |

#### 2. vLLM 的特殊行為

```python
# vLLM 啟動時的實際行為
vllm serve llama-7b --gpu-memory-utilization 0.9

# 實際發生的事：
1. 計算模型權重大小：15GB
2. 根據剩餘顯存規劃 KV cache：(80GB * 0.9) - 15GB = 57GB
3. 立即用 CUDA 分配這 57GB 的顯存
4. 這些顯存在 vLLM 進程結束前「絕不會釋放」

# 關鍵：這不是 OS 管理的，是 CUDA 驅動直接分配的
```

**CPU 不會這樣**：
```python
# 普通 Python 程式
import numpy as np
arr = np.zeros((1000000,))  # 分配記憶體

# OS 會：
- 先給你虛擬記憶體位址
- 實際用到時才分配實體記憶體
- 可以 swap 到硬碟
- 程序結束自動回收

# GPU 顯存：
- 分配就是實際占用
- 不能 swap
- 不會自動共享
- 程序不結束就不會釋放
```

#### 3. Ray Serve 的資源管理假設

Ray Serve 的資源模型基於：
```python
@serve.deployment(num_replicas=2, ray_actor_options={"num_cpus": 2})
```

**Ray 假設**：
- 資源可以細分共享 (fractional allocation)
- 可以 overcommit（超額分配）
- OS 會自動調度

**GPU 顯存現實**：
- ❌ 不能細分（vLLM 不會因為你說 0.5 GPU 就只用一半顯存）
- ❌ 不能 overcommit（會直接 OOM）
- ❌ OS 不會調度（CUDA 不是 OS 管的）

---

## 🎭 可以模擬 vs 不能模擬的界線

### ✅ 可以模擬的部分（與 CPU/GPU 無關）

| 項目 | 可模擬性 | 原因 |
|-----|---------|------|
| **調度決策邏輯** | ✅ 100% | 純演算法，與硬體無關 |
| **資源分配策略** | ✅ 100% | first-fit/best-fit 等演算法 |
| **驅逐策略** | ✅ 100% | LRU/TTL 純軟體邏輯 |
| **生命週期管理** | ✅ 100% | 啟動→運行→停止的狀態機 |
| **請求路由** | ✅ 100% | HTTP 轉發邏輯 |
| **並發控制** | ✅ 100% | 鎖、佇列等機制 |
| **健康檢查** | ✅ 100% | HTTP 輪詢 |
| **配置管理** | ✅ 100% | YAML 解析 |

**為何可以模擬？**
因為這些都是**控制面邏輯**，不涉及真實硬體特性。

---

### ❌ 不能模擬的部分（GPU 特有）

| 項目 | 不可模擬性 | 原因 | 替代方案 |
|-----|-----------|------|---------|
| **真實顯存占用行為** | ❌ | 需要真實 CUDA 驅動 | 用計數器記帳 |
| **vLLM 啟動時間** | ❌ | 涉及權重載入、CUDA 初始化 | 用 sleep() 模擬 |
| **推論延遲** | ❌ | GPU 計算特性 | 用 sleep() 模擬 |
| **OOM 錯誤** | ❌ | 真實的顯存不足 | 用邏輯判斷拒絕 |
| **多卡互連** | ❌ | NVLink/PCIe 拓撲 | 簡化為獨立節點 |
| **顯存碎片化** | ❌ | CUDA 記憶體管理器的行為 | 假設連續分配 |

**為何不能模擬？**
因為這些是**數據面特性**，涉及硬體與驅動層行為。

---

### 🎯 本 POC 的定位

```
┌────────────────────────────────────────┐
│  控制面 (Control Plane)                 │  ← ✅ POC 驗證這層
│  - 調度決策                             │
│  - 資源分配                             │
│  - 生命週期管理                          │
└────────────────┬───────────────────────┘
                 │
┌────────────────▼───────────────────────┐
│  數據面 (Data Plane)                    │  ← ❌ POC 用假數據
│  - 真實推論計算                          │
│  - 顯存實際占用                          │
│  - GPU 硬體特性                          │
└────────────────────────────────────────┘
```

**關鍵認知**：
- 我們要驗證的是「調度器邏輯」，不是「GPU 性能」
- 即使用 CPU 跑輕量模型，調度邏輯仍然有效
- 真實環境只需替換執行層，控制層完全複用

---

## 🤖 Ray Serve 的本質與限制

### Ray Serve 是什麼？

**定位**：模型服務框架 (Model Serving Framework)

**核心功能**：
1. **請求路由**：智能分發請求到健康副本
2. **自動擴縮容**：根據 QPS 自動增減副本數
3. **版本管理**：金絲雀發布、A/B 測試
4. **資源聲明**：`num_gpus=1`（告訴 Ray 需要幾張 GPU）

### Ray Serve 的資源管理模型

```python
@serve.deployment(
    num_replicas=2,
    ray_actor_options={"num_gpus": 1}
)
class MyModel:
    def __init__(self):
        # Ray 會確保這個 actor 被分配到有 GPU 的節點
        # 但 Ray 不會限制你實際用多少顯存！
        pass
```

**Ray 做的事**：
- ✅ 確保副本被調度到有 GPU 的機器
- ✅ 設置 `CUDA_VISIBLE_DEVICES` 環境變數
- ✅ 管理副本的生命週期

**Ray 不做的事**：
- ❌ **不會限制顯存使用量**
- ❌ **不會監控實際顯存占用**
- ❌ **不會因為顯存不足而驅逐副本**
- ❌ **不理解 vLLM 的顯存預分配行為**

### 關鍵問題

```
場景：GPU-0 有 80GB 顯存

Ray Serve 配置：
  deployment_a: num_gpus=0.5  # llama-7b
  deployment_b: num_gpus=0.5  # mistral-7b

Ray 的期望：
  - 兩個 deployment 共享 GPU-0

實際結果：
  - deployment_a 啟動 vLLM → 占用 72GB (0.9 utilization)
  - deployment_b 啟動 vLLM → OOM！❌

原因：
  Ray 說「你們各用 0.5 GPU」，但 vLLM 根本不理會，
  它會根據「看到的總顯存」來預分配。
```

**結論**：Ray Serve 的 `num_gpus` 只是調度標籤，不是硬限制。

---

## 📊 A 方案 vs B 方案對比分析

### A 方案：自製資源分配調度核心

```
架構：
Client → LiteLLM → 自製 Scheduler → vLLM 容器
                        ↓
                   VRAM Pool (自己管理)
```

**自己實現**：
1. VRAM Token Pool（顯存記帳）
2. Instance Manager（啟動/停止 vLLM 容器）
3. Eviction Engine（LRU/TTL 驅逐）
4. Health Checker（健康檢查）
5. Request Router（請求轉發）

**優點**：
- ✅ 完全控制：精確掌握每個環節
- ✅ 輕量級：無額外依賴
- ✅ 透明：邏輯清晰，易於除錯
- ✅ 彈性：可以針對 vLLM 特性深度客製化

**缺點**：
- ⚠️ 需自己實現所有功能
- ⚠️ 沒有內建監控、日誌
- ⚠️ 高可用需自己做
- ⚠️ 分散式擴展需自己設計

---

### B 方案：Ray Serve 處理資源分配調度

```
架構：
Client → LiteLLM → Ray Serve → vLLM Deployment
                        ↓
                   Ray 的資源調度器
```

**Ray Serve 提供**：
1. ✅ 請求路由（內建負載均衡）
2. ✅ 健康檢查（自動摘除不健康副本）
3. ✅ 自動擴縮容（基於 QPS）
4. ✅ 版本管理（金絲雀發布）

**需自己補充**：
1. ⚠️ VRAM 管理（Ray 不理解顯存）
2. ⚠️ TTL 驅逐（Ray 只有基於負載的擴縮容）
3. ⚠️ 顯存感知調度（需自己實現）

**混合方案**：
```python
# 用 Ray Serve 的路由 + 自己的 VRAM 管理
@serve.deployment
class SchedulerDeployment:
    def __init__(self):
        self.vram_pool = VRAMPool()  # 自己的
        self.ray_serve_handle = ...  # Ray 的
    
    async def route_request(self, model_name):
        # 自己判斷顯存
        if not self.vram_pool.can_allocate(model_name):
            self.evict_idle_models()
        
        # 用 Ray Serve 轉發
        return await self.ray_serve_handle.remote(...)
```

**優點**：
- ✅ 省下路由、健康檢查的開發
- ✅ 內建監控（Ray Dashboard）
- ✅ 分散式擴展相對容易
- ✅ 社群支援

**缺點**：
- ⚠️ 引入重依賴（Ray 生態系統）
- ⚠️ 學習曲線陡峭
- ⚠️ Ray 的資源模型與 GPU 顯存不匹配
- ⚠️ 需要 Ray 集群（增加部署複雜度）
- ⚠️ 過度工程（對於單機多 GPU 場景）

---

## 🎯 完整 POC 測試重點

### 目標：對比兩種方案的優劣

| 測試維度 | A 方案（自製） | B 方案（Ray Serve） | 驗證方法 |
|---------|--------------|-------------------|---------|
| **功能完整性** | 手動實現所有功能 | 部分依賴 Ray | 跑相同測試案例 |
| **開發複雜度** | 純 Python，500-800 行 | 需理解 Ray 概念 | 開發時間 |
| **部署複雜度** | 單一容器 | 需 Ray 集群 | Docker Compose |
| **資源利用率** | 精確控制 VRAM | 需額外實現 VRAM 管理 | 監控顯存占用 |
| **驅逐策略** | 自由實現 LRU/TTL | 需自己補充 | 閒置時是否釋放 |
| **擴展性** | 單機優化 | 天生分散式 | 多節點測試 |
| **可維護性** | 邏輯清晰 | 依賴 Ray 版本 | 程式碼可讀性 |
| **監控能力** | 需自己實現 | Ray Dashboard | 查看指標 |

---

## 🧪 POC 實作規劃

### 階段一：基礎架構（兩方案共用）

**組件**：
1. **輕量 LLM 模型**：使用 `TinyLlama-1.1B` 或 `Qwen-0.5B`
2. **vLLM 容器**：真實的 vLLM，但用 CPU 模式或小模型
3. **LiteLLM**：作為統一入口
4. **Docker Compose**：整合所有服務

**配置**：
```yaml
# docker-compose.yml
services:
  litellm:
    image: ghcr.io/berriai/litellm:latest
    ports:
      - "4000:4000"
  
  scheduler-a:  # A 方案
    build: ./scheduler-custom
    
  scheduler-b:  # B 方案
    build: ./scheduler-ray
    
  vllm-template:  # 用於動態啟動
    image: vllm/vllm-openai:latest
    command: --model TinyLlama/TinyLlama-1.1B-Chat-v1.0
```

---

### 階段二：A 方案實作

**目錄結構**：
```
scheduler-custom/
├── src/
│   ├── vram_pool.py       # 顯存池管理
│   ├── orchestrator.py    # 調度核心
│   ├── docker_manager.py  # Docker SDK 操作
│   ├── eviction.py        # 驅逐策略
│   └── router.py          # Gateway API
├── config/
│   ├── models.yaml
│   └── gpus.yaml
├── Dockerfile
└── requirements.txt
```

**核心邏輯**：
```python
# orchestrator.py 偽代碼
class Orchestrator:
    def handle_request(self, model_name):
        # 1. 查找實例
        instance = self.find_running_instance(model_name)
        if instance:
            return self.forward_to(instance)
        
        # 2. 檢查顯存
        if not self.vram_pool.can_allocate(model_name):
            self.evict_by_lru()
        
        # 3. 啟動容器
        container = docker_client.containers.run(
            image="vllm/vllm-openai",
            command=["--model", model_name],
            device_requests=[...],  # GPU 分配
            detach=True
        )
        
        # 4. 等待健康檢查
        self.wait_for_health(container)
        
        # 5. 記帳
        self.vram_pool.allocate(gpu_id, model_name)
        
        return self.forward_to(container)
```

---

### 階段三：B 方案實作

**目錄結構**：
```
scheduler-ray/
├── src/
│   ├── ray_serve_app.py   # Ray Serve 主程式
│   ├── vram_manager.py    # 自製的 VRAM 管理（補充 Ray）
│   ├── deployments.py     # Ray Deployment 定義
│   └── router.py          # 入口
├── config/
│   └── serve_config.yaml  # Ray Serve 配置
├── Dockerfile
└── requirements.txt
```

**核心邏輯**：
```python
# ray_serve_app.py 偽代碼
@serve.deployment
class VLLMDeployment:
    def __init__(self, model_name):
        # Ray 會幫忙調度到有 GPU 的節點
        # 但我們需要自己管理顯存
        pass
    
    async def __call__(self, request):
        # Ray 自動處理請求路由
        return vllm_inference(request)

# 自製的調度器（補充 Ray 不足的部分）
@serve.deployment
class SchedulerDeployment:
    def __init__(self):
        self.vram_manager = VRAMManager()  # 自己的
        self.deployments = {}
    
    async def route(self, model_name, request):
        # 檢查顯存
        if not self.vram_manager.can_allocate(model_name):
            await self.scale_down_idle()  # 手動觸發 Ray 的 scale down
        
        # 動態創建 Deployment（如果不存在）
        if model_name not in self.deployments:
            deployment = VLLMDeployment.options(
                num_replicas=1,
                ray_actor_options={"num_gpus": 1}
            ).bind(model_name)
            self.deployments[model_name] = deployment
        
        # Ray 處理轉發
        return await self.deployments[model_name].remote(request)
```

---

## 📋 測試案例設計

### 測試 1：冷啟動性能
```
步驟：
1. 首次請求 TinyLlama
2. 記錄啟動時間
3. 驗證推論成功

驗證點：
- A 方案：Docker 啟動時間
- B 方案：Ray Deployment 啟動時間
- 對比：誰更快？
```

### 測試 2：資源驅逐
```
步驟：
1. 啟動模型 A（占用顯存）
2. 閒置 5 分鐘
3. 請求模型 B（顯存不足）
4. 驗證模型 A 被驅逐

驗證點：
- A 方案：自製 TTL/LRU 是否生效
- B 方案：需自己實現，Ray 原生不支援
```

### 測試 3：並發請求
```
步驟：
1. 同時發送 10 個請求到同一模型
2. 驗證只啟動一個實例
3. 請求正確分發

驗證點：
- A 方案：自製路由邏輯
- B 方案：Ray 內建負載均衡
- 對比：Ray 可能更穩定
```

### 測試 4：LiteLLM 整合
```
步驟：
1. LiteLLM 配置指向 Scheduler
2. 透過 LiteLLM 發送請求
3. 驗證端到端流程

驗證點：
- 兩方案都需提供 OpenAI 兼容 API
- 整合難度對比
```

### 測試 5：多模型切換
```
步驟：
1. 請求模型 A → B → C → A
2. 驗證資源正確分配與釋放
3. 檢查顯存記帳正確性

驗證點：
- A 方案：完全自主控制
- B 方案：依賴 Ray + 自製管理
```

---

## 🏆 評估標準

### 技術維度

| 評估項 | 權重 | A 方案預期 | B 方案預期 |
|-------|------|-----------|-----------|
| 功能完整性 | 20% | 需全部手寫 | 部分依賴 Ray |
| 開發時間 | 15% | 2-3 天 | 3-5 天（學習成本） |
| 程式碼量 | 10% | 500-800 行 | 600-1000 行 |
| 部署複雜度 | 15% | 單容器 | 需 Ray 集群 |
| 顯存管理精確度 | 25% | ✅ 完全控制 | ⚠️ 需補充實現 |
| 監控能力 | 10% | 需自建 | ✅ Ray Dashboard |
| 擴展性 | 5% | 單機優化 | ✅ 分散式友好 |

### 業務維度

| 評估項 | A 方案 | B 方案 |
|-------|--------|--------|
| 適合場景 | 單機多 GPU，需精確控制 | 多機集群，需分散式 |
| 維護成本 | 低（邏輯清晰） | 中（依賴 Ray 版本） |
| 團隊學習成本 | 低 | 高（需學 Ray） |
| 社群支援 | 無 | Ray 社群 |

---

## 💡 建議的測試策略

### 先做 A 方案（1-2 天）

**原因**：
1. 快速驗證核心邏輯
2. 建立對問題的深刻理解
3. 作為 B 方案的對照基準

### 再做 B 方案（2-3 天）

**原因**：
1. 有了 A 方案經驗，更清楚 Ray 的價值
2. 可以複用部分邏輯（VRAM Pool）
3. 直接對比兩者差異

### 最終產出

1. **技術報告**：對比分析文件
2. **兩套代碼**：可運行的 POC
3. **測試結果**：性能、資源利用率數據
4. **決策建議**：哪種方案更適合你們的場景

---

## 🎯 關鍵結論

### 為何不能用 Ray Serve 控制 CPU 模擬 GPU？

**根本原因**：
- Ray 的資源模型假設「可共享、可超額分配」
- GPU 顯存是「獨占、不可超額」
- 兩者範式完全不同

### POC 的價值

✅ **可以驗證**：
- 調度決策邏輯
- 驅逐策略
- 生命週期管理
- A/B 方案架構差異

❌ **無法驗證**：
- 真實顯存占用特性
- GPU 性能
- 大規模集群行為

### Ray Serve 的定位

**適合的場景**：
- 多機分散式部署
- 需要金絲雀發布、A/B 測試
- 已有 Ray 生態系統

**不適合的場景**：
- 單機多 GPU（過度工程）
- 需要精確顯存控制（Ray 管不到）
- 團隊沒有 Ray 經驗（學習成本高）

---

**下一步**：確認這個分析是否符合您的預期，我即可開始設計兩套方案的詳細架構與實作計畫。
