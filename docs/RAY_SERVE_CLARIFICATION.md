# Ray Serve 深度解析：調度標籤 vs 硬限制

## 🔍 調度標籤 vs 硬限制

### 調度標籤（Ray Serve 的 num_gpus）

**定義**：告訴調度器「這個任務需要什麼資源」，但**不強制限制**實際使用量。

```python
@serve.deployment(ray_actor_options={"num_gpus": 0.5})
class ModelA:
    pass

# Ray 做的事：
1. ✅ 檢查：哪個節點有「至少 0.5 張 GPU 空閒」？
2. ✅ 調度：把這個 deployment 分配到那個節點
3. ✅ 設置：CUDA_VISIBLE_DEVICES=0（讓應用看到 GPU-0）
4. ❌ 不做：限制這個應用「只能用 40GB 顯存」
5. ❌ 不做：監控這個應用「實際用了多少顯存」
```

**類比**：
```
調度標籤 = 餐廳訂位
- 你訂了「4 人桌」
- 餐廳確保有 4 人桌給你
- 但你實際來了 8 個人，擠在 4 人桌上
- 餐廳不會阻止你（只是很擠）
```

---

### 硬限制（真正的資源限制）

**定義**：強制限制應用**實際能使用**的資源量，超過就拒絕或報錯。

```python
# 例子：Docker 的 CPU/Memory 限制（這是硬限制）
docker run --memory=10g --cpus=2 my-app

# Docker 做的事：
1. ✅ 用 cgroup 限制這個容器最多用 10GB RAM
2. ✅ 超過 10GB → OOM Killer 殺掉程序
3. ✅ 限制最多用 2 個 CPU 核心
4. ✅ 持續監控實際使用量

# 關鍵：這是 OS 層級的硬性限制！
```

**類比**：
```
硬限制 = 遊樂園身高限制
- 規定「身高 140cm 以下不能搭」
- 工作人員會實際量身高
- 不夠高就是不能搭（物理阻止）
```

---

## 🆚 對比總結

| 特性 | 調度標籤（Ray num_gpus） | 硬限制（Docker memory） |
|-----|------------------------|----------------------|
| **作用階段** | 調度時（決定去哪裡） | 運行時（持續限制） |
| **檢查方式** | 只檢查「有沒有空閒資源」 | 持續監控「實際使用量」 |
| **超額後果** | 不會阻止（可能導致衝突） | 強制中止（OOM/拒絕） |
| **實現層級** | 應用層（Python 程式） | OS 層（cgroup 內核） |
| **能否欺騙** | ✅ 可以（應用可以超用） | ❌ 不行（OS 會強制） |

---

## 💥 為何 Ray 對 GPU 只能做調度標籤？

### 技術根源

```
Docker 的 cgroup 可以限制 CPU/Memory：
  應用程式
      ↓
    OS 內核（cgroup）← 可以攔截和限制
      ↓
   物理資源

Ray/Docker 無法限制 GPU 顯存：
  應用程式
      ↓
   CUDA Runtime
      ↓
   CUDA Driver ← 繞過 OS！
      ↓
   GPU 硬體

問題：cgroup 管不到 CUDA Driver！
```

### 實際案例

```bash
# 嘗試用 Docker 限制 GPU 顯存（這行不存在！）
docker run --gpus all --gpu-memory=40g my-app  # ❌ 無此選項

# Docker 只能控制「能看到哪些 GPU」
docker run --gpus '"device=0"' my-app  # ✅ 只能看到 GPU-0
docker run --gpus '"device=0,1"' my-app  # ✅ 能看到 GPU-0 和 GPU-1

# 但看到 GPU 後，應用想用多少顯存就用多少
```

**為什麼？**
- NVIDIA 沒有提供「顯存限制」的 API
- CUDA 驅動不受 cgroup 控制
- GPU 虛擬化技術（如 MIG）可以做，但需要特定硬體（A100/H100）且複雜

---

## 🤔 Ray Serve 對我們的 POC 有意義嗎？

### 如果只看「顯存管理」：意義不大

**Ray Serve 不能做的**：
- ❌ 限制 vLLM 用多少顯存
- ❌ 監控實際顯存占用
- ❌ 顯存不足時自動驅逐
- ❌ 理解 vLLM 的預分配行為

**結論**：核心問題（顯存動態管理）Ray Serve 解決不了。

---

