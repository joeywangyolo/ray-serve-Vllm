# CPU vs GPU 記憶體管理的根本差異

## 🔬 硬體層面的差異

### CPU 記憶體（RAM）

```
架構：
┌─────────────────────────────────────┐
│  Application (Python/vLLM)         │
│  ↓ malloc() / new                  │
├─────────────────────────────────────┤
│  OS Kernel (Linux)                 │
│  - 虛擬記憶體管理 (MMU)              │
│  - 分頁機制 (Paging)                │
│  - Swap 交換區                      │
│  ↓                                  │
├─────────────────────────────────────┤
│  Physical RAM (實體記憶體)          │
│  - 可動態分配                        │
│  - 可回收                           │
│  - 可 Swap 到硬碟                   │
└─────────────────────────────────────┘
```

**關鍵特性**：
1. **虛擬記憶體**：應用程式看到的記憶體位址不是真實的
2. **按需分配**：宣告 10GB 陣列不會立即占用 10GB 實體記憶體
3. **可回收**：OS 可以強制回收不活躍的記憶體頁（Page Out）
4. **可超額分配**：總虛擬記憶體可以超過實體記憶體（依賴 Swap）

---

### GPU 顯存（VRAM）

```
架構：
┌─────────────────────────────────────┐
│  Application (Python/vLLM)         │
│  ↓ torch.cuda.malloc()             │
├─────────────────────────────────────┤
│  CUDA Runtime                       │
│  ↓                                  │
├─────────────────────────────────────┤
│  CUDA Driver                        │
│  - 直接操作硬體                      │
│  - 無虛擬記憶體                      │
│  - 無 Swap                          │
│  ↓                                  │
├─────────────────────────────────────┤
│  GPU VRAM (實體顯存)                │
│  - 分配即占用                        │
│  - 不可回收（除非應用釋放）            │
│  - 不可 Swap                        │
└─────────────────────────────────────┘
```

**關鍵特性**：
1. **無虛擬記憶體**：分配的位址就是實體位址
2. **立即占用**：`cudaMalloc(10GB)` 立即占用 10GB 實體顯存
3. **不可回收**：OS 無權回收，只能由應用自己釋放
4. **不可超額分配**：要多少給多少，不夠就 OOM

---

## 💻 作業系統層面的差異

### CPU 記憶體管理（OS 主導）

```python
# Python 程式
import numpy as np

# 宣告 10GB 陣列
arr = np.zeros((10 * 1024**3,), dtype=np.uint8)  # 10GB

# OS 實際做的事：
1. 分配虛擬記憶體空間（不占實體記憶體）
2. 標記為「未使用」
3. 等到真正寫入資料時才分配實體記憶體（lazy allocation）

# 如果實體記憶體不夠？
- OS 會把不常用的記憶體頁寫到 Swap（硬碟）
- 需要時再讀回來（Page In）
- 程式不會崩潰，只是變慢
```

**查看記憶體使用**：
```bash
$ free -h
              total        used        free      shared  buff/cache   available
Mem:           62Gi       15Gi       30Gi       1.0Gi        17Gi        45Gi
Swap:          8.0Gi       2.0Gi      6.0Gi

# 注意：used + free ≠ total
# 因為有些是「已分配但未使用」的虛擬記憶體
```

**OS 可以做的事**：
- ✅ 強制回收不活躍的記憶體
- ✅ 動態調整分配
- ✅ 把記憶體 Swap 到硬碟
- ✅ 限制程序記憶體使用（cgroup）

---

### GPU 顯存管理（應用主導）

```python
# PyTorch 程式
import torch

# 分配 10GB 張量
tensor = torch.zeros((10 * 1024**3,), dtype=torch.uint8, device='cuda')

# CUDA 實際做的事：
1. 直接向 GPU 驅動請求 10GB 實體顯存
2. 驅動檢查：有沒有 10GB 空閒顯存？
   - 有 → 立即分配（從空閒池扣除）
   - 沒有 → 拋出 CUDA OOM 錯誤，程式崩潰

# 沒有「Swap」概念：
- 顯存無法交換到硬碟
- 顯存無法虛擬化
- 分配就是實際占用
```

**查看顯存使用**：
```bash
$ nvidia-smi
+-----------------------------------------------------------------------------+
| GPU  Name        Persistence-M| Bus-Id        Disp.A | Volatile Uncorr. ECC |
|   0  H100 PCIe          Off  | 00000000:00:1E.0 Off |                    0 |
| N/A   45C    P0    65W / 300W |  72000MiB / 81920MiB |      0%      Default |
+-----------------------------------------------------------------------------+

# 注意：72000MiB 是「實際占用」
# 不是「虛擬分配」
# 如果程式宣稱要用 72GB，就真的占了 72GB
```

