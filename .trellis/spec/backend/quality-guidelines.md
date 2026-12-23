# Quality Guidelines

> Code standards, testing, and forbidden patterns for the backend.

---

## Pre-Development Checklist

Before writing backend code, verify:

- [ ] Read the relevant route file (e.g., `routes/customers.py`) to match the existing pattern
- [ ] Use `ErrorCodes` constants from `constants/error_codes.py` — never hardcode error codes
- [ ] Every route handler has `@auth_required` (minimum) or `@auth_required` + `@require_permission("module:action")`
- [ ] DB session comes from `request.ctx.db_session` — never create sessions manually in routes
- [ ] Business logic lives in a service class, not in the route handler

---

## Testing Architecture

[来源: 项目源码 — `backend/tests/` directory]

The project uses **pytest + pytest-asyncio** with three test tiers:

| Tier | Location | Purpose | DB Required |
|------|----------|---------|-------------|
| **Unit** | `tests/unit/` | Service-level logic with mocked DB | No (MagicMock/AsyncMock) |
| **Integration** | `tests/integration/` | API endpoint tests via Sanic ASGI client | Yes (PostgreSQL test DB) |
| **E2E** | `tests/e2e/` | Full workflow tests | Yes |

### Test configuration

- `tests/conftest.py` — sets env vars before any app import, clears module cache
- `tests/integration/conftest.py` — fixtures: `sync_test_engine`, `test_user`, `db_session`, `app`, `test_client`, `mock_cache`
- `tests/e2e/conftest.py` — 同上一组 fixture（e2e 层副本，`test_client` 用 Sanic 自带 `asgi_client`）；`mock_cache` 额外覆盖 `app.routes.sync_tasks.cache_service` 模块级引用
- Test DB: `customer_platform_test` (PostgreSQL), Redis DB index 1

---

## Unit Test Pattern

[来源: 项目源码 — `backend/tests/unit/test_customer_service.py:15-42`]

Mock the `AsyncSession` with `MagicMock` + `AsyncMock`:

```python
from unittest.mock import AsyncMock, MagicMock
import pytest
from app.services.customers import CustomerService

@pytest.fixture
def mock_db_session():
    """Mock 数据库会话"""
    session = MagicMock()
    session.execute = AsyncMock()
    session.add = MagicMock()
    session.flush = AsyncMock()
    session.commit = AsyncMock()
    session.refresh = AsyncMock()
    session.new = set()
    return session

@pytest.fixture
def customer_service(mock_db_session):
    return CustomerService(db_session=mock_db_session)

class TestCustomerService_CreateCustomer:
    @pytest.mark.asyncio
    async def test_create_customer_success(self, mock_db_session_with_flush):
        # ... arrange, act, assert ...
        result = await customer_service.create_customer(customer_data)
        assert result is not None
        assert result.company_id == 1001
```

**Key conventions**:
- Test classes group related tests: `class TestCustomerService_<Method>`
- Test functions: `test_<action>_<condition>` (e.g., `test_create_customer_success`)
- Every async test has `@pytest.mark.asyncio`

### E2E 测试选择器规范（避开 DOM 顺序/宽文本匹配）

[来源: 2026-10-13 — Full E2E 全量验证暴露 3 处失配]

弹窗/表单定位禁止依赖**字段顺序**（`modal.locator('input').first()`）或**宽泛文本**
（`button:has-text("导入")`）：组件加字段、按钮文案含关键词都会静默破坏用例。

- 输入框用 placeholder 精确定位：`modal.locator('input[placeholder="请输入行业类型名称"]')`
- 按钮用 role + 精确名：`page.getByRole('button', { name: '导入客户' })`（宽泛
  `has-text("导入")` 会同时命中「导入客户」与弹窗内「确认导入」，strict mode violation）
- 真实案例：
  - `dd2822c`（2026-09-29）行业类型弹窗首位新增「ID（可选）」数字框 →
    `input.first()` 填名称失效、提交静默失败（H03/H04）
  - 两步导入改版（ImportBalanceModal/ImportModal）按钮文案从「开始导入」变
    「预检查/确认导入」→ 断言旧文案的用例全挂；Arco 关闭按钮 class 是
    `.arco-modal-close-btn` 而非 `close-icon`
- UI 改版（文案/按钮/表单字段）后，**必须全量 E2E 验证**——只用集成测试收尾会
  漏掉 UI 层断言失配（2026-10-13 教训：dry_run 功能集成全绿但 3 个 E2E 文件挂）

### 陷阱：mock 返回值式断言无法防御筛选条件写错

[来源: 2026-09-20 — 客户列表新增布尔筛选]

Mock 查询返回后断言「返回的客户符合筛选条件」是**无效防御**：mock 不会执行真实 SQL，
筛选条件写错（字段名、NULL 兼容方向）测试照样通过。既有 `is_key_customer` 用例即此形态。

