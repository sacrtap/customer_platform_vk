# Journal - sacrtap (Part 1)

> AI development session journal
> Started: 2026-08-12

---



## Session 1: 余额燃尽列：趋势列重设计为 burn-down 可视化

**Date**: 2026-08-12
**Task**: 余额燃尽列：趋势列重设计为 burn-down 可视化
**Branch**: `main`

### Summary

基于会议讨论实现余额燃尽功能：后端 get_balances API 扩展 daily_avg_cost/consumption_days/days_remaining 三字段（基于 daily_consumptions 真实数据+CTE 排序+Redis L1 缓存），前端合并趋势+预计耗尽两列为油表进度条（满=安全/空=紧急），新增即将耗尽 KPI 卡片，修复 Home 页 balance_days 恒等于 30 的 bug。9 文件变更，492 插入 201 删除，lint+type-check+测试全部通过。

### Git Commits

| Hash | Message |
|------|---------|
| `103a48d` | (see git log) |

### Status

[OK] **Completed**

---

## Session 2: 包年结算规则优化：设备类型和楼层类型字段可选化

**Date**: 2026-08-12
**Task**: 包年结算规则优化：设备类型和楼层类型字段可选化
**Branch**: `pricing-rules-bug-fix`

### Summary

包年结算只与套餐类型和时间有关，不应要求设备类型/楼层类型。改动：
- **后端模型**：`PricingRule.device_type` 与 `InvoiceItem.device_type` 改为 nullable
- **数据库迁移**：新增 `j9e0f1g2h3i4`，ALTER 两表 device_type DROP NOT NULL
- **后端服务**：新增 `_check_package_overlap`/`_check_package_conflict`，包年规则冲突只按 customer_id + pricing_type='package' + 有效期判断；create/update 走独立包年分支
- **费用计算**：cost_calc 新增 `_get_active_package_rule`，包年规则优先于 (device_type, layer_type) 匹配；发票明细生成同样优先包年规则
- **路由**：冲突检查端点 pricing_type 必填、device_type/layer_type 可选
- **前端**：PricingRuleModal 包年时隐藏设备/楼层字段、提交不传；列表设备类型显示 "-"；发票明细展示 "包年"
- **测试**：新增包年冲突/创建/费用计算用例，59 个相关单元测试 + 46 个 billing 集成测试全部通过

### Verification

- 后端 394 单元测试 + 46 billing 集成测试通过
- 前端 vue-tsc + eslint 通过
- 浏览器实测：包年弹框隐藏设备/楼层、创建/冲突检查/编辑回显/列表展示全部验证
- 数据库迁移已应用（alembic current = head）

### Git Commits

（未提交，等待 review 后提交）

### Status

[OK] **Implemented & Verified**（待提交）


## Session 2: 包年结算规则优化：设备类型和楼层类型字段可选化

**Date**: 2026-08-12
**Task**: 包年结算规则优化：设备类型和楼层类型字段可选化
**Branch**: `pricing-rules-bug-fix`

### Summary

包年结算只与套餐类型和时间有关，不应要求设备类型/楼层类型。后端 PricingRule/InvoiceItem device_type 改为 nullable，新增迁移；包年规则冲突检查只按 customer_id + pricing_type='package' + 有效期；cost_calc 包年规则优先于 (device_type, layer_type) 匹配；前端包年结算时隐藏设备/楼层字段，提交不传，列表展示 '-'。

### Git Commits

| Hash | Message |
|------|---------|
| `ea2be12` | (see git log) |

### Status

[OK] **Completed**


## Session 3: 余额管理增量同步与数据一致性修复

**Date**: 2026-08-12
**Task**: 余额管理增量同步与数据一致性修复
**Branch**: `pricing-rules-bug-fix`

### Summary

余额管理页只显示9个客户，根因是数据不一致：存量客户未建余额记录+测试客户软删未清理余额。一次性脚本删除310条孤儿记录、回填353条；get_balances惰性补建缺失余额记录（幂等、单次200条）；create_customer防御性按需创建；delete_customer同步软删余额；两页默认排序统一为company_id升序。验证：活跃客户1480=余额记录1480完全对齐，394单测+46集成通过。

### Git Commits

| Hash | Message |
|------|---------|
| `ad3ef5e` | (see git log) |

### Status

[OK] **Completed**


## Session 4: 预测消费页面 MVP 实现

**Date**: 2026-08-12
**Task**: 预测消费页面 MVP 实现
**Branch**: `feature/optimize-forecast-page`

### Summary

将预测回款页面改造为预测消费：基于 order_count 用量 × 单价矩阵估算消费、冷启动按消费等级分层、离群截断、活跃度判断、置信度计算。新增 3 接口（forecast/forecast-trend/data-readiness）、预测准确度追踪（MAPE 日志）、前端页面重构（数据就绪度横幅/置信度标签/设备拆解图/方法标注）。7 个单元测试。

### Git Commits

| Hash | Message |
|------|---------|
| `3ed7858` | (see git log) |

### Status

[OK] **Completed**

## 2026-08-13 预测消费单价配置 UI 优化

**任务**: forecast-price-config (已归档)
**提交**: 3a9b2aa feat(analytics): 预测消费单价配置UI与参数控制

### 完成内容
1. **后端**：
   - 新增 ForecastUnitPrice 模型（直接继承 Base，非 BaseModel）
   - GET/PUT /consumption/price-config API
   - 扩展 forecast/trend 接口支持 apply_to/forecast_months/forecast_until
   - 缓存 key 含参数，PUT 时 invalidate 预测缓存

2. **前端**：
   - 移除内联配置面板，改为筛选区"预测参数"按钮
   - 弹框式配置：单价输入 + 预测范围 radio + 月数 select
   - 保存时显示进度弹框（模拟进度条 + 阶段提示）
   - 取消时还原修改

3. **Bug 修复**：
   - ForecastUnitPrice 继承 BaseModel 导致生产 500（表缺少 id/deleted_at 列）
   - 改为直接继承 Base，手动声明三列

### 验证
- 后端 ruff check ✅
- 后端单元测试 ✅
- 前端 vue-tsc ✅
- 浏览器端到端验证 ✅（弹框打开/保存/进度/取消全流程）


## Session 5: 修复预测消费页面 apply_to 参数逻辑和年份选择器类型错误

**Date**: 2026-08-13
**Task**: 修复预测消费页面 apply_to 参数逻辑和年份选择器类型错误
**Branch**: `feature/optimize-forecast-page`

### Summary

1. 后端 get_forecast_trend 方法支持 apply_to 参数动态计算月份范围（all/future_only）\n2. 前端修复 selectedYear 类型处理，兼容 Date/dayjs/string 三种情况\n3. 前端图表根据后端返回数据动态生成 X 轴标签

### Git Commits

| Hash | Message |
|------|---------|
| `7de5a25` | (see git log) |

### Status

[OK] **Completed**


## Session 6: ERP 系统管理模块 + 客户筛选器增强 + account_type 修复 + company_id 唯一性检查

**Date**: 2026-08-25
**Task**: ERP 系统管理模块 + 客户筛选器增强 + account_type 修复 + company_id 唯一性检查
**Branch**: `main`

### Summary

完成 ERP 系统管理模块（模型/服务/路由/迁移/前端页面），客户筛选器支持更多展开（ERP系统/合作状态/结算方式），修复 account_type 选项不一致和 create_customer company_id 唯一性检查缺失问题

### Git Commits

| Hash | Message |
|------|---------|
| `e6bc38b` | (see git log) |

### Status

[OK] **Completed**


## Session 7: 开放平台API-Key管理与ERP余额查询接口

**Date**: 2026-08-26
**Task**: 开放平台API-Key管理与ERP余额查询接口
**Branch**: `add-qiangfang-balances`

### Summary

实现开放平台API-Key管理模块和ERP渠道客户余额查询API。后端新增ApiKey模型/服务/路由，auth中间件增加/api/v1/erp/前缀的API-Key认证分支，实现GET /api/v1/erp/balances接口。前端新增ApiKeyManagement管理页面和OpenApiGuide文档页面（/openapi公开访问）。修复sanic-ext蓝图名冲突（openapi→open_platform）和前端响应数据解析问题。渠道编码表动态从ERP系统配置加载。

### Git Commits

| Hash | Message |
|------|---------|
| `21ec5d5` | (see git log) |

### Status

[OK] **Completed**


## Session 8: 订单结算范围扩大+时区重构+同步日志加固
<!-- trellis-session: v=2 fp=075305e168199a03 -->

**Date**: 2026-09-07
**Task**: 订单结算范围扩大+时区重构+同步日志加固
**Branch**: `check-order-nums`

### Summary

将订单同步SQL过滤条件从 order_status > 3 AND < 11 改为 >= 3 AND <= 12，移除 nest_id != '' 过滤。sync_date 从 date 升级为 datetime(timezone=True)，全链路使用 UTC 范围查询。sync_task_service 新增数据完整性校验方法和逐天同步日志加固。修复 timezone.py utc_to_cst_date_str 兼容 date 对象。排查确认广州共和地产 144 vs 145 差异根因为 status=3 被正确过滤。全量验证 23 个客户订单数，7 个精确匹配，其余差异来自外部数据源本身。

### Git Commits

| Hash | Message |
|------|---------|
| `6d0c54a` | fix(billing): 扩大订单结算范围+时区重构+同步日志加固 |

### Status

[OK] **Completed**


## Session 9: better-harness 4 个 finding 修复 + 收尾摩擦消除
<!-- trellis-session: v=2 fp=41064c8b6909eb20 -->

**Date**: 2026-09-12
**Task**: better-harness 4 个 finding 修复 + 收尾摩擦消除
**Branch**: `fix-bug`

### Summary

修复 billing-validation-loop/billing-no-diagnostics/migration-no-gate/no-correlation-id 4 个 finding；lifecycle-tail-friction：pre-commit 环境规则、提交→finish-work 次序文档化、pre-push 阻塞修复（级联删测试断言+industry_type_id）、收尾全链路验证

### Git Commits

| Hash | Message |
|------|---------|
| `8f375c4` | chore(workflow): 明确提交与 finish-work 次序 + pre-commit 环境规则落地 |
| `33fd579` | fix(quality): 修复 pre-push 阻塞 - 级联删除测试断言与 industry_type_id 类型 |
| `094a3a4` | chore(task): archive 09-12-lifecycle-tail-verify |

### Status

[OK] **Completed**


## Session 10: 修复分析页面报错+角色权限清单修正+部署加固
<!-- trellis-session: v=2 fp=7764d308c608bed9 -->

**Date**: 2026-09-16
**Task**: 修复分析页面报错+角色权限清单修正+部署加固
**Branch**: `fix/health-prediction-bugs`

### Summary

1) 修复健康度分析与预测消费页面 500：get_inactive_customers 日期类型错误（date-datetime 相减 TypeError）+ forecast_unit_prices 表无迁移致远程缺表，补建迁移、注册模型、get_unit_prices 表缺失兜底，新增 6 项单元测试（b674bbf）。2) 按 ROLE_PERMISSION_CONFIG_PLAN.md 修正角色权限清单：analytics:forecast→forecast_edit、billing:export 接上控制点、删 7 孤儿权限（权限总数 49→42）、清理脚本追加 8 code（含历史残留 profiles:export）、permissionGroups 删冗余键、侧边栏补 4 入口、conftest 同步，并修复导出接口 response_file 传参 bug（648ba1c）。3) 部署加固：清理脚本增加代码引用校验（防误删在用权限，容器内无 frontend 自动降级），compose 新增 cleanup 一次性服务，deploy.sh 接入 migrate→seed→cleanup 链（d39e0ea）。

### Git Commits

| Hash | Message |
|------|---------|
| `b674bbf` | fix(analytics): 修复健康度分析与预测消费页面 500 报错 |
| `648ba1c` | fix(roles): 角色权限清单修正 - 消除 code 不一致与孤儿权限 |
| `d39e0ea` | chore(deploy): 弃用权限清理脚本接入部署流程并增加代码引用校验 |

