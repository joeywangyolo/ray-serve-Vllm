# Solution A - 自制 AutoScaling Gateway

## 📋 概述

这是一个**简化版的自制AutoScaling方案**，用于对比Ray Serve的优缺点。

**核心功能**：
- ✅ 按需启动vLLM容器（min_instances=0）
- ✅ 闲置自动停止（idle_timeout=300秒）
- ✅ Docker容器生命周期管理
- ✅ 简单的健康检查
- ✅ 请求路由到对应模型

**简化的部分**（与生产级方案的差异）：
- ⚠️ 无复杂的负载均衡
- ⚠️ 无监控面板
- ⚠️ 无完整的错误恢复机制
- ⚠️ 无分布式支持

---

## 🏗️ 架构

```
Client
  ↓
API Gateway (FastAPI)
  ↓
AutoScaler (自制核心)
  ├── 资源管理
  ├── 启停决策
  └── 闲置检测
  ↓
Container Manager (Docker SDK)
  ↓
vLLM Containers (Docker)
```

---

## 🚀 快速开始

### 前置要求

- Python 3.10+
- Docker Desktop (已安装并运行)
- 8GB+ RAM

### 1. 安装依赖

```bash
cd solution-a
pip install -r requirements.txt
```

### 2. 配置模型

编辑 `config/models.yaml`：

```yaml
models:
  tinyllama:
    hf_model: "TinyLlama/TinyLlama-1.1B-Chat-v1.0"
    port: 8001
    
autoscaling:
  idle_timeout_seconds: 300  # 调整闲置超时时间
```

### 3. 启动服务

```bash
cd src
python main.py
```

启动后访问：
- API文档: http://localhost:8000/docs
- 系统状态: http://localhost:8000/status

### 4. 测试功能

**快速测试**（不等待闲置超时）：
```bash
cd tests
python test_autoscaling.py quick
```

**完整测试**（包含闲置超时）：
```bash
python test_autoscaling.py
```

**多模型测试**：
```bash
python test_autoscaling.py multi
```

---

## 📊 测试场景

### 场景1: 冷启动 vs 热启动

```bash
# 第一次请求（冷启动，30-60秒）
curl -X POST http://localhost:8000/v1/completions \
  -H "Content-Type: application/json" \
  -d '{
    "model": "tinyllama",
    "prompt": "Hello, world!",
    "max_tokens": 20
  }'

# 第二次请求（热启动，<1秒）
curl -X POST http://localhost:8000/v1/completions \
  -H "Content-Type: application/json" \
  -d '{
    "model": "tinyllama",
    "prompt": "What is AI?",
    "max_tokens": 30
  }'
```

### 场景2: 闲置自动停止

1. 发送请求启动模型
2. 等待5分钟（默认idle_timeout）
3. 检查状态：`curl http://localhost:8000/status`
4. 确认模型已自动停止

### 场景3: 多模型并发

```bash
# 同时请求两个模型
curl -X POST http://localhost:8000/v1/completions \
  -d '{"model": "tinyllama", "prompt": "Hello"}' &

curl -X POST http://localhost:8000/v1/completions \
  -d '{"model": "qwen", "prompt": "Hi"}' &

# 检查状态（应该有2个容器运行）
curl http://localhost:8000/status
```

---

## 🔧 配置说明

### models.yaml

```yaml
autoscaling:
  min_instances: 0              # 最小实例数（0=完全停止）
  idle_timeout_seconds: 300     # 闲置超时（秒）
  health_check_interval: 10     # 健康检查间隔（秒）
  startup_timeout: 120          # 启动超时（秒）
```

---

## 📈 性能指标

**预期性能**（笔记本CPU，TinyLlama-1.1B）：

| 指标 | 数值 |
|-----|------|
| 冷启动时间 | 30-60秒 |
| 热启动延迟 | <1秒 |
| 推理速度 | 5-10 tokens/s |
| 内存占用 | ~4GB (单模型) |

---

## 🐛 故障排查

### 问题1: 容器启动失败

**检查**：
```bash
docker ps -a  # 查看所有容器
docker logs <container_id>  # 查看日志
```

**常见原因**：
- Docker未运行
- 端口被占用
- 内存不足

### 问题2: 健康检查超时

**解决**：
- 增加 `startup_timeout` (config/models.yaml)
- 使用更小的模型
- 减少 `max_model_len`

---

## 📝 开发时间记录

**预估**: 3-4天
**实际**: _(待填写)_

**开发工作量**：
- Docker集成: 0.5天
- AutoScaler逻辑: 1天
- API Gateway: 0.5天
- 健康检查: 0.5天
- 测试: 0.5天
- 调试: 1天

---

## 🆚 与Ray Serve对比

| 功能 | Solution A | Ray Serve |
|-----|-----------|-----------|
| 自动启停 | ✅ 手动实现 | ✅ 内建 |
| 健康检查 | ✅ 手动实现 | ✅ 自动 |
| 负载均衡 | ❌ 简化版 | ✅ 完整 |
| 监控面板 | ❌ 无 | ✅ Dashboard |
| 开发时间 | 3-4天 | 1-2天 |
| 学习曲线 | 低（纯Python） | 中（需学Ray） |
| 定制性 | 高 | 中 |

---

## 📦 项目结构

```
solution-a/
├── config/
│   └── models.yaml          # 模型配置
├── src/
│   ├── main.py             # 应用入口
│   ├── gateway.py          # API网关
│   ├── autoscaler.py       # 核心调度逻辑
│   ├── container_manager.py # Docker管理
│   └── health_checker.py   # 健康检查
├── tests/
│   └── test_autoscaling.py # 测试脚本
├── requirements.txt        # 依赖
└── README.md              # 本文件
```

---

## 🎯 测试目标

本方案主要用于**对比验证**，测试重点：

1. **开发复杂度**：从零实现AutoScaling的工作量
2. **功能完整性**：哪些功能需要自己实现
3. **维护成本**：后续迭代和调试的难度
4. **性能表现**：冷/热启动时间

**结论将用于决策**：是否值得引入Ray Serve框架。
