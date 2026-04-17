"""
資源追蹤器 - RAM 預算管理（類比 GPU VRAM 管理）

在 CPU 環境下，使用 Docker mem_limit 真實限制每個容器的 RAM 用量，
以 RAM 預算類比 GPU VRAM 預算。調度邏輯與 GPU 環境完全等價：
- 設定總 RAM 預算（類比 GPU VRAM 總量）
- 每個模型有固定的 RAM 配額（類比模型的 VRAM 需求）
- Docker mem_limit 真實限制容器 RAM（類比 GPU 硬體限制 VRAM）
- 調度器根據剩餘預算決定啟動/驅逐

遷移到 GPU 時，只需將 RAM 預算改為 nvidia-smi 讀取的 VRAM 總量即可。
"""
import time
import logging
from typing import Optional

logger = logging.getLogger(__name__)


class ResourceTracker:
    """
    RAM 預算追蹤器（類比 GPU VRAM 追蹤器）
    
    - 預算數字 = Docker mem_limit = 真實資源限制
    - 可搭配 docker stats 讀取容器真實 RAM 用量
    """
    
    def __init__(self, total_gpu_memory_mb: int = 8000):
        """
        Args:
            total_gpu_memory_mb: RAM 預算總量（MB），類比 GPU VRAM 總量
        """
        self.total_gpu_memory_mb = total_gpu_memory_mb
        self.allocations: dict[str, dict] = {}  # model_name -> {memory_mb, allocated_at}
        self._container_manager = None  # 延遲綁定，用於讀取 docker stats
        logger.info(f"資源追蹤器初始化: RAM 預算 {total_gpu_memory_mb}MB (透過 Docker mem_limit 真實限制)")
    
    def bind_container_manager(self, container_manager):
        """綁定容器管理器，用於讀取 docker stats 真實用量"""
        self._container_manager = container_manager
    
    def can_allocate(self, model_name: str, memory_mb: int) -> bool:
        """檢查是否有足夠記憶體分配給新模型"""
        if model_name in self.allocations:
            return True  # 已分配，不需要額外記憶體
        free = self.get_free_memory_mb()
        return free >= memory_mb
    
    def allocate(self, model_name: str, memory_mb: int) -> bool:
        """
        分配記憶體給模型
        
        Returns:
            是否分配成功
        """
        if model_name in self.allocations:
            logger.warning(f"模型 {model_name} 已有記憶體分配，跳過")
            return True
        
        free = self.get_free_memory_mb()
        if free < memory_mb:
            logger.error(
                f"記憶體不足: 需要 {memory_mb}MB, 可用 {free}MB, "
                f"總量 {self.total_gpu_memory_mb}MB"
            )
            return False
        
        self.allocations[model_name] = {
            "memory_mb": memory_mb,
            "allocated_at": time.time(),
        }
        
        used = self.get_used_memory_mb()
        logger.info(
            f"✅ 記憶體分配: {model_name} = {memory_mb}MB | "
            f"已用: {used}/{self.total_gpu_memory_mb}MB "
            f"({self.get_utilization():.1f}%)"
        )
        return True
    
    def release(self, model_name: str) -> int:
        """
        釋放模型佔用的記憶體
        
        Returns:
            釋放的記憶體量（MB）
        """
        if model_name not in self.allocations:
            return 0
        
        memory_mb = self.allocations[model_name]["memory_mb"]
        del self.allocations[model_name]
        
        used = self.get_used_memory_mb()
        logger.info(
            f"🔓 記憶體釋放: {model_name} = {memory_mb}MB | "
            f"已用: {used}/{self.total_gpu_memory_mb}MB "
            f"({self.get_utilization():.1f}%)"
        )
        return memory_mb
    
    def get_free_memory_mb(self) -> int:
        """取得可用記憶體（MB）"""
        return self.total_gpu_memory_mb - self.get_used_memory_mb()
    
    def get_used_memory_mb(self) -> int:
        """取得已使用記憶體（MB）"""
        return sum(a["memory_mb"] for a in self.allocations.values())
    
    def get_utilization(self) -> float:
        """取得記憶體使用率（%）"""
        if self.total_gpu_memory_mb == 0:
            return 0.0
        return (self.get_used_memory_mb() / self.total_gpu_memory_mb) * 100
    
    def find_eviction_candidate(self, exclude: Optional[str] = None) -> Optional[str]:
        """
        找到最適合驅逐的模型（LRU 策略：最久未分配的優先驅逐）
        
        Args:
            exclude: 排除的模型名稱（不驅逐正在請求的模型）
        
        Returns:
            應該被驅逐的模型名稱，若無則返回 None
        """
        candidates = [
            (name, info) for name, info in self.allocations.items()
            if name != exclude
        ]
        
        if not candidates:
            return None
        
        # LRU: 按分配時間排序，最早分配的優先驅逐
        candidates.sort(key=lambda x: x[1]["allocated_at"])
        return candidates[0][0]
    
    def get_memory_needed_to_free(self, required_mb: int) -> int:
        """計算需要釋放多少記憶體才能滿足需求"""
        free = self.get_free_memory_mb()
        if free >= required_mb:
            return 0
        return required_mb - free
    
    def get_status(self) -> dict:
        """取得完整的資源狀態（含真實 Docker 容器用量）"""
        allocations_detail = {}
        for name, info in self.allocations.items():
            entry = {
                "budgeted_mb": info["memory_mb"],
                "allocated_seconds_ago": int(time.time() - info["allocated_at"]),
            }
            # 讀取 Docker 真實用量
            if self._container_manager:
                real_stats = self._container_manager.get_container_stats(name)
                if real_stats:
                    entry["actual_usage_mb"] = real_stats["memory_usage_mb"]
                    entry["docker_limit_mb"] = real_stats["memory_limit_mb"]
                    entry["actual_percent"] = real_stats["memory_percent"]
            allocations_detail[name] = entry
        
        return {
            "total_budget_mb": self.total_gpu_memory_mb,
            "used_budget_mb": self.get_used_memory_mb(),
            "free_budget_mb": self.get_free_memory_mb(),
            "utilization_percent": round(self.get_utilization(), 1),
            "allocations": allocations_detail,
        }