### Status

[OK] **Completed**


## Session 11: 导入导出功能优化：结算页面补齐导入导出与权限码细粒度拆分
<!-- trellis-session: v=2 fp=a960171db6b0b824 -->

**Date**: 2026-09-16
**Task**: 导入导出功能优化：结算页面补齐导入导出与权限码细粒度拆分
**Branch**: `feature/import-export-optimization`

### Summary

检查客户管理导入导出链路并修复两处硬缺陷（模板中文说明行被当数据行、日期列写字符串导致 500）；为余额管理补导出、计费规则/包年套餐补导入导出、结算单管理补导入；权限码拆分 8 个细粒度码并完成存量等价迁移与旧码清理；新增集成测试 27 项；浏览器端到端验证五页面按钮/导出下载/模板下载及部分成功导入（成功1失败1，行号定位准确、列表刷新）；覆盖率 50.95% 达标
## Session 18: 同步日志执行信息优化与定时同步配置化
<!-- trellis-session: v=2 fp=8d717d52ed24607f -->

**Date**: 2026-09-18
**Task**: 同步日志执行信息优化与定时同步配置化
**Branch**: `feature/sync-execution-info`

### Summary

同步日志「错误信息」列改为「执行信息」三态（警告/正常/错误）+明细Drawer（含客户ID/名称）；定时任务合并为每日自动同步（原01:00订单+01:30费用），纳入同步日志页配置（开关/时间/模式，权限system:sync_schedule仅超管）；遗留/consumption/sync统一进任务链路。AC1-AC10全量实证通过（浏览器+接口）；发现并修复2个缺陷（迁移缺created_at/updated_at/deleted_at列、local_yesterday_utc_start().date()取UTC日期致同步前天而非昨天）。全量测试835 passed（28+3为既有失败）。

### Git Commits

| Hash | Message |
|------|---------|
| `043d2a5` | feat(billing): 结算页面补齐导入导出并细粒度拆分权限码 |
| `f5b3cdf` | docs(spec): 收录导入导出端点契约与前端组件规范 |

### Status

[OK] **Completed**


## Session 12: 运行期技术债修复：middleware logger / Blob 错误体 / 导入校验 / 无效补建
<!-- trellis-session: v=2 fp=a534966fa8fc325f -->

**Date**: 2026-09-16
**Task**: 运行期技术债修复：middleware logger / Blob 错误体 / 导入校验 / 无效补建
**Branch**: `feature/import-export-optimization`

### Summary

修复 5 项运行期缺陷：P1 middleware 误用 app.logger（共 5 处；request 中间件异常时返回 HTML 500 而非约定 JSON，真实异常被 AttributeError 掩盖）；P2 前端 axios 未解析 Blob 错误体（下载链路失败提示英文 Bad Request）；P3 计费规则导入缺 device_type/layer_type 行级校验（可写脏数据）；P4 docs/specs 旧权限码迁移至 billing:balance_import；P5 删除余额无效惰性补建（写入被回滚）并交付补偿脚本 backfill_balance_archives.sql。新增 3 个回归测试（中间件 JSON 500 / 导入字段校验 / 余额列表无写入）；相关集成测试 37 passed、unit+integration 690 passed 且覆盖率 51.47%；前端 type-check+lint 通过；浏览器实测五页面导入导出与模板下载。同步更新 spec：logging-guidelines（中间件禁用 app.logger，此为本次缺陷源头规范）、import-export（收录新增校验规则）、component-guidelines。另发现既有测试基础设施问题未在本次修复：同名测试文件跨目录冲突致 pytest 收集失败 2 例、根目录老测试引用已变更模型字段致 34 failed（使 make test-cov 失效）。

### Git Commits

| Hash | Message |
|------|---------|
| `76f71fc` | fix(runtime): 修复 middleware logger 误用、Blob 错误提示与导入校验 |

### Status

[OK] **Completed**


## Session 14: 测试基础设施修复：收集冲突、遗留测试过时与 3 处生产缺陷
<!-- trellis-session: v=2 fp=21d1c7bd65e22cf8 -->

**Date**: 2026-09-16
**Task**: 测试基础设施修复：收集冲突、遗留测试过时与 3 处生产缺陷
**Branch**: `feature/import-export-optimization`

### Summary

修复 pytest 全量收集冲突（--import-mode=importlib，恢复被同名遮蔽的 23 项）、tests/ 根目录遗留测试过时断言、.trellis 脚本产物缺尾换行导致的 pre-commit 反复阻断。定位过程中额外修复 3 处生产缺陷（customer_repo 的 cast 误用必抛 TypeError；sync_logs 返回体缺 task_id/operator_id/start_date/end_date/sync_mode；sync_task_service.get_progress 用 bytes 键查 decode_responses=True 的 Redis 导致进度恒为空）与 2 处测试隔离缺陷（JWT_SECRET 单例冲突致 e2e 401；mock_cache 未覆盖模块级 import 绑定致端点绕过 mock）。二分定位方法：tests/unit 根目录逐级收敛至 test_avatar_upload.py。最终 872 passed / 0 failed，覆盖率 57.61%，unit 447、integration 243。

### Git Commits

| Hash | Message |
|------|---------|
| `f94e54a` | fix(test): 修复全量测试收集冲突、遗留测试过时与 3 处生产缺陷 |

### Status

[OK] **Completed**


## Session 15: 结算单两任务验收与归档（09-02 / 09-03）
<!-- trellis-session: v=2 fp=5bb021c8faf5fc2c -->

**Date**: 2026-09-16
**Task**: 结算单两任务验收与归档（09-02 / 09-03）
**Branch**: `feature/import-export-optimization`

### Summary

逐条验收 09-02（7 AC）与 09-03（10 AC）共 17 项 AC，全部通过；期间发现并修复 3 处缺陷：detail-logs 端点因未预加载关系抛 MissingGreenlet 导致 500、生成结算单弹窗重开后客户输入框未清空、列表页与提交提示残留「折扣」文案；同步沉淀 2 条 spec 惯例（异步 ORM 关系序列化必须预加载、受控显示文本组件需 :key 重建）；两份 prd 的 AC 已回写并归档两个历史任务。

### Git Commits

| Hash | Message |
|------|---------|
| `8f82ba1` | fix(billing): 修复明细日志 500、弹窗客户清空与减免文案残留 |

### Status

[OK] **Completed**


## Session 16: 遗留项修复：清理任务误删业务凭证、tiers 契约冲突与文案统一
<!-- trellis-session: v=2 fp=a1efc468b7818758 -->

**Date**: 2026-09-17
**Task**: 遗留项修复：清理任务误删业务凭证、tiers 契约冲突与文案统一
**Branch**: `feature/import-export-optimization`

### Summary

定位并修复 09-16 验收暴露的四个遗留缺陷。主因：cleanup_temp_files 每日以存储根为 os.walk 起点且无排除规则，把 7 天前的业务文件当临时文件删除（DB 实测 5 条 completed 记录中 4 条文件缺失，不一致率 80%）；修复为物理收缩到 uploads/temp/ 子树并补软链接防御与启动期相对路径告警。次要：pricing_rules.tiers 契约冲突（导入写数组、结算读对象必 500）收敛为数组单一形态并建立前后端各一归一化 owner；min_quantity/threshold 键名残留清除；补 max>=min、price>=0 关系校验避免静默错值。后端 8 处用户可见折扣文案统一为减免（保留模板必填/可选前缀与列序）。前端三份 tiers 解析合并为单一实现。门禁：pytest 874 passed 覆盖率 58%、ruff check/format、pnpm type-check 全绿；浏览器实跑三处阶梯渲染正确。spec 更新 backend/file-storage.md（新增临时文件清理边界契约并修正事故根因归因）与 guides/cross-layer-thinking-guide.md（两处反面案例标注修复）。

### Git Commits

| Hash | Message |
|------|---------|
| `a619eda` | fix(billing): 修复清理任务误删业务凭证、tiers 契约冲突与文案不一致 |

### Status

[OK] **Completed**


## Session 17: 测试基础设施遗留项修复（TD-1/2/4/5 + R6）
<!-- trellis-session: v=2 fp=739135da0778c5f9 -->

**Date**: 2026-09-17
**Task**: 测试基础设施遗留项修复（TD-1/2/4/5 + R6）
**Branch**: `feature/import-export-optimization`

### Summary

修复 TD-1/2/4/5（TD-3 按用户要求排除）：42 项权限清单 4 处逐字副本收敛为 tests/_test_data.py 单一常量并加种子漂移守护；WEBHOOK_SECRET 收敛至 tests/conftest.py 一处 setdefault；移除 test_user 内 8 处 [DEBUG] stdout 探针；TTL 收敛为 _ttl_config + ttl_for() 单一入口（清 5 个零消费/谎值条目、拆 analytics_prediction_forecast 前缀、消除 analytics.py 9 处与 balances.py 1 处硬编码副本）。R6 删除 app/config.py 的 9 个零消费 cache_ttl_* 字段并清理 .env.example 与 cache-strategy.md 的误导性可配项文档。零行为变更。验证：876 passed（基线 874），覆盖率 57.65%；同会话 e2e+integration 246 passed。

### Git Commits

| Hash | Message |
|------|---------|
| `b60d3cd` | fix(test,cache): 收敛测试权限清单与 TTL 配置为单一真相 |
| `1d0d78c` | docs: 回写 TD-1/2/4/5 修复状态（提交 b60d3cd） |
| `0a5f5b0` | docs(spec): 沉淀 TTL 配置单一真相契约（_ttl_config + ttl_for） |
| `23a0a1d` | feat(sync): 新增执行明细与定时配置迁移（建表/operator_id可空/权限） |
| `7fcbce5` | feat(sync): 新增 SyncTaskLogDetail/SyncScheduleConfig 模型与 SyncDetail DTO |
| `ba889b8` | feat(sync): 订单同步与费用计算注入 detail_collector 埋点（警告/错误/成功聚合） |
| `f6df04f` | feat(sync): 任务服务支持明细收集落库/三态回退/计数聚合/operator可空 |
| `afdabbb` | feat(sync): 执行明细接口/定时配置接口(权限隔离)/遗留 consumption/sync 纳入任务链路 |
| `1fcedd1` | feat(sync): 定时任务合并为每日自动同步并支持动态配置注册（删除旧任务文件） |
| `dccd38e` | feat(sync): 同步日志页执行信息三态/明细Drawer/定时配置区（权限隔离） |
| `fc0c766` | test(sync): 新增明细落库/三态回退/接口权限测试并适配既有断言 |

### Status

[OK] **Completed**


## Session 19: 运营工作台页面功能修复（3 个显示问题）
<!-- trellis-session: v=2 fp=b5bb8d3dd491ab6c -->

**Date**: 2026-09-18
**Task**: 运营工作台页面功能修复（3 个显示问题）
**Branch**: `feature/dashboard-visual-fixes`

### Summary

修复运营工作台 3 个问题：1)「异常与待办」宽度——hero grid 子项 min-width:0 恢复 1.35fr/0.65fr（800/385px），根因 echarts canvas 固定宽撑破 fr 轨道；2)「经营趋势」图表空白——前端改按 tab 请求 /dashboard/trend（consumption 用 DailyConsumption 真实数据，payment 修 list.get 500，customer_count/health 补真实源），tab 切换数据源+空态文案；3)「今日优先跟进客户」表格空——后端 risk_customers 键不存在改为 get_risk_customers 真实查询（余额覆盖不足+流失风险）。AC1-AC8 全通过（浏览器实测+接口验证），全量测试 835 passed 与基线一致无新增回归。

### Git Commits

| Hash | Message |
|------|---------|
| `38d43e1` | feat(analytics): 新增消耗趋势/客户数趋势/风险客户服务方法（Dashboard 数据源） |
| `7c4b03b` | fix(analytics): 修复 dashboard/trend 各 metric 与 priority-customers 风险客户数据源 |
| `e82c325` | fix(dashboard): 经营趋势按 tab 切换数据源、hero 宽度修复、优先跟进表格空态 |