对筛选条件，应捕获**实际传给 `execute` 的语句并编译为 SQL**，断言条件片段：

```python
class TestCustomerService_BooleanFilters:
    @staticmethod
    def _capture_count_stmt(mock_db_session) -> str:
        """捕获 get_all_customers 首条 COUNT 查询并编译为 SQL 字符串"""
        from sqlalchemy.dialects import postgresql

        assert mock_db_session.execute.call_count >= 1, "未执行任何查询"
        count_stmt = mock_db_session.execute.call_args_list[0][0][0]
        return str(count_stmt.compile(dialect=postgresql.dialect()))

    @pytest.mark.asyncio
    async def test_filter_is_settlement_enabled_false(self, mock_db_session):
        from sqlalchemy.ext.asyncio import AsyncSession

        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = []
        mock_result.scalar.return_value = 0
        mock_db_session.execute = AsyncMock(return_value=mock_result)
        mock_db_session.__class__ = AsyncSession

        service = CustomerService(db_session=mock_db_session)
        await service.get_all_customers(
            page=1, page_size=20, filters={"is_settlement_enabled": False}
        )

        sql = self._capture_count_stmt(mock_db_session)
        assert "is_settlement_enabled IS false" in sql
        assert "is_settlement_enabled IS NULL" not in sql  # 「否」不含 NULL 兼容
```

**断言要点**：
- 断言**精确片段**（`is_settlement_enabled IS false`），不要断言裸 `"IS NULL"` ——
  `deleted_at IS NULL` 恒存在，裸断言必然误伤。
- `call_args_list[0]` 是 COUNT 查询（先执行），`[-1]` 是数据查询；条件断言用 COUNT 即可。
- 布尔列 `.is_(True/False)` 编译为 `IS true/false`，`== value` 编译为 `= %(param)s`（字面量绑定）。

---

## Integration Test Pattern

[来源: 项目源码 — `backend/tests/integration/test_customers_api.py:24-38,108-122`]

Use Sanic ASGI client with real DB and auth token:

```python
@pytest.fixture
async def auth_token(test_client, test_user):
    """获取认证 Token"""
    login_request, login_response = await test_client.post(
        "/api/v1/auth/login",
        json={"username": test_user["username"], "password": test_user["password"]},
    )
    assert login_response.status == 200
    return login_response.json["data"]["access_token"]

@pytest.fixture
async def auth_headers(auth_token):
    return {"Authorization": f"Bearer {auth_token}"}

@pytest.mark.asyncio
async def test_list_customers_success(test_client, auth_headers, customer_data):
    request, response = await test_client.get(
        "/api/v1/customers",
        headers=auth_headers,
    )
    assert response.status == 200
    data = response.json
    assert data["code"] == 0
    assert data["message"] == "success"
    assert "list" in data["data"]
```

**Key conventions**:
- Test data created via raw SQL `db_session.execute(text("INSERT ..."))` in fixtures
- Cleanup: `db_session.execute(text("DELETE FROM ... WHERE ..."))` or `TRUNCATE ... CASCADE`
- Assertions check both HTTP status and business `code` field
- Unauthenticated tests omit `headers` entirely

---

## Cache Mocking in Tests

[来源: 项目源码 — `backend/tests/integration/conftest.py:418-492`]

Tests mock both `cache_service` and `permission_cache` to avoid Redis dependency:

```python
@pytest.fixture(scope="function")
async def mock_cache():
    from unittest.mock import AsyncMock, MagicMock
    from app.cache import base, permissions

    mock_cache = MagicMock()
    mock_cache.get = AsyncMock(return_value=None)
    mock_cache.set = AsyncMock(return_value=True)
    # ... other methods ...

    mock_perm_cache = MagicMock()
    mock_perm_cache.get_permissions = AsyncMock(return_value=FULL_PERMISSIONS)

    # Replace global instances
    base.cache_service = mock_cache
    permissions.permission_cache = mock_perm_cache
    yield mock_cache
    # Restore originals
    base.cache_service = original_cache
    permissions.permission_cache = original_perm_cache
```

### 陷阱：模块级 `from ... import cache_service` 使属性替换失效

[来源: Bug fix 2026-09-16 — e2e `test_full_sync_flow` 在全量会话中恒失败，单独跑却通过]

替换 `base.cache_service` **属性**只对「以 `base.cache_service` 形式访问」的代码生效。若被测模块用 `from app.cache.base import cache_service` **导入时绑定名字**，替换对其无效 —— 端点仍拿到真实 `CacheService` 并连真实 Redis：

```python
# 被测代码（app/routes/sync_tasks.py）
from app.cache.base import cache_service          # 导入时绑定
redis_client = await cache_service._get_redis()   # 属性替换影响不到这里

# 测试 fixture（仅替换属性 → 对上面的引用无效）
base.cache_service = mock_cache
```

