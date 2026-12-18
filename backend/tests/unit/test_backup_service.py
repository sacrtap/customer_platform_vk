"""BackupService 单元测试（mock pg_dump/pg_restore 子进程）"""

import asyncio
import os
from datetime import date, datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy.exc import IntegrityError

from app.config import settings
from app.models.backup import BackupRecord
from app.services.backup_service import BackupService


@pytest.fixture
def mock_db_session():
    """Mock 数据库会话"""
    session = MagicMock()
    session.execute = AsyncMock()
    session.add = MagicMock()
    session.commit = AsyncMock()
    session.refresh = AsyncMock()
    session.get = AsyncMock(return_value=None)
    return session


@pytest.fixture
def backup_service(mock_db_session):
    return BackupService(db=mock_db_session)


def make_proc(returncode: int, stderr: bytes = b"") -> MagicMock:
    """构造 mock 子进程（communicate 返回 (stdout, stderr)）"""
    proc = MagicMock()
    proc.returncode = returncode
    proc.communicate = AsyncMock(return_value=(b"", stderr))
    return proc


def make_record(**overrides) -> BackupRecord:
    """构造未持久化的 BackupRecord 实例（仅用于属性断言）"""
    defaults = {
        "task_type": "daily_backup",
        "status": "pending",
        "file_path": None,
        "file_size_bytes": None,
        "backup_date": date(2026, 10, 20),
        "retention_check_passed": None,
        "deleted_count": 0,
        "duration_seconds": None,
        "error_message": None,
        "operator_id": None,
        "started_at": datetime(2026, 10, 20, 2, 0, tzinfo=timezone(timedelta(hours=8))),
        "completed_at": None,
    }
    defaults.update(overrides)
    return BackupRecord(**defaults)


def make_short_session(rowcount: int = 1) -> MagicMock:
    """构造恢复后写终态用的短会话 mock"""
    session = MagicMock()
    session.commit = AsyncMock()
    result = MagicMock()
    result.rowcount = rowcount
    session.execute = AsyncMock(return_value=result)
    return session


def make_factory(short_session: MagicMock) -> MagicMock:
    """构造返回指定短会话的 session_factory mock（支持 async with）"""
    factory = MagicMock()
    factory.return_value.__aenter__ = AsyncMock(return_value=short_session)
    factory.return_value.__aexit__ = AsyncMock(return_value=None)
    return factory


def stmt_calls(session: MagicMock, kind: str) -> list:
    """筛出指定类型的语句调用（kind: insert/update）"""
    return [
        call
        for call in session.execute.call_args_list
        if getattr(call[0][0], "__visit_name__", "") == kind
    ]


class TestExecuteBackup:
    """execute_backup：pending → running → 终态"""

    async def test_backup_success_writes_file_path_and_size(
        self, backup_service, mock_db_session, tmp_path
    ):
        """pg_dump 成功 → 写 file_path/file_size_bytes/status=success"""
        record = make_record()
        mock_db_session.get = AsyncMock(return_value=record)

        dest_file = tmp_path / "backup_20261020_020000.dump"
        dest_file.write_bytes(b"x" * 2048)

        frozen = datetime(2026, 10, 20, 2, 0, 0, tzinfo=timezone(timedelta(hours=8)))
        with (
            patch.object(BackupService, "_backup_root", return_value=tmp_path),
            patch("app.services.backup_service.cst_now", return_value=frozen),
            patch("asyncio.create_subprocess_exec", new=AsyncMock(return_value=make_proc(0))),
        ):
            result = await backup_service.execute_backup(record_id=1)

        assert result.status == "success"
        assert result.file_path == "backup_20261020_020000.dump"
        assert result.file_size_bytes == 2048
        assert result.error_message is None
        assert result.completed_at is not None
        # running 与终态各一次 commit
        assert mock_db_session.commit.await_count == 2

    async def test_backup_failure_writes_error_message(
        self, backup_service, mock_db_session, tmp_path
    ):
        """pg_dump 非0 → status=failed + error_message=stderr"""
        record = make_record()
        mock_db_session.get = AsyncMock(return_value=record)

        with (
            patch.object(BackupService, "_backup_root", return_value=tmp_path),
            patch(
                "asyncio.create_subprocess_exec",
                new=AsyncMock(return_value=make_proc(1, stderr=b"pg_dump: connection refused")),
            ),
        ):
            result = await backup_service.execute_backup(record_id=1)

        assert result.status == "failed"
        assert "connection refused" in result.error_message
        assert result.file_path is None

    async def test_backup_missing_record_raises(self, backup_service, mock_db_session):
        """记录不存在 → ValueError"""
        mock_db_session.get = AsyncMock(return_value=None)
        with pytest.raises(ValueError, match="不存在"):
            await backup_service.execute_backup(record_id=999)