**OS 不能做的事**：
- ❌ 不能強制回收顯存（除非殺掉程序）
- ❌ 不能動態調整
- ❌ 不能 Swap（顯存不能寫到硬碟）
- ❌ 不能限制顯存使用（cgroup 管不到 CUDA）

---

## 🔥 vLLM 的實際行為

### vLLM 啟動時發生的事

```python
# 啟動 vLLM
vllm serve llama-7b --gpu-memory-utilization 0.9

# Step 1: 載入模型權重
model = LLM.from_pretrained("llama-7b")
# → 這會佔用約 15GB 顯存（FP16 格式）

# Step 2: 計算可用顯存
total_vram = 80GB
available = total_vram * 0.9 = 72GB
free_for_kv_cache = 72GB - 15GB = 57GB

# Step 3: 預分配 KV Cache
kv_cache = torch.cuda.malloc(57GB)  # ← 關鍵！

# 這 57GB 會立即從顯存扣除
# 即使目前沒有任何推論請求！
```

**為何要預分配？**
```
vLLM 使用 PagedAttention 機制：
- 預先規劃好所有可用的 KV cache blocks
- 推論時動態分配 blocks 給不同請求
- 這樣可以避免推論時頻繁的顯存分配（很慢）

代價：
- 顯存在啟動時就被「預定」了
- 即使閒置也不會釋放
- 除非停止 vLLM 程序
```

---

## ⚖️ 對比總結

| 維度 | CPU 記憶體 | GPU 顯存 | 為何不同？ |
|-----|-----------|---------|-----------|
| **管理者** | OS 內核 | CUDA 驅動 | GPU 不受 OS 直接管理 |
| **分配方式** | 虛擬記憶體 (lazy) | 實體顯存 (eager) | GPU 無 MMU 單元 |
| **回收機制** | OS 可強制回收 | 只能應用自己釋放 | GPU 驅動不信任 OS |
| **超額分配** | ✅ 可以 (Overcommit) | ❌ 不行 | 顯存無 Swap |
| **Swap** | ✅ 可以 Swap 到硬碟 | ❌ 不可以 | GPU-CPU 頻寬太低 |
| **限制手段** | cgroup, ulimit | 無 | cgroup 管不到 CUDA |
| **可見性** | `free`, `top` | `nvidia-smi` | 不同監控體系 |

---

## 🚫 為何不能用 CPU 模擬 GPU 顯存？

### 問題 1：行為完全不同

```python
# CPU 記憶體（可以這樣玩）
arr1 = np.zeros(50GB)  # 分配 50GB
arr2 = np.zeros(50GB)  # 再分配 50GB
# 在只有 64GB RAM 的機器上，OS 會用 Swap，程式不會崩潰

# GPU 顯存（不能這樣玩）
tensor1 = torch.zeros(50GB, device='cuda')  # 占 50GB
tensor2 = torch.zeros(50GB, device='cuda')  # ← OOM！
# 在 80GB 顯存的 GPU 上，直接崩潰
```

**為何不同？**
- CPU：OS 可以把 `arr1` 的某些頁 Swap 出去，騰出空間給 `arr2`
- GPU：沒有 Swap，50GB + 50GB > 80GB = OOM

---

### 問題 2：無法模擬「預分配」行為

```python
# 用 CPU 記憶體嘗試模擬 vLLM
class MockVLLM:
    def __init__(self):
        # 嘗試預分配 57GB
        self.kv_cache = np.zeros(57 * 1024**3, dtype=np.uint8)
    
    def inference(self, prompt):
        # 使用 kv_cache
        pass

# 問題：
1. 即使宣告 57GB，OS 可能只實際用了 10GB（lazy allocation）
2. OS 可能把不活躍的部分 Swap 出去
3. 其他程式可能也能用這些「名義上已分配」的記憶體

# 結果：
- 無法模擬 GPU 的「硬性占用」
- 無法模擬 OOM 行為
- 無法驗證資源衝突場景
```

---

### 問題 3：管理機制不同

```python
# CPU：可以用 Docker 限制記憶體
docker run --memory=10g my-app
# → cgroup 會限制容器最多用 10GB RAM

# GPU：Docker 無法限制顯存
docker run --gpus all my-app
# → 容器可以用滿整張 GPU 的顯存
# --gpus 只控制「能看到哪些 GPU」，不控制「能用多少顯存」
```

**為何？**
- CPU 記憶體：OS 內核層面的 cgroup 機制
- GPU 顯存：CUDA 驅動層面，繞過 OS

**實驗證明**：
```bash
# 啟動兩個容器，都指定 --gpus 0（同一張 GPU）
docker run --gpus '"device=0"' -d vllm-1
docker run --gpus '"device=0"' -d vllm-2

# 第二個容器啟動 vLLM 時會直接 OOM
# Docker 無法阻止這件事
```

---

## 💡 那我們的 POC 在驗證什麼？

