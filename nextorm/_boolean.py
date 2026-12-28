"""Rebuild ``and``, ``or`` and ``not`` from the conditional jumps of bytecode.

The compiler turns a boolean expression into tests that jump to each other.
:class:`ConditionGraph` records those tests and folds them back, pair by pair,
into the expression they came from.
"""

from __future__ import annotations

from collections import Counter

from nextorm.sql.nodes import BinOp, Literal, SqlNode, UnaryOp

__all__ = ["ACCEPT", "REJECT", "ConditionGraph", "negate"]

#: The two ends of the graph: the row is selected, or it is not.
ACCEPT = -1
REJECT = -2

_OPPOSITES = {
    "=": "!=",
    "!=": "=",
    "<>": "=",
    "<": ">=",
    ">=": "<",
    ">": "<=",
    "<=": ">",
    "IN": "NOT IN",
    "NOT IN": "IN",
    "IS": "IS NOT",
    "IS NOT": "IS",
}


def negate(node: SqlNode) -> SqlNode:
    """Return the SQL opposite of the condition *node*."""
    if isinstance(node, UnaryOp) and node.op == "NOT":
        return node.operand
    if isinstance(node, BinOp) and node.op in _OPPOSITES:
        return BinOp(node.left, _OPPOSITES[node.op], node.right)
    return UnaryOp("NOT", node)


class ConditionGraph:
    """Tests, each leading to another test or to an end for either outcome."""

    def __init__(self) -> None:
        self._tests: dict[int, tuple[SqlNode, int, int]] = {}
        self._known: dict[tuple[str, int, int], int] = {}

    def add(self, condition: SqlNode, when_true: int, when_false: int) -> int:
        """Record a test and return the reference leading to it."""
        if when_true == when_false:
            return when_true  # the outcome does not matter
        # The compiler may repeat a test, which is still one test
        key = (repr(condition), when_true, when_false)
        if key not in self._known:
            self._known[key] = len(self._tests)
            self._tests[self._known[key]] = (condition, when_true, when_false)
        return self._known[key]

    def condition(self, root: int) -> SqlNode | None:
        """Return the condition under which *root* leads to :data:`ACCEPT`.

        ``None`` means always.  Raises :exc:`ValueError` for tests that are not
        a combination of ``and``, ``or`` and ``not``, such as ``x if y else z``.
        """
        if root == ACCEPT:
            return None
        if root == REJECT:
            return BinOp(Literal(1), "=", Literal(0))
        while self._merge_one(root):
            pass
        condition, when_true, when_false = self._tests[root]
        if (when_true, when_false) == (ACCEPT, REJECT):
            return condition
        if (when_true, when_false) == (REJECT, ACCEPT):
            return negate(condition)
        raise ValueError("Not a combination of 'and', 'or' and 'not'.")

    def _merge_one(self, root: int) -> bool:
        """Fold one test into the only test leading to it, if two combine."""
        reachable = [root]
        uses: Counter[int] = Counter()
        for ref in reachable:  # grows while iterating
            for successor in self._tests[ref][1:]:
                if successor >= 0:
                    if not uses[successor]:
                        reachable.append(successor)
                    uses[successor] += 1
        for ref in reachable:
            first, when_true, when_false = self._tests[ref]
            for other, joiner in ((when_false, "OR"), (when_true, "AND")):
                if other < 0 or uses[other] != 1:
                    continue
                second, second_true, second_false = self._tests[other]
                if joiner == "OR":  # first leads on to the second when false
                    if second_true == when_true:
                        merged = (BinOp(first, "OR", second), when_true, second_false)
                    elif second_false == when_true:
                        merged = (BinOp(first, "OR", negate(second)), when_true, second_true)
                    else:
                        continue
                elif second_false == when_false:
                    merged = (BinOp(first, "AND", second), second_true, when_false)
                elif second_true == when_false:
                    merged = (BinOp(first, "AND", negate(second)), second_false, when_false)
                else:
                    continue
                self._tests[ref] = merged
                return True
        return False