class TestValidateRecentBackups:
    """validate_recent_backups：近保留窗口备份文件存在且 pg_restore --list 通过"""

    @staticmethod
    def _mock_execute_returning(records):
        result = MagicMock()
        result.scalars.return_value.all.return_value = records
        return result

    async def test_all_valid_passes(self, backup_service, mock_db_session, tmp_path):
        """全部有效 → passed=True"""
        valid_file = tmp_path / "a.dump"
        valid_file.write_bytes(b"data")
        records = [make_record(id=1, file_path="a.dump")]

        mock_db_session.execute = AsyncMock(return_value=self._mock_execute_returning(records))

        with (
            patch.object(BackupService, "_backup_root", return_value=tmp_path),
            patch("asyncio.create_subprocess_exec", new=AsyncMock(return_value=make_proc(0))),
        ):
            result = await backup_service.validate_recent_backups(days=5)

        assert result["passed"] is True
        assert result["total"] == 1
        assert result["valid"] == 1
        assert result["invalid_records"] == []
        assert result["missing"] == []

    async def test_invalid_file_fails(self, backup_service, mock_db_session, tmp_path):
        """pg_restore --list 非0 → passed=False + invalid_records"""
        bad_file = tmp_path / "bad.dump"
        bad_file.write_bytes(b"corrupted")
        records = [
            make_record(id=1, file_path="bad.dump"),
            make_record(id=2, file_path="good.dump"),
        ]

        mock_db_session.execute = AsyncMock(return_value=self._mock_execute_returning(records))

        good_file = tmp_path / "good.dump"
        good_file.write_bytes(b"data")

        procs = [make_proc(1, stderr=b"pg_restore: error"), make_proc(0)]
        exec_mock = AsyncMock(side_effect=procs)

        with (
            patch.object(BackupService, "_backup_root", return_value=tmp_path),
            patch("asyncio.create_subprocess_exec", new=exec_mock),
        ):
            result = await backup_service.validate_recent_backups(days=5)

        assert result["passed"] is False
        assert result["valid"] == 1
        assert len(result["invalid_records"]) == 1
        assert result["invalid_records"][0]["id"] == 1

    async def test_missing_file_fails(self, backup_service, mock_db_session, tmp_path):
        """文件缺失 → passed=False + missing"""
        records = [make_record(id=1, file_path="gone.dump")]
        mock_db_session.execute = AsyncMock(return_value=self._mock_execute_returning(records))

        with patch.object(BackupService, "_backup_root", return_value=tmp_path):
            result = await backup_service.validate_recent_backups(days=5)

        assert result["passed"] is False
        assert len(result["missing"]) == 1
        assert result["missing"][0]["id"] == 1

    async def test_path_traversal_rejected(self, backup_service, mock_db_session, tmp_path):
        """路径穿越 → 计入 invalid_records，不读文件"""
        records = [make_record(id=1, file_path="../../etc/passwd")]
        mock_db_session.execute = AsyncMock(return_value=self._mock_execute_returning(records))

        with (
            patch.object(BackupService, "_backup_root", return_value=tmp_path),
            patch("asyncio.create_subprocess_exec", new=AsyncMock()) as exec_mock,
        ):
            result = await backup_service.validate_recent_backups(days=5)

        assert result["passed"] is False
        assert result["invalid_records"][0]["reason"] == "路径非法"
        exec_mock.assert_not_called()

    async def test_empty_window_fails(self, backup_service, mock_db_session, tmp_path):
        """保留窗口内 0 条成功备份 → passed=False（备份连续失败时不得清理旧备份）"""
        mock_db_session.execute = AsyncMock(return_value=self._mock_execute_returning([]))

        with patch.object(BackupService, "_backup_root", return_value=tmp_path):
            result = await backup_service.validate_recent_backups(days=5)

        assert result["passed"] is False
        assert result["total"] == 0