**是否暴露取决于导入时机**：若某个测试文件在**收集阶段**提前导入 `app.routes` 包（例如 `from app.routes.users import upload_avatar`），绑定发生在 fixture 替换**之前** → mock 失效；否则绑定在替换之后 → mock 侥幸生效。这正是「单独跑通过、全量跑失败」类隔离问题的典型成因。

**修复**：fixture 必须显式覆盖端点真正引用的模块属性，并在 teardown 还原：

```python
from app.routes import sync_tasks as sync_tasks_routes

original_routes_cache = sync_tasks_routes.cache_service
sync_tasks_routes.cache_service = mock_cache
yield mock_cache
sync_tasks_routes.cache_service = original_routes_cache
```

**排查手法**：二分定位触发文件（`pytest <可疑测试文件> <目标测试>`），再用临时探针打印 `type(模块.cache_service).__name__` 确认 mock 是否生效，最后移除探针。

### 陷阱：子层 conftest 不得强制覆盖 `JWT_SECRET`

[来源: Bug fix 2026-09-16 — 全量会话中 e2e 登录成功但请求仍 401]

`app/config.py` 的 `settings` 是**模块级单例**（`lru_cache`）。`tests/conftest.py` 以 `os.environ.setdefault("JWT_SECRET", "test-secret-key")` 设定基线后，子层 conftest（`integration/`、`e2e/`）**不得**再强制赋值不同密钥：全量会话中两者都会被导入，最后加载者胜出 → 「签发用 A、验证用 B」→ 401。

正确判据不是「哪一层需要」，而是「该变量是否经共享的 `app.config.settings` 单例读取」。**任何**经该单例读取的变量（`JWT_SECRET`、`WEBHOOK_SECRET` 等）都**只能在 `tests/conftest.py` 设定一次基线**（`setdefault`）；子层需要不同值时，应在本层测试内 `monkeypatch`，而不是在子层 conftest 里永久覆盖 settings 单例——否则同样落入「最后加载者胜出」。

> 本次修复依据：integration 与 e2e 两层曾各自强制设置**不同**的 `WEBHOOK_SECRET`（与已修的 `JWT_SECRET` 401 同型，`settings.webhook_secret` 由 `os.getenv("WEBHOOK_SECRET")` 读取），已于 2026-09-17 收敛为仅 `tests/conftest.py` 一处 `setdefault`。

### 陷阱：脚本中循环变量遮蔽外层「主对象」变量

[来源: Bug fix 2026-09-18 — CI E2E 客户管理测试 403，本地却正常]

**症状**：全新数据库（CI）上 `POST /api/v1/customers` 返回 `403 权限不足`，但本地（历史库）正常。`scripts/seed.py` 日志显示「已分配角色: 超级管理员」，数据库里 admin 却只有「销售经理」角色（8 权限，缺 `customers:create`）。

**根因**：Python **无块级作用域**，`for` 循环变量在循环结束后仍存活并覆盖同名外层变量：

```python
# seed.py 步骤 2：role = 「超级管理员」
role = session.execute(select(Role).where(Role.name == SUPER_ADMIN_ROLE_NAME)).scalar_one_or_none()
...
# 步骤 2.6/2.7：同名循环变量覆盖 role
for legacy_code, new_codes in LEGACY_TO_NEW_PERMISSIONS.items():
    for role in all_roles:          # ← 覆盖外层 role！
        ...
# 循环结束后 role 指向 all_roles 最后一个角色（按 id 排序 =「销售经理」）
# 步骤 3：
admin.roles.append(role)            # ← 把 admin 绑到「销售经理」而非「超级管理员」
```

**掩盖因素**：日志 `print(f"✅ 已分配角色: {SUPER_ADMIN_ROLE_NAME}")` 打印的是**常量**，与实际 append 的变量无关 → 输出永远「正确」，掩盖了绑定错误。

**修复**：主对象与遍历变量用**不同名字**：

```python
super_admin_role = session.execute(...).scalar_one_or_none()
...
for iter_role in all_roles:         # 遍历用独立名，不遮蔽 super_admin_role
...
admin.roles.append(super_admin_role)
```

**排查手法**：怀疑「seed 成功但权限缺失」时，不要在本地历史库验证（历史数据可能恰好正确），应建**全新库**完整模拟 CI 流程（`alembic upgrade head` + `python scripts/seed.py --reset`），再查 `user_roles` 绑定：`SELECT u.username, r.name FROM users u JOIN user_roles ur ON u.id=ur.user_id JOIN roles r ON ur.role_id=r.id WHERE u.username='admin';`。

**预防**：脚本/长函数中，先声明的「主对象」变量与后续遍历变量**禁止同名**；断言「分配成功」的日志/断言应打印**实际变量内容**而非常量。

### 陷阱：新增权限码只改 seed，测试侧清单不同步 → 集成测试 403

