# Solution A 架構導讀：vLLM 控制機制解析

## 🎯 核心問題

**Q: Solution A 真的有控制 CPU/GPU 資源使用嗎？**

**A: ❌ 沒有直接控制，只有間接控制（生命週期管理）**

---

## 🏗️ 整體架構圖

```
┌─────────────────────────────────────────────────────────┐
│                    主機（Host）                          │
│                                                          │
│  ┌────────────────────────────────────────────────┐    │
│  │  Gateway（FastAPI，Python 直接運行）            │    │
│  │                                                  │    │
│  │  ┌──────────────┐      ┌──────────────┐       │    │
│  │  │ AutoScaler   │─────▶│ Container    │       │    │
│  │  │              │      │ Manager      │       │    │
│  │  └──────────────┘      └──────┬───────┘       │    │
│  │                                │                │    │
│  │                                │ docker SDK     │    │
│  └────────────────────────────────┼────────────────┘    │
│                                   │                      │
│                                   ▼                      │
│  ┌────────────────────────────────────────────────┐    │
│  │           Docker Engine                        │    │
│  │                                                 │    │
│  │  ┌──────────────────┐  ┌──────────────────┐  │    │
│  │  │ vLLM Container 1 │  │ vLLM Container 2 │  │    │
│  │  │ (TinyLlama)      │  │ (Qwen)           │  │    │
│  │  │                  │  │                  │  │    │
│  │  │ CPU: 自由使用    │  │ CPU: 自由使用    │  │    │
│  │  │ RAM: 自由使用    │  │ RAM: 自由使用    │  │    │
│  │  └──────────────────┘  └──────────────────┘  │    │
│  └────────────────────────────────────────────────┘    │
└─────────────────────────────────────────────────────────┘
```

---

## 📍 vLLM 配置位置

### 1. 模型配置（`config/models.yaml`）

```yaml
models:
  tinyllama:
    name: "TinyLlama-1.1B-Chat"
    hf_model: "TinyLlama/TinyLlama-1.1B-Chat-v1.0"  # ← HuggingFace 模型路徑
    max_model_len: 512                              # ← vLLM 參數
    port: 8001                                      # ← 映射端口
```

**作用**：定義要啟動哪些模型、使用哪個端口。

---

### 2. 容器啟動配置（`src/container_manager.py`）

```python
def start_vllm(self, model_name: str, hf_model: str, port: int, max_model_len: int = 512):
    container = self.client.containers.run(
        image="vllm/vllm-openai:latest",  # ← vLLM 官方鏡像
        
        command=[
            "--model", hf_model,           # ← 模型路徑
            "--max-model-len", str(max_model_len),  # ← 上下文長度
            "--dtype", "float16",          # ← 數據精度
        ],
        
        ports={"8000/tcp": port},          # ← 端口映射
        
        environment={
            "CUDA_VISIBLE_DEVICES": "",    # ← ⚠️ CPU 模式（無 GPU）
        },
        
        # ⚠️ 注意：沒有設置資源限制！
        # 沒有 mem_limit、cpu_quota 等參數
    )
```

**關鍵發現**：
- ✅ 有配置 vLLM 參數（模型、精度、長度）
- ✅ 有配置運行環境（CPU模式）
- ❌ **沒有配置資源限制**（CPU、記憶體上限）

---

## ⚠️ 資源控制的真相

### Solution A 的控制方式

| 控制類型 | 是否實現 | 實現方式 |
|---------|---------|---------|
| **生命週期控制** | ✅ 是 | 啟動/停止容器 |
| **資源配額限制** | ❌ 否 | 無 `--memory`、`--cpus` 等參數 |
| **資源使用監控** | ❌ 否 | 沒有監控 CPU/RAM 實際用量 |
| **超用驅逐機制** | ❌ 否 | 只有閒置超時驅逐 |

---

### 實際發生的事情

