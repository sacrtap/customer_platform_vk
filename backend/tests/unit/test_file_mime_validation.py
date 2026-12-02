"""文件上传 MIME 校验单元测试

回归守护（2026-12-02）：用户上传的「常州爱家2026.11.xlsx」实为 OLE2（xls）内容，
被扩展名/MIME 严格匹配拒绝，且前端把裸 400 码渲染成「系统繁忙」。
Excel 扩展名与 Excel 内容（OOXML/zip/OLE2）应允许错配，非 Excel 内容仍拒绝。
"""

import pytest

from app.routes.files import validate_mime_type


def _detect(monkeypatch, detected: str):
    monkeypatch.setattr("app.routes.files.magic.from_buffer", lambda _body, mime=True: detected)


@pytest.mark.parametrize(
    ("filename", "detected"),
    [
        # 正常情况
        (
            "明细.xlsx",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        ),
        ("明细.xls", "application/vnd.ms-excel"),
        # 用户侧常见错配：.xlsx 文件名下是 OLE2 内容（WPS/Excel 另存为）
        ("明细.xlsx", "application/vnd.ms-excel"),
        ("明细.xls", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
        # .xlsx 本质是 ZIP
        ("明细.xlsx", "application/zip"),
    ],
)
def test_excel_extension_accepts_excel_content(monkeypatch, filename, detected):
    _detect(monkeypatch, detected)

    valid, mime, error = validate_mime_type(b"content", filename)

    assert valid is True, error
    assert mime == detected


@pytest.mark.parametrize(
    ("filename", "detected"),
    [
        # 非 Excel 内容改名 .xlsx/.xls 仍拒绝
        ("明细.xlsx", "application/pdf"),
        ("明细.xlsx", "image/png"),
        ("明细.xls", "application/pdf"),
        # 非白名单内容
        ("明细.xlsx", "text/plain"),
    ],
)
def test_excel_extension_rejects_non_excel_content(monkeypatch, filename, detected):
    _detect(monkeypatch, detected)

    valid, _mime, error = validate_mime_type(b"content", filename)

    assert valid is False
    assert error
