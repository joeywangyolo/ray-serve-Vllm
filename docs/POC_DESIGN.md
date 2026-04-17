# vLLM GPU 显存动态调度 POC 设计说明

## 📋 POC 目标

验证一套**按需启动、闲置释放**的GPU显存管理机制，解决多模型服务无法共享GPU的问题。

**核心能力验证**：
- ✅ 请求路由：将推论请求导向正确的模型实例
- ✅ 生命周期管理：按需启动模型服务，闲置时自动停止释放显存
- ✅ 资源治理：显存不足时执行驱逐策略，避免OOM

---

## 🎯 模拟方案概述

由于没有真实GPU和vLLM环境，本POC采用**完全模拟**的方式验证调度逻辑。

### 模拟对应关系

| 真实环境 | POC模拟方式 | 实现技术 |
|---------|-----------|---------|
| GPU显存 (80GB) | **VRAM Tokens** (1000个token) | Python字典计数 |
| vLLM容器启动 | **Mock Server进程** | subprocess.Popen |
| 模型权重加载 | **延迟N秒 + 占用tokens** | time.sleep() |
| 推论计算 | **返回假数据 + 延迟** | FastAPI返回mock response |
| 显存占用 | **Tokens扣除** | 整数减法 |
| 容器停止 | **进程终止 + Tokens释放** | process.terminate() |

**关键原理**：通过**记账系统**模拟显存的"占用"与"释放"，验证调度器决策是否正确。

---

## 🧩 核心模拟逻辑

### 1️⃣ VRAM Token 抽象

将GPU显存抽象为**可分配的整数token**：

```yaml
# 配置示例
gpus:
  GPU-0:
    total_tokens: 1000    # 代表一张H100的80GB显存
    available_tokens: 1000

models:
  llama-7b:
    vram_tokens: 300      # 启动需要300 tokens (约24GB)
  llama-13b:
    vram_tokens: 500      # 启动需要500 tokens (约40GB)
```

**运作逻辑**：
- 模型启动时：从GPU池中**扣除**对应tokens
- 模型运行中：tokens保持**占用状态**
- 模型停止时：**归还**tokens到GPU池

---

### 2️⃣ Mock vLLM Server

用轻量级FastAPI进程**模拟vLLM的行为**：

```python
# 每个模型实例 = 一个独立进程
# 启动命令示例：
python mock_vllm_server.py \
  --model llama-7b \
  --gpu-id GPU-0 \
  --port 8001 \
  --vram-tokens 300
```

**提供的功能**：
- `GET /health` → 健康检查（让Scheduler知道服务就绪）
- `POST /v1/completions` → 模拟推论（延迟150ms，返回假数据）
- `GET /metrics` → 报告占用的GPU ID和tokens

**关键点**：
- 进程存活 = tokens被占用
- 进程终止 = tokens自动释放
- 模拟启动耗时（5-10秒）

---

### 3️⃣ Scheduler/Orchestrator（调度器）

**核心组件**，负责所有决策：

#### 数据结构
```python
class ModelInstance:
    model_name: str          # "llama-7b"
    gpu_id: str              # "GPU-0"
    port: int                # 8001
    status: str              # "starting" | "running" | "stopping"
    last_access_time: float  # 最后请求时间戳
    vram_tokens: int         # 占用的tokens
    process: subprocess.Popen  # 进程对象
```

#### 核心决策流程
```
收到推论请求
    ↓
该模型已启动？
    ├─ 是 → 转发请求 + 更新访问时间
    └─ 否 → 需要启动
        ↓
    查询GPU资源
        ↓
    显存充足？
        ├─ 是 → 分配tokens + 启动Mock进程
        └─ 否 → 执行驱逐策略
            ↓
        找到闲置模型？
            ├─ 是 → 停止释放 → 重新分配
            └─ 否 → 返回"资源不足"错误
```

---

### 4️⃣ 驱逐策略