### 但 Ray Serve 仍有其他價值

**Ray Serve 能做的**：
1. ✅ **請求路由**：自動負載均衡到多個副本
2. ✅ **健康檢查**：自動摘除不健康的 deployment
3. ✅ **自動擴縮容**：根據 QPS 增減副本（但這對我們用處不大）
4. ✅ **版本管理**：金絲雀發布、A/B 測試
5. ✅ **分散式部署**：多節點調度（但我們是單機多 GPU）
6. ✅ **監控面板**：Ray Dashboard（可視化）

---

### POC 的目的：對比兩種方案

| 方案 | 核心價值 |
|-----|---------|
| **A 方案（自製）** | 驗證「從零開始實現調度器」的複雜度 |
| **B 方案（Ray Serve）** | 驗證「借用現成框架」能省多少功夫、付出什麼代價 |

**B 方案的意義**：
- ✅ 看看 Ray Serve 能幫我們做什麼
- ✅ 看看我們仍需要自己實現什麼
- ✅ 評估「引入 Ray 依賴」是否值得

**即使 Ray 無法解決核心問題（顯存管理），但如果它能省下 30% 的開發工作（路由、監控），對某些團隊可能仍然值得。**

---

## 🛠️ 實際解決方案

### 方案 1：自製完整調度器（A 方案）

**架構**：
```
Client → LiteLLM → 自製 Scheduler
                        ↓
                   ┌─────────────────┐
                   │ VRAM Pool       │
                   │ - 記帳顯存占用   │
                   │ - 分配/釋放      │
                   └─────────────────┘
                        ↓
                   ┌─────────────────┐
                   │ Instance Manager│
                   │ - 啟動 vLLM 容器 │
                   │ - 健康檢查       │
                   │ - 停止容器       │
                   └─────────────────┘
                        ↓
                   ┌─────────────────┐
                   │ Eviction Engine │
                   │ - LRU 策略       │
                   │ - TTL 策略       │
                   └─────────────────┘
                        ↓
                   vLLM Containers
```

**核心邏輯**：
```python
class Scheduler:
    def __init__(self):
        self.vram_pool = VRAMPool()  # 自己記帳
        self.instances = {}
    
    def handle_request(self, model_name):
        # 1. 查找實例
        instance = self.find_running_instance(model_name)
        if instance:
            instance.last_access_time = now()
            return self.forward_to(instance)
        
        # 2. 檢查顯存（自己查 nvidia-smi）
        required = MODEL_CONFIG[model_name]['vram']
        gpu = self.vram_pool.find_suitable_gpu(required)
        
        if not gpu:
            # 3. 驅逐閒置實例（自己實現）
            self.evict_by_lru(required)
            gpu = self.vram_pool.find_suitable_gpu(required)
        
        if not gpu:
            return {"error": "資源不足"}
        
        # 4. 啟動容器（用 Docker SDK）
        container = docker_client.containers.run(
            image="vllm/vllm-openai",
            command=["--model", model_name],
            device_requests=[
                docker.types.DeviceRequest(
                    device_ids=[gpu.id],
                    capabilities=[['gpu']]
                )
            ],
            detach=True
        )
        
        # 5. 記帳
        self.vram_pool.allocate(gpu.id, model_name, required)
        
        return self.forward_to(container)
```

**優點**：
- ✅ 完全掌控每個環節
- ✅ 精確的顯存管理
- ✅ 輕量級，無重依賴

**缺點**：
- ⚠️ 全部要自己寫（路由、健康檢查、監控）

---

### 方案 2：Ray Serve + 自製顯存管理（B 方案）

**架構**：
```
Client → LiteLLM → Ray Serve Ingress
                        ↓
                   ┌─────────────────────────┐
                   │ Scheduler Deployment    │
                   │ (自己的邏輯)             │
                   │ ┌──────────────────┐    │
                   │ │ VRAM Pool        │    │
                   │ │ (自己實現)        │    │
                   │ └──────────────────┘    │
                   │ ┌──────────────────┐    │
                   │ │ Eviction Logic   │    │
                   │ │ (自己實現)        │    │
                   │ └──────────────────┘    │
                   └────────┬────────────────┘
                            ↓
                   ┌─────────────────┐
                   │ Ray 的功能       │
                   │ - 路由（自動）   │
                   │ - 健康檢查（自動）│
                   │ - 監控（Dashboard）│
                   └────────┬────────┘
                            ↓
                   vLLM Deployments
```

