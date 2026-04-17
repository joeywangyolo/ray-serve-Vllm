"""自動縮放器 - 核心調度邏輯
負責按需啟動/停止vLLM容器，包含 GPU 記憶體調度策略
"""
import asyncio
import logging
from typing import Optional
from container_manager import ContainerManager, VLLMContainer
from health_checker import HealthChecker
from resource_tracker import ResourceTracker

logger = logging.getLogger(__name__)


class AutoScaler:
    """自動縮放器 - 管理vLLM容器的生命週期，含 GPU 記憶體調度"""
    
    def __init__(
        self,
        container_manager: ContainerManager,
        health_checker: HealthChecker,
        resource_tracker: ResourceTracker,
        idle_timeout: int = 300,
        check_interval: int = 60,
        startup_timeout: int = 120,
    ):
        """
        初始化自動縮放器
        
        Args:
            container_manager: 容器管理器
            health_checker: 健康檢查器
            resource_tracker: 資源追蹤器
            idle_timeout: 閒置超時時間（秒）
            check_interval: 檢查間隔（秒）
            startup_timeout: 啟動超時時間（秒）
        """
        self.container_manager = container_manager
        self.health_checker = health_checker
        self.resource_tracker = resource_tracker
        self.idle_timeout = idle_timeout
        self.check_interval = check_interval
        self.startup_timeout = startup_timeout
        self.model_configs = {}
        self._running = False
        self._task: Optional[asyncio.Task] = None
        self._scheduling_lock = asyncio.Lock()  # 防止同時調度多個模型造成競爭
    
    def register_model(
        self, 
        model_name: str, 
        hf_model: str, 
        port: int,
        max_model_len: int = 512,
        gpu_memory_mb: int = 2000,
    ):
        """註冊模型配置"""
        self.model_configs[model_name] = {
            "hf_model": hf_model,
            "port": port,
            "max_model_len": max_model_len,
            "gpu_memory_mb": gpu_memory_mb,
        }
        logger.info(f"註冊模型: {model_name} -> {hf_model} (GPU記憶體: {gpu_memory_mb}MB)")
    
    async def ensure_running(self, model_name: str) -> Optional[VLLMContainer]:
        """
        確保模型容器運行中
        包含資源調度邏輯：記憶體檢查 → 驅逐舊模型 → 啟動新模型
        
        Args:
            model_name: 模型名稱
        
        Returns:
            VLLMContainer實例，如果啟動失敗則返回None
        """
        # 檢查容器是否已運行
        container = self.container_manager.get_container(model_name)
        if container and self.container_manager.is_running(model_name):
            logger.info(f"容器已運行: {model_name}")
            container.update_access_time()
            self.resource_tracker.allocations.setdefault(model_name, {
                "memory_mb": self.model_configs[model_name]["gpu_memory_mb"],
                "allocated_at": container.last_access_time,
            })
            return container
        
        # 容器未運行，需要啟動
        if model_name not in self.model_configs:
            logger.error(f"未註冊的模型: {model_name}")
            return None
        
        config = self.model_configs[model_name]
        required_memory = config["gpu_memory_mb"]
        
        # 使用調度鎖防止並發請求同時調度
        async with self._scheduling_lock:
            logger.info(f"📋 調度請求: {model_name} (需要 {required_memory}MB GPU記憶體)")
            
            # === 記憶體調度策略 ===
            if not self.resource_tracker.can_allocate(model_name, required_memory):
                logger.warning(
                    f"⚠️  GPU記憶體不足: 需要 {required_memory}MB, "
                    f"可用 {self.resource_tracker.get_free_memory_mb()}MB"
                )
                
                # 驅逐策略：停止佔用記憶體的舊模型，直到有足夠空間
                evicted = await self._evict_for_memory(model_name, required_memory)
                if not evicted:
                    logger.error(f"❌ 無法釋放足夠記憶體給 {model_name}")
                    return None
            
            # 分配記憶體
            if not self.resource_tracker.allocate(model_name, required_memory):
                logger.error(f"❌ 記憶體分配失敗: {model_name}")
                return None
            
            # 啟動容器
            try:
                container = await self._start_and_wait(model_name, config)
                if not container:
                    self.resource_tracker.release(model_name)
                    return None
                return container
            except Exception as e:
                self.resource_tracker.release(model_name)
                logger.error(f"啟動容器異常: {model_name} - {e}")
                return None
    
    async def _evict_for_memory(
        self, requesting_model: str, required_memory_mb: int
    ) -> bool:
        """
        驅逐策略：釋放足夠的記憶體給新模型
        使用 LRU（最近最少使用）策略選擇要驅逐的模型
        
        Args:
            requesting_model: 請求資源的模型名稱
            required_memory_mb: 需要的記憶體量
        
        Returns:
            是否成功釋放足夠記憶體
        """
        logger.info(f"🔄 開始驅逐調度: 需為 {requesting_model} 釋放記憶體")
        
        while not self.resource_tracker.can_allocate(requesting_model, required_memory_mb):
            # 找到最適合驅逐的模型
            victim = self.resource_tracker.find_eviction_candidate(exclude=requesting_model)
            
            if victim is None:
                logger.error("❌ 沒有可驅逐的模型，無法釋放記憶體")
                return False
            
            victim_memory = self.resource_tracker.allocations[victim]["memory_mb"]
            logger.info(
                f"🔻 驅逐模型: {victim} (釋放 {victim_memory}MB) "
                f"→ 為 {requesting_model} 騰出空間"
            )
            
            # 停止被驅逐的容器
            self.container_manager.stop_vllm(victim)
            self.resource_tracker.release(victim)
            
            logger.info(
                f"✅ 驅逐完成: GPU記憶體可用 "
                f"{self.resource_tracker.get_free_memory_mb()}MB / "
                f"{self.resource_tracker.total_gpu_memory_mb}MB"
            )
        
        return True
    
    async def _start_and_wait(
        self, model_name: str, config: dict
    ) -> Optional[VLLMContainer]:
        """
        啟動容器並等待健康檢查通過
        """
        logger.info(f"🚀 啟動模型容器: {model_name}")
        
        container = self.container_manager.start_vllm(
            model_name=model_name,
            hf_model=config["hf_model"],
            port=config["port"],
            max_model_len=config["max_model_len"],
            mem_limit_mb=config.get("gpu_memory_mb", 0),
        )
        
        # 驗證容器是否真的在運行
        import time
        time.sleep(2)
        
        if not self.container_manager.is_running(model_name):
            logger.error(f"容器啟動後立即停止，可能啟動失敗: {model_name}")
            logger.error(f"請執行 'docker logs {container.container.name}' 查看詳細錯誤")
            self.container_manager.stop_vllm(model_name)
            return None
        
        # 等待健康檢查通過
        logger.info(f"容器正在運行，開始健康檢查: {model_name}")
        is_healthy = await self.health_checker.wait_for_healthy(
            url=container.get_url(),
            max_wait=self.startup_timeout,
        )
        
        if not is_healthy:
            logger.error(f"容器啟動失敗（健康檢查未通過）: {model_name}")
            logger.error(f"請執行 'docker logs {container.container.name}' 查看詳細錯誤")
            self.container_manager.stop_vllm(model_name)
            return None
        
        container.is_ready = True
        container.update_access_time()
        logger.info(f"✅ 容器啟動成功: {model_name}")
        return container
    
    async def scale_down_loop(self):
        """後台任務：定期檢查並停止閒置容器"""
        logger.info("啟動自動縮容循環")
        
        while self._running:
            try:
                await self._check_and_scale_down()
            except Exception as e:
                logger.error(f"自動縮容異常: {e}")
            
            await asyncio.sleep(self.check_interval)
        
        logger.info("自動縮容循環已停止")
    
    async def _check_and_scale_down(self):
        """檢查並停止閒置容器"""
        running_models = self.container_manager.list_running()
        
        if not running_models:
            return
        
        logger.debug(f"檢查閒置容器... (運行中: {len(running_models)})")
        
        for model_name in running_models:
            container = self.container_manager.get_container(model_name)
            if not container:
                continue
            
            # 跳過尚未就緒的容器（正在啟動/暖機中，不計算閒置時間）
            if not container.is_ready:
                logger.debug(f"容器尚在啟動中，跳過閒置檢查: {model_name}")
                continue
            
            idle_seconds = container.get_idle_seconds()
            
            if idle_seconds > self.idle_timeout:
                logger.info(
                    f"停止閒置容器: {model_name} "
                    f"(閒置: {int(idle_seconds)}秒 > {self.idle_timeout}秒)"
                )
                self.container_manager.stop_vllm(model_name)
                self.resource_tracker.release(model_name)
            else:
                logger.debug(
                    f"容器仍活躍: {model_name} "
                    f"(閒置: {int(idle_seconds)}秒)"
                )
    
    def start(self):
        """啟動自動縮放器"""
        if self._running:
            logger.warning("自動縮放器已在運行")
            return
        
        self._running = True
        self._task = asyncio.create_task(self.scale_down_loop())
        logger.info("自動縮放器已啟動")
    
    async def stop(self):
        """停止自動縮放器"""
        if not self._running:
            return
        
        logger.info("停止自動縮放器...")
        self._running = False
        
        if self._task:
            await self._task
        
        # 清理所有容器
        self.container_manager.cleanup_all()
        logger.info("自動縮放器已停止")
    
    def get_status(self) -> dict:
        """取得當前狀態（含資源使用資訊）"""
        running = self.container_manager.list_running()
        return {
            "running": self._running,
            "models_registered": list(self.model_configs.keys()),
            "models_running": running,
            "idle_timeout": self.idle_timeout,
            "gpu_memory": self.resource_tracker.get_status(),
        }