[来源: 2026-10-24 — 减免审批节点新增 `billing:discount_approve`]

**症状**：新权限路由的集成测试断言 `400`（业务校验失败）却拿到 `403 权限不足`；
单测（MagicMock 绕过权限）与 type-check 全绿，本地 seed 后库里有权限。

**根因**：集成测试的 `test_user` fixture 用 `tests/_test_data.py::PERMISSION_ROWS`
（测试侧裁剪副本，45 条）建权限，**不读** `scripts/seed.py::ALL_PERMISSIONS`。
seed 加了新权限 ≠ 测试 fixture 的 admin 有该权限。守护测试
`test_test_data_consistency.py` 只断言「测试权限 ⊆ seed 权限」单向子集——
seed 新增的权限不会让测试失败，所以漂移无声通过。

**附带发现**：该清单还缺 `billing:ops_approve` / `billing:sales_approve`（存量遗漏，
只因没有测试覆盖这两个路由才未暴露）。

**修复**：`_test_data.py` 的 `PERMISSION_ROWS` 补三条；`ALL_PERMISSIONS` 与
`PERMISSION_ROWS` 的计数注释同步更新。

**预防 checklist：新增 `module:action` 权限码时**
- [ ] `scripts/seed.py::ALL_PERMISSIONS` 加一行
- [ ] `tests/_test_data.py::PERMISSION_ROWS` 同步加一行（否则集成测试 403）
- [ ] 两处段注释的计数同步更新
- [ ] 跑 `tests/unit/test_test_data_consistency.py` 确认子集关系仍成立
- [ ] 若该权限有路由级集成测试：本地库里 `test_user` 是 session 级 fixture，
      admin 已存在时**不会重建**；需手工补 `role_permissions` 绑定或删库重建

---

### 陷阱：新增/修改缓存前缀只改 `_ttl_config`，快照测试不同步 → 单测红

[来源: 2026-12-21 — CRM 开放 API token 缓存 `crm_token: 1800`]

**症状**：`tests/test_cache.py::test_init_default_ttl_config` 持续失败，报
`Left contains 1 more item: {'crm_token': 1800}`，与当次改动无关。

**根因**：`app/cache/base.py::CacheService._ttl_config` 用**全量快照式**断言
（`assert cache_service._ttl_config == {...}`），新增/调整任何前缀都会让该测试失败；
引入新前缀的提交（22e76de）只改了实现，没有同步测试期望，失败一直静默留在主干。

**修复**：测试期望字典补 `"crm_token": 1800,  # 30 分钟（CRM 开放 API token 的本地缓存寿命）`。

**预防 checklist：新增/修改缓存前缀或 TTL 时**
- [ ] `tests/test_cache.py::test_init_default_ttl_config` 的期望字典同步增/改一行（含注释）
- [ ] 若前缀有专属 `invalidate_*()` 或读写封装：补一条读写/失效用例
- [ ] 跑 `pytest tests/test_cache.py`——0.6 秒的全量快照测试是成本最低的配置漂移探针

---

## Forbidden Patterns

- ❌ **Creating DB sessions manually in routes** — always use `request.ctx.db_session`
- ❌ **Using `print()` for debugging** — use `logging.getLogger(__name__)`
- ❌ **Hardcoding error codes as raw numbers** — import from `ErrorCodes`
- ❌ **Skipping `@auth_required` on any non-public route** — only `/health`, `/`, `/api/v1/auth/login`, `/api/v1/auth/refresh`, and `/uploads/*` skip auth
- ❌ **Returning ORM objects directly** — always serialize to dict in the response
- ❌ **Forgetting cache invalidation** — after mutations, call the appropriate `cache_service.invalidate_*()` method

---

## 活动任务闸门与互斥锁（必须带租约/超时放行）

[来源: 2026-10-31 备份/恢复并发互斥 → 2026-11-01 开发库 3 条 `running` 僵尸留痕让「立即备份」按钮永久禁用、恢复入口被隐藏]

任何以 `pending` / `running` 记录作为**闸门**（互斥、去重、禁用入口）的实现，必须同时声明
**租约或超时放行**——只判「存在未终态记录」会在进程崩溃、服务中断、取消丢终态时留下永久僵尸，
闸门再也打不开（用户侧表现为按钮永久禁用、入口消失，且页面上没有可清理的终态记录）。

**强制要求**（每新增一个闸门逐条对齐）：

1. **闸门判定必须带时间窗**：`started_at` / `created_at` 早于阈值（`now - lease_minutes`）的
   未终态记录视为僵尸，不得计入「活跃」。
2. **僵尸必须被收敛**：判定为僵尸时在同一事务内标记 `failed`（或 `cancelled`）并写入
   `completed_at` + `error_message`，避免僵尸记录持续命中闸门。
