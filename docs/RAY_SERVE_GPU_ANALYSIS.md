# Ray Serve GPU 資源管理分析報告

> **分析日期**：2025-03-19
> **分析目標**：評估 Ray Serve 是否能自動分配 GPU 資源、處理大模型跨多張 GPU，以及關鍵參數的官方文件佐證
> **硬體背景**：4 顆 H100 NVL GPU，其中 GPU 0-1 NVLink 互連，GPU 2-3 NVLink 互連

---

## 目錄

1. [核心發現：ray.serve.llm 模組](#1-核心發現rayservellm-模組)
2. [問題 A：Ray Serve 能否自動分配 GPU？](#2-問題-a-ray-serve-能否自動分配-gpu)
3. [問題 B：Ray Serve 能否處理大模型跨多張 GPU？](#3-問題-b-ray-serve-能否處理大模型跨多張-gpu)
4. [關鍵參數說明與文件佐證](#4-關鍵參數說明與文件佐證)
   - [4.1 tensor_parallel_size](#41-tensor_parallel_size)
   - [4.2 accelerator_type](#42-accelerator_type)
   - [4.3 engine_kwargs](#43-engine_kwargs)
   - [4.4 placement_group_config](#44-placement_group_config)
5. [術語解釋：Model Ranks、vLLM Engine](#5-術語解釋model-ranksvllm-engine)
6. [Model Multiplexing（模型多工）與 LRU 驅逐](#6-model-multiplexing模型多工與-lru-驅逐)
7. [與現行 Podman 方案對比](#7-與現行-podman-方案對比)
8. [限制與注意事項](#8-限制與注意事項)
9. [參考文件清單](#9-參考文件清單)

---

## 1. 核心發現：ray.serve.llm 模組

Ray Serve 提供了一個專門用於 LLM 推理部署的高階模組 `ray.serve.llm`，內含 `LLMConfig` 和 `build_openai_app` 等 API，可大幅簡化 GPU 分配與多 GPU 模型部署。

**部署範例（Python）**：

```python
from ray import serve
from ray.serve.llm import LLMConfig, build_openai_app

llm_config = LLMConfig(
    model_loading_config={
        "model_id": "qwen-0.5b",
        "model_source": "Qwen/Qwen2.5-0.5B-Instruct",
    },
    deployment_config={
        "autoscaling_config": {
            "min_replicas": 1,
            "max_replicas": 2,
        }
    },
    accelerator_type="H100",
    engine_kwargs={
        "tensor_parallel_size": 2,
    },
)
app = build_openai_app({"llm_configs": [llm_config]})
serve.run(app, blocking=True)
```

**部署範例（YAML config-driven）**：

```yaml
# config.yaml
applications:
  - args:
      llm_configs:
        - model_loading_config:
            model_id: qwen-0.5b
            model_source: Qwen/Qwen2.5-0.5B-Instruct
          accelerator_type: H100
          deployment_config:
            autoscaling_config:
              min_replicas: 1
              max_replicas: 2
    import_path: ray.serve.llm:build_openai_app
    name: llm_app
    route_prefix: "/"
```

```bash
serve run config.yaml
```

> **資料來源**：[Ray Serve LLM Quickstart](https://docs.ray.io/en/latest/serve/llm/quick-start.html)

---

## 2. 問題 A：Ray Serve 能否自動分配 GPU？

### 結論：✅ 可以，不需要手動寫 `CUDA_VISIBLE_DEVICES`

透過 `LLMConfig`，只需指定：
- `accelerator_type`：GPU 型號（如 `"H100"`）
- `tensor_parallel_size`：需要幾顆 GPU

**Ray Serve 會自動：**
1. 確認叢集中有符合型號的 GPU 節點（根據 `accelerator_type`）
2. 建立 Placement Group 預留 GPU 資源（根據 `tensor_parallel_size`）
3. 設定 `CUDA_VISIBLE_DEVICES` 環境變數（劃定 GPU 可用範圍）

**接著 vLLM engine 會自動：**
4. 讀取 `CUDA_VISIBLE_DEVICES`，在 Ray 劃定的 GPU 範圍內啟動 workers
5. 自行決定 rank 0 對應哪顆 GPU、rank 1 對應哪顆 GPU

**兩邊都無法手動指定「用哪幾顆 GPU」或「rank 對應哪顆 GPU」。**

**文件佐證（Ray Core Accelerator Support）**：

> *"Typically, it is not necessary to call `get_accelerator_ids()` because **Ray automatically sets the corresponding environment variable (e.g. `CUDA_VISIBLE_DEVICES`)**, which most ML frameworks respect for purposes of accelerator assignment."*

> **資料來源**：[Ray Core Accelerator Support](https://docs.ray.io/en/latest/ray-core/scheduling/accelerators.html)

**文件佐證（Ray Serve Resource Allocation）**：

> *"To assign hardware resources per replica, you can pass resource requirements to `ray_actor_options`."*

> **資料來源**：[Ray Serve Resource Allocation](https://docs.ray.io/en/latest/serve/resource-allocation.html)

### ⚠️ 限制：無法指定「用哪幾顆 GPU」

**文件佐證（Cross-node parallelism）**：

> *"While you can specify the degree of tensor and pipeline parallelism, **the specific assignment of model ranks to GPUs is managed by the vLLM engine and can't be directly configured through the Ray Serve LLM API**."*

> **資料來源**：[Cross-node parallelism](https://docs.ray.io/en/latest/serve/llm/user-guides/cross-node-parallelism.html)

意思是：你可以說「我要用 2 顆 GPU」，但不能說「我要用 GPU 2 和 GPU 3」。具體用哪幾顆由 vLLM engine 自行決定。

---

## 3. 問題 B：Ray Serve 能否處理大模型跨多張 GPU？

### 結論：✅ 可以，支援三種平行方式

### 3.1 Tensor Parallelism（拆模型權重）

**文件原文**：

> *"**Tensor parallelism splits model weights across multiple GPUs**, with each GPU processing a portion of the model's tensors for each forward pass. This approach is useful for **models that don't fit on a single GPU**."*

> **資料來源**：[Cross-node parallelism](https://docs.ray.io/en/latest/serve/llm/user-guides/cross-node-parallelism.html)

```python
engine_kwargs=dict(
    tensor_parallel_size=2,  # 拆到 2 顆 GPU
)
```

### 3.2 Pipeline Parallelism（拆模型層數）

**文件原文**：

> *"**Pipeline parallelism splits the model's layers across multiple GPUs**, with each GPU processing a subset of the model's layers. This approach is useful for very large models where tensor parallelism alone isn't sufficient."*

> **資料來源**：[Cross-node parallelism](https://docs.ray.io/en/latest/serve/llm/user-guides/cross-node-parallelism.html)

```python
engine_kwargs=dict(
    pipeline_parallel_size=2,  # 每顆 GPU 跑一半的 layers
)
```

### 3.3 合併使用（TP + PP）

**文件原文**：

> *"For extremely large models, you can combine both tensor and pipeline parallelism. The total number of GPUs is the product of `tensor_parallel_size` and `pipeline_parallel_size`."*

> **資料來源**：[Cross-node parallelism](https://docs.ray.io/en/latest/serve/llm/user-guides/cross-node-parallelism.html)

```python
engine_kwargs=dict(
    tensor_parallel_size=2,
    pipeline_parallel_size=2,  # 總共用 4 顆 GPU（2 × 2）
)
```

### 3.4 關於 NVLink

#### ⚠️ 限制：不保證分到 NVLink 互連的 GPU pair，但底層 NCCL 會自動偵測並利用 NVLink

**此結論為推論，以下列出推論依據的 4 個文件事實與推論邏輯。**

---

#### 事實 1：NCCL 是 topology-aware 的，且明確支援 NVLink

**文件原文**：

> *"The NVIDIA Collective Communications Library (NCCL) is a library providing inter-GPU communication primitives that are **topology-aware** and can be easily integrated into applications."*

> *"It supports a variety of interconnect technologies including **PCIe, NVLINK**, InfiniBand Verbs, and IP sockets."*

> **資料來源**：[NCCL User Guide — Overview](https://docs.nvidia.com/deeplearning/nccl/user-guide/docs/overview.html)

**關鍵字**：**topology-aware**（拓撲感知）— 代表 NCCL 會自動偵測 GPU 之間的連接方式（NVLink / PCIe），並選擇最快的通訊路徑。

---

#### 事實 2：vLLM 使用 NCCL 做 GPU 間通訊

**文件原文**：

> *"One way to confirm if the Infiniband is working is to run vLLM with **`NCCL_DEBUG=TRACE`** environment variable set, e.g. `NCCL_DEBUG=TRACE vllm serve ...` and check the logs for the **NCCL version and the network used**."*

> **資料來源**：[vLLM — Distributed Inference and Serving](https://docs.vllm.ai/en/v0.8.3/serving/distributed_serving.html)

vLLM 文件直接使用 `NCCL_DEBUG`、`NCCL_IB_HCA`、`NCCL_SOCKET_IFNAME` 等 NCCL 環境變數來 debug GPU 通訊，證明 **vLLM 底層通訊庫就是 NCCL**。

---

#### 事實 3：Ray PACK 策略只考慮「同一節點」，不考慮 NVLink 拓撲

**文件原文**：

> *"By default, Ray Serve LLM uses the **PACK** placement strategy, which tries to **place workers on as few nodes as possible**."*

> **資料來源**：[Cross-node parallelism](https://docs.ray.io/en/latest/serve/llm/user-guides/cross-node-parallelism.html)

PACK 的邏輯是「盡量放在同一台機器」，**文件中沒有提到任何 NVLink 或 GPU 拓撲的考量**。

---

#### 事實 4：Ray 無法控制 rank-to-GPU 分配

**文件原文**：

> *"the specific assignment of model ranks to GPUs is managed by the vLLM engine and **can't be directly configured** through the Ray Serve LLM API"*

> **資料來源**：[Cross-node parallelism](https://docs.ray.io/en/latest/serve/llm/user-guides/cross-node-parallelism.html)

---

#### 推論邏輯

```
事實 3：Ray PACK 策略只保證「同一節點」，不感知 NVLink 拓撲
   +
事實 4：rank-to-GPU 分配由 vLLM 決定，Ray 無法控制
   ↓
推論 A：Ray 不保證分到 NVLink 互連的 GPU pair

   ---

事實 2：vLLM 底層使用 NCCL 做 GPU 間通訊
   +
事實 1：NCCL 是 topology-aware 的，自動偵測 NVLink 並支援
   ↓
推論 B：如果分到的 GPU 剛好有 NVLink 互連，NCCL 會自動利用 NVLink 加速通訊

   ---

推論 A + 推論 B
   ↓
最終結論：Ray 不保證分到 NVLink pair，
         但如果碰巧分到了，NCCL 會自動利用 NVLink 加速
```

#### 風險場景舉例

```
硬體拓撲：
  GPU 0 ←NVLink→ GPU 1
  GPU 2 ←NVLink→ GPU 3

情境：GPU 0 已被其他任務佔用，Ray 分配 GPU 1 和 GPU 2 給模型
  → GPU 1 和 GPU 2 之間沒有 NVLink
  → NCCL 偵測到沒有 NVLink，改走 PCIe 通訊（速度較慢）
  → 模型仍可正常運作，但 GPU 間通訊速度下降
```

---

## 4. 關鍵參數說明與文件佐證

### 4.1 `tensor_parallel_size`

| 項目 | 內容 |
|------|------|
| **歸屬** | vLLM 引擎參數（透過 Ray Serve LLM 的 `engine_kwargs` 傳入） |
| **官方定義** | *"Number of tensor parallel replicas."* |
| **白話意思** | 把模型的權重拆成 N 份，分散到 N 顆 GPU 上，每顆 GPU 各處理一部分 tensor 運算 |
| **預設值** | 1（只用一顆 GPU） |
| **使用時機** | 模型太大，單顆 GPU 放不下 |

**文件佐證（vLLM Engine Arguments）**：

> `--tensor-parallel-size`: *"Number of tensor parallel replicas."* Default: 1

> **資料來源**：[vLLM Engine Arguments](https://docs.vllm.ai/en/v0.8.3/serving/engine_args.html)

**文件佐證（Ray Serve LLM Cross-node parallelism）**：

> *"Tensor parallelism splits model weights across multiple GPUs, with each GPU processing a portion of the model's tensors for each forward pass."*

> **資料來源**：[Cross-node parallelism](https://docs.ray.io/en/latest/serve/llm/user-guides/cross-node-parallelism.html)

**文件佐證（Ray Serve LLM LLMConfig API）**：

> `engine_kwargs`: *"Additional keyword arguments for the engine. In case of vLLM, this will include all the configuration knobs they provide out of the box"*

> **資料來源**：[ray.serve.llm.LLMConfig API](https://docs.ray.io/en/latest/serve/api/doc/ray.serve.llm.LLMConfig.html)

### 4.2 `accelerator_type`

| 項目 | 內容 |
|------|------|
| **歸屬** | Ray Serve LLM 的 `LLMConfig` 參數 |
| **官方定義** | *"The type of accelerator runs the model on."* |
| **白話意思** | 告訴 Ray「這個模型要跑在哪種型號的 GPU 上」，Ray 會自動找到有該型號 GPU 的節點 |
| **支援的值** | V100, T4, A10G, L4, L40S, A100, H100, H200, B200 等 |
| **注意** | **不是「指定哪顆 GPU」，是「指定 GPU 型號」** |

**文件佐證（LLMConfig API）**：

> `accelerator_type`: *"The type of accelerator runs the model on. Only the following values are supported: ['V100', 'P100', 'T4', 'P4', 'K80', 'A10G', 'L4', 'L40S', 'A100', 'H100', 'H200', ...]"*

> **資料來源**：[ray.serve.llm.LLMConfig API](https://docs.ray.io/en/latest/serve/api/doc/ray.serve.llm.LLMConfig.html)

**文件佐證（Ray Core Accelerator Support - 底層機制）**：

> *"The `accelerator_type` option can be used to **force to a task or actor to run on a node with a specific type of accelerator**. Under the hood, the accelerator type option is implemented as a custom resource requirement of `"accelerator_type:<type>": 0.001`. This **forces the task or actor to be placed on a node with that particular accelerator type available**."*

> **資料來源**：[Ray Core Accelerator Support](https://docs.ray.io/en/latest/ray-core/scheduling/accelerators.html)

### 4.3 `engine_kwargs`

| 項目 | 內容 |
|------|------|
| **歸屬** | Ray Serve LLM 的 `LLMConfig` 參數 |
| **官方定義** | *"Additional keyword arguments for the engine. In case of vLLM, this will include all the configuration knobs they provide out of the box"* |
| **白話意思** | 一個字典，裡面放的參數會直接傳給 vLLM 引擎 |
| **常用參數** | `tensor_parallel_size`, `pipeline_parallel_size`, `max_model_len`, `gpu_memory_utilization` 等 |

> **資料來源**：[ray.serve.llm.LLMConfig API](https://docs.ray.io/en/latest/serve/api/doc/ray.serve.llm.LLMConfig.html)

### 4.4 `placement_group_config`

| 項目 | 內容 |
|------|------|
| **歸屬** | Ray Serve LLM 的 `LLMConfig` 參數 |
| **官方定義** | *"Ray placement group configuration for scheduling vLLM engine workers. Defines resource bundles and placement strategy for multi-node deployments."* |
| **預設策略** | `PACK`（盡量把 workers 放在同一台機器上） |

**文件佐證（LLMConfig API）**：

> `placement_group_config`: *"Should contain 'bundles' (list of resource dicts) and optionally 'strategy' (defaults to 'PACK'). Example: `{'bundles': [{'GPU': 1, 'CPU': 2}], 'strategy': 'PACK'}`"*

> **資料來源**：[ray.serve.llm.LLMConfig API](https://docs.ray.io/en/latest/serve/api/doc/ray.serve.llm.LLMConfig.html)

**進階範例（使用 SPREAD 策略）**：

```python
placement_group_config=dict(
    bundles=[{"GPU": 1}] * 4,
    strategy="SPREAD",  # 分散到不同節點，增加容錯
)
```

> **資料來源**：[Cross-node parallelism](https://docs.ray.io/en/latest/serve/llm/user-guides/cross-node-parallelism.html)

---

## 5. 術語解釋：Model Ranks、vLLM Engine

### 5.1 Model Rank（模型秩 / Worker 編號）

**原文**：

> *"the specific assignment of model ranks to GPUs is managed by the vLLM engine"*

> **資料來源**：[Cross-node parallelism](https://docs.ray.io/en/latest/serve/llm/user-guides/cross-node-parallelism.html)

**Rank** 是分散式運算中每個 worker process 的編號。當設定 `tensor_parallel_size=4` 時，vLLM 啟動 4 個 worker：

| Rank | 負責內容 |
|------|---------|
| Rank 0 | 模型的第 1/4 權重 |
| Rank 1 | 模型的第 2/4 權重 |
| Rank 2 | 模型的第 3/4 權重 |
| Rank 3 | 模型的第 4/4 權重 |

「Model ranks to GPUs」指的是**「把 Rank N 分配到哪顆實體 GPU」的對應關係**，這個對應由 vLLM engine 自行決定。

### 5.2 vLLM Engine（vLLM 推理引擎）

vLLM engine 是 vLLM 的核心推理引擎，負責：

1. **載入模型權重** — 從磁碟/網路讀取模型檔案
2. **切分模型** — 根據 `tensor_parallel_size` 把模型拆成 N 份
3. **分配 Rank 到 GPU** — 決定哪個 worker（rank）跑在哪顆 GPU 上
4. **執行推理** — 接收 prompt → 生成 token → 回傳結果
5. **管理 KV cache** — 管理 GPU 記憶體中的 attention cache

**文件佐證（LLMConfig API）**：

> `llm_engine`: *"The LLMEngine that should be used to run the model. Only the following values are supported: ['vLLM']"*

> **資料來源**：[ray.serve.llm.LLMConfig API](https://docs.ray.io/en/latest/serve/api/doc/ray.serve.llm.LLMConfig.html)

**文件佐證（vLLM Engine Arguments - distributed executor）**：

> `--distributed-executor-backend`: *"Backend to use for distributed model workers, either "ray" or "mp" (multiprocessing). If the product of pipeline_parallel_size and tensor_parallel_size is less than or equal to the number of GPUs available, "mp" will be used to keep processing on a single host. Otherwise, this will default to "ray" if Ray is installed..."*

> **資料來源**：[vLLM Engine Arguments](https://docs.vllm.ai/en/v0.8.3/serving/engine_args.html)

**架構關係**：

```
使用者請求 → Ray Serve（路由 / Autoscaling / Health Check）
                ↓
            vLLM Engine（模型載入 / GPU 分配 / Token 生成）
                ↓
            GPU（實際運算）
```

---

## 6. Model Multiplexing（模型多工）與 LRU 驅逐

Ray Serve 原生支援在同一組 replica 中動態載入/卸載多個模型，使用 LRU（Least Recently Used）策略自動驅逐最久沒用的模型。

**文件佐證（Model Multiplexing）**：

> *"Model multiplexing is a technique used to efficiently serve multiple models with similar input types from a pool of replicas. Traffic is routed to the corresponding model based on the request header."*

> *"If the number of models is larger than `max_num_models_per_replica`, **Serve uses the LRU policy to evict the least recently used model**."*

> **資料來源**：[Model Multiplexing](https://docs.ray.io/en/latest/serve/model-multiplexing.html)

**程式碼範例**：

```python
@serve.deployment
class ModelInferencer:
    @serve.multiplexed(max_num_models_per_replica=3)  # 每個 replica 最多同時 3 個模型
    async def get_model(self, model_id: str):
        # 載入模型...超過 3 個時自動 LRU 驅逐最久沒用的
        return loaded_model

    async def __call__(self, request):
        model_id = serve.get_multiplexed_model_id()
        model = await self.get_model(model_id)
        return model.forward(...)
```

**關鍵特性**：

- 透過 request header `serve_multiplexed_model_id` 指定要使用的模型
- 如果 replica 已載入該模型，直接路由到該 replica（避免重複載入）
- 超過 `max_num_models_per_replica` 時，LRU 自動驅逐

> **資料來源**：[Model Multiplexing](https://docs.ray.io/en/latest/serve/model-multiplexing.html)

---

## 7. 與現行 Podman 方案對比

| 功能 | 現行 Podman 做法 | Ray Serve LLM |
|------|-----------------|---------------|
| 部署模型 | 手動 `podman run` + 環境變數 | `serve run config.yaml` 一行指令 |
| GPU 分配 | 手動 `CUDA_VISIBLE_DEVICES=2,3` | **自動分配**（`accelerator_type` + `tensor_parallel_size`） |
| 多 GPU 模型 | 手動設定 tensor parallel 環境變數 | `tensor_parallel_size=2` 自動處理 |
| Autoscaling | ❌ 需手動擴縮 | ✅ 自動（`min_replicas` / `max_replicas`） |
| LRU 驅逐 | ❌ 需自行實作 | ✅ 原生支援（`@serve.multiplexed`） |
| 多模型管理 | 每個模型一個容器 | 多模型共享 replica pool |
| 監控 | `nvidia-smi` | Ray Dashboard |
| OpenAI API | vLLM 內建 | ✅ 同樣支援（`build_openai_app`） |
| 設定方式 | Shell script + 環境變數 | Python 或 YAML |

---

## 8. 限制與注意事項

### 8.1 無法精確指定 GPU 編號

> *"the specific assignment of model ranks to GPUs is managed by the vLLM engine and can't be directly configured through the Ray Serve LLM API."*

> **資料來源**：[Cross-node parallelism](https://docs.ray.io/en/latest/serve/llm/user-guides/cross-node-parallelism.html)

你可以控制「用幾顆 GPU」和「GPU 型號」，但不能控制「用哪幾顆 GPU（如 GPU 2 和 3）」。

### 8.2 Ray 不偵測 NVLink 拓撲

Ray 的排程器不感知 NVLink 拓撲。但 PACK 策略會盡量將 workers 打包在同一節點，而 vLLM 底層使用的 NCCL 通訊庫會自動偵測 NVLink 並利用最快通訊路徑。

### 8.3 目前 Ray Serve LLM 只支援 vLLM 作為推理引擎

> `llm_engine`: *"The LLMEngine that should be used to run the model. Only the following values are supported: ['vLLM']"*

> **資料來源**：[ray.serve.llm.LLMConfig API](https://docs.ray.io/en/latest/serve/api/doc/ray.serve.llm.LLMConfig.html)

### 8.4 API 狀態為 Alpha

> *"PublicAPI (alpha): This API is in alpha and may change before becoming stable."*

> **資料來源**：[ray.serve.llm.LLMConfig API](https://docs.ray.io/en/latest/serve/api/doc/ray.serve.llm.LLMConfig.html)

---

## 9. 參考文件清單

| # | 文件名稱 | URL | 用途 |
|---|---------|-----|------|
| 1 | Ray Serve LLM Quickstart | https://docs.ray.io/en/latest/serve/llm/quick-start.html | LLMConfig 部署範例、YAML 設定 |
| 2 | Ray Serve LLM Cross-node Parallelism | https://docs.ray.io/en/latest/serve/llm/user-guides/cross-node-parallelism.html | TP / PP 說明、PACK 策略、rank-to-GPU 分配 |
| 3 | ray.serve.llm.LLMConfig API | https://docs.ray.io/en/latest/serve/api/doc/ray.serve.llm.LLMConfig.html | accelerator_type、engine_kwargs、placement_group_config 定義 |
| 4 | Ray Core Accelerator Support | https://docs.ray.io/en/latest/ray-core/scheduling/accelerators.html | accelerator_type 底層機制、CUDA_VISIBLE_DEVICES 自動設定 |
| 5 | Ray Serve Resource Allocation | https://docs.ray.io/en/latest/serve/resource-allocation.html | ray_actor_options、num_gpus、fractional GPU |
| 6 | Ray Serve Model Multiplexing | https://docs.ray.io/en/latest/serve/model-multiplexing.html | 模型多工、LRU 驅逐機制 |
| 7 | vLLM Engine Arguments | https://docs.vllm.ai/en/v0.8.3/serving/engine_args.html | tensor_parallel_size、pipeline_parallel_size 官方定義 |
| 8 | Ray Serve Autoscaling Guide | https://docs.ray.io/en/latest/serve/autoscaling-guide.html | Autoscaling 設定說明 |