class TestExecuteCleanup:
    """execute_cleanup：校验通过才删除超期文件"""

    @staticmethod
    def _mock_execute_returning(records):
        result = MagicMock()
        result.scalars.return_value.all.return_value = records
        return result

    async def test_cleanup_reclaims_stale_uploaded_dumps(
        self, backup_service, mock_db_session, tmp_path
    ):
        """上传的 dump 无备份记录可依：按 mtime 超期回收，新鲜文件保留"""
        stale_upload = tmp_path / "uploaded_20261001_000000_000000.dump"
        stale_upload.write_bytes(b"old")
        old_ts = (datetime.now() - timedelta(days=10)).timestamp()
        os.utime(stale_upload, (old_ts, old_ts))
        fresh_upload = tmp_path / "uploaded_20261217_000000_000000.dump"
        fresh_upload.write_bytes(b"new")

        mock_db_session.execute = AsyncMock(return_value=self._mock_execute_returning([]))

        with (
            patch.object(BackupService, "_backup_root", return_value=tmp_path),
            patch.object(
                BackupService,
                "validate_recent_backups",
                new=AsyncMock(
                    return_value={
                        "passed": True,
                        "total": 1,
                        "valid": 1,
                        "invalid_records": [],
                        "missing": [],
                    }
                ),
            ),
        ):
            result = await backup_service.execute_cleanup()

        assert result.status == "success"
        assert result.deleted_count == 1
        assert not stale_upload.exists()
        assert fresh_upload.exists()

    async def test_cleanup_deletes_stale_files_when_validation_passes(
        self, backup_service, mock_db_session, tmp_path
    ):
        """校验通过 → 删除 >5天 文件 + deleted_count>0 + retention_check_passed=True"""
        stale_file = tmp_path / "stale.dump"
        stale_file.write_bytes(b"old")
        stale_record = make_record(id=1, file_path="stale.dump")

        # validate_recent_backups 已 patch（不查库），execute 只服务于超期记录查询
        stale_result = self._mock_execute_returning([stale_record])
        mock_db_session.execute = AsyncMock(return_value=stale_result)

        with (
            patch.object(BackupService, "_backup_root", return_value=tmp_path),
            patch.object(
                BackupService,
                "validate_recent_backups",
                new=AsyncMock(
                    return_value={
                        "passed": True,
                        "total": 1,
                        "valid": 1,
                        "invalid_records": [],
                        "missing": [],
                    }
                ),
            ),
        ):
            result = await backup_service.execute_cleanup()

        assert result.task_type == "cleanup"
        assert result.status == "success"
        assert result.deleted_count == 1
        assert result.retention_check_passed is True
        assert not stale_file.exists()

    async def test_cleanup_skips_deletion_when_validation_fails(
        self, backup_service, mock_db_session, tmp_path
    ):
        """校验失败 → 不删任何文件 + retention_check_passed=False + status=failed"""
        stale_file = tmp_path / "stale.dump"
        stale_file.write_bytes(b"old")
        stale_record = make_record(id=1, file_path="stale.dump")

        mock_db_session.execute = AsyncMock(
            return_value=self._mock_execute_returning([stale_record])
        )

        with (
            patch.object(BackupService, "_backup_root", return_value=tmp_path),
            patch.object(
                BackupService,
                "validate_recent_backups",
                new=AsyncMock(
                    return_value={
                        "passed": False,
                        "total": 1,
                        "valid": 0,
                        "invalid_records": [
                            {
                                "id": 9,
                                "file_path": "bad.dump",
                                "reason": "pg_restore --list 校验失败",
                            }
                        ],
                        "missing": [],
                    }
                ),
            ),
        ):
            result = await backup_service.execute_cleanup()

        assert result.status == "failed"
        assert result.retention_check_passed is False
        assert result.deleted_count == 0
        assert stale_file.exists()
        assert "校验未通过" in result.error_message

    async def test_cleanup_refuses_when_no_recent_backups(
        self, backup_service, mock_db_session, tmp_path
    ):
        """窗口内无成功备份（total=0）→ 拒绝清理，超期文件保留"""
        stale_file = tmp_path / "stale.dump"
        stale_file.write_bytes(b"old")

        mock_db_session.execute = AsyncMock(
            return_value=self._mock_execute_returning([make_record(id=1, file_path="stale.dump")])
        )

        with (
            patch.object(BackupService, "_backup_root", return_value=tmp_path),
            patch.object(
                BackupService,
                "validate_recent_backups",
                new=AsyncMock(
                    return_value={
                        "passed": False,
                        "total": 0,
                        "valid": 0,
                        "invalid_records": [],
                        "missing": [],
                    }
                ),
            ),
        ):
            result = await backup_service.execute_cleanup()

        assert result.status == "failed"
        assert result.deleted_count == 0
        assert result.retention_check_passed is False
        assert stale_file.exists()
        assert "无成功备份" in result.error_message


