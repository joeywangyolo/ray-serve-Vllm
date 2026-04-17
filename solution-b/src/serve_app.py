"""
Solution B - Ray Serve 入口
啟動 Ray Cluster 並部署 VLLMGateway + VLLMModelManager

對應 Solution A: main.py
差異: Solution A 用 uvicorn 啟動 FastAPI，這裡用 ray.serve.run() 啟動 Ray Serve
"""
import os
import sys
import time
import yaml
import logging

import ray
from ray import serve

# 配置日誌
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)


def main():
    logger.info("=" * 60)
    logger.info("啟動 Solution B - Ray Serve vLLM Gateway")
    logger.info("=" * 60)

    # 載入配置
    project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    config_path = os.path.join(project_root, "config", "models.yaml")

    with open(config_path, "r", encoding="utf-8") as f:
        config = yaml.safe_load(f)

    logger.info(f"已載入配置: {config_path}")
    logger.info(f"  模型: {list(config['models'].keys())}")
    logger.info(f"  RAM 預算: {config['resource_management']['total_memory_mb']}MB")

    # 連接到已啟動的 Ray cluster（由 start.sh 啟動）
    ray.init(
        address="auto",
        ignore_reinit_error=True,
    )
    logger.info(f"Ray 初始化完成 (版本: {ray.__version__})")

    # 啟動 Ray Serve HTTP Proxy，綁定到 0.0.0.0（讓 Docker 外部可以連進來）
    serve.start(http_options={"host": "0.0.0.0", "port": 8000})

    # Import deployments
    from vllm_manager import VLLMModelManager
    from gateway import VLLMGateway

    # 建立 deployment graph
    # VLLMModelManager: 管理模型載入/卸載 + LRU 驅逐 + 推理
    manager = VLLMModelManager.bind(
        model_configs=config["models"],
        total_memory_mb=config["resource_management"]["total_memory_mb"],
        idle_timeout=config["resource_management"]["idle_timeout_seconds"],
    )

    # VLLMGateway: HTTP 入口，透過 DeploymentHandle 呼叫 manager
    gateway = VLLMGateway.bind(model_manager_handle=manager)

    # 部署到 Ray Serve
    serve.run(
        gateway,
        name="vllm-gateway",
    )

    # 部署 EchoService（Autoscaling Demo）
    from echo_service import EchoService
    echo = EchoService.bind()
    serve.run(
        echo,
        name="echo-autoscaling-demo",
        route_prefix="/echo-service",
    )

    logger.info("=" * 60)
    logger.info("✅ Ray Serve 部署完成")
    logger.info("📡 vLLM API: http://localhost:8000")
    logger.info("📡 Echo Demo: http://localhost:8000/echo-service/echo?msg=test")
    logger.info("📊 Ray Dashboard: http://localhost:8265")
    logger.info("=" * 60)
    logger.info("按 Ctrl+C 停止服務")

    # 保持主程式運行（Ray Serve 在背景執行）
    try:
        while True:
            time.sleep(10)
    except KeyboardInterrupt:
        logger.info("收到停止信號，正在關閉...")
        serve.shutdown()
        ray.shutdown()
        logger.info("✅ 服務已停止")


if __name__ == "__main__":
    main()
