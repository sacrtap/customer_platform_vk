"""通用 Redis 缓存服务

提供热点数据缓存功能，支持：
- 客户列表缓存
- 标签列表缓存
- 客户详情缓存
- 缓存失效管理
"""

import json
import logging
from typing import Any, Optional

from ..config import settings

logger = logging.getLogger(__name__)


class CacheService:
    """通用缓存服务"""

    def __init__(self):
        self._redis = None
        # 本表是「经 ttl_for() 统一读取」的 key 的 TTL 语义来源：值必须与线上实际生效
        # 的 TTL 一致，否则配置沦为谎值。CacheService.set() 默认走 ttl_for(prefix)，
        # 但仍有少数调用方显式传 ttl= 硬编码、绕过本表（已知例外，值为其实际生效 TTL）：
        #   - routes/analytics.py 8 处：dashboard_trend / cross_dimension / tag_usage /
        #     health_risk_trend / forecast_vs_actual / payment_top / monthly_compare /
        #     priority_customers（均 300，等于 default）
        #   - routes/customers.py 2 处：customer_usage_30d（300）、customer_kpi（60）
        # 这些 key 未入本表，ttl_for() 会回退 default(300)。若将来迁移到 ttl_for()，
        # customer_kpi 会 60→300（可观测行为变更），需单独评估，故暂保持硬编码。
        self._ttl_config = {
            "customer_list": 600,  # 10 分钟
            "customer_detail": 600,  # 10 分钟
            "tag_list": 3600,  # 1 小时
            "analytics_dashboard_stats": 300,  # 5 分钟
            "analytics_dashboard_chart": 900,  # 15 分钟
            "analytics_health_stats": 600,  # 10 分钟
            "analytics_health_warning": 180,  # 3 分钟
            "analytics_health_inactive": 600,  # 10 分钟
            "analytics_profile": 300,  # 5 分钟
            "analytics_invoice_status": 300,  # 5 分钟
            "analytics_consumption_trend": 900,  # 15 分钟
            "analytics_top_customers": 900,  # 15 分钟
            "analytics_device_distribution": 900,  # 15 分钟
            "analytics_payment_analysis": 600,  # 10 分钟
            "analytics_prediction": 300,  # 5 分钟（回款预测，读实时结算数据）
            "analytics_prediction_forecast": 1800,  # 30 分钟（消费预测，基于单价矩阵）
            "billing_consumption": 300,  # 5 分钟（每客户每日消费聚合）
            "system_updates": 600,  # 10 分钟（GitHub 部署更新摘要，匿名 60/h 限流兜底）
            "crm_token": 1800,  # 30 分钟（CRM 开放 API token 的本地缓存寿命，非上游有效期）
            "default": 300,  # 5 分钟
        }

    async def _get_redis(self):
        """懒加载 Redis 连接"""
        if self._redis is None:
            import redis.asyncio as redis

            self._redis = redis.from_url(
                settings.redis_url,
                encoding="utf-8",
                decode_responses=True,
            )
        return self._redis

    async def check_redis_available(self) -> bool:
        """检查 Redis 是否可用（执行 PING）。

        Returns:
            True 如果 Redis 可用，False 如果不可用。
        """
        try:
            redis = await self._get_redis()
            await redis.ping()
            return True
        except Exception as e:
            logger.error(f"Redis 连接检查失败: {e}")
            return False

    def _build_key(self, prefix: str, *parts: Any) -> str:
        """构建缓存键"""
        parts_str = ":".join(str(p) for p in parts)
        return f"cache:{prefix}:{parts_str}"

    def ttl_for(self, prefix: str) -> int:
        """返回指定缓存前缀的 TTL（秒）；未配置时回退 default。

        这是 TTL 配置的唯一读取入口：CacheService 内部与需自行拼键批量读写的路由
        都应经过它，避免同一语义出现硬编码副本。
        """
        return self._ttl_config.get(prefix, self._ttl_config["default"])

    async def get(self, prefix: str, *parts: Any) -> Optional[Any]:
        """
        从缓存获取数据

        Args:
            prefix: 缓存前缀
            *parts: 键的组成部分

        Returns:
            缓存的数据，不存在返回 None
        """
        try:
            redis = await self._get_redis()
            key = self._build_key(prefix, *parts)
            data = await redis.get(key)
            if data is not None:
                return json.loads(data)
            return None
        except Exception as e:
            logger.warning(f"缓存读取失败 {prefix}:{parts}: {e}")
            return None

    async def set(
        self,
        prefix: str,
        data: Any,
        *parts: Any,
        ttl: Optional[int] = None,
    ) -> bool:
        """
        设置缓存数据

        Args:
            prefix: 缓存前缀
            data: 要缓存的数据
            *parts: 键的组成部分
            ttl: 过期时间（秒），None 则使用默认配置

        Returns:
            是否设置成功
        """
        try:
            redis = await self._get_redis()
            key = self._build_key(prefix, *parts)
            expire = ttl or self.ttl_for(prefix)
            serialized = json.dumps(data, ensure_ascii=False, default=str)
            await redis.setex(key, expire, serialized)
            return True
        except Exception as e:
            logger.warning(f"缓存写入失败 {prefix}:{parts}: {e}")
            return False

    async def delete(self, prefix: str, *parts: Any) -> bool:
        """
        删除指定缓存

        Args:
            prefix: 缓存前缀
            *parts: 键的组成部分

        Returns:
            是否删除成功
        """
        try:
            redis = await self._get_redis()
            key = self._build_key(prefix, *parts)
            await redis.delete(key)
            return True
        except Exception as e:
            logger.warning(f"缓存删除失败 {prefix}:{parts}: {e}")
            return False

    async def invalidate_pattern(self, pattern: str) -> bool:
        """
        批量删除匹配模式的缓存

        Args:
            pattern: 匹配模式，如 "cache:customer_list:*"

        Returns:
            是否删除成功
        """
        try:
            redis = await self._get_redis()
            keys = await redis.keys(pattern)
            if keys:
                await redis.delete(*keys)
                logger.info(f"已清除 {len(keys)} 个匹配 '{pattern}' 的缓存")
            return True
        except Exception as e:
            logger.warning(f"缓存模式清除失败 {pattern}: {e}")
            return False

    async def invalidate_customer_cache(self, customer_id: Optional[int] = None) -> bool:
        """
        清除客户相关缓存

        Args:
            customer_id: 指定客户 ID 则只清除该客户缓存，None 则清除所有客户缓存
        """
        if customer_id:
            await self.delete("customer_detail", customer_id)
            logger.info(f"已清除客户详情缓存: customer_id={customer_id}")
        cleared = await self.invalidate_pattern("cache:customer_list:*")
        if cleared:
            logger.info("已清除所有客户列表缓存")
        # 30 天消耗聚合缓存独立于列表缓存（key 为 usage30d_<ids>），必须一并清除
        await self.invalidate_pattern("cache:customer_usage_30d:*")
        return True

    async def invalidate_tag_cache(self) -> bool:
        """清除所有标签相关缓存"""
        await self.invalidate_pattern("cache:tag_list:*")
        await self.invalidate_pattern("cache:tag_stats:*")
        return True

    async def invalidate_analytics_cache(self, category: Optional[str] = None) -> bool:
        """
        清除分析相关缓存

        Args:
            category: 指定类别，如 "dashboard", "health", "profile", "invoice", "consumption", "prediction"
                     None 则清除所有分析缓存
        """
        if category:
            await self.invalidate_pattern(f"cache:analytics_{category}_*")
        else:
            await self.invalidate_pattern("cache:analytics_*")
            await self.invalidate_pattern("cache:billing_*")
        return True

    async def invalidate_billing_cache(self) -> bool:
        """清除结算相关缓存"""
        await self.invalidate_pattern("cache:billing_*")
        await self.invalidate_pattern("cache:analytics_*")
        return True


# 全局缓存实例
cache_service = CacheService()