**LRU (Least Recently Used)**：
- 按`last_access_time`排序，优先驱逐最久未用的实例
- 适合请求模式不均匀的场景

**TTL (Time To Live)**：
- 后台线程每30秒扫描
- 闲置超过5分钟的实例自动停止
- 适合降低整体资源占用

**组合策略**（推荐）：
- 平时用TTL自动回收
- 资源紧急时用LRU强制驱逐

---

## 🏗️ 系统架构

```
┌─────────────────────────────────────────┐
│  Client (测试脚本/Curl)                   │
└──────────────┬──────────────────────────┘
               │ POST /v1/models/llama-7b/completions
               ↓
┌──────────────────────────────────────────┐
│  Gateway / Router (FastAPI)              │
│  - 统一入口                               │
│  - 请求路由                               │
└──────────────┬───────────────────────────┘
               │
               ↓
┌──────────────────────────────────────────┐
│  Scheduler / Orchestrator                │
│  ┌────────────────────────────────────┐  │
│  │ VRAM Token Pool                    │  │
│  │  GPU-0: 700/1000 available         │  │
│  │  GPU-1: 1000/1000 available        │  │
│  └────────────────────────────────────┘  │
│  ┌────────────────────────────────────┐  │
│  │ Instance Manager                   │  │
│  │  llama-7b: running on GPU-0:8001   │  │
│  │  mistral-7b: running on GPU-0:8002 │  │
│  └────────────────────────────────────┘  │
│  ┌────────────────────────────────────┐  │
│  │ Eviction Engine (LRU/TTL)          │  │
│  └────────────────────────────────────┘  │
└──────────────┬───────────────────────────┘
               │
      ┌────────┴────────┐
      ↓                 ↓
┌──────────┐      ┌──────────┐
│ Mock vLLM│      │ Mock vLLM│
│ llama-7b │      │mistral-7b│
│ :8001    │      │ :8002    │
│ (300 tok)│      │ (280 tok)│
└──────────┘      └──────────┘
```

---

## 🔄 完整工作流程示例

### 场景：冷启动 + 资源不足 + 驱逐

#### 时间线

**T=0s - 首次请求 llama-7b**
```
1. Client → Gateway: POST /v1/models/llama-7b/completions
2. Scheduler检查：llama-7b未启动
3. VRAM Pool查询：GPU-0有1000 tokens可用
4. 分配300 tokens → GPU-0剩余700
5. 启动Mock进程：python mock_vllm_server.py --port 8001
6. 等待健康检查（模拟8秒启动时间）
7. 转发请求到 localhost:8001
8. 返回推论结果
9. 记录：llama-7b.last_access_time = 0s
```

**状态快照**：
```
GPU-0: 300/1000 已用
  └─ llama-7b (port 8001, 最后访问 0s)
```

---

**T=30s - 请求 mistral-7b**
```
1. Client → Gateway: POST /v1/models/mistral-7b/completions
2. Scheduler检查：mistral-7b未启动
3. VRAM Pool查询：GPU-0有700 tokens可用
4. 分配280 tokens → GPU-0剩余420
5. 启动Mock进程：port 8002
6. 等待7秒健康检查
7. 返回结果
8. 记录：mistral-7b.last_access_time = 30s
```

**状态快照**：
```
GPU-0: 580/1000 已用
  ├─ llama-7b (port 8001, 最后访问 0s)
  └─ mistral-7b (port 8002, 最后访问 30s)
```

---

**T=60s - 请求 llama-13b（资源不足）**
```
1. Client → Gateway: POST /v1/models/llama-13b/completions
2. Scheduler检查：llama-13b未启动，需要500 tokens
3. VRAM Pool查询：GPU-0只剩420 tokens ❌
4. 触发LRU驱逐策略
5. 找到最久未访问：llama-7b (60秒前)
6. 停止llama-7b进程：process.terminate()
7. 释放300 tokens → GPU-0剩余720
8. 现在可以分配500 tokens
9. 启动llama-13b (port 8003)
10. 返回结果
```