3. **阈值单源**：后端以 `app/config.py` 的 settings 为准（如 `settings.backup_task_timeout_minutes`，
   默认 30）；前端展示层的同款时间窗常量必须在注释里回指该 settings 与本节，改动时同提交修改，
   禁止前后端各自漂移。
4. **既有实现参考**：`app/services/sync_task_service.py` 的 `recover_stuck_tasks()`
   （`running` 超过 `max_running_minutes`，或 Redis 进度 key 消失即恢复为 `failed`）与
   `create_task` 的卡死判定；备份侧为 `app/services/backup_service.py::has_active_task()`
   （`pending`/`running` 超过 `backup_task_timeout_minutes` 标记 `failed` 并放行）。
5. **边界语义显式**：恰好等于阈值视为活跃（备份侧 `started_at >= threshold` 为活跃；
   同步侧 `running_minutes > max_running_minutes` 才判僵尸），两个方向都要有测试锁死，
   不得一处 `>` 一处 `>=`。时间基准同样不得混用：naive 墙钟列用 `cst_now()`，
   timestamptz 用 UTC（见时区规范章节）。

**排查信号**：按钮/入口因「有任务进行中」永久禁用、任务列表存在长时间 `running` 却无进度、
服务重启后入口仍不可用——先按本节的僵尸放行要求核对，而不是继续叠加禁用条件。

**验证锚点**：
```bash
grep -n "活动任务闸门" .trellis/spec/backend/quality-guidelines.md
cd backend && grep -rn "has_active_task\|recover_stuck_tasks" app/services app/routes app/tasks
```

---

## CI Requirements

- Test coverage ≥ 50% (enforced in CI: merged unit + integration coverage, see `.github/workflows/pr-checks.yml`)
- Type check: `cd backend && pyright` 必须 0 error（配置 `backend/pyrightconfig.json`，范围 `app/`；在 `ci.yml` 与 `pr-checks.yml` 的 backend job 执行，基线已归零）
- ORM 模型字段必须用 SQLAlchemy 2.0 typed 声明（见 `database-guidelines.md` 的 Model Pattern）
- Pre-commit hooks: ruff (lint), formatting check
- Run tests: `cd backend && python -m pytest tests/ -v`

### GitHub Actions 事件契约（schedule × workflow_dispatch）

[来源: 2026-10-13 — Full E2E Suite 定时任务连续 4 次失败]

同时支持 `schedule` 与 `workflow_dispatch` 的 workflow，**`inputs.*` 在 schedule 触发下
为空字符串**（`inputs` 上下文只属于 `workflow_dispatch`；手动触发才填入所选值/默认值）。
直接展开会得到 `--workers=` 空值，Playwright 启动即报
`Workers must be a number or percentage`，测试从未运行（job 2-3 分钟即败，连 report
都不生成）。

引用 inputs 必须带回退默认：

```yaml
env:
  PLAYWRIGHT_WORKERS: ${{ inputs.workers || '3' }}
run: |
  # run 内引用 shell 变量单一来源，避免多处内联展开漂移
  npx playwright test --workers=$PLAYWRIGHT_WORKERS
```

排查信号：workflow 支持双事件、定时任务在分钟级失败且无测试输出、日志里命令参数
展开为空——先怀疑 inputs 上下文缺失，而不是测试本身。手动 dispatch 有默认值，
**无法复现**该问题，验证定时分支需靠表达式回退 + 推理。

### Affected tests（codegraph 依赖图补充）

[来源: 2026-09-29 — PR 门禁 integration 引入 `codegraph affected` 补充]

`backend-integration-tests` job 在 smoke 子集之外，用依赖图推导本次变更相关的 integration 测试并**追加执行**（失败与 smoke 同等阻断）。

- 命令链（必须遵守，实测关键点）：
  ```bash
  BASE_SHA="${{ github.event.pull_request.base.sha || github.event.before }}"
  git diff --name-only "${BASE_SHA}...HEAD" | \
    codegraph affected --stdin --quiet 2>/dev/null | \
    grep '^backend/tests/integration/' | \
    grep -v '/conftest\.py$' > "$GITHUB_WORKSPACE/affected_tests.txt"
  ```
