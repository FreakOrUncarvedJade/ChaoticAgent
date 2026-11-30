"""跨服务共用的指标计算纯函数（单一事实源）。"""


def gini(values: list[float]) -> float:
    """基尼系数：0 表示完全均等，越接近 1 表示越集中。

    空列表、全零或总和为 0 时返回 0.0（不除零）；出现负值直接报错，避免把脏数据算成公平。
    """
    if not values:
        return 0.0
    if any(value < 0 for value in values):
        raise ValueError("gini 只接受非负数值")
    total = sum(values)
    if total <= 0:
        return 0.0
    ordered = sorted(values)
    n = len(ordered)
    weighted = sum((index + 1) * value for index, value in enumerate(ordered))
    return round(2 * weighted / (n * total) - (n + 1) / n, 6)