### Status

[OK] **Completed**


## Session 20: 修复PR #26 CI E2E失败：seed.py循环变量遮蔽导致admin权限不足
<!-- trellis-session: v=2 fp=a686c8f547e0dc29 -->

**Date**: 2026-09-19
**Task**: 修复PR #26 CI E2E失败：seed.py循环变量遮蔽导致admin权限不足
**Branch**: `feat/sync-task-log-page`

### Summary

PR #26（feat/sync-task-log-page）的 CI E2E Tests job 失败根因定位：backend/scripts/seed.py 中步骤2.6/2.7 的 for role in all_roles: 循环变量遮蔽了步骤2定义的「超级管理员」role 变量（Python 无块级作用域），循环结束后 role 指向 all_roles 最后一个角色（销售经理），步骤3 admin.roles.append(role) 将 admin 错误绑定到销售经理角色（8权限，缺 customers:create），导致 CI 全新库上 POST /api/v1/customers 403 权限不足。修复：超级管理员角色改用独立变量 super_admin_role，迁移/清理循环改用 iter_role。全新库 ci_repro 完整模拟 CI 流程验证：修复前 admin 仅销售经理（8权限），修复后正确绑定超级管理员（49权限）。单元测试 test_sync_task_details + test_test_data_consistency 通过。CI 重跑后 7/7 job 全绿（含 E2E Tests 与 PR Quality Gate）。经验沉淀至 .trellis/spec/backend/quality-guidelines.md（陷阱：脚本中循环变量遮蔽外层主对象变量）并 learn 记录。

### Git Commits

| Hash | Message |
|------|---------|
| `1d91e59` | fix(seed): 修复超级管理员角色被循环变量遮蔽导致admin权限不足 |
| `c1236c3` | docs(spec): 沉淀seed.py循环变量遮蔽导致admin权限不足的排查经验 |

### Status

[OK] **Completed**


## Session 21: 合并 PR #26：同步任务日志页面功能优化落地 main
<!-- trellis-session: v=2 fp=03a9f76fa34fbc7d -->

**Date**: 2026-09-19
**Task**: 合并 PR #26：同步任务日志页面功能优化落地 main
**Branch**: `main`

### Summary

PR #26（feat/sync-task-log-page → main，同步任务日志页面功能优化：筛选/搜索/字段展示/小计/布局）已合并，merge commit bb9ff15。合并前 CI 7/7 job 全绿（含 E2E Tests 与 PR Quality Gate）；合并方式为 merge commit，与仓库惯例一致。此前轮次已修复该 PR 的 CI E2E 失败（根因：backend/scripts/seed.py 步骤2.6/2.7 的 for role in all_roles: 循环变量遮蔽步骤2的超级管理员 role 变量，导致 admin 被错误绑定销售经理角色、缺 customers:create 权限，CI 全新库上 POST /api/v1/customers 403；修复为 super_admin_role/iter_role 独立变量，commit 1d91e59；经验沉淀 spec c1236c3 与 learn）。本地已切回 main 并同步远端。

### Git Commits

| Hash | Message |
|------|---------|
| `bb9ff15` | Merge pull request #26 from sacrtap/feat/sync-task-log-page |

### Status

[OK] **Completed**


## Session 22: 开放平台 VitePress 文档站搭建与 PR #27 合并
<!-- trellis-session: v=2 fp=b126cd4f203869ca -->

**Date**: 2026-09-20
**Task**: 开放平台 VitePress 文档站搭建与 PR #27 合并
**Branch**: `api-docs`

### Summary

基于 VitePress 搭建开放平台文档站（openapi-docs/），替换前端 SPA 手写 OpenApiGuide.vue；认证围绕 API-Key 管理；nginx 集成 /openapi/ 静态托管；修复 PR checks 集成测试超时（paths-filter + timeout 60）与 acceptance record 上传（if: always()）；沉淀 spec 经验指南

### Git Commits

| Hash | Message |
|------|---------|
| `0b22c51` | Merge pull request #27 from sacrtap/api-docs |

### Status

[OK] **Completed**


## Session 23: 健康度评估排除规则优化
<!-- trellis-session: v=2 fp=28029e9f851259fb -->

**Date**: 2026-09-20
**Task**: 健康度评估排除规则优化
**Branch**: `customer-module-optimization`

### Summary

健康度评分排除三类客户（不结算/客户测试账号/内部账号）：后端 get_customer_health_score 命中排除返回 score=null+not_applicable，客户不存在兜底 ValueError；顺带修复既有 bug（select(PricingRule) Row 键为实体名致 pricing_result.tiers 恒 KeyError → .scalars().first()）。前端 CustomerProfileTab 对 score==null 展示「不参与评估」，CustomerHealthScore 类型允许 null。单测 11/11、集成 26/26、ruff、vue-tsc 通过；API+浏览器实测三场景正确；AC5 分析页接口正常。spec 沉淀 select(实体) 必须 .scalars() 与 Python 布尔恒等判断。

### Git Commits

| Hash | Message |
|------|---------|
| `694abd5` | feat(analytics): 健康度评分排除不结算、客户测试账号、内部账号 |
| `92ec9d1` | docs(spec): 沉淀 select(实体) 必须 .scalars() 与 Python 侧布尔恒等判断 |

### Status

[OK] **Completed**


## Session 24: 编辑弹窗 loading 居中修复
<!-- trellis-session: v=2 fp=0058691b695e8a9e -->

**Date**: 2026-09-20
**Task**: 编辑弹窗 loading 居中修复
**Branch**: `customer-module-optimization`

### Summary

EditCustomerDialog.vue 加载态 loading 图标未居中修复：a-spin 根元素 loading 时容器塌陷（表单 v-show 隐藏致宽高为 0），Arco mask-icon 的 top:50%/left:50% 参照为 0 → 图标偏上偏左。修复：加 edit-dialog-spin class，AND 组合选择器 .edit-dialog-spin.arco-spin-loading 设置 display:block; width:100%; height:100%（height:100% 对齐 modal body content-box 552px，避免 min-height 叠加 padding 溢出）；加载完成 class 移除样式失效无残留。前端 vue-tsc、浏览器三断点（720px/90vw/95vw）实测 dy=0 垂直居中、图标中心=内容区中心水平居中、无布局抖动。trellis-check 审查通过。spec 沉淀 a-spin 加载态居中陷阱（AND 组合选择器 vs :deep 后代、height:100% vs min-height、XHR 拦截验证法）。

### Git Commits

| Hash | Message |
|------|---------|
| `fabf9a9` | fix(customers): 编辑弹窗加载态 loading 图标居中 |
| `706c830` | docs(spec): 沉淀 a-spin 加载态居中陷阱与验证方法 |

### Status

[OK] **Completed**

## Session 25: 批量编辑弹框新增行业与 ERP 编辑项
<!-- trellis-session: v=2 -->

**Date**: 2026-09-21
**Task**: 09-21-batch-edit-industry（客户列表批量编辑增加行业与ERP编辑项）
**Branch**: `customer-batch-edit-optimization`

### Summary

客户列表批量编辑弹框新增「行业类型」「ERP 系统」两个编辑项（checkbox + select，allow-clear 清空置 null）。后端 batch_update_customers 白名单早已支持 industry_type_id/erp_system，纯前端改动 2 文件：
- CustomerBatchEditModal.vue：props 新增 industryTypes/erpSystems（Index.vue useCustomerList 已加载字典，组件内兜底自载）；batchForm/batchFieldsSelected/fieldNames/resetForm 同步扩展；template 新增 2 个编辑项
- Index.vue：传入 :industry-types / :erp-systems

决策：仅纳入行业 + ERP；首次回款时间/接入时间/备注/名称/公司ID/邮箱不纳入（日期批量覆盖场景少、备注误覆盖风险、唯一字段不宜批量）。

验证：vue-tsc 通过、eslint 通过、后端 test_batch_update.py 8 passed；浏览器实测端到端——勾选 3 客户→批量编辑→勾选行业/ERP→选「房产经纪」+「自研」→预览显示 2 字段→提交成功「共修改 3 个客户」→DB 核验 3 客户 industry_type_id=2（房产经纪）/erp_system=self，审计日志 batch_update 完整记录。

补充：本机 /usr/local/bin/node(npm) llhttp 动态库损坏，vite 需用 nvm node 启动；hub start 需直接启动 node_modules/.bin/vite，经 npm wrapper 会失败。

### Status

[OK] **Completed**

## Session 26: 批量编辑行业/ERP 功能 code review 与修复
<!-- trellis-session: v=2 -->

**Date**: 2026-09-21
**Task**: 09-21-batch-edit-industry（ocr 审查与修复）

### Summary

对 commit c258d8a（批量编辑弹框新增行业/ERP 编辑项）执行 open-code-review v1.12.7 审查（bifrost/deepseek-v4-pro，4m47s，3 次 429 重试），产出 1 高 2 中，全部属实并修复：
1. [high] 勾选无值提交 → 批量清空 + allow-clear 清除值 JSON 丢失：previewRows 空值显性显示「清空」+ confirmBatchSubmit 将 undefined/'' 归一为 null
2. [medium] 字典兜底 `if (!props.xxx)` 对空数组恒 false：改 `?.length`，computed 非空才用 props
3. [medium] resetForm 无调用方：新增 watch visible → resetForm

实测额外发现：Arco allow-clear 清除后值为 `''` 而非 undefined，初版归一仅处理 undefined，拦截到 `{"industry_type_id":""}` 错误 payload；扩展为 `value === undefined || value === ''` 后 payload 正确为 null，后端成功清空。

验证：vue-tsc/eslint 通过、端到端浏览器实测 4 场景全部通过（含清空链路 DB 核验 + 审计）。报告保存 docs/code-review/2026-09-21-batch-edit-industry-review.md。

### Status

[OK] **Completed**


## Session 27: 批量编辑弹框新增行业与ERP编辑项（含 code review 修复）
<!-- trellis-session: v=2 fp=81758757c188821e -->

**Date**: 2026-09-21
**Task**: 批量编辑弹框新增行业与ERP编辑项（含 code review 修复）
**Branch**: `customer-batch-edit-optimization`

### Summary

客户列表批量编辑弹框新增行业类型(industry_type_id, CustomerProfile)与ERP系统(erp_system)编辑项, 后端白名单已支持零改动。open-code-review 审出 1 高 2 中全部修复: 空值提交归一 null+预览显性清空、字典兜底 ?.length、watch visible 重置表单。vue-tsc/eslint/pre-commit/后端回归 8 passed, 浏览器端到端 4 场景通过, 报告保存 docs/code-review/。PR #29 已创建。

### Git Commits

| Hash | Message |
|------|---------|
| `c258d8a` | feat(customers): 批量编辑弹框新增行业类型与ERP系统编辑项 |
| `30c86f7` | chore(trellis): 批量编辑新增行业与ERP编辑项任务文档 |
| `0b6cf4d` | fix(customers): 修复批量编辑空值提交与表单残留问题 |
| `f1b5579` | docs(code-review): 批量编辑行业与ERP功能审查报告 |

### Status

[OK] **Completed**


## Session 28: 余额管理页按结算类型拆分与筛选优化 + ocr 代码审查修复
<!-- trellis-session: v=2 fp=4b97a919e3591f91 -->

**Date**: 2026-09-23
**Task**: 余额管理页按结算类型拆分与筛选优化 + ocr 代码审查修复
**Branch**: `main`

### Summary