- **计算步骤与执行步骤必须用同一绝对路径**：计算步骤写完 `affected_tests.txt` 后，执行步骤先 `cd backend`，`[ -s affected_tests.txt ]` 在 backend/ 下找仓库根的相对文件必然为空 → affected 被静默跳过（日志同时出现「✅ affected 补充 N 个文件」与「ℹ️ 无 affected 补充测试，跳过」）。用 `$GITHUB_WORKSPACE/affected_tests.txt` 两端对齐；此类静默跳过只能靠 nightly 发现，代价是一整天的红灯延迟。
- `codegraph affected` 会**原样透传**非代码文件（如 `.md`），必须前缀过滤到 `backend/tests/integration/`。
- 不启用 `--filter`：它是**覆盖式**而非追加，容易漏掉前端 `.test.ts` / `.spec.ts` 之一；auto-detect 已正确识别本仓库两种后缀。
- `conftest.py` 会被依赖图命中（如模型改动），pytest 直接传参无意义，必须排除。
- affected 输出为仓库根相对路径（`backend/...`）；运行前 `sed 's|^backend/||'` 去前缀，保证 backend 目录下 pytest 加载 `backend/pytest.ini`（markers）。
- 基础设施故障（CLI 安装 / `codegraph init` 索引 / 计算失败）**降级不阻断**——只跑 smoke；测试执行失败才是真实回归信号。
- affected 是**补充**不是替换：smoke 子集、nightly 全量（`backend-integration-full` + 合并覆盖率 50%）兜底保持不变；动态依赖漏边由夜间全量兜底。
- 前端 vitest 全量已足够快，不加 affected；unit 层用 affected 会拉低覆盖率导致 `--cov-fail-under=34` 误杀，也不加。
- 分层串行约束不变：受影响列表同时含 e2e/integration 时不得并行执行（共库伪失败约定，见 Testing Architecture）。

---

## 枚举/状态废弃的标准清理面

[来源: 2026-10-23 结算单 `paid` 旧流程废弃 — `InvoiceStatus.PAID`、`pay`/`complete` 路由、`billing:pay` 权限整体移除]

废弃一个枚举值（状态、类型码）时，仅删枚举成员会留下**四处静默失效面**。
标准清理清单（按此顺序执行，每步都有可 grep 的锚点）：

| # | 面 | 位置 | 清理动作 |
|---|---|---|---|
| 1 | 后端枚举 | `app/models/*.py` | 删成员 + 删 docstring 中对应的流程说明 |
| 2 | 路由与服务 | `app/routes/**`、`app/services/**` | 删整段路由函数/服务方法；状态文本映射（导出 `status_map`）删对应行 |
| 3 | 前端常量与类型 | `src/constants/<x>Status.ts`、`src/api/*.ts` 联合类型 | 从 map/class map/联合类型删除；`OPTIONS` 若由 `Object.entries(MAP)` 派生则自动生效 |
| 4 | 前端时间线节点 | `src/components/**Timeline.vue` 的 `allNodes` 数组 | 删节点 + 从 `TimeField` 联合类型删除对应字段名 |

**容易被漏的三处**（本次实测漏点）：

- **前端 `Invoice.status` 联合类型**（`src/api/billing.ts`）—— 删常量后类型仍含旧值，`vue-tsc` 不会报错（宽联合），但后续 `includes()` 判断会带死分支。
- **前端时间线节点**（`InvoiceTimeline.vue`）—— 与状态枚举解耦，删枚举不会让它报错，只是永远渲染不出该节点。
- **审计中间件动作映射**（`app/middleware/audit.py::map_method_to_action` 的 `action_patterns`）—— 路由删除后 `/pay`、`/complete` 成为死分支，需连带删除 `tests/unit/test_audit_middleware.py` 中的对应断言。

**权限废弃要登记到 seed 的 `LEGACY_TO_NEW_PERMISSIONS`**：从 `ALL_PERMISSIONS` 删除权限码只是停止新建授予，运行库里的旧 `permissions` 行与角色绑定仍在（角色权限页会显示僵尸权限）。在该字典登记旧码（无等价新码时给空列表 `[]`），seed 步骤 2.7 会解绑并删除记录。

**存量数据迁移**：新增 alembic revision 用 `UPDATE ... WHERE status = '<old>'` 迁移，并在同一条语句里 `COALESCE` 回填新状态的时间戳/操作人字段；`downgrade` 留空并注释「迁移后无法区分原始值与迁移值，不可逆」。历史凭证列（如 `paid_at`）保留不删。

**验证锚点**：
```bash
cd backend && grep -rn '"paid"\|InvoiceStatus.PAID\|billing:pay' app/ scripts/ tests/   # 应无输出
cd frontend && grep -rn "'paid'\|\"paid\"" src/                                        # 应无输出
```

**回款金额字段名 ≠ 状态**：`analytics.py` 的 `data["total_paid"]`、`item.get("paid", 0)` 是金额字段名，与状态枚举无关，不要顺手改。

---

## Excel 导出的时间列必须显式选格式化函数（naive 墙钟 vs UTC 时刻）

[来源: 2026-10-23 结算单导出时间显示不正确 — `period_start/end` 输出 `2026-08-31T16:00:00+00:00`、`created_at` 输出 `2026-10-22T17:13:20.535487`]

导出/报表里写时间列时，**先确认列的时区语义，再选函数**。本项目有两类时间列，
混用会分别导致「日期少一天」和「再偏 8 小时」两种相反方向的错误：