**状态快照**：
```
GPU-0: 780/1000 已用
  ├─ mistral-7b (port 8002, 最后访问 30s)
  └─ llama-13b (port 8003, 最后访问 60s)

已停止：
  └─ llama-7b ❌
```

---

**T=360s - TTL自动回收**
```
1. 后台线程扫描（每30秒）
2. 发现mistral-7b闲置330秒（超过300秒阈值）
3. 自动停止mistral-7b
4. 释放280 tokens → GPU-0剩余500
```

**状态快照**：
```
GPU-0: 500/1000 已用
  └─ llama-13b (port 8003, 最后访问 60s)

可用资源：500 tokens
```

---

## 📊 模拟的有效性

### ✅ 能够验证的内容

| 验证项 | 真实度 |
|-------|-------|
| 调度决策逻辑 | 100% |
| 资源分配算法 | 100% |
| 驱逐策略正确性 | 100% |
| 生命周期状态机 | 100% |
| 并发请求处理 | 100% |
| 边界条件处理 | 100% |

### ❌ 无法验证的内容

- 真实vLLM的启动时间（只能模拟）
- 真实推论性能
- GPU硬件兼容性
- 网络IO瓶颈

---

## 🛠️ 技术实现要点

### 关键代码逻辑

#### 1. VRAM Pool分配与释放
```python
class VRAMTokenPool:
    def allocate(self, gpu_id, instance_id, tokens):
        """分配tokens（启动模型时调用）"""
        if self.gpus[gpu_id]['available'] >= tokens:
            self.gpus[gpu_id]['available'] -= tokens
            self.gpus[gpu_id]['allocated'][instance_id] = tokens
            return True
        return False
    
    def release(self, gpu_id, instance_id):
        """释放tokens（停止模型时调用）"""
        tokens = self.gpus[gpu_id]['allocated'].pop(instance_id)
        self.gpus[gpu_id]['available'] += tokens
```

#### 2. 模型启动流程
```python
def start_model_instance(model_name):
    # 1. 查询VRAM需求
    required_tokens = MODEL_CONFIG[model_name]['vram_tokens']
    
    # 2. 找到合适的GPU
    gpu_id = vram_pool.find_suitable_gpu(required_tokens)
    if not gpu_id:
        # 3. 尝试驱逐
        evict_idle_instances(required_tokens)
        gpu_id = vram_pool.find_suitable_gpu(required_tokens)
    
    if not gpu_id:
        return None  # 资源不足
    
    # 4. 分配tokens
    instance_id = generate_id()
    vram_pool.allocate(gpu_id, instance_id, required_tokens)
    
    # 5. 启动Mock进程
    port = allocate_port()
    process = subprocess.Popen([
        "python", "mock_vllm_server.py",
        "--model", model_name,
        "--port", str(port),
        "--gpu-id", gpu_id
    ])
    
    # 6. 等待健康检查
    wait_for_health(port)
    
    # 7. 记录实例
    instance = ModelInstance(
        model_name=model_name,
        gpu_id=gpu_id,
        port=port,
        status="running",
        last_access_time=time.time(),
        vram_tokens=required_tokens,
        process=process
    )
    running_instances[instance_id] = instance
    return instance
```

#### 3. LRU驱逐逻辑
```python
def evict_by_lru(required_tokens):
    # 按最后访问时间排序
    candidates = sorted(
        running_instances.values(),
        key=lambda x: x.last_access_time
    )
    
    freed_tokens = 0
    for instance in candidates:
        if freed_tokens >= required_tokens:
            break
        
        # 停止实例
        instance.process.terminate()
        instance.process.wait()
        
        # 释放tokens
        vram_pool.release(instance.gpu_id, instance.instance_id)
        freed_tokens += instance.vram_tokens
        
        # 移除记录
        del running_instances[instance.instance_id]
    
    return freed_tokens >= required_tokens
```

