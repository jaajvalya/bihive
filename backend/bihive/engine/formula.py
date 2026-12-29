"""KPI formulas: + - × ÷, brackets, numbers and {approved_terms}. Nothing else can be expressed."""

import re
from collections.abc import Callable
from dataclasses import dataclass

from ..errors import Invalid


@dataclass(frozen=True)
class Num:
    value: float


@dataclass(frozen=True)
class TermRef:
    slug: str


@dataclass(frozen=True)
class Op:
    symbol: str
    left: "Node"
    right: "Node"


Node = Num | TermRef | Op
_TOKEN = re.compile(r"\s*(?:\{([a-z0-9_]+)\}|(\d+(?:\.\d+)?)|([-+*/×÷()]))")
_PRECEDENCE = {"+": 1, "-": 1, "*": 2, "/": 2}


def _tokens(text: str) -> list:
    position, found = 0, []
    text = text.rstrip()
    while position < len(text):
        match = _TOKEN.match(text, position)
        if not match:
            raise Invalid(f"The formula cannot be read near “{text[position : position + 15].strip()}”")
        term, number, symbol = match.groups()
        if term:
            found.append(TermRef(term))
        elif number:
            found.append(Num(float(number)))
        else:
            found.append({"×": "*", "÷": "/"}.get(symbol, symbol))
        position = match.end()
    return found


def parse(text: str) -> Node:
    if len(text) > 2000:
        raise Invalid("The formula is too long")
    tokens = _tokens(text)
    position = 0

    def primary() -> Node:
        nonlocal position
        if position >= len(tokens):
            raise Invalid("The formula ends too early")
        token = tokens[position]
        position += 1
        if isinstance(token, Num | TermRef):
            return token
        if token == "(":  # noqa: S105
            inner = expression(1)
            if position >= len(tokens) or tokens[position] != ")":
                raise Invalid("A bracket is not closed")
            position += 1
            return inner
        raise Invalid(f"“{token}” is in the wrong place")

    def expression(minimum: int) -> Node:
        nonlocal position
        left = primary()
        while position < len(tokens) and _PRECEDENCE.get(tokens[position], 0) >= minimum:
            symbol = tokens[position]
            position += 1
            left = Op(symbol, left, expression(_PRECEDENCE[symbol] + 1))
        return left

    if not tokens:
        raise Invalid("Enter a formula")
    tree = expression(1)
    if position != len(tokens):
        raise Invalid("Two parts of the formula are not joined by an operator")
    if not terms(tree):
        raise Invalid("A formula needs at least one approved term")
    return tree


def terms(node: Node) -> list[str]:
    if isinstance(node, TermRef):
        return [node.slug]
    if isinstance(node, Op):
        return list(dict.fromkeys(terms(node.left) + terms(node.right)))
    return []


def is_additive(node: Node) -> bool:
    """True when results for several periods can be added, such as hours or units."""
    if isinstance(node, TermRef):
        return True
    if isinstance(node, Num):
        return False
    if node.symbol in "+-":
        return is_additive(node.left) and is_additive(node.right)
    constants = isinstance(node.right, Num) or (node.symbol == "*" and isinstance(node.left, Num))
    return constants and (is_additive(node.left) or is_additive(node.right))


def grows_with_period(node: Node, averaged: set[str]) -> bool:
    """True when a longer period gives a larger result, such as hours, or cost ÷ average stock.

    Such results are judged for each period of the indicator's grain, because limits are set for one
    period. `averaged` names terms that are averages, which do not grow with time.
    """

    def degree(item: Node) -> int | None:
        if isinstance(item, Num):
            return 0
        if isinstance(item, TermRef):
            return 0 if item.slug in averaged else 1
        left, right = degree(item.left), degree(item.right)
        if left is None or right is None:
            return None
        if item.symbol in "+-":
            return left if left == right else None
        return left + right if item.symbol == "*" else left - right

    return degree(node) == 1


def to_sql(node: Node, leaf: Callable[[str], str]) -> str:
    if isinstance(node, Num):
        return f"{node.value:g}"
    if isinstance(node, TermRef):
        return leaf(node.slug)
    left, right = to_sql(node.left, leaf), to_sql(node.right, leaf)
    return f"({left} / NULLIF({right}, 0))" if node.symbol == "/" else f"({left} {node.symbol} {right})"


def to_mongo(node: Node, leaf: Callable[[str], object]):
    if isinstance(node, Num):
        return node.value
    if isinstance(node, TermRef):
        return leaf(node.slug)
    left, right = to_mongo(node.left, leaf), to_mongo(node.right, leaf)
    if node.symbol == "/":
        blocked = {"$or": [{"$eq": [right, 0]}, {"$eq": [right, None]}, {"$eq": [left, None]}]}
        return {"$cond": [blocked, None, {"$divide": [left, right]}]}
    return {{"+": "$add", "-": "$subtract", "*": "$multiply"}[node.symbol]: [left, right]}


def to_text(node: Node, names: Callable[[str], str], parent: int = 0) -> str:
    if isinstance(node, Num):
        return f"{node.value:g}"
    if isinstance(node, TermRef):
        return names(node.slug)
    level = _PRECEDENCE[node.symbol]
    symbol = {"*": "×", "/": "÷"}.get(node.symbol, node.symbol)
    text = f"{to_text(node.left, names, level)} {symbol} {to_text(node.right, names, level + 1)}"
    return f"({text})" if level < parent else text
