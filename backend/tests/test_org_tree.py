"""部门树纯函数（`domain/org.py`）的单测 —— 不碰数据库。

`ancestor_ids` 是**建链候选范围**的判据（申请人所在部门及其上级链），
与**办事判据**（申请部门落在审批人部门的子树内，`resolve_request_scope`）
互为逆命题 —— 两边必须严格一致，否则要么建不出链（提交 422）、
要么建出了没人能办的任务。算错方向不报错，所以用纯函数测试钉死。
"""

import uuid

import pytest

from app.domain.org import MAX_DEPTH, ancestor_ids, descendant_ids, parent_map

pytestmark = pytest.mark.unit


def _ids(*n: int) -> list[uuid.UUID]:
    return [uuid.UUID(int=i) for i in n]


class TestAncestorIds:
    def test_walks_up_multi_levels(self) -> None:
        """三级树：最底层的上级链是上面两级；根没有上级。"""
        g1, g2, g3 = _ids(1, 2, 3)
        parents = parent_map([(g1, None), (g2, g1), (g3, g2)])
        assert ancestor_ids(g3, parents) == {g1, g2}
        assert ancestor_ids(g2, parents) == {g1}
        assert ancestor_ids(g1, parents) == set()

    def test_does_not_include_self(self) -> None:
        (g,) = _ids(1)
        assert g not in ancestor_ids(g, parent_map([(g, None)]))

    def test_unknown_department_yields_empty(self) -> None:
        (g,) = _ids(1)
        assert ancestor_ids(g, parent_map([])) == set()

    def test_cycle_stops_and_excludes_self(self) -> None:
        """数据成环（A 的上级是 B、B 的上级又是 A）时停住，不把起点算进去。"""
        a, b = _ids(1, 2)
        parents = parent_map([(a, b), (b, a)])
        assert ancestor_ids(a, parents) == {b}

    def test_deep_chain_respects_max_depth(self) -> None:
        """比 `MAX_DEPTH` 更深的链：展开到上限就停，不无限递归。"""
        n = MAX_DEPTH + 4
        ids = [uuid.UUID(int=i) for i in range(1, n + 1)]
        rows = [(ids[0], None)] + [(ids[i], ids[i - 1]) for i in range(1, n)]
        parents = parent_map(rows)
        assert len(ancestor_ids(ids[-1], parents)) == MAX_DEPTH

    def test_ancestors_and_descendants_are_inverse_views(self) -> None:
        """建链判据 ⟺ 办事判据：x 在 y 的上级链上 ⟺ y 在 x 的子树内。

        树：1 > {2 > {3, 4}, 5}。对全树任意两节点验证双向等价 ——
        这是「建链找到的人一定办得了、办得了的人建链一定找得到」的数学基础。
        """
        ids = _ids(1, 2, 3, 4, 5)
        parents = parent_map(
            [
                (ids[0], None),
                (ids[1], ids[0]),
                (ids[2], ids[1]),
                (ids[3], ids[1]),
                (ids[4], ids[0]),
            ]
        )
        for x in ids:
            subtree_of_x = {x, *descendant_ids(x, parents)}
            for y in ids:
                chain_of_y = {y, *ancestor_ids(y, parents)}
                assert (x in chain_of_y) == (y in subtree_of_x), (x, y)