class TestExecuteRestore:
    """execute_restore：源备份校验 + pg_restore 终态"""

    async def test_resolve_source_success(self, backup_service, mock_db_session, tmp_path):
        """可恢复源 → 返回绝对路径"""
        source_file = tmp_path / "src.dump"
        source_file.write_bytes(b"data")
        source = make_record(id=5, task_type="daily_backup", status="success", file_path="src.dump")
        mock_db_session.get = AsyncMock(return_value=source)

        with patch.object(BackupService, "_backup_root", return_value=tmp_path):
            resolved = await backup_service.resolve_restorable_source(5)

        assert resolved == (tmp_path / "src.dump").resolve()

    async def test_restore_success(self, mock_db_session, tmp_path):
        """pg_restore returncode 0 → 终态写入 success，源文件不被破坏"""
        source_file = tmp_path / "src.dump"
        source_file.write_bytes(b"data")
        restore_record = make_record(
            id=20, task_type="restore", operator_id=1, file_path="src.dump"
        )
        mock_db_session.get = AsyncMock(return_value=restore_record)

        short_session = make_short_session(rowcount=1)
        service = BackupService(db=mock_db_session, session_factory=make_factory(short_session))

        exec_mock = AsyncMock(return_value=make_proc(0))
        with (
            patch.object(BackupService, "_backup_root", return_value=tmp_path),
            patch("asyncio.create_subprocess_exec", new=exec_mock),
        ):
            await service.execute_restore(20, source_file)

        # 终态由短会话按 id 更新（留痕表可能已被恢复操作重建）
        update_calls = stmt_calls(short_session, "update")
        assert len(update_calls) == 1
        assert update_calls[0][0][0].table.name == "backup_records"
        short_session.commit.assert_awaited()
        # 源备份文件不被恢复操作修改/删除
        assert source_file.exists()
        # 两段式：pg_restore 只转 SQL（不再 --clean），psql 单事务 DROP SCHEMA + 导入
        assert exec_mock.await_count == 2
        dump_argv, apply_argv = (call[0] for call in exec_mock.call_args_list)
        assert {"--no-owner", "--no-privileges"} <= set(dump_argv)
        assert "--clean" not in dump_argv
        assert "--single-transaction" in apply_argv
        # 恢复与在线读写争锁时快速失败，避免应用连接池整体排队
        assert any("lock_timeout" in arg for arg in apply_argv)
        assert any("DROP SCHEMA IF EXISTS public CASCADE" in arg for arg in apply_argv)
        # 中间 SQL 文件不残留
        assert list(tmp_path.glob(".restore_*.sql")) == []

    async def test_communicate_with_timeout_kills_subprocess(self, backup_service):
        """子进程超时必须 kill：仅收敛留痕不会终止旧恢复进程"""
        proc = MagicMock()
        proc.communicate = AsyncMock(side_effect=asyncio.TimeoutError)
        proc.kill = MagicMock()
        proc.wait = AsyncMock()

        with patch.object(settings, "backup_task_timeout_minutes", 0):
            finished, stdout, message = await backup_service._communicate_with_timeout(
                proc, "psql 恢复"
            )

        assert finished is False
        assert stdout == b""
        assert "已终止" in message.decode()
        proc.kill.assert_called_once()
        proc.wait.assert_awaited()

    async def test_restore_helper_failure_keeps_final_state(self, mock_db_session, tmp_path):
        """序列修复/中间态收敛失败只记日志：终态已提交，任务不会卡在 pending"""
        source_file = tmp_path / "src.dump"
        source_file.write_bytes(b"data")
        restore_record = make_record(
            id=20, task_type="restore", operator_id=1, file_path="src.dump"
        )
        mock_db_session.get = AsyncMock(return_value=restore_record)

        update_result = MagicMock()
        update_result.rowcount = 1
        short_session = MagicMock()
        short_session.commit = AsyncMock()
        short_session.rollback = AsyncMock()
        short_session.execute = AsyncMock(
            side_effect=[update_result, RuntimeError("sequence repair failed")]
        )
        service = BackupService(db=mock_db_session, session_factory=make_factory(short_session))

        with (
            patch.object(BackupService, "_backup_root", return_value=tmp_path),
            patch("asyncio.create_subprocess_exec", new=AsyncMock(return_value=make_proc(0))),
        ):
            await service.execute_restore(20, source_file)

        # 终态已提交；收尾失败被 rollback + 日志吞掉，不向调用方抛出
        assert stmt_calls(short_session, "update")
        short_session.commit.assert_awaited()
        short_session.rollback.assert_awaited()

    async def test_restore_failure_writes_error_message(self, mock_db_session, tmp_path):
        """pg_restore 非0 → 终态写入 failed + error_message"""
        source_file = tmp_path / "src.dump"
        source_file.write_bytes(b"data")
        restore_record = make_record(
            id=20, task_type="restore", operator_id=1, file_path="src.dump"
        )
        mock_db_session.get = AsyncMock(return_value=restore_record)

        short_session = make_short_session(rowcount=1)
        service = BackupService(db=mock_db_session, session_factory=make_factory(short_session))

        exec_mock = AsyncMock(return_value=make_proc(1, stderr=b"pg_restore: fatal"))
        with (
            patch.object(BackupService, "_backup_root", return_value=tmp_path),
            patch("asyncio.create_subprocess_exec", new=exec_mock),
        ):
            await service.execute_restore(20, source_file)

        update_stmt = stmt_calls(short_session, "update")[0][0][0]
        # 终态 UPDATE 携带 failed 状态与错误信息
        params = update_stmt.compile().params
        assert params["status"] == "failed"
        assert "fatal" in params["error_message"]
        # 失败路径只写终态：序列修复/中间态收敛属于成功收尾，失败时不执行
        assert stmt_calls(short_session, "textclause") == []
        # dump 转 SQL 失败即终止，不再调用 psql；不依赖 dump 源库角色
        assert exec_mock.await_count == 1
        argv = exec_mock.call_args[0]
        assert {"--no-owner", "--no-privileges"} <= set(argv)
        assert "--clean" not in argv
        # 中间 SQL 文件已清理
        assert list(tmp_path.glob(".restore_*.sql")) == []

    async def test_restore_reinserts_record_when_table_dropped(self, mock_db_session, tmp_path):
        """留痕表被 pg_restore --clean 重建导致 UPDATE 0 行时，重新 INSERT 终态行

        回归：恢复清空全库（含 backup_records），pending 留痕行随之消失，
        UPDATE 匹配 0 行；此时必须按快照 INSERT 重插，保证留痕不丢。
        """
        source_file = tmp_path / "src.dump"
        source_file.write_bytes(b"data")
        restore_record = make_record(
            id=20, task_type="restore", operator_id=1, file_path="src.dump"
        )
        mock_db_session.get = AsyncMock(return_value=restore_record)

        # 短会话：模拟留痕行已被删（rowcount=0）→ 必须走 INSERT 重插
        short_session = make_short_session(rowcount=0)
        service = BackupService(db=mock_db_session, session_factory=make_factory(short_session))

        with (
            patch.object(BackupService, "_backup_root", return_value=tmp_path),
            patch("asyncio.create_subprocess_exec", new=AsyncMock(return_value=make_proc(0))),
        ):
            await service.execute_restore(20, source_file)

        # UPDATE 未命中 → 按快照重插终态行
        insert_calls = stmt_calls(short_session, "insert")
        assert len(insert_calls) == 1
        insert_stmt = insert_calls[0][0][0]
        assert insert_stmt.table.name == "backup_records"
        params = insert_stmt.compile().params
        # id 由序列分配：恢复前序列可能小于 dump 内 max id，显式 id 会主键冲突
        assert "id" not in params
        assert params["status"] == "success"
        short_session.commit.assert_awaited()

    async def test_restore_repairs_sequences(self, mock_db_session, tmp_path):
        """恢复成功后先重置全库序列（setval DO 块），再写终态"""
        source_file = tmp_path / "src.dump"
        source_file.write_bytes(b"data")
        restore_record = make_record(
            id=20, task_type="restore", operator_id=1, file_path="src.dump"
        )
        mock_db_session.get = AsyncMock(return_value=restore_record)

        short_session = make_short_session(rowcount=1)
        service = BackupService(db=mock_db_session, session_factory=make_factory(short_session))

        with (
            patch.object(BackupService, "_backup_root", return_value=tmp_path),
            patch("asyncio.create_subprocess_exec", new=AsyncMock(return_value=make_proc(0))),
        ):
            await service.execute_restore(20, source_file)

        # 终态写入优先：序列修复与中间态收敛在终态提交之后单独执行
        text_stmts = [call[0][0] for call in stmt_calls(short_session, "textclause")]
        assert len(text_stmts) == 2
        assert "setval" in str(text_stmts[0])
        # 恢复后残留的 pending/running 中间态必须收敛，否则活动闸门锁定 30 分钟
        assert "UPDATE backup_records" in str(text_stmts[1])
        # 终态提交 + 收尾提交
        assert short_session.commit.await_count >= 2

    async def test_restore_reinsert_falls_back_when_operator_fk_violates(
        self, mock_db_session, tmp_path
    ):
        """旧备份 users 表不含当前操作人 → FK 违反时置空 operator_id 重插"""
        source_file = tmp_path / "src.dump"
        source_file.write_bytes(b"data")
        restore_record = make_record(
            id=20, task_type="restore", operator_id=99, file_path="src.dump"
        )
        mock_db_session.get = AsyncMock(return_value=restore_record)

        update_result = MagicMock()
        update_result.rowcount = 0
        short_session = MagicMock()
        short_session.commit = AsyncMock()
        short_session.rollback = AsyncMock()
        short_session.execute = AsyncMock(
            side_effect=[
                update_result,  # 内容条件 UPDATE 未命中（记录已随恢复重建消失）
                IntegrityError("stmt", {}, Exception("fk")),  # 首次 INSERT 外键违反
                MagicMock(),  # 置空 operator_id 重插
                MagicMock(),  # 序列修复 DO 块（终态提交后的收尾步骤）
                MagicMock(),  # 收敛恢复时点残留的 pending/running 行
            ]
        )
        service = BackupService(db=mock_db_session, session_factory=make_factory(short_session))

        with (
            patch.object(BackupService, "_backup_root", return_value=tmp_path),
            patch("asyncio.create_subprocess_exec", new=AsyncMock(return_value=make_proc(0))),
        ):
            await service.execute_restore(20, source_file)

        short_session.rollback.assert_awaited()
        insert_calls = stmt_calls(short_session, "insert")
        assert len(insert_calls) == 2
        assert insert_calls[0][0][0].compile().params["operator_id"] == 99
        retried = insert_calls[1][0][0].compile().params
        assert retried["operator_id"] is None
        assert "id" not in retried
        assert retried["status"] == "success"

    @pytest.mark.parametrize(
        "overrides",
        [
            {"task_type": "cleanup"},
            {"status": "failed"},
            {"status": "pending"},
            {"file_path": None},
        ],
    )
    async def test_resolve_unrestorable_source_raises(
        self, backup_service, mock_db_session, tmp_path, overrides
    ):
        """源记录非 success 备份 / 无文件路径 → ValueError"""
        source = make_record(id=5, **overrides)
        mock_db_session.get = AsyncMock(return_value=source)

        with patch.object(BackupService, "_backup_root", return_value=tmp_path):
            with pytest.raises(ValueError, match="源备份不可恢复"):
                await backup_service.resolve_restorable_source(5)

    async def test_resolve_missing_file_raises(self, backup_service, mock_db_session, tmp_path):
        """源备份文件不存在 → ValueError"""
        source = make_record(
            id=5, task_type="daily_backup", status="success", file_path="gone.dump"
        )
        mock_db_session.get = AsyncMock(return_value=source)

        with patch.object(BackupService, "_backup_root", return_value=tmp_path):
            with pytest.raises(ValueError, match="源备份不可恢复"):
                await backup_service.resolve_restorable_source(5)

    async def test_resolve_path_traversal_raises(self, backup_service, mock_db_session, tmp_path):
        """源备份路径越界 → ValueError"""
        source = make_record(
            id=5, task_type="daily_backup", status="success", file_path="../../../etc/passwd"
        )
        mock_db_session.get = AsyncMock(return_value=source)

        with patch.object(BackupService, "_backup_root", return_value=tmp_path):
            with pytest.raises(ValueError, match="源备份不可恢复"):
                await backup_service.resolve_restorable_source(5)


