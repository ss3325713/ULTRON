"""ULTRON Open-Source Symbolic Math & Step-by-Step Solver (Powered by SymPy).

Solves algebra, equations, calculus (derivatives, integrals, factoring, simplification)
offline with 100% mathematical accuracy, highlighting ONLY the final solution block cleanly
and producing natural teacher-style spoken explanations.
"""

import re
from typing import Dict, Any, Optional
import sympy as sp
from sympy.parsing.sympy_parser import (
    parse_expr,
    standard_transformations,
    implicit_multiplication_application,
    convert_xor,
)

TRANSFORMATIONS = standard_transformations + (
    implicit_multiplication_application,
    convert_xor,
)


def expr_to_spoken(expr_str: str) -> str:
    """Converts a SymPy expression or LaTeX string into warm spoken English."""
    s = str(expr_str)
    s = re.sub(r"\\frac\{([^}]+)\}\{([^}]+)\}", r"\1 over \2", s)
    s = re.sub(r"\\sqrt\{([^}]+)\}", r"the square root of \1", s)
    s = s.replace("\\pi", " pi ").replace("\\theta", " theta ")
    s = s.replace("\\quad", " ")
    s = s.replace("**2", " squared ").replace("^2", " squared ")
    s = s.replace("**3", " cubed ").replace("^3", " cubed ")
    s = re.sub(r"\*\*(\d+)|\^\{(\d+)\}", lambda m: f" to the power of {m.group(1) or m.group(2)} ", s)
    s = s.replace(")(", " times ")
    s = s.replace("*", " ").replace("/", " over ").replace("+", " plus ").replace("=", " equals ")
    s = re.sub(r"\s-\s", " minus ", s)
    s = re.sub(r"^-\s*", "negative ", s)
    s = re.sub(r"[{}()\\]", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


class SymPyMathSolver:
    def __init__(self):
        self.x = sp.Symbol("x")
        self.y = sp.Symbol("y")
        self.t = sp.Symbol("t")
        self.local_dict = {"x": self.x, "y": self.y, "t": self.t, "e": sp.E, "pi": sp.pi}
        self.safe_globals = {
            "__builtins__": {},
            "Symbol": sp.Symbol,
            "Integer": sp.Integer,
            "Float": sp.Float,
            "Rational": sp.Rational,
            "sin": sp.sin,
            "cos": sp.cos,
            "tan": sp.tan,
            "cot": sp.cot,
            "sec": sp.sec,
            "csc": sp.csc,
            "asin": sp.asin,
            "acos": sp.acos,
            "atan": sp.atan,
            "sinh": sp.sinh,
            "cosh": sp.cosh,
            "tanh": sp.tanh,
            "exp": sp.exp,
            "log": sp.log,
            "ln": sp.log,
            "sqrt": sp.sqrt,
            "Abs": sp.Abs,
            "abs": sp.Abs,
        }

    def _safe_parse_expr(self, expr_str: str):
        """Strictly validates and parses a symbolic math expression without builtins or attribute access."""
        s = (expr_str or "").strip()
        if not s or len(s) > 200:
            raise ValueError("Math expression must be between 1 and 200 characters.")
        if re.search(
            r"__|\[|\]|\{|\}|lambda|import|eval|exec|getattr|open|[a-zA-Z_)]\s*\.|\.(?![0-9])",
            s,
            flags=re.IGNORECASE,
        ):
            raise ValueError("Disallowed token or attribute access in math expression.")
        if not re.fullmatch(r"[0-9a-zA-Z+\-*/^=().,\s]+", s):
            raise ValueError("Unsupported characters in math expression.")
        return parse_expr(
            s,
            global_dict=self.safe_globals,
            local_dict=self.local_dict,
            transformations=TRANSFORMATIONS,
        )

    def _clean_expr_str(self, raw: str) -> str:
        s = raw.strip()
        s = s.replace("×", "*").replace("÷", "/").replace("−", "-").replace("²", "**2").replace("³", "**3")
        s = re.sub(r"\bwith\s+respect\s+to\s+[a-z]\b", "", s, flags=re.IGNORECASE)
        s = re.sub(r"\bd[xt]\b$", "", s, flags=re.IGNORECASE).strip()
        return s

    def try_solve(self, user_text: str) -> Optional[Dict[str, Any]]:
        """Attempts to recognize and solve a symbolic math / calculus query accurately via SymPy."""
        low = user_text.lower().strip()

        # 1. Derivative
        diff_m = re.search(
            r"\b(?:differentiate|derivative\s+of|find\s+d/dx\s+of|d/dx)\s+(.+)",
            low
        )
        if diff_m:
            expr_str = self._clean_expr_str(diff_m.group(1))
            try:
                expr = self._safe_parse_expr(expr_str)
                var = sorted(expr.free_symbols, key=lambda s: s.name)[0] if expr.free_symbols else self.x
                res = sp.simplify(sp.diff(expr, var))
                reply = (
                    f"Using SymPy symbolic calculus:\n\n"
                    f"**Step 1:** Identify the function to differentiate with respect to ${sp.latex(var)}$:\n"
                    f"$$f({sp.latex(var)}) = {sp.latex(expr)}$$\n\n"
                    f"**Step 2:** Apply differentiation rules term-by-term:\n"
                    f"$$\\frac{{d}}{{d{sp.latex(var)}}} \\left({sp.latex(expr)}\\right) = {sp.latex(res)}$$\n\n"
                    f"**Final Answer:**\n[[SOL]]$${sp.latex(res)}$$[[/SOL]]"
                )
                spoken = (
                    f"Let's differentiate {expr_to_spoken(expr)} with respect to {var.name}. "
                    f"Applying the differentiation rules term by term gives our final derivative: {expr_to_spoken(res)}."
                )
                return {"success": True, "kind": "derivative", "latex": sp.latex(res), "reply": reply, "spoken": spoken}
            except Exception:
                return None

        # 2. Integral
        int_m = re.search(
            r"\b(?:integrate|integral\s+of|antiderivative\s+of)\s+(.+)",
            low
        )
        if int_m:
            expr_str = self._clean_expr_str(int_m.group(1))
            try:
                expr = self._safe_parse_expr(expr_str)
                var = sorted(expr.free_symbols, key=lambda s: s.name)[0] if expr.free_symbols else self.x
                res = sp.simplify(sp.integrate(expr, var))
                reply = (
                    f"Using SymPy symbolic integration:\n\n"
                    f"**Step 1:** Set up the integral with respect to ${sp.latex(var)}$:\n"
                    f"$$\\int \\left({sp.latex(expr)}\\right) d{sp.latex(var)}$$\n\n"
                    f"**Step 2:** Evaluate the antiderivative and include constant $C$:\n\n"
                    f"**Final Answer:**\n[[SOL]]$${sp.latex(res)} + C$$[[/SOL]]"
                )
                spoken = (
                    f"To integrate {expr_to_spoken(expr)} with respect to {var.name}, we find its antiderivative "
                    f"and add the constant C. The final result is {expr_to_spoken(res)}, plus C."
                )
                return {"success": True, "kind": "integral", "latex": sp.latex(res), "reply": reply, "spoken": spoken}
            except Exception:
                return None

        # 3. Algebraic Equation
        eq_m = re.search(r"(?:solve(?:\s+the\s+equation)?(?:\s+for\s+[a-z])?\s*:?\s*)?([a-z0-9\^\*\+\-\/\(\)\s\.]+=[a-z0-9\^\*\+\-\/\(\)\s\.]+)$", low)
        if eq_m and any(ch in eq_m.group(1) for ch in ["x", "y", "t", "^", "+", "-", "*", "/"]):
            eq_str = self._clean_expr_str(eq_m.group(1))
            if "=" in eq_str:
                try:
                    lhs_s, rhs_s = eq_str.split("=", 1)
                    lhs = self._safe_parse_expr(lhs_s)
                    rhs = self._safe_parse_expr(rhs_s)
                    syms = sorted((lhs - rhs).free_symbols, key=lambda s: s.name)
                    if not syms:
                        return None
                    var = syms[0]
                    eq = sp.Eq(lhs, rhs)
                    rearranged = sp.simplify(lhs - rhs)
                    sols = sp.solve(eq, var)
                    sol_latex = ", \\quad ".join([f"{sp.latex(var)} = {sp.latex(s)}" for s in sols]) if sols else "\\text{No solution}"
                    reply = (
                        f"Let's solve this step by step:\n\n"
                        f"**Step 1:** Start with the given equation:\n"
                        f"$${sp.latex(lhs)} = {sp.latex(rhs)}$$\n\n"
                        f"**Step 2:** Move all terms to one side and simplify:\n"
                        f"$${sp.latex(rearranged)} = 0$$\n\n"
                        f"**Final Answer:**\n[[SOL]]$${sol_latex}$$[[/SOL]]"
                    )
                    if sols:
                        sol_words = " or ".join([f"{var.name} equals {expr_to_spoken(s)}" for s in sols])
                        spoken = (
                            f"Let's solve {expr_to_spoken(lhs)} equals {expr_to_spoken(rhs)} together. "
                            f"First we gather all terms on one side and simplify. Solving for {var.name} gives us {sol_words}."
                        )
                    else:
                        spoken = "After simplifying the equation, there is no real solution for this variable."
                    return {"success": True, "kind": "equation", "latex": sol_latex, "reply": reply, "spoken": spoken}
                except Exception:
                    return None

        # 4. Factoring / Simplifying
        fac_m = re.search(r"\b(?:factor|factorize|simplify)\s+(.+)", low)
        if fac_m:
            expr_str = self._clean_expr_str(fac_m.group(1))
            try:
                expr = self._safe_parse_expr(expr_str)
                res = sp.factor(expr) if "factor" in low else sp.simplify(expr)
                op_name = "Factorize" if "factor" in low else "Simplify"
                reply = (
                    f"**Step 1:** Expression:\n$${sp.latex(expr)}$$\n\n"
                    f"**Final Answer:**\n[[SOL]]$${sp.latex(res)}$$[[/SOL]]"
                )
                spoken = (
                    f"Taking the expression {expr_to_spoken(expr)}, we {op_name.lower()} it step by step "
                    f"to get {expr_to_spoken(res)}."
                )
                return {"success": True, "kind": op_name.lower(), "latex": sp.latex(res), "reply": reply, "spoken": spoken}
            except Exception:
                return None

        return None
