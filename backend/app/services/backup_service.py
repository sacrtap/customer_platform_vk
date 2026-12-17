"""数据备份服务

提供数据库备份（pg_dump -Fc）、备份有效性校验（pg_restore --list）、
过期备份清理（清理前校验保留窗口内备份有效）、在线恢复（pg_restore 转 SQL +
psql 单事务 DROP SCHEMA public CASCADE 后导入，失败整体回滚）
与全流程任务留痕。

路径安全：备份文件名固定为 backup_YYYYMMDD_HHMMSS.dump，落 settings.backup_dir；
所有磁盘操作前解析绝对路径并校验位于 backup_dir 内（防路径穿越）。
"""

import asyncio
import logging
import os
import re
from datetime import date, timedelta
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.config import settings
from app.models.backup import BackupRecord, BackupScheduleConfig
from app.utils.timezone import cst_now, cst_today

logger = logging.getLogger(__name__)

BACKUP_TASK_NAME = "daily_backup"
BACKUP_FILE_PREFIX = "backup_"
BACKUP_FILE_SUFFIX = ".dump"
UPLOAD_FILE_PREFIX = "uploaded_"
_UPLOAD_SUFFIXES = (".dump", ".backup")
_DUMP_MAGIC = b"PGDMP"
# 上传文件的 pg_restore --list 校验在请求路径内同步等待，畸形归档不能把请求挂死
UPLOAD_INSPECT_TIMEOUT_SECONDS = 300
# pg_restore --list 的表行：`123; 1259 456 TABLE public customers user`；
# 排除 TABLE DATA 行；恢复只重建 public schema，其他 schema 的同名表不算数
_TABLE_ENTRY_RE = re.compile(r"^\d+; \d+ \d+ TABLE (?!DATA )")
_TABLE_NAME_RE = re.compile(r"^\d+; \d+ \d+ TABLE public (\S+)")
# 全库恢复会先 DROP SCHEMA public，导入无关/空归档等于清空业务库；
# 核心表缺失一律拒绝，把不可逆风险拦在创建恢复记录之前
_REQUIRED_DUMP_TABLES = frozenset({"users", "customers", "backup_records", "alembic_version"})
_ERROR_MESSAGE_MAX = 2000
# cleanup 记录 created_at 为 naive 墙钟（TimestampMixin: DateTime 无 tz），
# cst_now() 为 aware → 剥离 tzinfo 后比较（asyncpg 同样不接受 aware 参数）
_NAIVE_NOW = lambda: cst_now().replace(tzinfo=None)  # noqa: E731

# pg_restore --clean 会把全库序列值一并回滚到备份时点（pg_dump 导出的 setval），
# 恢复后任意表 INSERT 都会主键冲突。deptype='a' 命中 serial/identity 的自有序列；
# 第三参数保证空表下次 nextval 从 1 开始。
_SEQ_REPAIR_SQL = """
DO $$
DECLARE
    r RECORD;
    max_id BIGINT;
BEGIN
    FOR r IN
        SELECT t.relname AS table_name, a.attname AS column_name, s.relname AS seq_name
        FROM pg_class s
        JOIN pg_depend d ON d.objid = s.oid AND d.deptype = 'a'
        JOIN pg_class t ON t.oid = d.refobjid
        JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = d.refobjsubid
        WHERE s.relkind = 'S'
    LOOP
        EXECUTE format('SELECT COALESCE(MAX(%I), 0) FROM %I', r.column_name, r.table_name)
            INTO max_id;
        EXECUTE format('SELECT setval(%L, %s, %s)', r.seq_name, GREATEST(max_id, 1),
                       CASE WHEN max_id > 0 THEN 'true' ELSE 'false' END);
    END LOOP;
END $$;
"""


