"""
主應用入口
"""
import asyncio
import logging
import yaml
from contextlib import asynccontextmanager
from fastapi import FastAPI
from container_manager import ContainerManager
from health_checker import HealthChecker
from resource_tracker import ResourceTracker
from autoscaler import AutoScaler
from gateway import Gateway, CompletionRequest

# 配置日誌
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

# 全域變數
gateway_instance: Gateway = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    """應用生命週期管理"""
    global gateway_instance
    
    # 啟動時
    logger.info("=" * 60)
    logger.info("啟動 Solution A - 自製 AutoScaling Gateway")
    logger.info("=" * 60)
    
    # 載入配置
    import os
    # 获取项目根目录（src 的父目录）
    project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    config_path = os.path.join(project_root, "config", "models.yaml")
    
    with open(config_path, "r", encoding="utf-8") as f:
        config = yaml.safe_load(f)
    
    # 初始化元件
    container_manager = ContainerManager()
    health_checker = HealthChecker()
    resource_tracker = ResourceTracker(
        total_gpu_memory_mb=config["autoscaling"].get("total_gpu_memory_mb", 8000)
    )
    resource_tracker.bind_container_manager(container_manager)
    
    autoscaler = AutoScaler(
        container_manager=container_manager,
        health_checker=health_checker,
        resource_tracker=resource_tracker,
        idle_timeout=config["autoscaling"]["idle_timeout_seconds"],
        check_interval=config["autoscaling"]["health_check_interval"],
        startup_timeout=config["autoscaling"]["startup_timeout"],
    )
    
    # 註冊模型
    for model_name, model_config in config["models"].items():
        autoscaler.register_model(
            model_name=model_name,
            hf_model=model_config["hf_model"],
            port=model_config["port"],
            max_model_len=model_config.get("max_model_len", 512),
            gpu_memory_mb=model_config.get("gpu_memory_mb", 2000),
        )
    
    # 建立Gateway
    gateway_instance = Gateway(autoscaler)
    
    # 啟動自動縮放器
    autoscaler.start()
    
    logger.info("✅ 應用啟動完成")
    logger.info(f"📋 已註冊模型: {list(config['models'].keys())}")
    logger.info(f"🎮 模擬 GPU 記憶體: {resource_tracker.total_gpu_memory_mb}MB")
    logger.info(f"⏱️  閒置超時: {config['autoscaling']['idle_timeout_seconds']}秒")
    logger.info(f"🔍 健康檢查間隔: {config['autoscaling']['health_check_interval']}秒")
    
    yield
    
    # 關閉時
    logger.info("關閉應用...")
    await autoscaler.stop()
    await gateway_instance.cleanup()
    logger.info("✅ 應用已關閉")


# 建立FastAPI應用
app = FastAPI(
    title="Solution A - AutoScaling vLLM Gateway",
    version="1.0.0",
    lifespan=lifespan
)


@app.get("/")
async def root():
    """根路徑"""
    return {
        "message": "Solution A - 自製 AutoScaling Gateway",
        "version": "1.0.0",
        "docs": "/docs"
    }


@app.get("/status")
async def get_status():
    """取得系統狀態"""
    return gateway_instance.get_status()


@app.post("/v1/completions")
async def create_completion(request: CompletionRequest):
    """建立推理請求"""
    return await gateway_instance.generate(request)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(
        "main:app",
        host="0.0.0.0",
        port=8000,
        reload=False,
        log_level="info"
    )