class TestPathSafety:
    """_abs_path 路径穿越防护"""

    def test_relative_path_inside_root(self, backup_service, tmp_path):
        with patch.object(BackupService, "_backup_root", return_value=tmp_path):
            resolved = backup_service._abs_path("backup_20261020.dump")
        assert resolved == (tmp_path / "backup_20261020.dump").resolve()

    @pytest.mark.parametrize(
        "bad_path",
        ["../outside.dump", "../../etc/passwd", "subdir/../../outside.dump"],
    )
    def test_traversal_rejected(self, backup_service, tmp_path, bad_path):
        with patch.object(BackupService, "_backup_root", return_value=tmp_path):
            with pytest.raises(ValueError, match="路径非法"):
                backup_service._abs_path(bad_path)


class TestListRecords:
    """list_records 分页与筛选"""

    async def test_list_returns_pagination(self, backup_service, mock_db_session):
        records = [make_record(id=1), make_record(id=2, task_type="cleanup")]

        count_result = MagicMock()
        count_result.scalar.return_value = 2
        data_result = MagicMock()
        data_result.scalars.return_value.all.return_value = records
        mock_db_session.execute = AsyncMock(side_effect=[count_result, data_result])

        with patch.object(BackupService, "has_active_task", new=AsyncMock(return_value=False)):
            result = await backup_service.list_records(page=1, page_size=20)

        assert result["pagination"] == {"total": 2, "page": 1, "page_size": 20}
        assert len(result["list"]) == 2
        assert result["list"][0]["id"] == 1
        assert result["list"][0]["backup_date"] == "2026-10-20"

    async def test_list_with_task_type_filter_passes_condition(
        self, backup_service, mock_db_session
    ):
        """task_type 筛选条件进入 SQL（捕获编译语句断言）"""
        from sqlalchemy.dialects import postgresql

        count_result = MagicMock()
        count_result.scalar.return_value = 0
        data_result = MagicMock()
        data_result.scalars.return_value.all.return_value = []
        mock_db_session.execute = AsyncMock(side_effect=[count_result, data_result])

        with patch.object(BackupService, "has_active_task", new=AsyncMock(return_value=False)):
            await backup_service.list_records(page=1, page_size=20, task_type="cleanup")

        count_stmt = mock_db_session.execute.call_args_list[0][0][0]
        sql = str(count_stmt.compile(dialect=postgresql.dialect()))
        assert "backup_records.task_type = " in sql

    async def test_list_serializes_operator_name(self, backup_service, mock_db_session):
        """列表序列化带出 operator_name（real_name 优先，username 兜底）"""
        from app.models.users import User

        record = make_record(id=3, task_type="manual_backup", operator_id=1)
        record.operator = User(id=1, username="zhangsan", real_name="张三")

        count_result = MagicMock()
        count_result.scalar.return_value = 1
        data_result = MagicMock()
        data_result.scalars.return_value.all.return_value = [record]
        mock_db_session.execute = AsyncMock(side_effect=[count_result, data_result])

        with patch.object(BackupService, "has_active_task", new=AsyncMock(return_value=False)):
            result = await backup_service.list_records(page=1, page_size=20)

        assert result["list"][0]["operator_name"] == "张三"

    async def test_list_includes_active_flag(self, backup_service, mock_db_session):
        """列表带出全局活跃闸门状态（前端据此禁用入口并决定轮询）"""
        count_result = MagicMock()
        count_result.scalar.return_value = 0
        data_result = MagicMock()
        data_result.scalars.return_value.all.return_value = []
        mock_db_session.execute = AsyncMock(side_effect=[count_result, data_result])

        with patch.object(BackupService, "has_active_task", new=AsyncMock(return_value=True)):
            result = await backup_service.list_records(page=1, page_size=20)

        assert result["active"] is True