余额管理页两轮优化：①KPI 按结算类型拆分（预付费/后付费+应收款，未设置结算类型归预付费，口径统计与列表共用 settlement_group），移除零余额卡片，余额不足/即将耗尽仅统计预付费，balance-stats 响应字段重构；②筛选区对齐客户管理页（首行+更多折叠：是否结算/是否重点/是否房产/标签，后端新增 is_settlement_enabled），默认行业改全部修复默认空视图，客户ID 列对齐取值，操作列 sticky、零余额中性、负余额欠费标签，移除未实现批量操作，更新单测/集成测试/视觉基线。open-code-review 审查 3 项问题（经理下拉 real_name、余额不足 KPI 联动口径、加载行 colspan）全部修复并实测，报告存 docs/code-review。

### Git Commits

| Hash | Message |
|------|---------|
| `af2b15f` | feat(billing): 余额管理页按结算类型拆分与筛选优化 |
| `6f90af7` | docs(code-review): 余额管理页优化代码审查报告 |

### Status

[OK] **Completed**


## Session 29: 计费规则编辑「参数格式错误」修复（UTC 存储 ↔ CST 日期串契约）
<!-- trellis-session: v=2 fp=13a0e1f27c04b0aa -->

**Date**: 2026-09-28
**Task**: 计费规则页面点击条目进入编辑页，修改「单价」后确定，提示「参数格式错误」
**Branch**: `main`

### Summary

根因是**跨层日期契约断裂**：`GET /billing/pricing-rules` 列表端点用
`effective_date.isoformat()` 输出 UTC ISO 时刻（如 `"2026-03-31T16:00:00+00:00"`），
编辑弹窗把该值回填进 `a-date-picker` 并原样提交；`check-conflict` / PUT 用
`date.fromisoformat()` 解析（只接受 `"YYYY-MM-DD"`）→ 冲突检查报 400
「参数格式错误」，绕过冲突检查直接 PUT 则 500。创建正常（日期由用户新选，格式天然正确）。

修复：列表端点改用 `utc_to_cst_date_str` 输出 CST 日期串（与导出路径
`_build_pricing_rules_excel` 早已采用的约定一致），新增回归测试
`test_pricing_rule_list_dates_round_trip_to_edit` 覆盖「创建 → 列表回填 →
冲突检查 → PUT → DB 往返闭合」全链路；教训沉淀到
`.trellis/spec/guides/cross-layer-thinking-guide.md`（Time Field Cross-Layer Contract 小节）。

### Verification

- 修复前 API 层复现：列表返回 ISO 时刻 → check-conflict 400 `参数格式错误`、PUT 500（临时复现测试，已删）
- 修复后：pricing 相关集成测试 19 passed（含新增回归测试）；ruff lint + format 通过
- 浏览器实测（dev server + 真实 DB）：编辑弹窗日期选择器正确显示 `2026-01-01`，
  修改单价 11.50 → PUT body 含 `unit_price: 11.5`、`effective_date: "2026-01-01"` → 落库 11.50 → 已回滚测试数据；全程无「参数格式错误」

### Git Commits

| Hash | Message |
|------|---------|
| （待提交） | fix(billing): 计费规则列表日期按 CST 输出，修复编辑回填「参数格式错误」 |

### Status

[OK] **Completed**


## Session 30: 修复客户导入大量报错 + 导入导出字段对称扩散排查
<!-- trellis-session: v=2 fp=d3b4156f8e72a5cd -->

**Date**: 2026-09-29
**Task**: 修复客户导入大量报错 + 导入导出字段对称扩散排查
**Branch**: `fix/customer-import-bug`

### Summary

客户管理页导入客户功能修复：根因=行业表被污染（项目_编辑_编辑_编辑_编辑）导致 1242 行行业名失配 + 导入模板缺 auto_initiate_settlement 列（22 vs 23）+ 服务层静默丢 scale_level/auto_initiate_settlement + settlement_type 中文不转英文 + convert_settlement_type_to_storage 方向写反 + 前端 @saved/@imported 事件名不匹配。修复后 dry-run 1363 行→1238 成功（121 去重+4 bding 报错，0 行业错误）。扩散排查四端点：余额/结算单为操作型导入（模板==解析），pricing/package 为实体型（导出⊇模板可回灌），补 package 回灌契约测试；convert_*_to_storage 三态契约（中文→英文/英文透传/未知→None）修复 price_policy/settlement_cycle 透传缺陷 + 52 个方向性单测；行业主数据补引用保护（被客户引用禁止删除）与改名/删除审计留痕。验证 225 测试全绿。spec 沉淀：import-export.md 四端点对称核验表 + cross-layer 操作型/实体型回灌判定。

### Git Commits

| Hash | Message |
|------|---------|
| `9e64732` | fix(customers): 修复导入客户大量报错与导入字段缺失 |
| `20e2e7d` | fix(billing): 扩散排查导入端点字段对称与枚举转换方向 |

### Status

[OK] **Completed**


## Session 31: 行业类型 ID 管理修复 + 客户导入导出运营/销售经理字段与预检查
<!-- trellis-session: v=2 fp=efb57d99c123dfae -->

**Date**: 2026-09-29
**Task**: 行业类型 ID 管理修复 + 客户导入导出运营/销售经理字段与预检查
**Branch**: `fix/customer-import-bug`

### Summary

行业类型修复（dd2822c）：①无法新增同名行业「项目」——根因 name 唯一索引被软删记录占用、get_by_name 只查未删除导致 INSERT 撞唯一约束 500；修复 create 查同名含软删、仅剩软删同名时恢复原记录（保留 id 与 849 客户引用）。②新增/编辑允许设定或修改 ID——body 可选 id（正整数）；占用（含软删）→409；被客户画像引用的行业禁改 id（外键悬空保护）；显式 id 越过自增序列时 setval 同步；审计记录 before.id/after.id。前端表单加「ID（可选）」输入框。客户导入导出优化（a7df598）：①模板/导入/导出三处对称 23→25 列，新增 manager/sales_manager（运营/销售经理）；导入中文姓名→user_id（real_name 优先、username 兜底，仅匹配启用用户），不存在/停用→行级错误并整行剔除（与 industry 同语义）；导出 user_id→中文姓名批量映射，与导入互逆可回灌；补 batch_create_customers 遗漏的 sales_manager_id 落库。②导入预检查二次确认：POST /customers/import?dry_run=true 完整行级校验不落库，返回可入库数+错误含行号（errors[:50]）；服务层 batch_create_customers(dry_run=True) 复用同一校验路径；前端 CustomerImportModal 两步流程（上传→预检查→确认导入），更换文件须重新预检。验证：全量 171 测试绿 + ruff/eslint/prettier/vue-tsc 通过；spec 沉淀 import-export.md（25 列契约+dry_run 契约+经理映射规则）。

### Git Commits

| Hash | Message |
|------|---------|
| `dd2822c` | fix(industry-types): 修复无法新增同名软删行业 + 支持设定/修改 ID |
| `a7df598` | feat(customers): 导入导出增加运营/销售经理字段 + 导入预检查二次确认 |

### Status

[OK] **Completed**


## Session 32: OCR 审查分支 fix/customer-import-bug + 修复 13 条发现
<!-- trellis-session: v=2 fp=8c2f5a1b7e94d30c -->

**Date**: 2026-09-30
**Task**: open-code-review 审查 main..HEAD（10 代码文件）+ 修复全部发现 + 报告存 docs/code-review/
**Branch**: `fix/customer-import-bug`

### Summary

OCR（v1.12.10，bifrost 网关）审查分支全部 10 个代码文件：首轮全量 2 次因网关 524/530/502/503 全组失败 → 改分组小批量并行 + resume 补审后 10/10 覆盖，去重 13 条发现（high 2 / medium 4 / low 7）全部修复：

- **high-1 重名经理静默错绑**（customers.py 导入）：`User.real_name` 无唯一约束，重名用户按姓名静默绑定任意同名人且无提示（manager_id 驱动可见性）；改 `dict[str, list[int]]` 收集同名全部候选，重名行级报错「改用用户名填写」。
- **high-2 update 名称唯一校验漏软删**（industry_type_service.py）：update 只查未删除，改名撞软删同名唯一索引 → IntegrityError 500；改 `get_any_by_name` 全量匹配 → 409，与 create 一致。
- **medium ×2 重复审计**（industry_type_routes.py PUT/DELETE）：全局审计中间件已自动记录 industry-types，路由手动审计导致每次操作两条日志（且手动 before 缺改名前的 name/sort_order）；删除手动审计块。连带：`test_update_writes_audit_log` 按中间件真实命名修正断言（module='industry-types'、record_type='industrytype'）。
- **medium ×2 导入弹窗**（CustomerImportModal.vue）：预检结果 errors 无空值兜底（缺字段模板 TypeError 白屏）→ 归一化 + 可选链；预检查失败未清旧结果（过期数据可确认导入）→ catch 清 previewResult。
- **low ×7**：docstring dry_run 移到 Query 段、dry_run 字段契约注释、恢复软删文案误导、new_id==id 冗余写库、success_count===0 未禁用、handleImportSubmit 死代码返回、空白枚举单元格误判无效值（settlement_type 走 prepaid / price_policy / settlement_cycle 跳过转换）。

回归测试 +3：重名经理行级报错、update 撞软删同名 409、空白枚举按未填处理。验证：后端 318 passed（基线 315+3）、ruff lint/format 通过、vue-tsc 通过、前端 100 单测通过。报告：`docs/code-review/2026-09-30-customer-import-export-review.md`。经验沉淀：`.trellis/spec/guides/code-review-guide.md`（网关不稳定下分组并行 + resume 补审策略）；import-export.md 补 manager 重名规则 / 空白枚举 / update 软删同名 / 中间件审计命名。

### Git Commits

| Hash | Message |
|------|---------|
| （待提交） | fix(customers): 导入经理重名行级报错 + 空白枚举按未填处理（OCR 审查修复） |
| （待提交） | fix(industry-types): update 名称唯一校验含软删 + 移除重复手动审计（OCR 审查修复） |
| （待提交） | test(customers): OCR 审查回归测试（重名经理/空白枚举） |
| （待提交） | docs: OCR 审查报告 + spec 沉淀（code-review-guide、import-export 契约） |

### Status

[OK] **Completed**


## Session 33: 开放平台全量客户余额接口开发与验证
<!-- trellis-session: v=2 fp=db11862f24caea1f -->

**Date**: 2026-10-10
**Task**: 开放平台全量客户余额接口开发与验证
**Branch**: `feat/openapi-all-balances`

### Summary

新增开放平台接口 GET /api/v1/balances（全量客户余额，与 ERP 渠道域平级），扩展认证中间件多前缀，抽取公共查询逻辑，补齐 100% 覆盖率（单元+集成互补，规避 asgi_client 下 coverage await 盲区），补充 VitePress 开放平台文档。实测验证：全量接口 1320 条 ~24ms、渠道接口与数据库口径逐条一致、qiaofang 渠道 4 客户余额正确；修复 openapi-docs dev 端口 5173→5174 冲突。

### Git Commits

| Hash | Message |
|------|---------|
| `37f613e` | feat: 开放平台新增全量客户余额接口 GET /api/v1/balances |
| `1f915eb` | fix(docs): openapi 文档站 dev 端口 5173 → 5174，避免与前端 Vite 默认端口冲突 |

### Status

[OK] **Completed**


## Session 34: Full E2E Suite 定时任务失败修复（workers 空值 + E2E 测试适配）
<!-- trellis-session: v=2 fp=49f92db421d8974f -->

**Date**: 2026-10-13
**Task**: Full E2E Suite 定时任务失败修复（workers 空值 + E2E 测试适配）
**Branch**: `fix/e2e-schedule-inputs`

### Summary

根因：schedule 事件无 workflow_dispatch 的 inputs 上下文，--workers= 空值致 Playwright 启动即败（近 4 次定时任务 2-3 分钟内全灭）。修复 e2e-full.yml（inputs.workers||'3' 回退 + shell 变量单一来源 + skip_visual 回退）。全量验证暴露 3 处 E2E 失配并修复：两步导入 UI 改版（balance 4 用例）、导入按钮宽泛选择器（strict violation）、dd2822c 新增 ID 输入框致 input.first() 失配（industry H03/H04）。最终全量 256 passed / 0 failed。spec 沉淀：GitHub Actions 事件契约 + E2E 选择器规范。

