"""单句试接结果的进程内缓存。

约定见 main.py 中的试接/正式记入流程：

- 每个台本只保留**最近一次有解**的单句试接结果（再次有解试接会覆盖；
  无解试接不覆盖旧结果）。
- 试接那句本身不入库，缓存只存在于内存，**进程重启后全部清空**，
  之后正式记入按当时已提交状态重新求解。
- 缓存条目的有效性完全由调用方比对（角色 + 原文 + 已提交状态摘要）决定，
  因此并发改动 / 被退回的改动 / max_gap 调整等都不需要主动失效：
  状态摘要对不上就按当时状态重算。
"""

from __future__ import annotations

from dataclasses import dataclass

from .solver import SolveResult


@dataclass(frozen=True)
class TrialEntry:
    """一次有解试接的留存结果。

    role/text 为试接那句的角色与原文（正式记入须与之完全一致才可能复用）；
    state_digest 为试接所依据的已提交状态摘要；
    result 为当时算出的整串（含试接句）求解结果。
    """

    role: str
    text: str
    state_digest: str
    result: SolveResult


# script_id -> 最近一次有解试接（每个台本至多一条）
_cache: dict[str, TrialEntry] = {}


def save_trial(script_id: str, entry: TrialEntry) -> None:
    """留存一次有解试接；同台本的旧试接（无论是否有解留存过）被覆盖。"""
    if not entry.result.solvable:
        # 双保险：无解试接不应写入，调用方也会先判断
        return
    _cache[script_id] = entry


def get_trial(script_id: str) -> TrialEntry | None:
    return _cache.get(script_id)


def clear(script_id: str) -> None:
    _cache.pop(script_id, None)


def clear_all() -> None:
    """清空全部试接缓存（测试用于模拟进程重启）。"""
    _cache.clear()
