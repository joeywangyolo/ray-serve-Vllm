# vLLM GPU Memory Scheduler POC

## 📋 项目概述

本项目旨在通过A/B对比测试，评估**自制AutoScaling方案**与**Ray Serve方案**的优缺点，用于解决vLLM GPU显存动态调度问题。

**核心目标**：
- 验证闲置模型自动释放GPU显存的可行性
- 对比两种方案的开发成本、功能完整性、维护难度
- 为生产环境选型提供决策依据

---

## 🏗️ 项目结构

```
vllm-gpu-memory-scheduler-poc/
├── docs/                          # 技术分析文档
│   ├── POC_OVERVIEW.md           # POC概述
│   ├── POC_DESIGN.md             # 原始设计方案
│   ├── POC_ANALYSIS.md           # A/B方案分析
│   ├── CORE_CONCEPTS.md          # 核心概念（CUDA、调度等）
│   ├── CPU_GPU_DIFFERENCES.md    # CPU vs GPU差异
│   ├── RAY_SERVE_AUTOSCALING_ANALYSIS.md  # Ray Serve深度分析
│   └── ...
│
├── solution-a/                    # A方案：自制AutoScaling ✅
│   ├── src/
│   │   ├── main.py               # 应用入口
│   │   ├── autoscaler.py         # 核心调度逻辑
│   │   ├── container_manager.py  # Docker容器管理
│   │   ├── health_checker.py     # 健康检查
│   │   └── gateway.py            # API网关
│   ├── config/
│   │   └── models.yaml           # 模型配置
│   ├── tests/
│   │   └── test_autoscaling.py   # 测试脚本
│   ├── requirements.txt
│   └── README.md
│
└── solution-b/                    # B方案：Ray Serve（待实作）
    └── (待创建)
```

---

## 📊 方案对比

### Solution A - 自制AutoScaling

**特点**：
- ✅ 完全自主控制，理解底层逻辑
- ✅ 轻量级，无额外框架依赖
- ⚠️ 需要从零实现所有功能
- ⚠️ 无监控面板、分布式支持

**开发时间**：预估3-4天

**适合场景**：
- 团队Python技能强，愿意自己维护
- 需要高度定制化
- 不需要复杂的分布式功能

---

### Solution B - Ray Serve

**特点**：
- ✅ 成熟的生产级框架
- ✅ 内建监控、健康检查、负载均衡
- ✅ 官方vLLM集成支持
- ⚠️ 学习曲线（需要了解Ray生态）
- ⚠️ 额外依赖和复杂度

**开发时间**：预估1-2天

**适合场景**：
- 追求快速上线
- 需要生产级稳定性
- 未来可能需要分布式扩展

---

## 🚀 使用指南

### Solution A - 快速开始

```bash
# 1. 进入目录
cd solution-a

# 2. 安装依赖
pip install -r requirements.txt

# 3. 启动服务
cd src
python main.py

# 4. 测试功能
cd ../tests
python test_autoscaling.py quick
```

详细文档：[solution-a/README.md](solution-a/README.md)

---

### Solution B - 快速开始

```bash
# 待实作
```

---

## 📈 测试计划

### 测试场景

1. **冷启动性能**
   - 第一次请求的启动时间
   - vLLM容器初始化耗时

2. **热启动性能**
   - 已运行容器的响应延迟
   - 对比冷启动的性能差异

3. **闲置自动停止**
   - 验证idle_timeout机制
   - 资源是否真正释放

4. **多模型并发**
   - 同时启动多个模型
   - 资源隔离和复用

5. **错误恢复**
   - 容器崩溃后的重启
   - 健康检查失败的处理

---

## 📝 评估指标

| 指标 | Solution A | Solution B |
|-----|-----------|-----------|
| **开发时间** | 3-4天 | 1-2天 |
| **代码行数** | ~500行 | ~200行 |
| **学习曲线** | 低（纯Python） | 中（需学Ray） |
| **功能完整性** | 基础功能 | 生产级功能 |
| **监控能力** | 无 | Ray Dashboard |
| **分布式支持** | 无 | 内建支持 |
| **维护成本** | 高（自己维护） | 低（框架维护） |
| **定制灵活性** | 高 | 中 |

---

## 🎯 当前进度

- [x] 技术调研和概念澄清
- [x] 文档整理（移至docs/）
- [x] Solution A 实作完成
- [ ] Solution A 功能测试
- [ ] Solution B 实作
- [ ] Solution B 功能测试
- [ ] A/B对比报告
- [ ] 最终推荐方案

---

## 📚 重要文档

### 技术概念理解

- [核心概念](docs/CORE_CONCEPTS.md) - CUDA、任务调度、资源限制
- [CPU vs GPU差异](docs/CPU_GPU_DIFFERENCES.md) - 为何不能用CPU模拟GPU
- [Ray Serve深度分析](docs/RAY_SERVE_AUTOSCALING_ANALYSIS.md) - min_replicas=0机制

### 设计和分析

- [POC概述](docs/POC_OVERVIEW.md) - 快速了解项目
- [POC设计](docs/POC_DESIGN.md) - 原始设计方案
- [A/B方案分析](docs/POC_ANALYSIS.md) - 对比分析

### 实现方案

- [Solution A README](solution-a/README.md) - 自制方案使用指南
- Solution B README - (待创建)

---

## 🔧 环境要求

### 硬件
- CPU: 4核心以上
- RAM: 8GB以上（建议16GB）
- 磁盘: 20GB可用空间

### 软件
- Python 3.10+
- Docker Desktop
- Git

### Python依赖
- FastAPI
- Docker SDK
- httpx
- Ray Serve (Solution B)

---

## 🐛 故障排查

### Docker相关

```bash
# 检查Docker是否运行
docker ps

# 查看vLLM容器日志
docker logs <container_name>

# 清理所有容器
docker stop $(docker ps -q)
docker rm $(docker ps -aq)
```

### 端口占用

```bash
# Windows
netstat -ano | findstr :8000

# 杀掉进程
taskkill /PID <pid> /F
```

---

## 📞 联系方式

项目负责人：[待填写]

---

## 📄 License

内部POC项目