class TestHasActiveTask:
    """has_active_task：pending/running 探测 + 30 分钟卡死判定"""

    FROZEN_NOW = datetime(2026, 10, 20, 12, 0, 0, tzinfo=timezone(timedelta(hours=8)))

    def _stub_records(self, mock_db_session, records):
        """mock db.execute 返回指定 pending/running 记录列表"""
        result = MagicMock()
        result.scalars.return_value.all.return_value = records
        mock_db_session.execute = AsyncMock(return_value=result)

    async def test_active_task_within_window_returns_true(self, backup_service, mock_db_session):
        """窗口内（<30min）的 running → True 且不改状态"""
        record = make_record(
            id=1,
            status="running",
            started_at=datetime(2026, 10, 20, 11, 45, tzinfo=timezone(timedelta(hours=8))),
        )
        self._stub_records(mock_db_session, [record])

        with patch("app.services.backup_service.cst_now", return_value=self.FROZEN_NOW):
            assert await backup_service.has_active_task() is True

        assert record.status == "running"
        mock_db_session.commit.assert_not_awaited()

    async def test_stale_task_marked_failed_and_returns_false(
        self, backup_service, mock_db_session
    ):
        """超 30 分钟无终态的 running → False 且顺手标记 failed（防僵尸锁死入口）"""
        record = make_record(
            id=2,
            status="running",
            started_at=datetime(2026, 10, 20, 11, 0, tzinfo=timezone(timedelta(hours=8))),
        )
        self._stub_records(mock_db_session, [record])

        with patch("app.services.backup_service.cst_now", return_value=self.FROZEN_NOW):
            assert await backup_service.has_active_task() is False

        assert record.status == "failed"
        assert "卡死" in record.error_message
        assert record.completed_at == self.FROZEN_NOW
        mock_db_session.commit.assert_awaited_once()

    async def test_missing_started_at_treated_as_stale(self, backup_service, mock_db_session):
        """started_at 缺失（脏数据）→ 按僵尸标记 failed"""
        record = make_record(id=3, status="pending", started_at=None)
        self._stub_records(mock_db_session, [record])

        with patch("app.services.backup_service.cst_now", return_value=self.FROZEN_NOW):
            assert await backup_service.has_active_task() is False

        assert record.status == "failed"
        mock_db_session.commit.assert_awaited_once()

    async def test_no_unfinished_returns_false(self, backup_service, mock_db_session):
        """无 pending/running → False 且不写库"""
        self._stub_records(mock_db_session, [])

        assert await backup_service.has_active_task() is False
        mock_db_session.commit.assert_not_awaited()

    async def test_mixed_keeps_active_and_marks_stale(self, backup_service, mock_db_session):
        """混合场景：窗口内任务保持占用，超期任务被顺手标记 failed"""
        active = make_record(
            id=4,
            status="running",
            started_at=datetime(2026, 10, 20, 11, 50, tzinfo=timezone(timedelta(hours=8))),
        )
        stale = make_record(
            id=5,
            status="pending",
            started_at=datetime(2026, 10, 20, 10, 0, tzinfo=timezone(timedelta(hours=8))),
        )
        self._stub_records(mock_db_session, [active, stale])

        with patch("app.services.backup_service.cst_now", return_value=self.FROZEN_NOW):
            assert await backup_service.has_active_task() is True

        assert active.status == "running"
        assert stale.status == "failed"
        mock_db_session.commit.assert_awaited_once()

    async def test_exactly_threshold_still_active(self, backup_service, mock_db_session):
        """恰好等于 30 分钟阈值 → 仍视为活跃（spec 强制边界语义：>= 为活跃）"""
        record = make_record(
            id=6,
            status="running",
            started_at=self.FROZEN_NOW - timedelta(minutes=30),
        )
        self._stub_records(mock_db_session, [record])

        with patch("app.services.backup_service.cst_now", return_value=self.FROZEN_NOW):
            assert await backup_service.has_active_task() is True

        assert record.status == "running"
        mock_db_session.commit.assert_not_awaited()