class BackupService:
    """数据备份服务"""

    def __init__(self, db: AsyncSession, session_factory=None):
        self.db = db
        # 恢复操作会 DROP 全库对象（含留痕表），终态写入需用新连接；
        # 与 InvoiceExcelService 同构，未提供时回退当前 session。
        self.session_factory = session_factory

    # ---------- 路径安全 ----------

    def _backup_root(self) -> Path:
        """备份根目录（绝对路径）"""
        return Path(settings.backup_dir).resolve()

    def _abs_path(self, file_path: str) -> Path:
        """相对路径 → 绝对路径，并校验位于 backup_dir 内（防路径穿越）"""
        root = self._backup_root()
        target = (root / file_path).resolve()
        if not target.is_relative_to(root):
            raise ValueError("备份文件路径非法")
        return target

    # ---------- 配置 ----------

    async def get_or_create_schedule_config(self) -> BackupScheduleConfig:
        """获取定时备份配置（不存在则创建默认行）"""
        result = await self.db.execute(
            select(BackupScheduleConfig).where(BackupScheduleConfig.task_name == BACKUP_TASK_NAME)
        )
        config = result.scalar_one_or_none()
        if config is None:
            config = BackupScheduleConfig(task_name=BACKUP_TASK_NAME)
            self.db.add(config)
            await self.db.commit()
            await self.db.refresh(config)
        return config

    # ---------- 留痕 ----------

    async def create_record(
        self,
        task_type: str,
        operator_id: int | None,
        file_path: str | None = None,
        backup_date: date | None = None,
    ) -> BackupRecord:
        """创建 pending 任务记录

        Args:
            task_type: daily_backup/manual_backup/cleanup/restore/local_restore
            operator_id: 操作人ID；定时任务为 None
            file_path: 备份相对路径（restore 传源备份路径）
            backup_date: 备份业务日期；backup 类缺省取 cst_today()，restore 由调用方传源日期
        """
        if backup_date is None and "backup" in task_type:
            backup_date = cst_today()

        record = BackupRecord(
            task_type=task_type,
            status="pending",
            file_path=file_path,
            backup_date=backup_date,
            operator_id=operator_id,
            started_at=cst_now(),
        )
        self.db.add(record)
        await self.db.commit()
        await self.db.refresh(record)
        # 序列化前显式加载 operator：async 会话中 relationship 懒加载会抛 MissingGreenlet
        await self.db.refresh(record, attribute_names=["operator"])
        return record

    async def _mark_running(self, record: BackupRecord) -> None:
        record.status = "running"
        await self.db.commit()

    async def _finalize(
        self,
        record: BackupRecord,
        *,
        success: bool,
        error_message: str | None = None,
        file_path: str | None = None,
        file_size_bytes: int | None = None,
        deleted_count: int | None = None,
        retention_check_passed: bool | None = None,
    ) -> BackupRecord:
        """写入终态并提交（成功/失败共用）"""
        record.status = "success" if success else "failed"
        completed_at = cst_now()
        record.completed_at = completed_at
        if record.started_at is not None:
            record.duration_seconds = int((completed_at - record.started_at).total_seconds())
        if file_path is not None:
            record.file_path = file_path
        if file_size_bytes is not None:
            record.file_size_bytes = file_size_bytes
        if deleted_count is not None:
            record.deleted_count = deleted_count
        if retention_check_passed is not None:
            record.retention_check_passed = retention_check_passed
        if error_message is not None:
            record.error_message = error_message[:_ERROR_MESSAGE_MAX]
        await self.db.commit()
        await self.db.refresh(record)
        return record

    def _snapshot(self, record: BackupRecord) -> dict:
        """留痕记录的字段快照（供短会话重插终态用）"""
        return {
            "id": record.id,
            "task_type": record.task_type,
            "file_path": record.file_path,
            "file_size_bytes": record.file_size_bytes,
            "backup_date": record.backup_date,
            "retention_check_passed": record.retention_check_passed,
            "deleted_count": record.deleted_count,
            "operator_id": record.operator_id,
            "started_at": record.started_at,
        }

    async def _write_final_state(
        self, snapshot: dict, *, success: bool, error_message: str | None
    ) -> None:
        """在**短会话**内写入任务终态（容忍留痕表被 pg_restore --clean 重建）

        pg_restore --clean 会 DROP 并重建全库对象，pending 留痕行随之消失，
        且原 session 的连接/事务状态已被破坏（greenlet 上下文失效）。
        因此必须用 session_factory 新开短会话（新连接）；
        先按 id UPDATE，匹配 0 行则按快照 INSERT，保证留痕连续。
        未提供工厂时（如测试）回退当前 session。
        """
        from sqlalchemy import insert, text, update

        completed_at = cst_now()
        started_at = snapshot.get("started_at")
        duration = None
        if started_at is not None:
            duration = int((completed_at - started_at).total_seconds())
        err_text = error_message[:_ERROR_MESSAGE_MAX] if error_message else None

        values = {
            "status": "success" if success else "failed",
            "completed_at": completed_at,
            "duration_seconds": duration,
            "error_message": err_text,
        }
        # created_at/updated_at 是 TIMESTAMP WITHOUT TIME ZONE（naive），
        # 而 completed_at 是 aware；显式剥离时区避免 asyncpg 编码失败。
        naive_now = completed_at.replace(tzinfo=None)

        async def _apply(db: AsyncSession) -> None:
            # 先写本条终态：序列修复/中间态收敛属于收尾动作，失败不能把主链路
            # 卡在 pending（否则活动闸门会锁死所有备份入口直到租约超时）。
            # 内容条件确保只更新「自己这条」：恢复后同 id 可能已是 dump 内的
            # 其它任务行，无内容校验会把别人的记录改成 restore/failed。
            result = await db.execute(
                update(BackupRecord)
                .where(
                    BackupRecord.id == snapshot["id"],
                    BackupRecord.task_type == snapshot["task_type"],
                    BackupRecord.file_path == snapshot.get("file_path"),
                )
                .values(**values)
            )
            if (result.rowcount or 0) == 0:  # pyright: ignore[reportAttributeAccessIssue]
                # 留痕行已随恢复重建消失：按快照重插。显式 id 可能与 dump 内既有
                # 记录重叠（恢复前序列小于 dump 内 max id），改由序列分配 id。
                row = {
                    **snapshot,
                    **values,
                    "created_at": naive_now,
                    "updated_at": naive_now,
                }
                row.pop("id", None)
                try:
                    await db.execute(insert(BackupRecord).values(**row))
                except IntegrityError:
                    # 恢复到的旧备份 users 表可能不含当前操作人 → operator_id 外键违反；
                    # 置空操作人重插，保住恢复结果留痕
                    await db.rollback()
                    row["operator_id"] = None
                    await db.execute(insert(BackupRecord).values(**row))
            await db.commit()

            if not success:
                return

            # 恢复（含半途失败的重建）会把全库序列回滚到备份时点，并按 dump 内容
            # 带回 pending/running 中间态；两者都在终态写入后单独收敛，失败仅记日志。
            try:
                await db.execute(text(_SEQ_REPAIR_SQL))
                await db.execute(
                    text(
                        "UPDATE backup_records SET status = 'failed',"
                        " error_message = '恢复操作重建数据库,该任务被中断',"
                        " completed_at = :now"
                        " WHERE status IN ('pending', 'running') AND id <> :own_id"
                    ),
                    {"now": completed_at, "own_id": snapshot["id"]},
                )
                await db.commit()
            except Exception as e:  # noqa: BLE001 -- 收尾失败不得影响终态留痕
                await db.rollback()
                logger.warning("恢复后的序列修复/中间态收敛失败（终态已写入）: %s", e)

        if self.session_factory is not None:
            async with self.session_factory() as fresh_db:
                await _apply(fresh_db)
        else:
            await _apply(self.db)

        logger.info(
            "恢复任务留痕已写入终态 id=%s status=%s",
            snapshot["id"],
            values["status"],
        )

    # ---------- 备份 ----------

    async def execute_backup(self, record_id: int) -> BackupRecord:
        """执行备份：pending → running → success/failed"""
        record = await self.db.get(BackupRecord, record_id)
        if record is None:
            raise ValueError(f"备份记录不存在: {record_id}")

        await self._mark_running(record)

        filename = f"{BACKUP_FILE_PREFIX}{cst_now().strftime('%Y%m%d_%H%M%S')}{BACKUP_FILE_SUFFIX}"
        dest_path = self._backup_root() / filename
        try:
            ok, error = await self._run_pg_dump(dest_path)
            if ok:
                return await self._finalize(
                    record,
                    success=True,
                    file_path=filename,
                    file_size_bytes=dest_path.stat().st_size,
                )
            return await self._finalize(record, success=False, error_message=error)
        except Exception as e:
            logger.error("执行备份失败: %s", e)
            return await self._finalize(record, success=False, error_message=str(e))

    async def _communicate_with_timeout(
        self,
        proc: asyncio.subprocess.Process,
        label: str,
        timeout_seconds: float | None = None,
    ) -> tuple[bool, bytes, bytes]:
        """等待子进程并施加卡死判定阈值

        超时必须 kill：仅把留痕记录收敛为 failed 并不会终止子进程，
        旧 pg_restore 继续提交会把后续写入回滚成旧快照。
        返回 (是否正常结束, stdout, stderr)；超时返回 (False, b"", 提示)。
        """
        timeout = (
            timeout_seconds
            if timeout_seconds is not None
            else settings.backup_task_timeout_minutes * 60
        )
        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
            return True, stdout, stderr
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            return False, b"", (f"{label} 超过 {timeout:.0f} 秒未完成，已终止").encode()

    async def _run_pg_dump(self, dest_path: Path) -> tuple[bool, str]:
        """pg_dump -Fc 整库备份；返回 (是否成功, 错误信息)"""
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        proc = await asyncio.create_subprocess_exec(
            "pg_dump",
            "-Fc",
            "-f",
            str(dest_path),
            settings.database_url,
            env={**os.environ},
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        finished, _, stderr = await self._communicate_with_timeout(proc, "pg_dump")
        if finished and proc.returncode == 0:
            return True, ""
        return False, (stderr or b"").decode("utf-8", errors="replace")

    # ---------- 清理 ----------

    async def validate_recent_backups(self, days: int) -> dict:
        """校验保留窗口内全部 success 备份文件存在且 pg_restore --list 通过

        Returns:
            {"passed": bool, "total": n, "valid": n, "invalid_records": [...], "missing": [...]}
        """
        import asyncio

        cutoff = _NAIVE_NOW() - timedelta(days=days)
        result = await self.db.execute(
            select(BackupRecord).where(
                BackupRecord.task_type.in_(["daily_backup", "manual_backup"]),
                BackupRecord.status == "success",
                BackupRecord.file_path.is_not(None),
                BackupRecord.created_at >= cutoff,
            )
        )
        records = result.scalars().all()

        invalid_records: list[dict] = []
        missing: list[dict] = []
        valid_count = 0

        for rec in records:
            assert rec.file_path is not None  # noqa: S101 -- 查询已过滤非空
            try:
                abs_path = self._abs_path(rec.file_path)
            except ValueError:
                invalid_records.append(
                    {"id": rec.id, "file_path": rec.file_path, "reason": "路径非法"}
                )
                continue

            if not abs_path.is_file():
                missing.append({"id": rec.id, "file_path": rec.file_path})
                continue

            proc = await asyncio.create_subprocess_exec(
                "pg_restore",
                "--list",
                str(abs_path),
                env={**os.environ},
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            await proc.communicate()
            if proc.returncode == 0:
                valid_count += 1
            else:
                invalid_records.append(
                    {
                        "id": rec.id,
                        "file_path": rec.file_path,
                        "reason": "pg_restore --list 校验失败",
                    }
                )

        return {
            # 窗口内 0 条成功备份同样视为校验未通过：备份连续失败时清理不得
            # 把仅存的旧备份也删掉，否则系统将无可恢复备份。
            "passed": len(records) > 0 and not invalid_records and not missing,
            "total": len(records),
            "valid": valid_count,
            "invalid_records": invalid_records,
            "missing": missing,
        }

    async def execute_cleanup(self) -> BackupRecord:
        """清理过期备份：先校验保留窗口内备份有效，通过才删除超期文件"""
        record = await self.create_record("cleanup", operator_id=None)
        await self._mark_running(record)

        try:
            check = await self.validate_recent_backups(settings.backup_retention_days)
            if not check["passed"]:
                if check["total"] == 0:
                    detail = "保留窗口内无成功备份，拒绝清理过期备份"
                else:
                    detail = (
                        f"保留窗口内备份校验未通过: {check['invalid_records'] + check['missing']}"
                    )
                return await self._finalize(
                    record,
                    success=False,
                    error_message=detail,
                    deleted_count=0,
                    retention_check_passed=False,
                )

            cutoff = _NAIVE_NOW() - timedelta(days=settings.backup_retention_days)
            result = await self.db.execute(
                select(BackupRecord).where(
                    BackupRecord.task_type.in_(["daily_backup", "manual_backup"]),
                    BackupRecord.status == "success",
                    BackupRecord.file_path.is_not(None),
                    BackupRecord.created_at < cutoff,
                )
            )
            stale_records = result.scalars().all()

            deleted_count = 0
            for rec in stale_records:
                assert rec.file_path is not None  # noqa: S101 -- 查询已过滤非空
                try:
                    abs_path = self._abs_path(rec.file_path)
                except ValueError:
                    logger.warning("清理跳过路径非法记录 id=%s path=%s", rec.id, rec.file_path)
                    continue
                abs_path.unlink(missing_ok=True)
                deleted_count += 1

            # 本地上传的 dump 是一次性恢复素材（无备份记录可依），按 mtime 超期回收
            root = self._backup_root()
            if root.is_dir():
                for path in root.glob(f"{UPLOAD_FILE_PREFIX}*{BACKUP_FILE_SUFFIX}"):
                    if path.stat().st_mtime < cutoff.timestamp():
                        path.unlink(missing_ok=True)
                        deleted_count += 1

            # 恢复进程被 OOM/SIGKILL 打断时 finally 不执行，系统临时目录可能残留
            # 整库明文 SQL（含用户表数据），同样按 mtime 超期回收
            import tempfile

            for path in Path(tempfile.gettempdir()).glob(".restore_*.sql"):
                try:
                    if path.stat().st_mtime < cutoff.timestamp():
                        path.unlink(missing_ok=True)
                        deleted_count += 1
                except OSError:
                    continue

            return await self._finalize(
                record,
                success=True,
                deleted_count=deleted_count,
                retention_check_passed=True,
            )
        except Exception as e:
            logger.error("执行备份清理失败: %s", e)
            return await self._finalize(record, success=False, error_message=str(e))

    # ---------- 恢复 ----------

    async def resolve_restorable_source(self, source_record_id: int) -> Path:
        """校验源备份可恢复并返回其绝对路径

        可恢复条件：daily_backup/manual_backup + status=success + file_path 非空
        + 文件存在 + 路径位于 backup_dir 内。
        """
        source = await self.db.get(BackupRecord, source_record_id)
        if source is None:
            raise ValueError("源备份记录不存在")
        if source.task_type not in ("daily_backup", "manual_backup"):
            raise ValueError("源备份不可恢复")
        if source.status != "success":
            raise ValueError("源备份不可恢复")
        if not source.file_path:
            raise ValueError("源备份不可恢复")
        try:
            abs_path = self._abs_path(source.file_path)
        except ValueError as e:
            raise ValueError("源备份不可恢复") from e
        if not abs_path.is_file():
            raise ValueError("源备份不可恢复")
        return abs_path

    # ---------- 本地上传恢复 ----------

    async def save_uploaded_dump(self, original_name: str | None, body: bytes) -> dict:
        """校验并落盘本地上传的备份文件（文件名由服务端生成，避免路径穿越）

        落盘走线程池：最大 ~95MiB 的同步写入会阻塞 Sanic 事件循环的全部请求。

        Returns:
            {"file_path": 相对路径, "file_size_bytes": 字节数}
        """
        if not body:
            raise ValueError("上传文件为空")
        if not (original_name or "").lower().endswith(_UPLOAD_SUFFIXES):
            raise ValueError("仅支持 .dump/.backup 格式的 PostgreSQL 备份文件")
        limit = settings.backup_upload_max_mb * 1024 * 1024
        if len(body) > limit:
            raise ValueError(f"文件大小超过 {settings.backup_upload_max_mb}MB 上限")
        if not body.startswith(_DUMP_MAGIC):
            raise ValueError("不是 PostgreSQL custom 格式备份（pg_dump -Fc）")

        root = self._backup_root()
        root.mkdir(parents=True, exist_ok=True)
        name = f"{UPLOAD_FILE_PREFIX}{cst_now():%Y%m%d_%H%M%S_%f}.dump"
        await asyncio.to_thread((root / name).write_bytes, body)
        return {"file_path": name, "file_size_bytes": len(body)}

    async def inspect_dump(self, file_path: str) -> dict:
        """用 pg_restore --list 校验备份文件可读，并统计包含的数据表数量"""
        abs_path = self._abs_path(file_path)
        if not abs_path.is_file():
            raise ValueError("备份文件不存在")

        proc = await asyncio.create_subprocess_exec(
            "pg_restore",
            "--list",
            str(abs_path),
            env={**os.environ},
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        # 归档来自用户上传：畸形/超大文件可能让 pg_restore 卡死，请求内等待必须有上限
        finished, stdout, stderr = await self._communicate_with_timeout(
            proc, "pg_restore --list", timeout_seconds=UPLOAD_INSPECT_TIMEOUT_SECONDS
        )
        if not finished or proc.returncode != 0:
            detail = (stderr or b"").decode("utf-8", errors="replace").strip()
            raise ValueError(f"pg_restore --list 校验失败: {detail[:200] or proc.returncode}")
        lines = stdout.decode("utf-8", errors="replace").splitlines()
        table_count = sum(1 for line in lines if _TABLE_ENTRY_RE.match(line))
        tables = {m.group(1) for line in lines if (m := _TABLE_NAME_RE.match(line)) is not None}
        # 全库恢复先 DROP SCHEMA public：空归档/无关库会直接把业务库清空且不可逆，
        # 必须在创建恢复记录前拦下
        missing = _REQUIRED_DUMP_TABLES - tables
        if missing:
            raise ValueError("备份文件缺少本系统核心表，拒绝恢复: " + ", ".join(sorted(missing)))
        return {"table_count": table_count, "file_size_bytes": abs_path.stat().st_size}

    def resolve_uploaded_source(self, file_path: str | None) -> Path:
        """上传文件必须是本页上传（uploaded_ 前缀）、位于 backup_dir 内且存在"""
        if not file_path or not file_path.startswith(UPLOAD_FILE_PREFIX):
            raise ValueError("仅支持恢复本页面上传的备份文件")
        abs_path = self._abs_path(file_path)
        if not abs_path.is_file():
            raise ValueError("备份文件不存在")
        return abs_path

    def delete_uploaded_dump(self, file_path: str) -> None:
        """删除上传文件（校验失败时清理，避免占用备份目录）"""
        try:
            self._abs_path(file_path).unlink(missing_ok=True)
        except ValueError:
            pass

    async def execute_restore(self, restore_record_id: int, abs_path: Path) -> BackupRecord:
        """对已创建的 restore 留痕记录执行 pg_restore --clean --if-exists

        pg_restore --clean 会 DROP 并重建全库对象（含 backup_records），留痕行随之消失，
        且当前 session 的连接/事务状态会被破坏。因此 `_run_pg_restore` 之后的
        终态写入**只用 session_factory 新开短会话**，不再触碰 self.db。
        """
        record = await self.db.get(BackupRecord, restore_record_id)
        if record is None:
            raise ValueError(f"恢复记录不存在: {restore_record_id}")

        # 取快照（必须在任何 DB 写操作前完成）
        snapshot = self._snapshot(record)

        try:
            await self._mark_running(record)
        except SQLAlchemyError as e:
            logger.warning("恢复留痕标记 running 失败（将继续执行恢复）: %s", e)

        try:
            ok, error = await self._run_pg_restore(abs_path)
        except Exception as e:
            logger.error("执行 pg_restore 失败: %s", e)
            ok, error = False, str(e)

        await self._write_final_state(snapshot, success=ok, error_message=error if not ok else None)
        return record

    async def _run_pg_restore(self, file_path: Path) -> tuple[bool, str]:
        """全库恢复：DROP SCHEMA + 导入在**同一事务**内执行；返回 (是否成功, 错误信息)

        pg_restore --clean 按 dump TOC 顺序发 DROP，遇到 FK 依赖 PK 时必然失败
        （cannot drop constraint customers_pkey ... daily_usage_customer_id_fkey
        depends on it），因此清理阶段改为整 schema 级联删除：先把 dump 转成纯 SQL，
        再由 psql --single-transaction 执行「DROP SCHEMA public CASCADE + CREATE
        SCHEMA public + 全部 SQL」，失败整体回滚，不留半恢复状态。
        --no-owner/--no-privileges：跨环境恢复不依赖 dump 源库角色与 ACL。
        lock_timeout：恢复与在线读写的锁竞争不容许无限等待（应用连接池会跟着排队）。
        中间 SQL 落系统临时目录：backup_dir 位于 /uploads 静态根内（免鉴权），
        内含整库明文数据的临时文件不能出现在那里。
        """
        import tempfile

        fd, sql_name = tempfile.mkstemp(prefix=".restore_", suffix=".sql")
        os.close(fd)
        sql_path = Path(sql_name)
        try:
            dump_proc = await asyncio.create_subprocess_exec(
                "pg_restore",
                "--no-owner",
                "--no-privileges",
                "-f",
                str(sql_path),
                str(file_path),
                env={**os.environ},
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            finished, _, dump_err = await self._communicate_with_timeout(dump_proc, "pg_restore")
            if not finished or dump_proc.returncode != 0:
                return False, (dump_err or b"").decode("utf-8", errors="replace")

            apply_proc = await asyncio.create_subprocess_exec(
                "psql",
                "-X",
                "-q",
                "-v",
                "ON_ERROR_STOP=1",
                "--single-transaction",
                "-d",
                settings.database_url,
                "-c",
                "SET lock_timeout='30s'; DROP SCHEMA IF EXISTS public CASCADE;"
                " CREATE SCHEMA public;",
                "-f",
                str(sql_path),
                env={**os.environ},
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            finished, _, apply_err = await self._communicate_with_timeout(apply_proc, "psql 恢复")
            if finished and apply_proc.returncode == 0:
                return True, ""
            return False, (apply_err or b"").decode("utf-8", errors="replace")
        finally:
            sql_path.unlink(missing_ok=True)

    # ---------- 查询 ----------

    async def has_active_task(self) -> bool:
        """是否存在进行中（pending/running）的备份类任务

        备份/恢复/清理任一进行中均视为占用：恢复的 pg_restore --clean 会
        DROP 全库对象，与并发的 pg_dump/清理存在对象消失冲突风险。

        启动超过 backup_task_timeout_minutes 仍无终态的 pending/running
        判定为僵尸（服务中断/进程崩溃后终态丢失，留痕永久滞留会锁死所有
        备份入口），检测到时顺手标记 failed 并放行——与
        SyncTaskService.create_task 的卡死判定同构。

        闸门契约见 .trellis/spec/backend/quality-guidelines.md
        「活动任务闸门与互斥锁」：时间窗单源为 settings.backup_task_timeout_minutes，
        列表接口把结果作为 active 返回前端。
        """
        timeout_threshold = cst_now() - timedelta(minutes=settings.backup_task_timeout_minutes)
        result = await self.db.execute(
            select(BackupRecord).where(BackupRecord.status.in_(("pending", "running")))
        )
        unfinished = result.scalars().all()

        truly_active = False
        stale_found = False
        for rec in unfinished:
            # started_at 为 aware timestamptz；缺失（极端脏数据）同样按僵尸处理。
            # 边界与 SyncTaskService 一致：恰好 threshold 分钟仍视为活跃
            if rec.started_at is not None and rec.started_at >= timeout_threshold:
                truly_active = True
            else:
                stale_found = True
                rec.status = "failed"
                rec.error_message = (
                    f"任务启动超过 {settings.backup_task_timeout_minutes} 分钟无终态，"
                    f"判定为卡死（服务中断或进程异常终止）并自动标记为失败"
                )
                rec.completed_at = cst_now()
                logger.warning(
                    "备份任务 %s 启动超过 %s 分钟无终态，标记为 failed",
                    rec.id,
                    settings.backup_task_timeout_minutes,
                )

        if stale_found:
            await self.db.commit()

        return truly_active

    async def list_records(
        self, page: int = 1, page_size: int = 20, task_type: str | None = None
    ) -> dict:
        """获取备份任务记录列表（分页）"""
        from sqlalchemy import desc as sa_desc

        # 必须先收敛僵尸再取列表：has_active_task 会把超时记录就地改为 failed，
        # 若在序列化之后才调用，同一响应会出现「list 仍 pending 但 active=false」，
        # 前端据 active 停轮询后界面会卡在那条永不刷新的记录上。
        active = await self.has_active_task()

        query = select(BackupRecord).options(selectinload(BackupRecord.operator))
        count_query = select(func.count(BackupRecord.id))

        if task_type:
            query = query.where(BackupRecord.task_type == task_type)
            count_query = count_query.where(BackupRecord.task_type == task_type)

        total_result = await self.db.execute(count_query)
        total = total_result.scalar() or 0

        offset = (page - 1) * page_size
        query = query.order_by(sa_desc(BackupRecord.created_at)).offset(offset).limit(page_size)

        result = await self.db.execute(query)
        records = result.scalars().all()

        return {
            "list": [self._record_to_dict(rec) for rec in records],
            "pagination": {"total": total, "page": page, "page_size": page_size},
            # 全局闸门状态（含僵尸收敛副作用），前端据此禁用入口并决定是否轮询
            "active": active,
        }

    async def get_record(self, record_id: int) -> BackupRecord:
        """获取单条任务记录"""
        result = await self.db.execute(
            select(BackupRecord)
            .options(selectinload(BackupRecord.operator))
            .where(BackupRecord.id == record_id)
        )
        record = result.scalar_one_or_none()
        if record is None:
            raise ValueError(f"记录不存在: {record_id}")
        return record

    @staticmethod
    def _record_to_dict(record: BackupRecord) -> dict:
        """序列化（UTC aware datetime → CST 展示串）"""
        from app.utils.timezone import naive_cst_datetime_str, utc_to_cst_datetime_str

        return {
            "id": record.id,
            "task_type": record.task_type,
            "status": record.status,
            "file_path": record.file_path,
            "file_size_bytes": record.file_size_bytes,
            "backup_date": record.backup_date.isoformat() if record.backup_date else None,
            "retention_check_passed": record.retention_check_passed,
            "deleted_count": record.deleted_count,
            "duration_seconds": record.duration_seconds,
            "error_message": record.error_message,
            "operator_id": record.operator_id,
            "operator_name": (
                (record.operator.real_name or record.operator.username) if record.operator else None
            ),
            "started_at": utc_to_cst_datetime_str(record.started_at),
            "completed_at": utc_to_cst_datetime_str(record.completed_at),
            # created_at 是 TimestampMixin 的 naive CST 墙钟列，不能再 astimezone（会 +8 小时）
            "created_at": naive_cst_datetime_str(record.created_at),
        }
