"""
EchoService - 用來觀察 Ray Serve Autoscaling（Replica 自動擴縮）的 Demo

這是一個「無狀態」的 Deployment：
- 每個請求進來，sleep 2 秒模擬忙碌，然後回傳
- 沒有記帳、沒有模型，純粹用來觀察 Replica 數量變化

使用方式：
1. 啟動 Solution B 容器後，這個服務會一起部署
2. 用壓測腳本 load_test.py 同時發大量請求
3. 打開 Ray Dashboard (http://localhost:8265) 觀察 EchoService 的 Replica 數量
"""
import time
import logging
from ray import serve
from fastapi import FastAPI

logger = logging.getLogger("ray.serve")

echo_app = FastAPI(title="Echo Service - Autoscaling Demo")


@serve.deployment(
    # === 這就是 Autoscaling 的設定 ===
    autoscaling_config={
        "min_replicas": 1,            # 最少 1 個 Replica（平時省資源）
        "max_replicas": 5,            # 最多 5 個 Replica（流量大時自動擴增）
        "target_ongoing_requests": 1,  # 每個 Replica 同時處理 1 個請求就算「忙」
        # 當所有 Replica 都「忙」→ Ray 自動多開一個
        # 當 Replica 閒置 → Ray 自動收掉
        "upscale_delay_s": 3,         # 忙了 3 秒後才擴（避免短暫抖動）
        "downscale_delay_s": 30,      # 閒了 30 秒後才縮（讓你有時間觀察）
    },
    max_ongoing_requests=2,  # 每個 Replica 最多同時處理 2 個請求
    ray_actor_options={"num_cpus": 0.1},  # 每個 Replica 只佔 0.1 顆 CPU（省資源）
)
@serve.ingress(echo_app)
class EchoService:
    """
    無狀態服務 — 純粹用來 Demo Autoscaling

    每個請求 sleep 2 秒模擬「推理耗時」
    當同時請求多 → Replica 不夠用 → Ray 自動開新的
    """

    def __init__(self):
        import os
        self.replica_id = os.getpid()  # 用 process ID 區分不同 Replica
        logger.info(f"✅ EchoService Replica 啟動 (PID: {self.replica_id})")

    @echo_app.get("/echo")
    async def echo(self, msg: str = "hello"):
        """
        收到請求 → sleep 2 秒 → 回傳

        在 Ray Dashboard 上觀察：
        - 同時發 10 個請求 → 1 個 Replica 忙不過來
        - Ray 自動擴增到 2, 3, 4... 個 Replica
        - 請求結束後，30 秒內 Replica 會自動縮回 1
        """
        start = time.time()
        logger.info(f"📨 Replica {self.replica_id} 收到請求: {msg}")

        # 模擬耗時操作（像模型推理一樣要花時間）
        time.sleep(2)

        elapsed = time.time() - start
        result = {
            "message": msg,
            "replica_pid": self.replica_id,
            "processing_time_sec": round(elapsed, 2),
        }
        logger.info(f"✅ Replica {self.replica_id} 完成: {elapsed:.1f}s")
        return result

    @echo_app.get("/info")
    async def info(self):
        """查看這個 Replica 的資訊"""
        return {
            "service": "EchoService (Autoscaling Demo)",
            "replica_pid": self.replica_id,
        }