### Git Commits

| Hash | Message |
|------|---------|
| `89e24d6` | fix(ci): Full E2E 定时触发时 workers 输入为空导致测试无法启动 |
| `f3ba2fe` | test(e2e): 适配两步导入 UI 改版 |
| `48704d4` | test(e2e): 修复余额导入关闭按钮与行业类型名称框选择器 |
| `49d0762` | test(e2e): 关闭按钮限定可见 modal 并补 import；spec 沉淀 E2E 选择器规范 |

### Status

[OK] **Completed**


## Session 35: 开放平台余额白名单（静态余额优先）
<!-- trellis-session: v=2 fp=e5b6e0274a915791 -->

**Date**: 2026-10-13
**Task**: 开放平台余额白名单（静态余额优先）
**Branch**: `feat/balance-whitelist`

### Summary

实施开放平台余额白名单：系统管理新增「余额白名单」页面（ERP 批量导入 dry_run 预检两步确认、单独添加默认 1000、编辑余额、移出软删、重复导入幂等/软删恢复）；开放平台 GET /api/v1/balances 白名单客户优先返回静态余额、/api/v1/erp/balances 不变。验证：白名单相关 29 测试、单元门禁 568 passed/34.08%、合并全量 893 passed/53.72%、ruff/pyright、前端 type-check/eslint/build、迁移可逆性（独立临时库）、E2E 浏览器全流程 + API-Key 接口对照（1264 客户逐条一致、48 白名单静态余额覆盖）。另：openapi 文档移除「数据来源」说明行并 docs:build 验证。期间修复前端 axios 解包层级 bug（res.data.data→res.data，类型迁至 types/index.ts）与 openapi 单元测试 5 列签名。

### Git Commits

| Hash | Message |
|------|---------|
| `5a0e4c0` | feat: 开放平台余额白名单（静态余额优先） |
| `d16dd30` | docs: 移除 openapi 文档接口信息表中的「数据来源」说明 |

### Status

[OK] **Completed**


## Session 36: 余额管理页第二排筛选项对齐客户管理页
<!-- trellis-session: v=2 fp=bc449420f38f801a -->

**Date**: 2026-10-13
**Task**: 余额管理页第二排筛选项对齐客户管理页
**Branch**: `feat/balance-filter-alignment`

### Summary

余额管理页第二排（更多）筛选项对齐客户管理页并去掉「标签」，新增 自动发起结算/是否停用/ERP系统/合作状态 四项，贯通列表、KPI 统计与导出。

### Main Changes

- 新增分支 feat/balance-filter-alignment；创建 Trellis 任务 10-13-balance-filter-alignment（prd/design/implement + jsonl）
- 后端 balances.py：_parse_balance_filters 解析四个新参数（布尔非法值 400）；_query_balance_rows_raw 列表/count 与 get_balance_stats 同步应用；新增 _bool_filter_condition 统一历史 NULL 兼容语义
- 前端：BalanceQueryParams/getBalanceStats 扩展；useBalance 新增字段与 ERP/合作状态加载、移除标签；BalanceFilters 第二排对齐（去标签、不重复结算方式）；Balance.vue 透传
- spec：更新 .trellis/spec/backend/billing-balance-stats.md 筛选契约、错误矩阵与测试清单

### Git Commits

| Hash | Message |
|------|---------|
| `060d970` | feat(billing): 余额管理页第二排筛选项对齐客户管理页 |

### Testing

- [OK] 前端 pnpm type-check 通过；vitest 全量 104 passed（含 useBalance 33）
- [OK] 后端 pytest：新增 3 用例（erp_system/cooperation_status、auto_initiate/is_disabled NULL 兼容）3 passed；balance_stats 6 passed；filter 组合用例通过
- [OK] ruff check/format、prettier、eslint 全部通过；pre-commit 钩子通过

### Status

[OK] **Completed**


## Session 37: 余额燃尽列 tooltip 改用 Arco 组件并修复无消耗进度条对比度（PR #45）
<!-- trellis-session: v=2 fp=9baeef6713709a98 -->

**Date**: 2026-10-14
**Task**: 余额燃尽列 tooltip 改用 Arco 组件并修复无消耗进度条对比度（PR #45）
**Branch**: `main`

### Summary

优化余额管理页「余额燃尽」列显示效果：1) Hover tooltip 由原生 title 改为 Arco a-tooltip，支持 \n 多行明细（主题补 white-space:pre-line + font-size:12px），teleport 到 body 不受表格 overflow 裁剪，与客户管理页「30天消耗」列深色气泡效果一致；2) 无消耗状态满格灰条 #cbd5e1 → #94a3b8，修复真实数据（days_remaining 全为 null）下与轨道色对比度不足导致进度条几乎不可见的问题。验证：vitest 105 passed、vue-tsc 通过、prettier/eslint 通过、vite build 成功、Playwright 实测 tooltip 5 行完整不裁剪 + 8 种燃尽状态对比清晰。PR #45 已合并（f0aba2a），本地 main 已同步。

### Git Commits

| Hash | Message |
|------|---------|
| `fcc0db7` | fix(balance-table): 余额燃尽列 tooltip 改用 Arco 组件并修复无消耗进度条对比度 |

### Status

[OK] **Completed**

### Next Steps

- 无


## Session 38: 客户管理页面优化（消费等级金额区间 / 删除客户级联补全 / 字段顺序）
<!-- trellis-session: v=2 fp=7cde9d40633a9fc5 -->

**Date**: 2026-10-14
**Task**: 客户管理页面优化（消费等级金额区间 / 删除客户级联补全 / 字段顺序）
**Branch**: `customer-management-page-optimization`

### Summary

三子任务完成：1) 编辑页消费等级选项参考规模等级方案显示金额区间（C1（100万以上）~C6（6万以下）），选值不变；2) 客户列表操作列新增删除按钮（customers:delete 权限门控），后端 delete_customer 级联软删除补全 BalanceWhitelist/DailyOrder/CustomerTag/ProfileTag，新增 9 表级联集成测试；3) 编辑页字段顺序调整（消费等级→合作状态下方，首次回款/接入时间→运营经理下方）。验证：前端 type-check+lint、后端 ruff+pyright、customers 集成测试 63 通过、浏览器冒烟验证删除确认弹窗与字段顺序。spec 沉淀级联软删除经验。

### Git Commits

| Hash | Message |
|------|---------|
| `1801e3a` | feat(customer-edit): 编辑页消费等级显示金额区间并调整字段顺序 |
| `f99912e` | feat(customer-delete): 列表操作列删除按钮 + 删除级联软删除补全 |
| `b5858b0` | docs(spec): 沉淀级联软删除经验（外键 CASCADE 不触发于软删除） |

### Status

[OK] **Completed**


## Session 39: 包年套餐余额显示优化（共享模块抽取 / 客户管理页跨页对齐 / 开放平台余额口径 / 拆分提交）
<!-- trellis-session: v=2 fp=0eec2ff58add48a4 -->

**Date**: 2026-10-14
**Task**: 包年套餐余额显示优化（共享模块抽取 / 客户管理页跨页对齐 / 开放平台余额口径 / 拆分提交）
**Branch**: `optimize/annual-plan-balance-display`

### Summary

实现并交付「包年套餐余额显示优化」全量需求，分两个阶段：(1) 核心口径落地——余额管理页改 Customer 驱动 + package_remaining CTE（窗口函数取每客户最新生效规则），输出包年 9 字段，燃尽列改「剩余 N 天到期」，余额范围筛选/排序/KPI/Excel 导出全部按套餐剩余额度参与，过期包年归 0 并标「套餐已过期」；修复 360 摘要接口既有 500 与余额预测返回 ORM 对象的 bug。(2) 跨页口径对齐与拆分提交——抽出共享模块 app/services/package_balance.py（build_package_remaining_cte / batch_query_package_info / resolve_effective_balance），余额管理页、客户管理页（列表/详情/预览/预测/360 摘要）、开放平台余额接口（/api/v1/balances、/api/v1/erp/balances，优先级：白名单 > 包年剩余额度 > 计算余额）统一复用，消除多份重复口径；余额页「已消耗」列包年客户改为套餐内累计消耗（实时含未结算），与余额列同口径、排序与导出同步。按要求把 18 个改动文件 + 4 个新增路径按逻辑关注点拆成 5 个提交，并在接受复核建议后追加 1 个 refactor 提交（_customer_effective_balance 改为调用 shared resolve_effective_balance）。验证：后端 pytest 相关 6 文件 48 passed（单元 23 / 集成 14+11）；前端 vitest 19 passed（BalanceTable 15 + CustomerBalanceTab 4）；vue-tsc --noEmit 通过；ruff check/format、prettier、eslint 通过；pyright 0 errors。spec 沉淀三个场景（共享模块与已消耗实时口径 / 客户管理页余额口径对齐 / 开放平台余额接口口径）。

### Git Commits

| Hash | Message |
|------|---------|
| `545b4bf` | feat(billing-balance): 包年客户余额显示套餐剩余额度/次数，燃尽改到期天数 |
| `cc8ae0b` | test(billing-balance): 包年余额单元与集成测试 |
| `ec2fba3` | docs(spec): 沉淀包年余额口径契约与 PG JSON 列聚合陷阱 |
| `d3d1129` | docs(specs): 包年套餐余额显示优化方案移入 docs/specs |
| `22ed060` | feat(billing-balance): 抽取包年口径共享模块并统一「已消耗」实时口径 |
| `5330009` | feat(customers): 客户管理页余额展示对齐包年口径 |
| `c8e7cf5` | fix(openapi): 开放平台余额接口按包年口径返回套餐剩余额度 |
| `92f90c3` | docs(spec): 沉淀包年余额跨页口径契约(共享模块/客户管理页/开放平台) |
| `862909b` | chore(task): 登记 10-14-annual-plan-balance-display 任务产物 |
| `ab681ae` | refactor(customers): 有效余额改为复用共享模块 resolve_effective_balance |

### Status

[OK] **Completed**

### Next Steps

- 分支 optimize/annual-plan-balance-display 尚未 push，也未开 PR；如需交付请 push 并创建 PR 到 main。


## Session 40: 结算单列表新增行业/ERP筛选 + 修复批量生成预览默认为空
<!-- trellis-session: v=2 fp=5e52b213bb77a14c -->

**Date**: 2026-10-21
**Task**: 结算单列表新增行业/ERP筛选 + 修复批量生成预览默认为空
**Branch**: `main`

### Summary

实现结算单管理页筛选栏新增「行业类型」「ERP系统」两个单选下拉：后端 get_invoices 新增 industry_type/erp_system 参数，行业按 IndustryType.name 匹配（outerjoin CustomerProfile/IndustryType，镜像 customers.py 范式）、ERP 按 Customer.erp_system 精确匹配，join/where 置于 count_stmt 之前保证计数与数据查询同口径；前端 InvoiceFilters 加两下拉 + 字典加载（复用 getIndustryTypes/getErpSystemsList 防御式解包），选项 value 分别取行业 name 与 ERP value 与后端对齐；新增集成测试 test_get_invoices_filter_industry_type_and_erp_system。随后排查并修复「按计费类型」生成预览默认为空：根因是 batchForm.is_real_estate 硬编码默认 true 而后端按 Customer.is_real_estate IS true 精确过滤，存量 1274 个客户全为 false/NULL 致匹配恒为 0（实测旧默认 0 条 → 新默认 104 条）；改为默认 null 不过滤 + 「是否房产客户」三态下拉（全部/是/否，computed 映射范式同 BalanceFilters）+ handleModeChange 改 async 等字典加载完再预览并用 loadingIndustryOptions 抑制并发。跨层契约已沉淀至 .trellis/spec/backend/billing-balance-stats.md。验证：billing 集成 59 passed、后端 ruff/pyright 0 error、前端 type-check + 116/116 单测、真实库匹配数对比证实。PR #54 squash 合并入 main（0b46e45），CI 10 项 SUCCESS。