```python
# 啟動容器時
container = docker.run(...)  
# ↓
# vLLM 進程啟動，會：
# - 載入模型到 RAM（約 1-2GB）
# - 使用 CPU 進行推理
# - 自由使用主機資源，沒有上限！

# 閒置 5 分鐘後
container.stop()
# ↓
# vLLM 進程終止，資源被釋放
# ✅ 這是唯一的"資源控制"方式
```

**結論**：Solution A 通過**停止進程**來釋放資源，而不是**限制進程**的資源使用。

---

## 🆚 與 Ray Serve（B方案）的對比

### Ray Serve 的 AutoScaling 機制

```python
# Ray Serve 配置（B方案將會用到）
@serve.deployment(
    ray_actor_options={"num_cpus": 2},  # ⚠️ 這只是"調度標籤"
    autoscaling_config={
        "min_replicas": 0,              # ← 關鍵！可以縮到 0
        "max_replicas": 2,
    }
)
class VLLMDeployment:
    ...
```

### 對比分析

| 特性 | Solution A（自製） | Ray Serve（B方案） |
|-----|-------------------|-------------------|
| **啟動容器** | `docker run ...` | Ray 自動管理 Actor |
| **停止容器** | `docker stop ...` | Ray 自動 scale to 0 |
| **資源限制** | ❌ 無 | ❌ 無（`num_cpus` 只是調度） |
| **閒置檢測** | 手動實現（記錄時間） | Ray 內建 |
| **健康檢查** | 手動實現 | Ray 內建 |
| **監控面板** | ❌ 無 | ✅ Ray Dashboard |
| **開發工作量** | 高（~500行代碼） | 低（~100行配置） |

**共同點**：兩者都是通過**停止進程**來釋放資源，而不是限制資源使用。

---

## 🔍 詳細流程追蹤

### 場景：用戶發送推理請求

```
1. 請求到達
   POST /v1/completions {"model": "tinyllama", ...}
   ↓
2. Gateway 接收（gateway.py）
   await autoscaler.ensure_running("tinyllama")
   ↓
3. AutoScaler 檢查容器狀態（autoscaler.py）
   if not container_manager.is_running("tinyllama"):
       # 容器未運行，需要啟動
   ↓
4. ContainerManager 啟動容器（container_manager.py）
   docker run vllm/vllm-openai:latest \
       --model TinyLlama/TinyLlama-1.1B-Chat-v1.0 \
       --max-model-len 512
   ↓
5. 等待 vLLM 就緒（health_checker.py）
   while True:
       if GET http://localhost:8001/health == 200:
           break
   ↓
6. 轉發推理請求
   POST http://localhost:8001/v1/completions
   ↓
7. vLLM 處理並返回
   返回生成文本
   ↓
8. 更新訪問時間
   container.last_access_time = now()
```

### 場景：閒置 5 分鐘後

```
1. 定期檢查循環（每 10 秒）
   for container in running_containers:
       if container.idle_time > 300:  # 5分鐘
   ↓
2. 停止容器
   docker stop vllm-tinyllama-xxx
   ↓
3. 資源釋放
   - vLLM 進程終止
   - RAM 中的模型被釋放（~1-2GB）
   - CPU 使用率降為 0
```

---

## 💡 關鍵洞察

### Solution A 實際上在做什麼？

```
傳統部署（Always On）：
┌────────────────────┐
│ vLLM 進程持續運行   │  ← 持續佔用 RAM
│ 無論有無請求       │  ← 持續佔用 CPU（待機）
└────────────────────┘

Solution A（On-Demand）：
有請求時：
┌────────────────────┐
│ vLLM 進程啟動      │  ← 佔用資源
│ 處理請求           │
└────────────────────┘

閒置 5 分鐘後：
┌────────────────────┐
│ vLLM 進程停止      │  ← 釋放所有資源
│ 容器被移除         │  ← RAM 歸還給系統
└────────────────────┘
```

**本質**：用**啟動延遲**換取**資源節省**。

---

## 🎓 與原始需求的對應

### 原始問題（回顧）

