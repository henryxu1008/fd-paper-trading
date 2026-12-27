"""Pure grid expansion and ranking shared by the two research engines."""

import itertools
from typing import Any, Sequence


def expand_grid(grid: dict[str, Sequence[Any]]) -> list[dict[str, Any]]:
    """笛卡尔积展开。空网格 → 空列表（调用方决定是否拒绝）。"""
    if not grid:
        return []
    names = list(grid)
    combos = itertools.product(*(grid[n] for n in names))
    return [dict(zip(names, combo)) for combo in combos]


def grid_size(grid: dict[str, Sequence[Any]]) -> int:
    n = 1
    for values in grid.values():
        n *= len(values)
    return n if grid else 0


def sort_matrix(matrix: list[dict], by: str, descending: bool = True) -> list[dict]:
    """按指定统计字段排序。

    缺该字段（或值为 None）的组排在最后，**不论升降序**——"没算出来"不该因为
    排序方向而被顶到前面冒充最优。
    """
    def key(row: dict):
        v = (row.get("stats") or {}).get(by)
        if v is None:
            return (1, 0.0)
        return (0, -float(v) if descending else float(v))

    return sorted(matrix, key=key)