| 列类型 | 存储 | 值的真实语义 | 正确函数 | 误用后果 |
|---|---|---|---|---|
| `DateTime(timezone=True)`（timestamptz） | UTC 时刻 | 绝对时刻 | `utc_to_cst_date_str` / `utc_to_cst_datetime_str`（内部 `astimezone(CST)`） | 裸 `isoformat()` → 输出 UTC 日期，**比 CST 少一天**（`2026-08-31T16:00:00+00:00` 应为 `2026-09-01`） |
| `DateTime`（timestamp without time zone） | PG 会话时区（Asia/Shanghai）的墙钟 | CST 墙钟 | `naive_cst_datetime_str`（纯 `strftime`，不转时区） | 误用 `utc_to_cst_*` → 内部 `replace(tzinfo=UTC)` 把墙钟当 UTC，**再 +8 小时** |

典型涉及列：`TimestampMixin.created_at/updated_at`（naive，`server_default=now()`）、
`RechargeRecord.created_at`（naive）、String 型流程字段（`approved_at` 等，`datetime.now().isoformat()` 写入的裸本地时间）；
vs `Invoice.period_start/period_end`、`PricingRule.effective_date/expiry_date`（timestamptz）。

**规则**：
1. 导出列一律输出 `YYYY-MM-DD`（日期列）或 `YYYY-MM-DD HH:MM:SS`（时间列）字符串，
   **禁止裸 `isoformat()`**——它输出 ISO `T` 分隔 + `+00:00` 时区后缀 + 微秒，用户不可读。
2. 新增时间列前先查 `information_schema.columns.data_type` 或模型注解是否含 `timezone=True`。
3. 纯 CPU 的 Excel 组装（含时间格式化）应放入 `asyncio.to_thread`，与 pricing/balances 导出一致。

**守护测试**：`tests/unit/test_timezone_utils.py::test_naive_cst_datetime_str_does_not_equal_utc_to_cst`
（两个函数结果相差 8 小时，防止互相误用）+ `tests/integration/test_billing_import_export_api.py`
的 `test_export_invoices_time_columns_use_cst_wallclock` / `test_export_package_plans_time_columns_use_cst_wallclock`
（真实下载 xlsx，断言单元格可被 `datetime.strptime(value, "%Y-%m-%d %H:%M:%S")` 解析且 `microsecond == 0`）。

**相关**：`app/main.py::_force_cst_timezone`（进程级 TZ 兜底）、`utils/timezone.py` 模块 docstring 的时间流转图。

---

## API JSON 响应的时间字段同样必须显式选格式化函数

[来源: 2026-10-26 同步日志页「完成时间」比「创建时间」早 8 小时 — `sync_tasks.completed_at`
以 `01:09:21` 显示，而同一任务的 `created_at` 是 `09:09:00`]

上一节管的是 Excel 导出，**API JSON 序列化是同一规则的第二个盲区**——而且更危险：
导出的错日期只在下载的文件里，而 API 的错时间直接显示在页面上，且**同一接口里
两列会互相矛盾**（见下表实测）。根因是同一张表里混用两种列类型，而 `isoformat()`
对它们的输出语义完全不同：

| 列 | 类型 | DB 实际值 | `isoformat()` 输出 | 前端 `formatDate` 纯截断后 |
|---|---|---|---|---|
| `sync_tasks.created_at` | `timestamp without time zone` | `09:09:00.002931` | `2026-10-26T09:09:00.002931` | `2026-10-26 09:09:00` ✅ |
| `sync_tasks.completed_at` | `timestamptz` | `09:09:21.063551+08` | `2026-10-26T01:09:21.063551+00:00` | `2026-10-26 01:09:21` ❌ 早 8 小时 |

asyncpg 读 `timestamptz` 时**一律返回 UTC aware**（`tzinfo=timezone.utc`，与 PG 会话
时区无关），所以 `completed_at` 在 Python 侧就是 `01:09:21+00:00`——与 `created_at`
（naive CST 墙钟）表示**同一绝对时刻**，但序列化后相差 8 小时。用户在页面上看到
「先完成后创建」。

**规则**：
1. API 响应里的 datetime 字段，**先按列的时区语义选函数，再输出**——与 Excel 导出
   完全同一套决策：timestamptz → `utc_to_cst_datetime_str` / `utc_to_cst_date_str`；
   naive 墙钟列 → `naive_cst_datetime_str`。**禁止裸 `isoformat()`**。
2. 输出统一为 `"YYYY-MM-DD HH:MM:SS"`（无 `T`、无 `+00:00`、无微秒）。契约依据：
   前端多处（如 `views/system/SyncLogs.vue` 的 `formatDate`）只做
   `replace('T',' ').substring(0,19)` 纯截断，**不做时区转换**——带时区后缀会让
   UTC 时刻被当成 CST 墙钟显示。
3. **同一接口/同一实体输出多个时间列时，必须核对它们的相对关系**。可自查的强断言：
   终态任务的 `completed_at` 不得早于 `created_at`；`period_start <= period_end`。
   本次 bug 两列都是「对的」，只有相对关系错，单看任何一列都发现不了。