> vLLM 預先佔用大量 GPU 顯存，導致多模型難以共存

### Solution A 的解決方案

**不是**：限制每個 vLLM 進程的顯存使用
**而是**：同一時間只運行需要的模型，其他模型停止

```
傳統方式（OOM風險）：
GPU Memory: [Model A 佔 80%] [Model B 想要 80% ❌ 無空間]

Solution A（時間換空間）：
時刻 T1: [Model A 佔 80%] [其他閒置]
   ↓ 5分鐘無請求
時刻 T2: [空閒 0%]
   ↓ 請求 Model B
時刻 T3: [Model B 佔 80%] [Model A 已停止]
```

---

## 📊 vLLM 容器資源使用分析

### 實際測試數據（預估）

| 模型 | 模型大小 | RAM 佔用 | CPU 使用 | 啟動時間 |
|-----|---------|---------|---------|---------|
| TinyLlama-1.1B | 1.1GB | ~2GB | 200-400% | 30-60s |
| Qwen2-0.5B | 0.5GB | ~1.5GB | 150-300% | 20-40s |

**注意**：
- CPU 使用率 200% = 使用 2 個核心滿載
- 沒有限制，vLLM 會盡量使用所有可用核心
- 推理時 CPU 使用率會飆高，閒置時降低

---

## 🔧 如果要加入資源限制

### 修改 `container_manager.py`

```python
def start_vllm(self, ...):
    container = self.client.containers.run(
        image="vllm/vllm-openai:latest",
        command=[...],
        
        # ✨ 新增資源限制
        mem_limit="4g",           # 最大 4GB RAM
        cpu_quota=200000,         # 2 個 CPU 核心（100000 = 1核）
        cpu_period=100000,
        
        # 或使用更簡單的方式
        # cpus=2.0,               # 限制 2 個核心
    )
```

**但這樣做的問題**：
- 限制太嚴：推理速度變慢
- 限制太鬆：還是可能 OOM
- **本質沒變**：同時運行多模型還是會衝突

**所以 Solution A 選擇**：不限制單個容器，而是限制同時運行的數量。

---

## 🎯 總結：三個層次的資源管理

```
第 1 層：進程級資源限制
┌────────────────────────────────┐
│ Docker: --memory 4g --cpus 2   │  ← Solution A 沒做
│ Cgroups: 硬性限制 CPU/RAM      │
└────────────────────────────────┘

第 2 層：調度器資源分配
┌────────────────────────────────┐
│ Ray: num_cpus=2 (調度標籤)     │  ← Ray Serve 做的
│ K8s: requests/limits           │  ← Solution A 沒做
└────────────────────────────────┘

第 3 層：生命週期管理
┌────────────────────────────────┐
│ 按需啟動/停止進程              │  ← Solution A 的核心
│ min_replicas=0 機制            │  ← Ray Serve 也做
└────────────────────────────────┘
```

**Solution A 和 Ray Serve 都聚焦在第 3 層**。

---

## 🚀 下一步

### 測試 Solution A

```bash
cd solution-a
pip install -r requirements.txt
cd src
python main.py
```

### 觀察資源使用

```bash
# 終端 1：查看容器
watch -n 1 docker ps

# 終端 2：查看資源
docker stats

# 終端 3：發送請求
curl -X POST http://localhost:8000/v1/completions \
  -H "Content-Type: application/json" \
  -d '{"model": "tinyllama", "prompt": "Hello", "max_tokens": 10}'
```

### 對比 Solution B

下一階段將實現 Ray Serve 版本，對比：
- 開發複雜度
- 功能完整性
- 資源管理效果
- 監控能力

---

## 📚 參考資料

- [vLLM GitHub](https://github.com/vllm-project/vllm)
- [Docker SDK for Python](https://docker-py.readthedocs.io/)
- [Ray Serve Autoscaling](https://docs.ray.io/en/latest/serve/autoscaling-guide.html)
- 項目文檔：`docs/RAY_SERVE_AUTOSCALING_ANALYSIS.md`
