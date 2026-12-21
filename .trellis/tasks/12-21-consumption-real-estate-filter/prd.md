# 消耗分析页新增「是否房产客户」筛选

## Goal

消耗分析页（`/analytics/consumption`）筛选区新增「是否房产客户」，默认选中「是」。

## Requirements

- 筛选同时作用于趋势图、设备分布、客户排行（含 `active_customers` / `total_customers` 口径）。
- 默认选中「是」，重置后仍为「是」；可切换「否」或「全部」。
- 后端参数 `is_real_estate=true|false`，缺省/空串不筛选；三个端点 cache_key 均纳入该参数。

## 验收边界

- 仅新增筛选维度，不改动 KPI 公式与既有筛选语义。
- 历史 NULL（未标记）不计入「否」，与客户管理页 `Customer.is_real_estate ==` 口径一致。

## 改动文件

- `backend/app/services/analytics.py` — trend/device 独立 where；top/counts 共用 `_apply_consumption_customer_filters`
- `backend/app/routes/analytics.py` — 参数解析、cache_key、service 透传
- `frontend/src/api/analytics.ts` — 三个接口参数
- `frontend/src/views/analytics/Consumption.vue` — 默认值/重置/下拉/请求参数
- `backend/tests/integration/test_analytics_api.py` — 筛选与缓存隔离测试
- `frontend/tests/e2e/test_analytics.spec.ts` — 默认选中「是」
- `.trellis/spec/backend/analytics-consumption-filters.md` — 契约同步

## 验证结果（最后一次编辑后）

- 后端 service 单测（`-k "consumption or device"`）：25 passed
- 后端集成（`-k "is_real_estate or counts_filter_scope or filter_erp_system"`）：5 passed
- 前端 E2E（默认「是」+ 统计卡片 + 临时对账）：3 passed
  - 真实数据：`is_real_estate=true` → `active=123 / total=401` → 页面显示占比 `31%`，与接口一致
- 缓存测试有效性：临时从 trend cache_key 删除 `is_real_estate` → 测试 FAILED；恢复后 PASSED
- `pnpm type-check` / ESLint / Prettier / Ruff 全部通过

## 风险 / 备注

- 历史 NULL 客户在默认「是」下不显示；「否」也不包含 NULL（与客户列表一致）。
- PR CI 不跑视觉回归；下次手动视觉回归时 A09 消耗分析基线需在种子环境刷新（新增下拉 + 默认数据范围变化）。