### Git Commits

| Hash | Message |
|------|---------|
| `56c005b` | feat(billing): 结算单列表新增「行业类型」「ERP系统」筛选 |
| `1252843` | fix(billing): 修复生成结算单「按计费类型」预览默认为空 |

### Status

[OK] **Completed**


## Session 41: 客户代扣结算功能（结算账户）开发与四项修复
<!-- trellis-session: v=2 fp=b8772c55428c9f34 -->

**Date**: 2026-10-21
**Task**: 客户代扣结算功能（结算账户）开发与四项修复
**Branch**: `main`

### Summary

在 feat/customer-withholding-settlement 分支完成客户代扣结算功能（结算账户）A-G 全阶段：Customer.settlement_account_id 自引用 FK + Invoice 快照列（迁移 y4z5a6b7c8d9 三态验证）、客户配置校验、结算单生成快照、扣款走结算账户（_execute_deduction/complete_invoice）、PUT /invoices/<id>/settlement-account 路由与状态锁定、消耗记录双方可见（OR + EXISTS scope）。端到端 API 七项全过，新增 28 项测试全绿。另修复四个问题：(1) vite dev proxy ETIMEDOUT——Node 18+ verbatim DNS 优先 localhost→::1 而后端仅监听 IPv4，target 改 127.0.0.1；(2) 既有失败 test_balances_list_excludes_customer_without_archive——无余额档案客户默认不可见（例外包年 price_policy=yearly），base_stmt 与 count_stmt 共享过滤条件修 total/list 漂移；(3) 清空运营/销售经理保存不生效——null 被 || undefined 擦除致 JSON 丢键，改为直接传 null；(4) 结算确认失败无提示——useInvoice 11 个 do* 方法统一 try/catch + Message.error。另在消耗记录新增「实际结算客户」列。PR #55 squash 合并入 main，CI 10 项全绿。

### Git Commits

