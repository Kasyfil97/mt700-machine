"""Kalkulator aman untuk tool LLM (hanya ekspresi aritmatika)."""

from __future__ import annotations

import ast
import math
import operator
import re
from decimal import Decimal

_BIN = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
        ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod, ast.Pow: operator.pow}
_UN = {ast.UAdd: operator.pos, ast.USub: operator.neg}
_FUN = {"abs": abs, "round": round, "min": min, "max": max, "sum": lambda *a: sum(a), "sqrt": math.sqrt}


class CalculatorError(ValueError):
    pass


def evaluate(expression: str) -> float:
    if len(expression) > 300:
        raise CalculatorError("ekspresi terlalu panjang")
    try:
        # buang pemisah ribuan (26,117.00) tanpa merusak pemisah argumen fungsi (round(x, 2))
        tree = ast.parse(re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", expression), mode="eval")
    except SyntaxError as exc:
        raise CalculatorError("ekspresi tidak valid") from exc

    def ev(node: ast.AST) -> float:
        if isinstance(node, ast.Expression):
            return ev(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return node.value
        if isinstance(node, ast.BinOp) and type(node.op) in _BIN:
            right = ev(node.right)
            if isinstance(node.op, ast.Pow) and abs(right) > 10:
                raise CalculatorError("pangkat terlalu besar")
            return _BIN[type(node.op)](ev(node.left), right)
        if isinstance(node, ast.UnaryOp) and type(node.op) in _UN:
            return _UN[type(node.op)](ev(node.operand))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _FUN:
            return _FUN[node.func.id](*[ev(a) for a in node.args])
        raise CalculatorError("operasi tidak diizinkan")

    try:
        value = ev(tree)
    except ZeroDivisionError as exc:
        raise CalculatorError("pembagian dengan nol") from exc
    return float(Decimal(str(value)).quantize(Decimal("0.000001")))


TOOL_SPEC = {
    "type": "function",
    "function": {
        "name": "calculator",
        "description": "Hitung ekspresi aritmatika (+ - * / %, abs, round, min, max, sum). "
                       "Gunakan untuk semua perhitungan angka (qty x harga, toleransi persen, selisih hari tidak didukung).",
        "parameters": {
            "type": "object",
            "properties": {"expression": {"type": "string", "description": "mis. 4560*148/26.0 atau 26117*1.10"}},
            "required": ["expression"],
        },
    },
}