class TestRecordToDict:
    """_record_to_dict：操作人姓名序列化"""

    def test_operator_name_uses_real_name(self):
        from app.models.users import User

        record = make_record(id=5, operator_id=1)
        record.operator = User(id=1, username="zhangsan", real_name="张三")

        data = BackupService._record_to_dict(record)

        assert data["operator_id"] == 1
        assert data["operator_name"] == "张三"

    def test_operator_name_falls_back_to_username(self):
        """real_name 为空时回退 username"""
        from app.models.users import User

        record = make_record(id=6, operator_id=2)
        record.operator = User(id=2, username="lisi", real_name=None)

        data = BackupService._record_to_dict(record)

        assert data["operator_name"] == "lisi"

    def test_operator_name_none_for_system_task(self):
        """定时任务 operator_id 为 None → operator_name 为 None（前端显示「系统自动」）"""
        record = make_record(id=7, operator_id=None)

        data = BackupService._record_to_dict(record)

        assert data["operator_name"] is None

    def test_created_at_uses_naive_wall_clock(self):
        """created_at 为 naive CST 墙钟列 → 不得再 +8 小时"""
        record = make_record(id=8)
        record.created_at = datetime(2026, 10, 20, 19, 40, 36)

        data = BackupService._record_to_dict(record)

        assert data["created_at"] == "2026-10-20 19:40:36"


