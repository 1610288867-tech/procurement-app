"""历史测试数据清理判据的防误伤测试。"""

import pytest

from scripts.testdata_cleanup import (
    is_historical_test_category,
    is_historical_test_department,
    is_old_narrow_test_supplier,
)

pytestmark = pytest.mark.unit


def test_historical_category_prefixes_do_not_hit_seed_or_demo() -> None:
    assert is_historical_test_category("t-CAT-abc")
    assert is_historical_test_category("PERFCAT-abc")
    for code in ("CAT-OFFICE", "CAT-IT", "DEMO-CAT", "SELFCHECK-abc", "TCAT-abc"):
        assert not is_historical_test_category(code)


def test_historical_department_prefixes_do_not_hit_seed_or_demo() -> None:
    for code in ("t-DEPT-abc", "t-DEPT2-abc", "PERF-abc", "t-OWN-abc"):
        assert is_historical_test_department(code)
    for code in ("ADM-LOG", "DEMO-DEPT", "FIN", "PUR", "TDEP-abc"):
        assert not is_historical_test_department(code)


def test_old_narrow_supplier_scope_excludes_new_performance_rows() -> None:
    assert is_old_narrow_test_supplier("PEER-abc", "同行 abc")
    assert is_old_narrow_test_supplier("SUP-abc", "中标供应商-abc")
    assert not is_old_narrow_test_supplier("SP-abc", "绩效供应商 abc")