### ✅ 可以驗證的（調度邏輯層）

```python
# 這些邏輯與 CPU/GPU 無關
class Scheduler:
    def allocate_resource(self, required):
        # 演算法邏輯：找到有足夠資源的節點
        # ✅ 完全可以用整數計數模擬
        for gpu in self.gpus:
            if gpu.available >= required:
                gpu.available -= required
                return gpu
    
    def evict_by_lru(self, required):
        # 驅逐策略：找到最少使用的實例
        # ✅ 純邏輯，與硬體無關
        victims = sorted(instances, key=lambda x: x.last_access_time)
        ...
```

**關鍵**：我們驗證的是**決策邏輯**，不是**硬體行為**。

---

### ❌ 無法驗證的（硬體特性層）

```python
# 這些涉及真實硬體
1. vLLM 實際啟動需要多久？（涉及 CUDA 初始化）
2. 推論延遲多少？（涉及 GPU 計算）
3. 顯存真的不夠時 CUDA 會報什麼錯？（需要真實 OOM）
4. 多進程同時搶顯存會怎樣？（需要真實 CUDA driver）
```

**但這些不重要**，因為：
- 啟動時間：可以用 `sleep(10)` 模擬
- 推論延遲：可以用 `sleep(0.1)` 模擬
- OOM 錯誤：可以用 `if available < required: raise Error` 模擬
- 資源衝突：可以用鎖機制模擬

**調度邏輯不會因為這些細節而改變。**

---

## 🎯 結論

### CPU 和 GPU 的差異根源

| 層面 | CPU | GPU | 根本原因 |
|-----|-----|-----|---------|
| **硬體** | 有 MMU（記憶體管理單元） | 無 MMU | GPU 設計給高速計算，不是通用 OS |
| **驅動** | OS 內核管理 | CUDA 驅動獨立管理 | GPU 廠商不信任 OS 調度效率 |
| **虛擬化** | 支援虛擬記憶體 | 不支援 | 虛擬化有開銷，GPU 要極致性能 |
| **回收** | OS 可強制回收 | 應用自主釋放 | GPU 不允許驅動介入運行中的計算 |

### 為何不能用 CPU 模擬 GPU？

**本質**：
- CPU 記憶體是「彈性的、可協商的、OS 主導的」
- GPU 顯存是「剛性的、不可協商的、應用主導的」

**類比**：
```
CPU 記憶體像「信用卡」：
- 可以超額消費（Overcommit）
- 銀行（OS）會想辦法處理（Swap）
- 不會立即拒絕（Page Fault 慢慢處理）

GPU 顯存像「現金」：
- 有多少用多少
- 沒有就是沒有（OOM）
- 立即決定成敗
```

### 我們的 POC 為何仍然有價值？

**因為我們要驗證的是「銀行經理的決策邏輯」，不是「錢本身的物理特性」**：

```
調度器 = 銀行經理：
- 決定給誰多少額度（資源分配）
- 決定何時收回額度（驅逐策略）
- 決定如何排優先級（調度算法）

這些決策邏輯：
- ✅ 與「錢是信用卡還是現金」無關
- ✅ 可以用模擬數字驗證正確性
- ✅ 驗證後可以直接應用到真實環境

唯一的差異：
- 模擬環境：決策錯誤 → 記帳錯誤（不會 crash）
- 真實環境：決策錯誤 → 顯存不足（會 OOM）

但決策邏輯本身是一樣的！
```

---

## 📌 給你的建議

### POC 要做的

1. **驗證調度邏輯**：用整數模擬顯存分配
2. **驗證驅逐策略**：LRU/TTL 算法正確性
3. **驗證生命週期**：啟動→運行→停止流程
4. **對比 A/B 方案**：自製 vs Ray Serve 的架構差異

### POC 不用糾結的

1. ❌ 不用真的讓 CPU 記憶體「表現得像 GPU 顯存」（做不到）
2. ❌ 不用模擬真實的推論性能（不是重點）
3. ❌ 不用擔心「模擬不夠真實」（調度邏輯才是核心）

### 真實環境只需改什麼

```python
# POC 版本
available_vram = vram_pool['GPU-0']['available']  # 整數

# 真實版本（只改這一行）
available_vram = get_real_vram('GPU-0')  # 呼叫 nvidia-smi

def get_real_vram(gpu_id):
    result = subprocess.run([
        'nvidia-smi', '--query-gpu=memory.free',
        '--format=csv,noheader,nounits', '-i', gpu_id
    ], capture_output=True)
    return int(result.stdout.strip())

# 其他調度邏輯完全不變！
```

**關鍵**：調度器不在乎數字從哪來，只在乎決策邏輯正確。

---

希望這樣解釋清楚了為何 CPU 和 GPU 在記憶體管理上有根本差異，以及為何我們的 POC 仍然有效！