#### 4. TTL后台扫描
```python
def ttl_background_task():
    while True:
        time.sleep(30)  # 每30秒扫描
        now = time.time()
        
        for instance_id, instance in list(running_instances.items()):
            idle_time = now - instance.last_access_time
            if idle_time > 300:  # 5分钟
                print(f"TTL驱逐：{instance.model_name} 闲置{idle_time}秒")
                stop_instance(instance_id)
```

---

## 📁 项目结构

```
vllm-gpu-memory-scheduler-poc/
├── config/
│   ├── gpus.yaml          # GPU配置
│   ├── models.yaml        # 模型配置
│   └── scheduler.yaml     # 调度器配置
│
├── src/
│   ├── scheduler/
│   │   ├── vram_pool.py        # VRAM Token Pool
│   │   ├── orchestrator.py     # 核心调度器
│   │   ├── eviction.py         # 驱逐策略
│   │   └── instance_manager.py # 实例生命周期管理
│   │
│   ├── mock_vllm/
│   │   └── server.py           # Mock vLLM Server
│   │
│   ├── gateway/
│   │   └── router.py           # Gateway API
│   │
│   └── utils/
│       ├── logger.py
│       ├── health_check.py
│       └── config_loader.py
│
├── tests/
│   ├── test_vram_pool.py
│   ├── test_scheduler.py
│   └── test_integration.py
│
├── requirements.txt
├── README.md
├── POC_DESIGN.md           # 本文档
└── run_poc.py              # 启动脚本
```

---

## 🚀 运行POC

### 启动方式
```bash
# 安装依赖
pip install -r requirements.txt

# 启动Gateway + Scheduler
python run_poc.py

# 测试请求
curl -X POST http://localhost:8000/v1/models/llama-7b/completions \
  -H "Content-Type: application/json" \
  -d '{"prompt": "Hello world"}'
```

### 观察日志
```
[2026-03-03 17:00:00] 收到请求: llama-7b
[2026-03-03 17:00:00] 模型未启动，准备启动
[2026-03-03 17:00:00] GPU-0 可用tokens: 1000
[2026-03-03 17:00:00] 分配300 tokens到GPU-0
[2026-03-03 17:00:00] 启动Mock vLLM: port 8001
[2026-03-03 17:00:08] 健康检查通过
[2026-03-03 17:00:08] 转发请求到 localhost:8001
[2026-03-03 17:00:08] 返回推论结果
```

---

## 📈 验证指标

### 功能性验证
- [ ] 首次请求能成功启动模型
- [ ] 重复请求复用实例
- [ ] 资源不足时触发驱逐
- [ ] TTL自动回收闲置实例
- [ ] 并发请求正确处理

### 性能指标
- 路由延迟: < 10ms
- 启动决策: < 100ms
- 支持并发: 10+ 请求

---

## 🔄 迁移到真实环境

### 需要修改的部分（<20%代码）

1. **进程启动**：subprocess → Docker SDK
2. **VRAM查询**：字典计数 → nvidia-smi
3. **配置文件**：模拟参数 → 真实模型路径

### 保持不变的部分（>80%代码）

- 调度器核心逻辑
- 驱逐策略算法
- 状态机流程
- API接口
- 配置结构

---

## ✅ 成功标准

POC成功需满足：
1. ✅ 调度逻辑能跑通完整流程
2. ✅ 资源分配/释放记账正确
3. ✅ 驱逐策略符合预期
4. ✅ 代码模块化，易于迁移
5. ✅ 有完整的测试用例
6. ✅ 文档清晰完整

---

## 📝 后续计划

- **阶段1（当前）**：POC验证调度逻辑
- **阶段2**：集成真实vLLM + GPU
- **阶段3**：与LiteLLM集成
- **阶段4**：生产环境部署

---

**文档版本**: v1.0  
**更新日期**: 2026-03-03  
**负责人**: [待填写]