| Hash | Message |
|------|---------|
| `cd9fe09` | feat(billing): 客户代扣结算功能（结算账户）+ 四项修复 (#55) |

### Status

[OK] **Completed**


## Session 42: 结算管理页五项功能 + 明细生成事件循环冻结修复
<!-- trellis-session: v=2 fp=273983e3cead4ccf -->

**Date**: 2026-10-22
**Task**: 结算管理页五项功能 + 明细生成事件循环冻结修复
**Branch**: `main`

### Summary

结算单管理页五项功能（经理筛选/无经理流程/批量操作/明细状态可见化/流程条优化）+ 修复明细批量生成期间接口无反馈。卡顿根因：AsyncIOScheduler 默认把 async job 跑在 Web 主事件循环，纯同步 openpyxl 构建零 await 点独占循环，实测详情接口 13ms→17.16s。修复：Excel 构建改 asyncio.to_thread + 任务体三段化释放 PG 连接 + 连接池扩容。修复后 8 张并发期间最高 0.557s、81 张全量 0 ERROR 全 completed。已通过 PR #56 合入 main。

### Git Commits

| Hash | Message |
|------|---------|
| `99874e6` | feat(billing): 结算管理页五项功能 |
| `6101694` | fix(billing): 明细批量生成期间事件循环冻结导致接口无反馈 |
| `e8bf83b` | fix(billing): 同步前后端结算状态文案 |
| `2877c42` | refactor(billing): 清理死代码 |
| `ef275b8` | chore: task.json 由 pre-commit 更新 |

### Status

[OK] **Completed**


## Session 43: 明细生成任务重启恢复与批量重试健壮性
<!-- trellis-session: v=2 fp=4cccb4ca7bdb3979 -->

**Date**: 2026-10-22
**Task**: 明细生成任务重启恢复与批量重试健壮性
**Branch**: `main`

### Summary

修复结算单明细 Excel 生成任务重启丢失问题：启动钩子恢复 generating→failed、pending 重新入队；定时检测 generating 超 10 分钟转 failed；生成器原子 claim + 终态条件写消除并发覆盖；批量/单条重试端点 try+rollback 健壮化；新增 tests/unit/test_detail_recovery.py。PR #59 合并，全量单元 681 + billing 集成 69 通过，ruff/pyright 全过。

### Git Commits

| Hash | Message |
|------|---------|
| `d14ee35` | fix(billing): 明细生成任务重启恢复与批量重试健壮性 (#59) |

### Status

[OK] **Completed**


## Session 44: 客户与余额页金额显示统一为小数点后两位
<!-- trellis-session: v=2 fp=ee1cb1044731324d -->

**Date**: 2026-10-22
**Task**: 客户与余额页金额显示统一为小数点后两位
**Branch**: `main`

### Summary

客户管理列表余额列原取整显示，修复为固定两位小数；排查扩展发现 BalanceTable.vue tooltip 金额、CustomerTable.vue 30天消耗、PreviewDrawer.vue 预览抽屉共3处同类口径不一致，统一为两位小数。BalanceTable.vue 新增 formatCount 保护套餐剩余次数等计数字段不被误加小数，删除3个本地取整 formatter 全部改用共享/同文件 formatCurrency/formatAmount。沉淀 Trellis task.json 与 pre-commit end-of-file-fixer 冲突导致提交静默失败的陷阱到 frontend spec。PR #62 CI 全绿合并入 main。

### Git Commits

| Hash | Message |
|------|---------|
| `989cb2b` | fix(customer): 客户管理列表余额列支持小数点后两位 |
| `2e30b9d` | fix(billing): 统一客户与余额页金额小数为两位 |
| `f57203a` | docs(spec): 沉淀 Trellis 任务文件 pre-commit 提交陷阱 |

### Status

[OK] **Completed**


## Session 45: 结算单导出时间列按 CST 墙钟输出
<!-- trellis-session: v=2 fp=fb7f06b439dcf776 -->

**Date**: 2026-10-23
**Task**: 结算单导出时间列按 CST 墙钟输出
**Branch**: `main`

### Summary

修复结算单/包年套餐/余额导出 Excel 的时间列格式：timestamptz 列（period_start/end）原裸 isoformat 输出 UTC 时刻导致日期少一天，改用 utc_to_cst_date_str；naive 墙钟列（created_at）输出 ISO T 分隔+微秒不可读，新增 naive_cst_datetime_str（纯 strftime，不可误用 utc_to_cst_* 否则 +8 小时）。顺手补齐 status_map 的 pending_ops/pending_sales，Excel 组装移入 asyncio.to_thread。新增 5 个单元测试 + 2 个集成测试（真实下载 xlsx 断言 strptime 可解析且 microsecond==0），单元 684 passed、集成 371 passed。spec 沉淀两类时间列的选型表。已通过 PR #65 合入 main（squash 7f9ddad）并删除分支。

### Git Commits

| Hash | Message |
|------|---------|
| `248387a` | fix(billing): 导出的时间列按 CST 墙钟输出，不再裸 isoformat |
| `fbd5550` | docs(spec): 沉淀 Excel 导出时间列的时区语义选型规则 |

### Status

[OK] **Completed**


## Session 46: 定位 pre-commit 与 Trellis journal 自动提交的冲突并修复
<!-- trellis-session: v=2 fp=98496fd503da3f79 -->

**Date**: 2026-10-23
**Task**: 定位 pre-commit 与 Trellis journal 自动提交的冲突并修复
**Branch**: `main`

### Summary

trellis-finish-work 的 add_session.py 自动提交 journal 时被 pre-commit 阻断。定位为两层原因：(1) add_session.py 的 append journal（existing + session_content）与 update_index（join(splitlines())）都不保证文件以单换行结尾，end-of-file-fixer/trailing-whitespace 改写后与暂存内容冲突导致 commit 回滚；(2) 更深层是 pre-commit 框架限制：pathspec 提交时 git 构建仅含指定文件的临时 index，若 .pre-commit-config.yaml 本身有改动则报 configuration is unstaged（已在 /tmp 最小仓库复现，确认非 Trellis bug）。修复：给两个 universal hook 加 exclude: ^\.trellis/，验证 hook 对 .trellis/ 跳过、对仓库其他路径仍生效。

### Git Commits

| Hash | Message |
|------|---------|
| `6330ac2` | fix(trellis): pre-commit 的格式 hook 排除 .trellis/，修复 journal 自动提交失败 |

### Status

[OK] **Completed**


## Session 47: 客户「是否对账」属性改造 + 存量测试与 schema 漂移修复
<!-- trellis-session: v=2 fp=e2c5d51ec51d00cb -->

**Date**: 2026-10-23
**Task**: 客户「是否对账」属性改造 + 存量测试与 schema 漂移修复
**Branch**: `main`

### Summary

交付客户 require_reconciliation 属性（默认否跳过经理确认直达 pending_customer；是走完整流程并强制经理非空），全链路移除死字段 auto_initiate_settlement。顺带修复三类存量问题：①update_customer 校验置于 setattr 之后导致 400 拦截后脏值仍落库（已前置）；②8 个测试失败（pricing fixture tiers NOT NULL、mock helper 缺 .first 链、side_effect 漏 customer_stmt 错位一位）；③check_schema_drift 增可空性比对，检出并修复 8 处模型/迁移链 nullable 漂移。沉淀 3 条 Forbidden Patterns + 跨层 mock 陷阱专题。PR #67 已合并，全量 1264 passed、覆盖率 63%、CI 全绿。

### Git Commits

| Hash | Message |
|------|---------|
| `e780377` | feat(customers): 新增「是否对账」属性并移除死字段 auto_initiate_settlement |
| `e085ad6` | test(customers): 对账属性测试改写 + 脏写回归防护 |
| `542a17b` | feat(frontend): 客户表单「是否对账」替换「自动发起结算」 |
| `e91ac1d` | docs: 对账属性方案归档 + 校验时序经验沉淀 |
| `b28f399` | fix(billing): 修复存量测试失败——pricing tiers NOT NULL 与 analytics mock 链缺陷 |
| `5566fab` | docs(spec): 沉淀 NOT NULL JSON 默认值与 mock 链缺陷两条教训 |
| `dbc6ee4` | feat(drift): check_schema_drift 增可空性比对，检出并修复 8 处存量 nullable 漂移 |

### Status

[OK] **Completed**

---

## 2026-10-24 减免审批节点（任务 10-24-discount-approval）

### Context

需求：结算单在「客户确认前」增加减免审批节点。仅 `discount_amount ≠ 0` 的单进入；具备 `billing:discount_approve` 权限的用户审批；通过才能到客户确认；驳回必填理由并退回销售确认阶段重新走流程。

### 关键发现（方案文档的三处错误假设，均已修正）

1. **status 列宽不足**：方案称「String(20) 无枚举约束，无需 DDL 变更」。`pending_discount_approval` 是 25 字符，写入即 `StringDataRightTruncationError` → 500。单测（MagicMock）测不出，只有集成测试暴露。已扩 `String(30)` + 迁移 `alter_column` + 运行库/测试库 ALTER。
2. **测试侧权限清单漂移**：集成测试 fixture 用 `tests/_test_data.py::PERMISSION_ROWS`（不读 seed.py），新权限不在其中 → 路由 403。守护测试只断言「测试 ⊆ seed」单向子集，seed 新增不会失败，漂移无声通过。顺带补回存量遗漏的 `billing:ops_approve`/`billing:sales_approve`。
3. **方案未提及的联动点**：`analytics.py` 两处「未结清」状态列表、`cancel_invoice`/`batch_cancel` 可取消状态、`update_settlement_account` 允许状态、`Payment.vue` 图表色映射——均需含新状态，否则统计少算/按钮不可用/图表显示原始键名。

### 实现要点

- 后端：`_route_to_approval_or_customer()` 内部分流复用于 submit_invoice/confirm_ops/confirm_sales/batch_submit 四处；`_discount_reject_revert_status()` 与正向分流对称推断退回点（对账+销售→pending_sales；对账仅运营→pending_ops；不对账→draft）。
- `apply_discount` 收紧至 draft/pending_ops/pending_sales——审批通过后不可改，防绕过审批。
- 前端：统一审批弹窗 `DiscountApprovalModal`（通过可选理由/驳回必填），详情抽屉、时间线（减免审批节点+审批意见）、流程步骤条同步。
- 删除死代码：`useInvoice` 的 `doApproveDiscount`/`doRejectDiscount` 无调用方（弹窗自调 API + success 回调刷新），连同 4 个对应测试一并删除。

### 沉淀

- `database-guidelines.md` 新增「列宽漂移（Schema Drift 第三维）」：String(N) 加新枚举成员前必须数字符；`sync_test_schema` 扩展为按 metadata 修正字符串列长度（只比 `length`——SQLAlchemy 与 information_schema 的类型别名差异 DECIMAL/NUMERIC、DATETIME/TIMESTAMP 会让通用类型比较产生 22 处误报）。
- `quality-guidelines.md` 新增「新增权限码只改 seed，测试侧清单不同步 → 集成测试 403」陷阱 + 5 步 checklist。
- `analytics-dashboard.md` 状态机说明更新，标注「未结清状态列表必须含 pending_discount_approval」。

### Verification

- 后端：单元 717 passed；billing 集成 73 passed（含 3 个新增端到端用例：审批全流程/驳回退回重走/无减免直通）；ruff + pyright 0 error。
- 前端：type-check 0 error；ESLint 0 issue；全量 133 passed。
- 冒烟（curl + 真实浏览器）：有减免单提交→`pending_discount_approval`→无理由驳回 400→带理由驳回退 draft→重提交→审批通过→`pending_customer`→通过后改减免 400；UI 验证徽章 violet 色、审批弹窗必填校验、时间线审批意见展示。

### Status

[OK] **Completed**


## Session 48: 减免审批节点（PR #71/#72 已合并）
<!-- trellis-session: v=2 fp=9eaebada4392f432 -->

**Date**: 2026-10-24
**Task**: 减免审批节点（PR #71/#72 已合并）
**Branch**: `main`

### Summary

实现减免审批节点：有减免（discount_amount≠0）的结算单经销售确认后进入 pending_discount_approval，由具备 billing:discount_approve 权限的用户审批；通过才能到客户确认，驳回必填理由并退回销售/运营确认阶段重新走流程。后端 Invoice 加三字段（discount_approver_id/approved_at/approval_comment）+ status 列宽 String(20)→30；_route_to_approval_or_customer 分流复用于 submit/confirm_ops/confirm_sales/batch_submit 四处；_discount_reject_revert_status 与正向分流对称推断退回点；apply_discount 收紧至 draft/pending_ops/pending_sales 防绕过审批；analytics 未结清状态列表补新状态。前端新建 DiscountApprovalModal（通过可选/驳回必填），列表/抽屉/时间线/图表全链路同步。执行中发现并修正方案文档 3 处错误假设：①status 列宽不足（25字符超20，集成测试才暴露，单测 MagicMock 测不出）②测试侧权限清单与 seed 漂移导致 403（fixture 用 _test_data.py 不读 seed.py）③方案未提及的联动点（analytics 统计、cancel/update_settlement_account 状态、Payment 图表）。删除死代码 useInvoice 的 doApproveDiscount/doRejectDiscount（弹窗自调 API，无调用方）及对应 4 个测试。验证：CI 两轮全绿含 PR Quality Gate、单测 717、billing 集成 70（含 3 新增端到端）、前端 133、ruff+pyright 0、真实浏览器端到端冒烟全通。沉淀 3 条经验到 .trellis/spec/backend/（列宽漂移、权限码漂移、analytics 状态机）。会话内另归档方案原文至 docs/specs/。PR #71/#72 已 squash 合并入 main。

### Git Commits

| Hash | Message |
|------|---------|
| `a087a81` | feat(billing): 新增减免审批节点 (#71) |
| `4bbcac4` | docs: 归档减免审批节点方案原文 (#72) |

### Status

[OK] **Completed**


## Session 49: 余额管理筛选项首行对齐客户管理（PR #82 已合并）
<!-- trellis-session: v=2 fp=fcde52bcc2e8f9f4 -->

**Date**: 2026-10-26
**Task**: 余额管理筛选项首行对齐客户管理（PR #82 已合并）
**Branch**: `main`

### Summary

修复余额管理页筛选项首行折行问题。根因两处累积：(1) Balance.vue 的 .main-card 显式 padding:20px 24px 覆盖全局 .card.pad 的 18px，内容区比客户管理少 12px，处于 7 项排满临界点（主因）；(2) BalanceFilters 首行按钮组有 3 个按钮（更多/清除筛选条件/筛选）而客户管理仅 2 个，empty=true 时多出的按钮挤占首行（次因）。修复：main-card padding 统一为 18px；「清除筛选条件」按钮从首行按钮组迁至筛选区底部独立空状态提示行 .empty-filter-hint，首行按钮组恒为 2 个。未动 FilterDropdown min-width 与 flex-wrap，窄屏 @media 兜底不回归。改动 2 文件 +22/-3，纯样式与渲染位置调整，无业务逻辑变更。验证：type-check/eslint/prettier/vite build 全通过；pre-commit 与 pre-push 钩子自然通过（未用 --no-verify）；headed Chromium 1440x900 实测常规与无结果两态首行 8 元素均严格同行（行高 41px，垂直中心偏移 0），与客户管理页 rowTop/rowHeight/rowWidth/子元素数/padding/按钮组完全一致，reset 链路可用，1000px 窄屏兜底未回归；CI 7 check 全 pass（含 11 分钟 E2E）。PR #82 以 merge commit 方式合入 main（遵循仓库 20/20 merge commit 惯例），分支已清理。

### Git Commits

| Hash | Message |
|------|---------|
| `2c20d74` | fix(billing): 余额管理筛选项首行对齐客户管理，消除折行 |
| `9498244` | Merge pull request #82 from sacrtap/fix/balance-filters-first-row-align |

### Status

[OK] **Completed**


## Session 50: 消耗分析页新增 ERP 系统筛选项
<!-- trellis-session: v=2 fp=edaa609046e6ff4d -->

**Date**: 2026-10-30
**Task**: 消耗分析页新增 ERP 系统筛选项
**Branch**: `main`

### Summary

在消耗分析页筛选器新增「ERP系统」下拉，贯通趋势图/客户排行/设备分布三个共用端点。关键正确性点：三端点的 900s Redis cache_key 均纳入 erp_system，避免切换 ERP 后命中上一次筛选的缓存（UI 显示新值但数据不变的假生效 bug）。契约沿用仓库既有口径：Customer.erp_system 存 ErpSystem.value，字典经 GET /erp-systems 加载，与客户管理页/余额管理页/结算单页一致。三 service 查询均已 join Customer，仅追加 where。顺带修复 test_analytics_api.py 既有缺陷：auth_token fixture 用 os.environ.get('JWT_SECRET') 自签 JWT 与中间件 settings.jwt_secret 验签不一致，导致任何显式请求 db_session 的测试 401，改为 AuthService.create_access_token。验证：后端全量 1392 passed；ruff/pyright/type-check/eslint 全绿；API 端到端 trend 599,520.81→24,664.00、不存在值→[]；真实 Redis 缓存隔离 yiao 24,664/dingjian 12,410/fangxin 0 无串味；浏览器实测选「易遨」后总消耗/活跃客户/最高客户同步变化，重置恢复全量。新增 4 个集成测试，缓存隔离测试经注入 bug 实证可捕获 cache_key 漏参（单跑与全量均 FAILED，还原后 32 passed）。CI 11 jobs 全绿，squash 合并为 7d888f5，分支已删。

### Git Commits

| Hash | Message |
|------|---------|
| `7d888f5` | feat(analytics): 消耗分析页新增 ERP 系统筛选项 (#92) |

### Status

[OK] **Completed**


## Session 51: 结算单明细一致性修复终版与多层冻结双口径
<!-- trellis-session: v=2 fp=70d74449b8819889 -->

**Date**: 2026-11-10
**Task**: 结算单明细一致性修复终版与多层冻结双口径
**Branch**: `fix/invoice-consistency`

### Summary

完成 1665 三表不一致修复全链：月份明细快照化（F9/F8/F7，19 展示列+房源级唯一键+跨日清理）、多层计费两列冻结与计费明细 8 列双口径（订单数+楼层数）、详情 API 冻结优先；移除 F1 外部实时比对（快照同源后断点不存在）；终版方案按命名规范存档 docs/specs/2026-11-05-invoice-detail-consistency-plan.md 并同步契约。验证：136 单测+5 集成 passed、迁移 head、regenerate 1665 端到端断言全过（三表 453 一致、966 验算）。含 1669 房源名回填（80→2，余 2 笔为外部改期残留）与 dev 库 staging 部署边界分析。

### Git Commits

| Hash | Message |
|------|---------|
| `c811901` | feat(billing): 月份明细改本地快照，三表同源零外部依赖 |
| `90ed047` | feat(billing): 计费明细双口径与多层计费冻结列 |
| `88caae6` | refactor(billing): 移除 F1 生成前外部实时比对 |
| `a7966fb` | docs: 一致性契约与终版方案文档 |

### Status

[OK] **Completed**

## Session 52: VR 列表客户列宽与列宽实测契约

**Date**: 2026-11-11
**Task**: VR 编辑费用结算页「客户」列显示 10 个汉字
**Branch**: `fix/vr-customer-column-width`

### Summary

客户列 88→154（内容区 134，10 汉字 130），同步按真实字体逐列重算：结算单号
204→224、总金额 104→112、减免金额 88→96、最终结算金额 110→118，`scroll.x`
1440→1484（列宽由内容决定，不为保持历史总宽压缩列）。A24 用例扩展为
「VR列表关键列宽不得重叠或截断」：改用 `closest('.arco-table-td')` 反查列、
fixture 客户名 10 汉字、新增全列横向溢出断言。

关键教训：E2E 里拦字体 CDN（`cdn.jsdelivr.net` abort）会让文本宽度偏窄 10-25%，
24 字符单号 fallback 下 177px、真实字体 201px —— 按 fallback 定的 204 列宽在
真实浏览器溢出 17px 压住客户列 7px。已沉淀到
`.trellis/spec/frontend/component-guidelines.md`（规则 6、7）。

### Git Commits

| Hash | Message |
|------|---------|
| `9d1b4f9` | fix(frontend): VR 客户列加宽至 154，可完整显示 10 个汉字 |
| `1951309` | fix(frontend): VR 列表列宽按真实字体实测重算，A24 扩展为全列溢出回归 |
| `ee37a09` | docs(spec): 列宽契约补充真实字体测量与反查定位两条陷阱 |

### Status

[OK] **Completed**（待 PR #126 CI 通过后合并）


## Session 53: 结算单与 VR 结算单支持移除减免
<!-- trellis-session: v=2 fp=8abe00e75aa6da9e -->

**Date**: 2026-12-01
**Task**: 结算单与 VR 结算单支持移除减免
**Branch**: `feature/remove-discount`

### Summary

两端详情抽屉新增移除减免入口，后端 DELETE /discount 清空减免与审批字段并写 0 金额历史；Invoice 审批中移除按正向分流回退；补双模块单测与真实页面验证。

### Git Commits

| Hash | Message |
|------|---------|
| `6b3941c` | feat(billing): 结算单与 VR 结算单支持移除减免 |

### Status

[OK] **Completed**


## Session 54: 客户管理列表新增「是否对账」筛选
<!-- trellis-session: v=2 fp=0a4fb09e341c7e11 -->

**Date**: 2026-12-03
**Task**: 客户管理列表新增「是否对账」筛选
**Branch**: `main`

### Summary

客户管理列表「更多」筛选区新增是否对账下拉；列表与导出接口按 require_reconciliation 过滤，NULL 视为否（筛否兼容历史 NULL）；补齐 service 单测、列表/导出集成测试与前端参数测试；规范沉淀布尔筛选 NULL 语义与导出同源规则。PR #145 已合并（merge 3afe1e9）。

### Git Commits

| Hash | Message |
|------|---------|
| `4b6a615` | feat(customers): 客户管理列表新增「是否对账」筛选 |
| `2246ee2` | chore(task): 回填客户对账筛选任务的分支与 PR 信息 |

### Status

[OK] **Completed**


## Session 55: 消耗趋势图按天/按月切换与移动平均线
<!-- trellis-session: v=2 fp=afd75fa0e6e7bcc9 -->

**Date**: 2026-12-18
**Task**: 消耗趋势图按天/按月切换与移动平均线
**Branch**: `main`

### Summary

消耗分析页「消耗趋势」图新增按天/按月切换（默认按天）与结算费用 7/30 日均线（按月 3/6 期）。按月在前端按 CST 日期串聚合，避免 UTC 本地日起点被 SQL date_trunc 归错月；新增 utils/trend.ts 纯函数与 8 个单测，同步消耗分析 spec。PR #151 已合并（52dd61f）。验证：vitest 8 passed、type-check/eslint/prettier 通过、浏览器实测按天与按月视图及 tooltip 正常。

### Git Commits

| Hash | Message |
|------|---------|
| `3cf2aa3` | feat(analytics): 消耗趋势图支持按天/按月切换并新增移动平均线 |
| `806c2f2` | chore(task): 回填消耗趋势图表任务的分支与 PR 信息 |

### Status

[OK] **Completed**


## Session 56: CRM充值管理列表新增销售负责人列并调整行业列位置
<!-- trellis-session: v=2 fp=237a4d871417782f -->

**Date**: 2026-12-18
**Task**: CRM充值管理列表新增销售负责人列并调整行业列位置
**Branch**: `main`

### Summary

CRM回款列表关联crm_customers返回owner_name，前端在CRM客户列后新增销售负责人列、行业列移至状态列后；补充前后端测试断言并通过。

### Git Commits

| Hash | Message |
|------|---------|
| `150b75a` | feat(crm-recharge): 列表新增销售负责人列并调整行业列位置 |
| `d7d3383` | fix(crm-recharge): 补回回款列表的 CRM 客户关联查询 |

### Status

[OK] **Completed**


## Session 57: 计费规则列表列宽优化
<!-- trellis-session: v=2 fp=b80fa33da170a553 -->

**Date**: 2026-12-21
**Task**: 计费规则列表列宽优化
**Branch**: `fix/pricing-rules-column-layout`

### Summary

计费规则页客户名称列宽 200→172 并启用 ellipsis+tooltip；套餐类型 76→146、有效期 116→196，按真实数据实测定宽，消除套餐类型 tag 与有效期文本重叠；全量 14 页在 1440/1600 视口实测无溢出，类型检查/lint/prettier 通过。

### Git Commits

| Hash | Message |
|------|---------|
| `b70632a` | fix(billing): 优化计费规则列表列宽，消除套餐类型与有效期重叠 |

### Status

[OK] **Completed**


## Session 58: 预测消费 v2-v4.1：金额优先、口径校准、季节因子与规则抽屉；方案归档 docs/specs
<!-- trellis-session: v=2 fp=c98649454af489de -->

**Date**: 2026-12-21
**Task**: 预测消费 v2-v4.1：金额优先、口径校准、季节因子与规则抽屉；方案归档 docs/specs
**Branch**: `feat/consumption-forecast-logic`

### Summary

完成预测消费四轮迭代：v1 加权移动平均与覆盖口径修复；v2 金额优先+结算兜底；v3 正式账号宇宙/真实不削顶/当月地板；v4 季节因子≥6用量月统一用量×单价口径、日历月键、明细随所选月、base 三级回退；v4.1 规则说明抽屉。4 份根目录方案核实后归档 docs/specs（含取代说明）。单测+集成+ruff+vue-tsc+eslint 全绿，dev 实测 12 月≈767,872；提交 9c87844 推送并建 PR #155。归档 logic/amount 两任务。

### Git Commits

| Hash | Message |
|------|---------|
| `74ff849` | feat(analytics): 预测消费改为近 3 月加权移动平均并修正活跃/覆盖口径 |
| `85da22d` | docs: 补充预测消费优化方案与代码探索说明 |
| `9c87844` | feat(analytics): 预测消费金额优先引擎、口径校准、季节因子与规则说明抽屉 |

### Status

[OK] **Completed**


## Session 59: 消耗分析 KPI 卡片改为周期内平均客单价
<!-- trellis-session: v=2 fp=02239a924584f77e -->

**Date**: 2026-12-21
**Task**: 消耗分析 KPI 卡片改为周期内平均客单价
**Branch**: `feat/analytics-avg-order-value`

### Summary

消耗分析页第 5 张 KPI 卡片「消耗最高客户」改为「周期内平均客单价」（总消耗÷订单总量，无订单显示 -）；修复空筛选时统计残留旧值；同步 e2e 断言与前端质量规范。验证：type-check/eslint/playwright 2 passed + 浏览器实测。

### Git Commits

| Hash | Message |
|------|---------|
| `4ff395c` | feat(analytics): 消耗分析 KPI 卡片改为周期内平均客单价 |

### Status

[OK] **Completed**


## Session 60: 预测消费全年总额卡片与筛选口径修复
<!-- trellis-session: v=2 fp=95d9e2e388441b34 -->

**Date**: 2026-12-22
**Task**: 预测消费全年总额卡片与筛选口径修复
**Branch**: `main`

### Summary

新增「预测消费总额（全年）」卡片（5 卡布局置首）；全年口径改为与趋势图严格一致：已结束月实盘 + 当前月 max(模型,实盘) + 未来月模型，保证全年卡片 = 趋势 12 柱之和（2026 ¥5,806,782.50 / 2027 ¥9,043,991.98）；修复设备类型/客户筛选未作用于本月实盘、环比与趋势图预测/实盘线的问题，trend 端点补三筛选、cache_key 升 fctrend:v4 与 fc:v2 分列 customer_id/keyword；新增 month_actuals 一条 SQL 按 CST 月分桶。验证：集成 7、unit 1112、e2e 14、ruff/pyright/vue-tsc/eslint 全过，浏览器实测两年卡片与筛选收窄无 JS 错误。PR #164 已 squash 合并。

### Git Commits

| Hash | Message |
|------|---------|
| `fe26c8b` | feat(analytics): 预测消费新增全年总额卡片并修复设备/客户筛选 (#164) |

### Status

[OK] **Completed**


## Session 61: 系统管理菜单四分组重构与权限 module 归位
<!-- trellis-session: v=2 fp=df3044a6649fd0a1 -->

**Date**: 2026-12-22
**Task**: 系统管理菜单四分组重构与权限 module 归位
**Branch**: `refactor/system-menu-groups`

### Summary

侧边栏系统管理 12 项平铺拆为业务配置/账号与权限/开放接口/数据与运维四个折叠分组，新增 systemMenu 常量作侧边栏、全局搜索、权限弹窗的唯一事实源；权限弹窗按菜单域收敛为 9 卡 89 项；新增 alembic 迁移把 5 个业务 manage 码的 module 从 system 归位，并加静态漂移守护测试。

### Main Changes

- 新增 frontend/src/constants/systemMenu.ts，AppSidebar 改为数据驱动渲染（+111/−263）
- 折叠态子菜单改为 hover flyout，修复父级点击无效与子菜单溢出被 .nav overflow 裁剪
- 修正父级高亮与路由自动展开：新增 submenuForPath 供高亮与展开共用
- 权限弹窗按菜单域收敛：业务 manage 码与导入导出码合卡、VR 结算并入结算管理、补登 billing:recharge_revoke、结算单日志补菜单入口
- alembic c8d9e0f1a2b3 归位 industry_types/cooperation_statuses/erp_systems/balance_whitelist/api_keys 的 manage 码 module，WHERE 限定旧值保证幂等
- 新增 test_permission_drift 守护：seed 中 module 必须等于权限码命名空间前缀（例外 sync_tasks:manage）

### Git Commits

| Hash | Message |
|------|---------|
| `61e05ce` | refactor(system-menu): 系统管理拆为四个折叠分组并对齐权限分组 |
| `5ea3301` | docs(spec): 记录菜单与权限分组契约及本次验收证据 |
| `4601c61` | fix(permissions): 归位 5 个业务 manage 码的 module 并加漂移守护 |
| `b522611` | fix(permissions): 新增 module 归位数据迁移 |

### Testing

- [OK] 前端 type-check / eslint / prettier 全通过；vitest 3 文件 32 例通过
- [OK] 后端 test_permission_drift 5 例通过；ruff check/format 通过
- [OK] 浏览器实测：4 组折叠、flyout 未被裁剪且可点击跳转、父级高亮与自动展开、权限弹窗 9 卡 89 项、全局搜索「余额白名单」命中「开放接口」
- [OK] alembic upgrade/downgrade -1 可逆（system 5↔10），seed 全量对比差异 0，check_schema_drift PASSED
- [OK] 分支已推送，pre-push 钩子全绿（Ruff/ESLint/Prettier/Vue TSC/Pytest unit/Vitest unit）

### Status

[OK] **Completed**

### Next Steps

- 创建 PR 触发全量 CI（覆盖率≥50%、集成测试、前端 build、E2E）
- 其他环境部署时执行 make db-migrate 使 c8d9e0f1a2b3 生效


## Session 62: 侧边栏折叠态浮层补齐与导航结构收口
<!-- trellis-session: v=2 fp=ad6f4646eecb5ef6 -->

**Date**: 2026-12-22
**Task**: 侧边栏折叠态浮层补齐与导航结构收口
**Branch**: `refactor/system-menu-groups`

### Summary

修复折叠态只有系统管理有悬浮子菜单的交互不一致，随后把三套子菜单实现收口为 NAV_SECTIONS 单一事实源与单一模板，并补齐导航结构与 AppSidebar 渲染测试。

### Main Changes

- a261f33：结算管理与客户分析改为数据驱动（billingItems/analyticsItems），折叠态补 .flyout，移除 11 个硬编码按钮
- 1625943：spec 记录折叠态子菜单契约（6 个父级清单、subnav 与 flyout 同源、.nav-item-wrap 陷阱、验证动作）
- 98a187c：新增 constants/navigation.ts（NAV_SECTIONS）统一侧边栏/全局搜索/高亮派生；AppSidebar 757→553 行、useAppLayout 278→148 行；删除 systemGroupOfPath 与 isBillingPath 两个特判
- 98a187c：新增 navigation.test.ts（6 父级、key 唯一、matchesMenuItem、权限过滤）与 AppSidebar.test.ts（折叠态逐组浮层且条目与 subnav 一致、移开消失、点击跳转）

### Git Commits

| Hash | Message |
|------|---------|
| `a261f33` | fix(sidebar): 折叠态为结算管理与客户分析补悬浮子菜单 |
| `1625943` | docs(spec): 记录折叠态子菜单契约与侧边栏盘点清单 |
| `98a187c` | refactor(sidebar): 六个可折叠父级收口为单一导航结构与单一模板 |

### Testing

- [OK] pnpm vitest run 全量 44 files / 362 tests 通过（首跑 1 例 mountDialog 时序 flaky，复跑两遍全过）
- [OK] pnpm type-check、eslint、prettier --check 通过；pre-push 钩子全绿
- [OK] 浏览器实测：4 section / 6 父级 / 折叠态 6 组浮层 left=65 / /roles 自动展开账号与权限 / /system/invoice-logs 高亮结算管理 / 全局搜索与单层入口跳转正常

### Status

[OK] **Completed**

### Next Steps

- 创建 PR 触发全量 CI（覆盖率、集成测试、E2E）
- 其他环境部署时执行 make db-migrate 使 alembic c8d9e0f1a2b3 生效