**核心邏輯**：
```python
@serve.deployment
class SchedulerDeployment:
    def __init__(self):
        # 自己實現的部分
        self.vram_pool = VRAMPool()  # 顯存記帳
        self.vllm_deployments = {}
    
    async def route_request(self, model_name, request):
        # 1. 檢查顯存（自己實現）
        required = MODEL_CONFIG[model_name]['vram']
        if not self.vram_pool.can_allocate(required):
            # 2. 驅逐策略（自己實現）
            await self.evict_idle_deployments(required)
        
        # 3. 動態創建 Deployment（如果不存在）
        if model_name not in self.vllm_deployments:
            # 找到合適的 GPU
            gpu_id = self.vram_pool.find_suitable_gpu(required)
            
            # 用 Ray Serve 啟動 Deployment
            deployment = VLLMDeployment.options(
                num_replicas=1,
                ray_actor_options={
                    "num_gpus": 1,
                    "resources": {f"GPU-{gpu_id}": 1}  # 指定 GPU
                }
            ).bind(model_name)
            
            # 記帳（自己實現）
            self.vram_pool.allocate(gpu_id, model_name, required)
            self.vllm_deployments[model_name] = deployment
        
        # 4. Ray Serve 自動處理路由和負載均衡
        return await self.vllm_deployments[model_name].remote(request)

@serve.deployment
class VLLMDeployment:
    def __init__(self, model_name):
        self.model = vllm.LLM(model_name)
    
    async def __call__(self, request):
        # Ray Serve 自動做健康檢查
        return self.model.generate(request)
```

**優點**：
- ✅ 路由、健康檢查、監控由 Ray 提供（省開發時間）
- ✅ Ray Dashboard 可視化

**缺點**：
- ⚠️ 引入 Ray 重依賴（需要 Ray 集群）
- ⚠️ 學習曲線陡峭
- ⚠️ 核心邏輯（顯存管理）仍需自己實現

---

### 方案 3：GPU 虛擬化（MIG）- 硬體層解決

**如果你有 A100/H100**：
```bash
# 用 NVIDIA MIG 將一張 GPU 切成多個實例
nvidia-smi mig -cgi 9,9,9 -C  # 創建 3 個 MIG 實例

# 每個 MIG 實例有獨立的顯存
# 真正的硬限制！
```

**優點**：
- ✅ 硬體層面的隔離
- ✅ 真正的顯存限制

**缺點**：
- ⚠️ 需要特定硬體（A100/H100）
- ⚠️ 配置複雜
- ⚠️ 靈活性較低（切分後不能動態調整）

---

## 🎯 結論與建議

### 調度標籤 vs 硬限制

| 項目 | 調度標籤 | 硬限制 |
|-----|---------|--------|
| **時機** | 調度時檢查 | 運行時持續限制 |
| **能力** | 「建議」資源需求 | 「強制」資源上限 |
| **實現** | 應用層 | OS/硬體層 |
| **GPU 顯存** | Ray Serve 可以做 | **目前無法做**（除非 MIG） |

### Ray Serve 對 POC 的意義

**不是「沒意義」，而是「意義有限」**：

| 方面 | 有用性 |
|-----|--------|
| 解決核心問題（顯存管理） | ❌ 無幫助 |
| 省開發時間（路由、監控） | ✅ 有幫助 |
| 評估技術選型 | ✅ 有價值（知道哪些能做、哪些不能） |

**建議的 POC 策略**：
1. **先做 A 方案**（1-2 天）：建立對問題的完整理解
2. **再做 B 方案**（2-3 天）：評估 Ray 能省多少功夫
3. **對比分析**：決定是否值得引入 Ray

### 實際解決問題的方法

**短期（目前可行）**：
- 方案 1 或 2：自己實現 VRAM Pool + 驅逐策略
- 用 nvidia-smi 查詢真實顯存
- 用 Docker SDK 管理容器生命週期

**長期（如果有預算）**：
- 升級到 A100/H100 + MIG
- 或等待 NVIDIA 提供顯存限制 API（目前沒有）

---

**核心認知**：Ray Serve 是好工具，但不是萬能。對於 GPU 顯存管理這個特定問題，核心邏輯必須自己實現。Ray 只能幫你做週邊的事（路由、監控）。