4. 例外：前端用 `new Date(...)` 解析的字段（`utils/formatters.ts::toDate` → `formatDate`
   /`formatDateTime`，以及 `UpgradeAnnouncementModal` 的 `toLocaleString` 显式带
   `timeZone:'Asia/Shanghai'`）**能**正确处理带时区后缀的 ISO 串，此时裸 `isoformat()`
   可不改。判断依据是**前端怎么解析这个字段**，不是「以前一直这么输出」。

**排查命令**（新增 timestamptz 列或改序列化时跑）：
```bash
# 1. 库里的 timestamptz 列全集
psql -d customer_platform -tAc "SELECT table_name||'.'||column_name FROM information_schema.columns \
  WHERE table_schema='public' AND data_type='timestamp with time zone' ORDER BY 1;"
# 2. 这些列的裸 isoformat 输出点（逐个人工判断前端解析方式）
cd backend && grep -rn "isoformat()" app/routes/ app/services/
```

**守护测试**：`tests/services/test_sync_task_service.py::TestTaskToDictTimezone`
（用实测 DB 数据构造：naive CST `created_at` + UTC aware `completed_at`，断言
`completed_at` 输出 CST 墙钟、且 `completed_at >= created_at`、无 `T`/`+`/`Z` 后缀）。

**相关**：`utils/timezone.py`（三个格式化函数）、`views/system/SyncLogs.vue::formatDate`
（纯截断，无时区转换）、`utils/formatters.ts::toDate`（`new Date()` 能转时区）。

---

## 外部 HTTP 客户端（httpx）新增约定：类 + 单例 + 工厂，异常吞掉返回 None/空

[来源: 2026-10-24 系统升级公告 — `services/github_updates.py` 新建]

新增调用外部 HTTP API 的客户端时，**仿 `services/external_api.py` 的 `ExternalAPIClient` 模式**，
不要自造风格：

```python
class XxxClient:
    def __init__(self):
        self.base_url = settings.xxx_base_url
        self.token = settings.xxx_token or None
        self.timeout = 15.0

    def _headers(self) -> Dict[str, str]: ...          # 同步方法，无 token 时省略 Authorization
    async def _get(self, path: str) -> Optional[dict]: # 统一入口：404 → warning + None；httpx.HTTPError → error + None
    async def get_xxx(self) -> List[Dict[str, Any]]: ...  # 业务方法，失败一律返回 [] / None（不抛）

xxx_client = XxxClient()                              # 模块级单例
def get_xxx_client() -> XxxClient:                    # 工厂函数（路由层经它取实例，便于测试 patch）
    return xxx_client
```

**要点**：
- 每次请求 `async with httpx.AsyncClient(timeout=...) as client:`（项目无共享 client 池，勿引连接池）。
- **降级不抛异常**：外部服务不可用/限流时返回 `None`/`[]`，由路由层决定是否缓存/兜底；
  配 `logger.error` 便于排查，用户侧静默。
- 配置走 `Settings` 字段（pydantic-settings 自动映射 `XXX_` 环境变量），默认值即本仓库，
  无需 `.env` 即可运行；`.env.example` 同步注释块。
- 缓存类只读端点：`cache_service.get(prefix)` 命中直接返回；**仅非空结果 `set`**，
  空结果（外部故障）不落缓存，下次请求可重试；TTL 登记进 `CacheService._ttl_config`。

## 陷阱：本地集成测试并发跑会互相污染，失败集合不可信

[来源: 2026-10-24 系统升级公告验收 — 同时跑多个 `pytest tests/integration` 进程]

集成/e2e 测试共享**同一个本地 Postgres/Redis 测试库**（`customer_platform_test` / DB 1）。
并行启动多个 pytest 进程会互相踩踏：用户表 Token 状态、白名单记录、缓存前缀内容被对方
清/改，产生**与本次改动无关**的失败（典型症状：`401 Unauthorized`、`KeyError: 'data'`、
`assert 404 == 200`）。

**规则**：
1. 同一时刻**只跑一个** pytest 进程；多 job 并发验证时其余 job 必须 `wait` 到前者结束。
2. 判定「改动是否引入回归」必须用**无并发窗口**的运行结果做对照：
   干净树（`git stash`）基线全过 + 带改动全过 = 无回归；两次都失败且失败集合相同 = 存量脆弱。
3. 存量顺序依赖模块（如 `tests/integration/test_balance_whitelist_routes.py` 单独跑会
   12 failed、随全套跑反而通过）**单独跑的结果同样不可信**——对照基线跑法必须一致
   （同样范围、同样顺序）。
4. 冒烟服务（`backend8000`/`frontend5173` 等）与 pytest 共用本地库/端口时同理，验证
   接口前先确认无并发测试在跑。
