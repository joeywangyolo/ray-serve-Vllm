"""
VLLMModelManager - Ray Serve Deployment
管理多模型的載入/卸載，實現 LRU 驅逐策略

對應 Solution A 的:
- container_manager.py（模型載入/卸載）
- resource_tracker.py（記憶體預算追蹤）
- autoscaler.py（LRU 驅逐策略）

關鍵差異: 不再透過 Docker 容器，而是在 process 內直接載入/卸載 vLLM 引擎
"""
import time
import gc
import logging
from ray import serve

logger = logging.getLogger("ray.serve")


@serve.deployment(
    ray_actor_options={
        "num_cpus": 2,
    },
    max_ongoing_requests=1,  # CPU 推理一次只處理一個請求
)
class VLLMModelManager:
    """
    模型管理器 - 在單一 Ray Actor 內管理多個 vLLM 引擎

    功能:
    1. 動態載入/卸載模型（取代 Docker 容器啟停）
    2. RAM 預算追蹤（取代 ResourceTracker）
    3. LRU 驅逐策略（取代 AutoScaler 的驅逐邏輯）
    """

    def __init__(self, model_configs: dict, total_memory_mb: int, idle_timeout: int):
        self.model_configs = model_configs
        self.total_memory_mb = total_memory_mb
        self.idle_timeout = idle_timeout

        # 模型狀態
        self.loaded_models = {}  # model_name -> vLLM LLM instance
        self.last_used = {}      # model_name -> timestamp
        self.allocated_memory = 0

        logger.info("=" * 60)
        logger.info("VLLMModelManager 初始化完成")
        logger.info(f"  RAM 預算: {total_memory_mb}MB")
        logger.info(f"  已註冊模型: {list(model_configs.keys())}")
        logger.info(f"  閒置超時: {idle_timeout}秒")
        logger.info("=" * 60)

    def _evict_lru(self, needed_mb: int):
        """
        LRU 驅逐策略 - 卸載最久未使用的模型直到有足夠空間

        對應 Solution A: autoscaler.py → _evict_for_model()
        差異: Solution A 是 docker stop 殺容器，這裡是 del 釋放 Python 物件
        """
        while (self.allocated_memory + needed_mb > self.total_memory_mb
               and self.loaded_models):
            # 找出最久未使用的模型
            lru_model = min(self.last_used, key=self.last_used.get)
            lru_idle = time.time() - self.last_used[lru_model]
            logger.info(
                f"🔄 記憶體不足，驅逐模型: {lru_model} "
                f"(閒置 {lru_idle:.0f}秒, 釋放 {self.model_configs[lru_model]['memory_mb']}MB)"
            )
            self._unload_model(lru_model)

    def _load_model(self, model_name: str):
        """
        載入模型到記憶體

        對應 Solution A: container_manager.py → start_vllm()
        差異: Solution A 是 docker run 啟動容器，這裡是 vllm.LLM() 在 process 內載入
        """
        if model_name not in self.model_configs:
            raise ValueError(f"未知模型: {model_name}")

        config = self.model_configs[model_name]
        needed_mb = config["memory_mb"]

        # 檢查是否需要驅逐（對應 Solution A: resource_tracker.can_allocate()）
        if self.allocated_memory + needed_mb > self.total_memory_mb:
            available = self.total_memory_mb - self.allocated_memory
            logger.info(
                f"⚠️ 記憶體不足: 需要 {needed_mb}MB, "
                f"可用 {available}MB, 觸發 LRU 驅逐"
            )
            self._evict_lru(needed_mb)

        # 載入 vLLM 引擎
        logger.info(
            f"🚀 載入模型: {model_name} "
            f"({config['hf_model']}, 預算 {needed_mb}MB)"
        )
        start_time = time.time()

        from vllm import LLM
        self.loaded_models[model_name] = LLM(
            model=config["hf_model"],
            max_model_len=config["max_model_len"],
            dtype="auto",
        )

        # 更新記帳（對應 Solution A: resource_tracker.allocate()）
        self.allocated_memory += needed_mb
        self.last_used[model_name] = time.time()

        elapsed = time.time() - start_time
        logger.info(f"✅ 模型載入完成: {model_name} (耗時 {elapsed:.1f}秒)")
        logger.info(
            f"📊 記憶體使用: {self.allocated_memory}/{self.total_memory_mb}MB "
            f"({self.allocated_memory / self.total_memory_mb * 100:.0f}%)"
        )

    def _unload_model(self, model_name: str):
        """
        卸載模型，釋放記憶體

        對應 Solution A: container_manager.py → stop_container() + resource_tracker.release()
        差異: Solution A 是 docker stop，這裡是 del + gc.collect()
        """
        if model_name in self.loaded_models:
            freed_mb = self.model_configs[model_name]["memory_mb"]

            # 刪除 vLLM 引擎物件，觸發記憶體釋放
            del self.loaded_models[model_name]
            del self.last_used[model_name]
            self.allocated_memory -= freed_mb

            # 強制垃圾回收，確保 RAM 被歸還給系統
            gc.collect()

            logger.info(f"🗑️ 已卸載模型: {model_name} (釋放 {freed_mb}MB)")
            logger.info(
                f"📊 記憶體使用: {self.allocated_memory}/{self.total_memory_mb}MB "
                f"({self.allocated_memory / self.total_memory_mb * 100:.0f}%)"
            )

    def _cleanup_idle_models(self):
        """
        清理閒置超時的模型

        對應 Solution A: autoscaler.py → _check_and_scale_down()
        差異: Solution A 用背景定時任務，這裡在每次請求時順便檢查
        """
        now = time.time()
        to_unload = []
        for name, last_time in self.last_used.items():
            if now - last_time > self.idle_timeout:
                to_unload.append(name)

        for name in to_unload:
            logger.info(
                f"⏱️ 模型 {name} 閒置超過 {self.idle_timeout}秒，自動卸載"
            )
            self._unload_model(name)

    def generate(self, model_name: str, prompt: str,
                 max_tokens: int = 50, temperature: float = 0.7) -> dict:
        """
        推理請求 - 確保模型已載入，然後生成回應

        對應 Solution A 的完整流程:
        1. gateway.py → generate() 收到請求
        2. autoscaler.py → ensure_running() 確保容器運行
        3. gateway.py → httpx.post() 轉發請求到 vLLM 容器

        差異: 這裡全部在一個 method 內完成，不需要 HTTP 轉發
        """
        start_time = time.time()

        # 順便清理閒置模型
        self._cleanup_idle_models()

        # 確保模型已載入（對應 Solution A: autoscaler.ensure_running()）
        if model_name not in self.loaded_models:
            self._load_model(model_name)

        # 更新最後使用時間
        self.last_used[model_name] = time.time()

        # 使用 vLLM 生成（直接呼叫，不需要 HTTP 轉發）
        from vllm import SamplingParams

        # 套用 chat template（對應 Solution A: gateway 發送 chat/completions 格式）
        llm = self.loaded_models[model_name]
        tokenizer = llm.get_tokenizer()
        messages = [{"role": "user", "content": prompt}]

        try:
            formatted_prompt = tokenizer.apply_chat_template(
                messages, tokenize=False, add_generation_prompt=True
            )
        except Exception:
            # Fallback: 如果 tokenizer 沒有 chat template，直接用 prompt
            formatted_prompt = prompt

        params = SamplingParams(max_tokens=max_tokens, temperature=temperature)
        outputs = llm.generate([formatted_prompt], params)
        text = outputs[0].outputs[0].text

        elapsed_ms = (time.time() - start_time) * 1000
        logger.info(f"推理完成: {model_name} (耗時 {elapsed_ms:.0f}ms)")

        return {
            "model": model_name,
            "text": text,
            "elapsed_ms": round(elapsed_ms, 1),
        }

    def get_status(self) -> dict:
        """
        取得系統狀態

        對應 Solution A: main.py → /status + resource_tracker.get_status()
        """
        models_status = {}
        for name, config in self.model_configs.items():
            if name in self.loaded_models:
                idle_time = time.time() - self.last_used[name]
                models_status[name] = {
                    "status": "loaded",
                    "idle_seconds": round(idle_time, 1),
                    "memory_mb": config["memory_mb"],
                }
            else:
                models_status[name] = {
                    "status": "unloaded",
                    "memory_mb": config["memory_mb"],
                }

        return {
            "total_memory_mb": self.total_memory_mb,
            "allocated_memory_mb": self.allocated_memory,
            "available_memory_mb": self.total_memory_mb - self.allocated_memory,
            "utilization_percent": round(
                self.allocated_memory / self.total_memory_mb * 100, 1
            ),
            "models": models_status,
            "loaded_models": list(self.loaded_models.keys()),
            "idle_timeout_seconds": self.idle_timeout,
        }