class TestUploadedDump:
    """本地上传 dump:落盘校验、pg_restore --list 检查、恢复前路径校验"""

    MAGIC = b"PGDMP\x01\x0e"

    @staticmethod
    def make_proc_full(returncode: int, stdout: bytes = b"", stderr: bytes = b""):
        proc = MagicMock()
        proc.returncode = returncode
        proc.communicate = AsyncMock(return_value=(stdout, stderr))
        return proc

    async def test_save_uploaded_dump_writes_server_named_file(self, backup_service, tmp_path):
        """上传文件名由服务端生成(uploaded_ 前缀),不采用客户端原名"""
        with patch.object(BackupService, "_backup_root", return_value=tmp_path):
            saved = await backup_service.save_uploaded_dump("local.dump", self.MAGIC + b"x" * 32)

        assert saved["file_path"].startswith("uploaded_")
        assert saved["file_path"].endswith(".dump")
        assert saved["file_size_bytes"] == len(self.MAGIC) + 32
        assert (tmp_path / saved["file_path"]).is_file()

    async def test_save_rejects_empty_body(self, backup_service):
        with pytest.raises(ValueError, match="为空"):
            await backup_service.save_uploaded_dump("local.dump", b"")

    async def test_save_rejects_non_dump_suffix(self, backup_service, tmp_path):
        with patch.object(BackupService, "_backup_root", return_value=tmp_path):
            with pytest.raises(ValueError, match="仅支持"):
                await backup_service.save_uploaded_dump("local.sql", self.MAGIC + b"x")

    async def test_save_rejects_wrong_magic(self, backup_service, tmp_path):
        with patch.object(BackupService, "_backup_root", return_value=tmp_path):
            with pytest.raises(ValueError, match="custom 格式"):
                await backup_service.save_uploaded_dump("local.dump", b"SQL text")

    async def test_save_rejects_oversized_body(self, backup_service, tmp_path):
        with (
            patch.object(BackupService, "_backup_root", return_value=tmp_path),
            patch.object(settings, "backup_upload_max_mb", 0),
        ):
            with pytest.raises(ValueError, match="上限"):
                await backup_service.save_uploaded_dump("local.dump", self.MAGIC + b"x")

    async def test_inspect_dump_counts_tables_only(self, backup_service, tmp_path):
        """只统计 TABLE 定义行,TABLE DATA 行不计入"""
        dump = tmp_path / "uploaded_x.dump"
        dump.write_bytes(self.MAGIC)
        stdout = (
            b"; archive header\n"
            b"200; 1259 16390 TABLE public users user\n"
            b"215; 1259 16391 TABLE public customers user\n"
            b"3347; 0 16391 TABLE DATA public customers user\n"
            b"216; 1259 16400 TABLE public backup_records user\n"
            b"217; 1259 16401 TABLE public alembic_version user\n"
            b"218; 1259 16402 TABLE public invoices user\n"
        )
        with (
            patch.object(BackupService, "_backup_root", return_value=tmp_path),
            patch(
                "asyncio.create_subprocess_exec",
                new=AsyncMock(return_value=self.make_proc_full(0, stdout=stdout)),
            ),
        ):
            info = await backup_service.inspect_dump("uploaded_x.dump")

        assert info["table_count"] == 5
        assert info["file_size_bytes"] == len(self.MAGIC)

    async def test_inspect_dump_rejects_dump_without_core_tables(self, backup_service, tmp_path):
        """空归档/无关库缺失核心表 -> 拒绝(避免 DROP SCHEMA 后导入空库)"""
        dump = tmp_path / "uploaded_empty.dump"
        dump.write_bytes(self.MAGIC)
        stdout = (
            b"215; 1259 16391 TABLE public customers user\n"
            b"216; 1259 16400 TABLE public invoices user\n"
        )
        with (
            patch.object(BackupService, "_backup_root", return_value=tmp_path),
            patch(
                "asyncio.create_subprocess_exec",
                new=AsyncMock(return_value=self.make_proc_full(0, stdout=stdout)),
            ),
        ):
            with pytest.raises(ValueError, match="核心表"):
                await backup_service.inspect_dump("uploaded_empty.dump")

    async def test_inspect_dump_rejects_broken_archive(self, backup_service, tmp_path):
        dump = tmp_path / "uploaded_y.dump"
        dump.write_bytes(self.MAGIC)
        with (
            patch.object(BackupService, "_backup_root", return_value=tmp_path),
            patch(
                "asyncio.create_subprocess_exec",
                new=AsyncMock(return_value=self.make_proc_full(1, stderr=b"bad archive")),
            ),
        ):
            with pytest.raises(ValueError, match="校验失败"):
                await backup_service.inspect_dump("uploaded_y.dump")

    async def test_inspect_dump_times_out_and_rejects(self, backup_service, tmp_path):
        """畸形归档让 pg_restore 卡死 → 请求内超时拒绝并 kill，不无限挂起"""
        dump = tmp_path / "uploaded_slow.dump"
        dump.write_bytes(self.MAGIC)
        proc = MagicMock()
        proc.returncode = 0
        proc.communicate = AsyncMock(side_effect=asyncio.TimeoutError)
        proc.kill = MagicMock()
        proc.wait = AsyncMock()
        with (
            patch.object(BackupService, "_backup_root", return_value=tmp_path),
            patch("asyncio.create_subprocess_exec", new=AsyncMock(return_value=proc)),
        ):
            with pytest.raises(ValueError, match="校验失败"):
                await backup_service.inspect_dump("uploaded_slow.dump")

        proc.kill.assert_called_once()

    async def test_inspect_dump_ignores_non_public_schema_tables(self, backup_service, tmp_path):
        """同名核心表位于其他 schema → 视为缺失（恢复只重建 public）"""
        dump = tmp_path / "uploaded_schema.dump"
        dump.write_bytes(self.MAGIC)
        stdout = (
            b"215; 1259 16391 TABLE other customers user\n216; 1259 16400 TABLE other users user\n"
        )
        with (
            patch.object(BackupService, "_backup_root", return_value=tmp_path),
            patch(
                "asyncio.create_subprocess_exec",
                new=AsyncMock(return_value=self.make_proc_full(0, stdout=stdout)),
            ),
        ):
            with pytest.raises(ValueError, match="核心表"):
                await backup_service.inspect_dump("uploaded_schema.dump")

    async def test_inspect_dump_missing_file(self, backup_service, tmp_path):
        with patch.object(BackupService, "_backup_root", return_value=tmp_path):
            with pytest.raises(ValueError, match="不存在"):
                await backup_service.inspect_dump("uploaded_missing.dump")

    def test_resolve_uploaded_source_rejects_foreign_file(self, backup_service, tmp_path):
        """只允许恢复本页上传(uploaded_ 前缀)的文件"""
        with patch.object(BackupService, "_backup_root", return_value=tmp_path):
            with pytest.raises(ValueError, match="本页面上传"):
                backup_service.resolve_uploaded_source("backup_20261020_020000.dump")

    def test_resolve_uploaded_source_returns_path(self, backup_service, tmp_path):
        dump = tmp_path / "uploaded_ok.dump"
        dump.write_bytes(self.MAGIC)
        with patch.object(BackupService, "_backup_root", return_value=tmp_path):
            assert backup_service.resolve_uploaded_source("uploaded_ok.dump") == dump.resolve()

    def test_delete_uploaded_dump_removes_file(self, backup_service, tmp_path):
        dump = tmp_path / "uploaded_del.dump"
        dump.write_bytes(self.MAGIC)
        with patch.object(BackupService, "_backup_root", return_value=tmp_path):
            backup_service.delete_uploaded_dump("uploaded_del.dump")
        assert not dump.exists()
