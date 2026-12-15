"""Preprocess, parse, and execute standalone PixelScript (.c/.h) units without native ELFs."""

from dataclasses import dataclass, field
import math
from pathlib import Path
import posixpath
import re
import sys
from typing import Any

if Path(__file__).is_file():
    _here = Path(__file__).resolve()
    _plan = _here.parent.parent
    for _dir in (_plan / "batch1-table-reader", _plan / "batch2-table-loader", _here.parents[5]):
        _path = str(_dir)
        if _dir.is_dir() and _path not in sys.path:
            sys.path.insert(0, _path)

from read_table import parse_int
from table_loader import AmbiguousRow, MissingRow, MissingTable


DEFAULT_BUILTIN_CONSTANTS = {
    "define": 23,
    "PlayerAtb_BoundMoney": 62,
    "NULL": None,
    "null": None,
    "true": True,
    "false": False,
}

BASE_TYPES = frozenset({
    "void", "bool", "char", "short", "int", "long", "float", "double",
    "uint8", "uint16", "uint32", "int64", "uint64", "DWORD", "WORD", "BYTE",
    "string", "variant", "UtilityData", "SAreaPos",
    "CScnUnitS", "CScnObjMngS", "CChaDataMngBase", "CPlayerDataMngS",
    "CNpcDataMngS", "CServerCha", "CServerChaPlayer", "CServerChaNPC",
    "CServerStill", "CPlayerUnit", "CStateMngBase", "CItemMngS",
    "SExcelLine", "SStateGroup",
})
TYPE_QUALIFIERS = frozenset({"const", "static", "unsigned", "signed"})

_RE_LINE_NUM = re.compile(r"\r\n?")
_RE_DEFINE = re.compile(r"^define\s+([A-Za-z_]\w*)(?:\(([^)]*)\))?(?:\s+(.*))?$")
_RE_INCLUDE = re.compile(r'^include\s+"([^"]+)"\s*$')
_RE_IDENT = re.compile(r"[A-Za-z_]\w*")
_RE_NUMBER_LIT = re.compile(r"^(?:0[xX][0-9A-Fa-f]+|[0-9]+(?:\.[0-9]*)?[fF]?)$")

_MULTI_OPS = (
    "::", "->", "++", "--", "<=", ">=", "==", "!=", "&&", "||", "<<", ">>",
    "+=", "-=", "*=", "/=", "%=", "&=", "|=", "^=",
)
_SINGLE_OPS = set("+-*/%<>=!&|^~?:")
_PUNCTS = set("(){}[];,.")


class PixelScriptError(RuntimeError):
    """Raised when script preprocessing, parsing, or execution fails."""


class _ReturnSignal(Exception):
    def __init__(self, value):
        self.value = value


class _BreakSignal(Exception):
    pass


class _ContinueSignal(Exception):
    pass


def _strip_comments_and_splice(text: str) -> list[str]:
    """Remove /*...*/ and //... comments outside literals, then join backslash continuations."""
    normalized = _RE_LINE_NUM.sub("\n", text)
    out = []
    i = 0
    n = len(normalized)
    in_line_comment = False
    in_block_comment = False
    quote = ""
    while i < n:
        ch = normalized[i]
        nxt = normalized[i + 1] if i + 1 < n else ""
        if in_line_comment:
            if ch == "\n":
                in_line_comment = False
                out.append("\n")
            i += 1
        elif in_block_comment:
            if ch == "*" and nxt == "/":
                in_block_comment = False
                out.append(" ")
                i += 2
            else:
                if ch == "\n":
                    out.append("\n")
                i += 1
        elif quote:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(nxt)
                i += 2
                continue
            if ch == quote:
                quote = ""
            i += 1
        else:
            if ch in ('"', "'"):
                quote = ch
                out.append(ch)
                i += 1
            elif ch == "/" and nxt == "/":
                in_line_comment = True
                i += 2
            elif ch == "/" and nxt == "*":
                in_block_comment = True
                i += 2
            else:
                out.append(ch)
                i += 1

    raw_lines = "".join(out).split("\n")
    joined: list[str] = []
    buf = ""
    for line in raw_lines:
        stripped_r = line.rstrip()
        if stripped_r.endswith("\\"):
            buf += stripped_r[:-1] + " "
        else:
            joined.append(buf + line)
            buf = ""
    if buf:
        joined.append(buf)
    return joined


def _read_script_source(mount: Any, path: str) -> str:
    """Resolve script source text from a ResourceMount, dict mapping, or callable."""
    norm = posixpath.normpath(path).lstrip("/")
    if callable(mount):
        return mount(norm)
    if isinstance(mount, dict):
        if norm in mount:
            entry = mount[norm]
            return entry.text if hasattr(entry, "text") else entry
        lower_map = {k.lower(): (v.text if hasattr(v, "text") else v) for k, v in mount.items()}
        if norm.lower() in lower_map:
            return lower_map[norm.lower()]
        raise FileNotFoundError(f"script source not found: {norm}")
    # WorldResources or snapshot wrapper
    names = list(mount.names("script"))
    if norm in names:
        return mount.read("script", norm).data.decode("gb18030", errors="replace")
    target_lower = norm.lower()
    for candidate in names:
        if candidate.lower() == target_lower:
            return mount.read("script", candidate).data.decode("gb18030", errors="replace")
    raise FileNotFoundError(f"script source not found in script mount: {norm}")


def _eval_if_expr(expr: str, macros: dict[str, tuple[list[str] | None, str]]) -> int:
    """Evaluate a preprocessor #if / #elif constant integer expression safely."""
    expr = re.sub(r"defined\s*\(\s*([A-Za-z_]\w*)\s*\)",
                  lambda m: " 1 " if m.group(1) in macros else " 0 ", expr)
    expr = re.sub(r"defined\s+([A-Za-z_]\w*)",
                  lambda m: " 1 " if m.group(1) in macros else " 0 ", expr)
    expanded = _expand_macros_in_line(expr, macros, set())
    tokens = _lex_preprocessor_expr(expanded)
    pos = 0

    def peek():
        return tokens[pos] if pos < len(tokens) else ("EOF", "")

    def match(val):
        nonlocal pos
        if peek()[1] == val:
            pos += 1
            return True
        return False

    def parse_or():
        val = parse_and()
        while match("||"):
            rhs = parse_and()
            val = int(bool(val) or bool(rhs))
        return val

    def parse_and():
        val = parse_eq()
        while match("&&"):
            rhs = parse_eq()
            val = int(bool(val) and bool(rhs))
        return val

    def parse_eq():
        nonlocal pos
        val = parse_rel()
        while peek()[1] in ("==", "!="):
            op = tokens[pos][1]
            pos += 1
            rhs = parse_rel()
            val = int(val == rhs) if op == "==" else int(val != rhs)
        return val

    def parse_rel():
        nonlocal pos
        val = parse_add()
        while peek()[1] in ("<", "<=", ">", ">="):
            op = tokens[pos][1]
            pos += 1
            rhs = parse_add()
            if op == "<":
                val = int(val < rhs)
            elif op == "<=":
                val = int(val <= rhs)
            elif op == ">":
                val = int(val > rhs)
            else:
                val = int(val >= rhs)
        return val

    def parse_add():
        nonlocal pos
        val = parse_mul()
        while peek()[1] in ("+", "-"):
            op = tokens[pos][1]
            pos += 1
            rhs = parse_mul()
            val = val + rhs if op == "+" else val - rhs
        return val

    def parse_mul():
        nonlocal pos
        val = parse_unary()
        while peek()[1] in ("*", "/", "%"):
            op = tokens[pos][1]
            pos += 1
            rhs = parse_unary()
            if op == "*":
                val *= rhs
            elif op == "/":
                val = int(val / rhs) if rhs else 0
            else:
                val = val % rhs if rhs else 0
        return val

    def parse_unary():
        nonlocal pos
        if match("!"):
            return int(not parse_unary())
        if match("-"):
            return -parse_unary()
        if match("+"):
            return +parse_unary()
        kind, text = peek()
        if kind == "PUNCT" and text == "(":
            pos += 1
            v = parse_or()
            match(")")
            return v
        if kind == "NUMBER":
            pos += 1
            return int(text, 0)
        if kind == "IDENT":
            pos += 1
            return 0
        raise PixelScriptError(f"invalid #if token: {text!r} in {expr!r}")

    return int(bool(parse_or()))


def _lex_preprocessor_expr(line: str) -> list[tuple[str, str]]:
    tokens = []
    i = 0
    n = len(line)
    while i < n:
        if line[i].isspace():
            i += 1
            continue
        if line[i:i + 2] in ("&&", "||", "==", "!=", "<=", ">="):
            tokens.append(("OP", line[i:i + 2]))
            i += 2
            continue
        if line[i] in "+-*/%<>!":
            tokens.append(("OP", line[i]))
            i += 1
            continue
        if line[i] in "()":
            tokens.append(("PUNCT", line[i]))
            i += 1
            continue
        if line[i].isdigit():
            m = re.match(r"0[xX][0-9A-Fa-f]+|[0-9]+", line[i:])
            tokens.append(("NUMBER", m.group(0)))
            i += len(m.group(0))
            continue
        if line[i].isalpha() or line[i] == "_":
            m = _RE_IDENT.match(line, i)
            tokens.append(("IDENT", m.group(0)))
            i = m.end()
            continue
        i += 1
    return tokens


def _expand_macros_in_line(line: str, macros: dict[str, tuple[list[str] | None, str]], active: set[str]) -> str:
    """Expand object and simple function macros while preserving quoted literals."""
    out = []
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if ch in ('"', "'"):
            q = ch
            start = i
            i += 1
            while i < n:
                if line[i] == "\\" and i + 1 < n:
                    i += 2
                    continue
                if line[i] == q:
                    i += 1
                    break
                i += 1
            out.append(line[start:i])
            continue
        if ch.isalpha() or ch == "_":
            m = _RE_IDENT.match(line, i)
            ident = m.group(0)
            i = m.end()
            if ident in macros and ident not in active:
                params, body = macros[ident]
                if params is None:
                    out.append(_expand_macros_in_line(body, macros, active | {ident}))
                    continue
                # Function-like macro: expect '('
                j = i
                while j < n and line[j].isspace():
                    j += 1
                if j < n and line[j] == "(":
                    args, end_pos = _split_macro_call_args(line, j + 1)
                    if args is not None and len(args) == len(params):
                        sub = body
                        for pname, aval in zip(params, args):
                            sub = re.sub(rf"\b{re.escape(pname)}\b", aval, sub)
                        out.append(_expand_macros_in_line(sub, macros, active | {ident}))
                        i = end_pos
                        continue
            out.append(ident)
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _split_macro_call_args(line: str, start: int) -> tuple[list[str] | None, int]:
    args: list[str] = []
    depth = 1
    cur: list[str] = []
    i = start
    n = len(line)
    quote = ""
    while i < n:
        ch = line[i]
        if quote:
            cur.append(ch)
            if ch == "\\" and i + 1 < n:
                cur.append(line[i + 1])
                i += 2
                continue
            if ch == quote:
                quote = ""
            i += 1
            continue
        if ch in ('"', "'"):
            quote = ch
            cur.append(ch)
            i += 1
            continue
        if ch == "(":
            depth += 1
            cur.append(ch)
        elif ch == ")":
            depth -= 1
            if depth == 0:
                piece = "".join(cur).strip()
                if piece or args:
                    args.append(piece)
                return args, i + 1
            cur.append(ch)
        elif ch == "," and depth == 1:
            args.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
        i += 1
    return None, start


def preprocess_script(mount: Any, script_path: str, *, defines: dict[str, str] | None = None) -> dict[str, Any]:
    """Preprocess #include, #define, and #if/#ifdef/#ifndef directives into one unit string."""
    macros: dict[str, tuple[list[str] | None, str]] = {}
    for k, v in (defines or {}).items():
        macros[k] = (None, str(v))
    included_files: list[str] = []
    emitted: list[str] = []

    def process_file(path: str, stack: tuple[str, ...]):
        norm = posixpath.normpath(path).lstrip("/")
        if norm in stack:
            raise PixelScriptError(f"cyclic #include detected: {norm}")
        included_files.append(norm)
        source = _read_script_source(mount, norm)
        cond_stack: list[dict[str, bool]] = []

        def currently_active() -> bool:
            return all(frame["active"] for frame in cond_stack)

        for raw_line in _strip_comments_and_splice(source):
            stripped = raw_line.strip()
            if stripped.startswith("#"):
                directive = stripped[1:].strip()
                # Inline trailing #endif on #define line seen in some PixelScript files
                if directive.startswith("define") and directive.endswith("#endif"):
                    tail_idx = directive.rfind("#endif")
                    if tail_idx > 0:
                        _handle_directive(directive[:tail_idx].strip(), norm, stack, cond_stack, currently_active)
                        _handle_directive("endif", norm, stack, cond_stack, currently_active)
                        continue
                _handle_directive(directive, norm, stack, cond_stack, currently_active)
            elif currently_active():
                emitted.append(_expand_macros_in_line(raw_line, macros, set()))
        if cond_stack:
            raise PixelScriptError(f"unterminated #if directive in {norm}")

    def _handle_directive(directive: str, cur_file: str, stack: tuple[str, ...], cond_stack, currently_active):
        m_kw = re.match(r"^([A-Za-z_]\w*)(.*)$", directive)
        kw = m_kw.group(1) if m_kw else ""
        arg = m_kw.group(2).strip() if m_kw else ""
        if kw == "ifdef":
            name = arg.split()[0]
            parent_active = currently_active()
            taken = name in macros
            cond_stack.append({"parent": parent_active, "active": parent_active and taken, "taken": taken})
            return
        if kw == "ifndef":
            name = arg.split()[0]
            parent_active = currently_active()
            taken = name not in macros
            cond_stack.append({"parent": parent_active, "active": parent_active and taken, "taken": taken})
            return
        if kw == "if":
            parent_active = currently_active()
            taken = bool(_eval_if_expr(arg, macros)) if parent_active else False
            cond_stack.append({"parent": parent_active, "active": parent_active and taken, "taken": taken})
            return
        if kw == "elif":
            if not cond_stack:
                raise PixelScriptError(f"unexpected #elif in {cur_file}")
            frame = cond_stack[-1]
            if frame["parent"] and not frame["taken"]:
                cond = bool(_eval_if_expr(arg, macros))
                frame["active"] = cond
                frame["taken"] = cond
            else:
                frame["active"] = False
            return
        if kw == "else":
            if not cond_stack:
                raise PixelScriptError(f"unexpected #else in {cur_file}")
            frame = cond_stack[-1]
            frame["active"] = frame["parent"] and not frame["taken"]
            frame["taken"] = True
            return
        if kw == "endif":
            if not cond_stack:
                raise PixelScriptError(f"unexpected #endif in {cur_file}")
            cond_stack.pop()
            return
        if not currently_active():
            return
        if kw == "undef":
            name = arg.split()[0]
            macros.pop(name, None)
            return
        m_inc = _RE_INCLUDE.match(directive)
        if m_inc:
            rel = m_inc.group(1).replace("\\", "/")
            joined = posixpath.normpath(posixpath.join(posixpath.dirname(cur_file), rel))
            process_file(joined, stack + (cur_file,))
            return
        m_def = _RE_DEFINE.match(directive)
        if m_def:
            name, params_raw, body = m_def.group(1), m_def.group(2), (m_def.group(3) or "").strip()
            params = [p.strip() for p in params_raw.split(",") if p.strip()] if params_raw is not None else None
            macros[name] = (params, body)
            return

    process_file(script_path, ())
    return {
        "entry": posixpath.normpath(script_path).lstrip("/"),
        "included_files": included_files,
        "defines": {k: v[1] for k, v in macros.items()},
        "source": "\n".join(emitted),
    }


@dataclass(frozen=True)
class Token:
    kind: str
    value: Any
    pos: int


def tokenize(source: str) -> list[Token]:
    """Tokenize preprocessed PixelScript source text."""
    tokens: list[Token] = []
    i = 0
    n = len(source)
    while i < n:
        ch = source[i]
        if ch.isspace():
            i += 1
            continue
        if ch in ('"', "'"):
            quote = ch
            i += 1
            chars: list[str] = []
            while i < n:
                c = source[i]
                if c == "\\" and i + 1 < n:
                    nxt = source[i + 1]
                    esc = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", '"': '"', "'": "'", "0": "\x00"}.get(nxt, nxt)
                    chars.append(esc)
                    i += 2
                    continue
                if c == quote:
                    i += 1
                    break
                chars.append(c)
                i += 1
            val = "".join(chars)
            if quote == "'":
                tokens.append(Token("NUMBER", ord(val[0]) if val else 0, i))
            else:
                tokens.append(Token("STRING", val, i))
            continue
        if ch.isdigit() or (ch == "." and i + 1 < n and source[i + 1].isdigit()):
            start = i
            if source[i:i + 2].lower() == "0x":
                i += 2
                while i < n and source[i] in "0123456789abcdefABCDEF":
                    i += 1
                tokens.append(Token("NUMBER", int(source[start:i], 16), start))
            else:
                has_dot = False
                while i < n and (source[i].isdigit() or (source[i] == "." and not has_dot)):
                    if source[i] == ".":
                        has_dot = True
                    i += 1
                raw_num = source[start:i]
                if i < n and source[i] in "fF":
                    has_dot = True
                    i += 1
                tokens.append(Token("NUMBER", float(raw_num) if has_dot else int(raw_num), start))
            continue
        if ch.isalpha() or ch == "_":
            m = _RE_IDENT.match(source, i)
            tokens.append(Token("IDENT", m.group(0), i))
            i = m.end()
            continue
        matched_multi = False
        for op in _MULTI_OPS:
            if source.startswith(op, i):
                tokens.append(Token("OP", op, i))
                i += len(op)
                matched_multi = True
                break
        if matched_multi:
            continue
        if ch in _PUNCTS:
            tokens.append(Token("PUNCT", ch, i))
            i += 1
            continue
        if ch in _SINGLE_OPS:
            tokens.append(Token("OP", ch, i))
            i += 1
            continue
        raise PixelScriptError(f"unexpected character {ch!r} at offset {i}")
    tokens.append(Token("EOF", "", n))
    return tokens


# --- AST Nodes ---

@dataclass
class Program:
    enums: list[tuple[str | None, list[tuple[str, Any]]]] = field(default_factory=list)
    globals: list[Any] = field(default_factory=list)
    functions: dict[str, Any] = field(default_factory=dict)


@dataclass
class Param:
    type_name: str
    name: str
    is_ref: bool = False
    is_ptr: bool = False


@dataclass
class FunctionDef:
    return_type: str
    name: str
    params: list[Param]
    body: list[Any]
    return_ref: bool = False


@dataclass
class VarDecl:
    type_name: str
    items: list[tuple[str, Any, bool, bool, tuple[Any, ...]]]  # (name, init_expr, is_ref, is_ptr, array_dims)


@dataclass
class Block:
    stmts: list[Any]


@dataclass
class IfStmt:
    cond: Any
    then_branch: Any
    else_branch: Any = None


@dataclass
class SwitchStmt:
    expr: Any
    cases: list[tuple[Any, list[Any]]]  # case_expr is None for default:


@dataclass
class WhileStmt:
    cond: Any
    body: Any


@dataclass
class ForStmt:
    init: Any
    cond: Any
    post: Any
    body: Any


@dataclass
class ReturnStmt:
    expr: Any = None


@dataclass
class BreakStmt:
    pass


@dataclass
class ContinueStmt:
    pass


@dataclass
class ExprStmt:
    expr: Any


@dataclass
class Literal:
    value: Any


@dataclass
class Ident:
    name: str


@dataclass
class ScopedIdent:
    scope_name: str
    member: str


@dataclass
class InitList:
    items: list[Any]


@dataclass
class UnaryOp:
    op: str
    expr: Any
    postfix: bool = False


@dataclass
class CastExpr:
    target_type: str
    expr: Any


@dataclass
class BinaryOp:
    op: str
    left: Any
    right: Any


@dataclass
class AssignOp:
    op: str
    target: Any
    value: Any


@dataclass
class TernaryOp:
    cond: Any
    true_expr: Any
    false_expr: Any


@dataclass
class CallExpr:
    callee: Any
    args: list[Any]


@dataclass
class MemberExpr:
    obj: Any
    member: str
    is_arrow: bool = False


@dataclass
class IndexExpr:
    obj: Any
    index: Any


class _Parser:
    def __init__(self, tokens: list[Token]):
        self.tokens = tokens
        self.pos = 0

    def peek(self, offset: int = 0) -> Token:
        idx = self.pos + offset
        return self.tokens[idx] if idx < len(self.tokens) else self.tokens[-1]

    def advance(self) -> Token:
        tok = self.peek()
        self.pos += 1
        return tok

    def match(self, kind: str, value: Any = None) -> bool:
        tok = self.peek()
        if tok.kind == kind and (value is None or tok.value == value):
            self.pos += 1
            return True
        return False

    def expect(self, kind: str, value: Any = None) -> Token:
        tok = self.peek()
        if tok.kind != kind or (value is not None and tok.value != value):
            raise PixelScriptError(f"expected {kind} {value!r}, got {tok.kind} {tok.value!r} at {tok.pos}")
        self.pos += 1
        return tok

    def parse_program(self) -> Program:
        prog = Program()
        while self.peek().kind != "EOF":
            while self.match("PUNCT", ";"):
                pass
            if self.peek().kind == "EOF":
                break
            if self.peek().kind == "IDENT" and self.peek().value == "enum":
                prog.enums.append(self._parse_enum())
                continue
            type_name, is_ptr, is_ref = self._parse_type_spec()
            ident = self.expect("IDENT").value
            if self.match("PUNCT", "("):
                params = self._parse_param_list()
                self.expect("PUNCT", ")")
                if self.match("PUNCT", ";"):
                    continue  # forward declaration
                self.expect("PUNCT", "{")
                body = self._parse_block_stmts()
                prog.functions[ident] = FunctionDef(type_name, ident, params, body, return_ref=is_ref)
            else:
                prog.globals.append(self._parse_var_decl_rest(type_name, ident, is_ref, is_ptr))
        return prog

    def _parse_enum(self):
        self.expect("IDENT", "enum")
        enum_name = None
        if self.peek().kind == "IDENT":
            enum_name = self.advance().value
        self.expect("PUNCT", "{")
        entries: list[tuple[str, Any]] = []
        while not (self.peek().kind == "PUNCT" and self.peek().value == "}"):
            name = self.expect("IDENT").value
            val_expr = None
            if self.match("OP", "="):
                val_expr = self._parse_expr()
            entries.append((name, val_expr))
            if not self.match("PUNCT", ","):
                break
        self.expect("PUNCT", "}")
        self.match("PUNCT", ";")
        return enum_name, entries

    def _parse_type_spec(self) -> tuple[str, bool, bool]:
        while self.peek().kind == "IDENT" and self.peek().value in TYPE_QUALIFIERS:
            self.advance()
        type_name = self.expect("IDENT").value
        is_ptr = False
        is_ref = False
        while self.peek().kind == "OP" and self.peek().value in ("*", "&"):
            op = self.advance().value
            if op == "*":
                is_ptr = True
            else:
                is_ref = True
        return type_name, is_ptr, is_ref

    def _parse_param_list(self) -> list[Param]:
        params: list[Param] = []
        if self.peek().kind == "PUNCT" and self.peek().value == ")":
            return params
        if self.peek().kind == "IDENT" and self.peek().value == "void" and self.peek(1).value == ")":
            self.advance()
            return params
        while True:
            tname, is_ptr, is_ref = self._parse_type_spec()
            pname = ""
            if self.peek().kind == "IDENT":
                pname = self.advance().value
            if self.match("OP", "="):
                self._parse_assign()  # skip unused default arg syntax if present
            params.append(Param(tname, pname, is_ref=is_ref, is_ptr=is_ptr))
            if not self.match("PUNCT", ","):
                break
        return params

    def _parse_initializer(self):
        if self.match("PUNCT", "{"):
            items = []
            while not (self.peek().kind == "PUNCT" and self.peek().value == "}"):
                items.append(self._parse_initializer())
                if not self.match("PUNCT", ","):
                    break
            self.expect("PUNCT", "}")
            return InitList(items)
        return self._parse_assign()

    def _parse_var_decl_rest(self, type_name: str, first_name: str, is_ref: bool, is_ptr: bool) -> VarDecl:
        items = []
        name, ref, ptr = first_name, is_ref, is_ptr
        while True:
            dims: list[Any] = []
            while self.match("PUNCT", "["):
                if self.match("PUNCT", "]"):
                    dims.append(None)
                else:
                    dims.append(self._parse_expr())
                    self.expect("PUNCT", "]")
            init = None
            if self.match("OP", "="):
                init = self._parse_initializer()
            elif not dims and self.match("PUNCT", "("):
                ctor_args = []
                if not (self.peek().kind == "PUNCT" and self.peek().value == ")"):
                    while True:
                        ctor_args.append(self._parse_assign())
                        if not self.match("PUNCT", ","):
                            break
                self.expect("PUNCT", ")")
                if len(ctor_args) == 1:
                    init = ctor_args[0]
                elif ctor_args:
                    init = InitList(ctor_args)
            items.append((name, init, ref, ptr, tuple(dims)))
            if not self.match("PUNCT", ","):
                break
            ref = False
            ptr = False
            while self.peek().kind == "OP" and self.peek().value in ("*", "&"):
                if self.advance().value == "*":
                    ptr = True
                else:
                    ref = True
            name = self.expect("IDENT").value
        self.expect("PUNCT", ";")
        return VarDecl(type_name, items)

    def _looks_like_var_decl(self) -> bool:
        idx = self.pos
        if self.tokens[idx].kind != "IDENT":
            return False
        if self.tokens[idx].value in ("return", "if", "else", "switch", "case", "default", "for", "while", "break", "continue"):
            return False
        while idx < len(self.tokens) and self.tokens[idx].kind == "IDENT" and self.tokens[idx].value in TYPE_QUALIFIERS:
            idx += 1
        if idx >= len(self.tokens) or self.tokens[idx].kind != "IDENT":
            return False
        first = self.tokens[idx].value
        idx += 1
        saw_ptr_or_ref = False
        while idx < len(self.tokens) and self.tokens[idx].kind == "OP" and self.tokens[idx].value in ("*", "&"):
            saw_ptr_or_ref = True
            idx += 1
        if idx < len(self.tokens) and self.tokens[idx].kind == "IDENT":
            # Guard against `a * b`: only treat `<type> * <name>` as declaration if <type> is a known type
            # or followed by `=`, `;`, `,`, `[`, or `(`.
            if first in BASE_TYPES or not saw_ptr_or_ref:
                return True
            after = self.tokens[idx + 1] if idx + 1 < len(self.tokens) else Token("EOF", "", 0)
            return after.value in ("=", ";", ",", "[", "(")
        return False

    def _parse_block_stmts(self) -> list[Any]:
        stmts = []
        while not (self.peek().kind == "PUNCT" and self.peek().value == "}"):
            if self.peek().kind == "EOF":
                raise PixelScriptError("unexpected EOF inside block")
            stmts.append(self._parse_stmt())
        self.expect("PUNCT", "}")
        return stmts

    def _parse_stmt(self) -> Any:
        if self.match("PUNCT", ";"):
            return Block([])
        if self.match("PUNCT", "{"):
            return Block(self._parse_block_stmts())
        tok = self.peek()
        if tok.kind == "IDENT":
            if tok.value == "if":
                self.advance()
                self.expect("PUNCT", "(")
                cond = self._parse_expr()
                self.expect("PUNCT", ")")
                then_b = self._parse_stmt()
                else_b = self._parse_stmt() if self.match("IDENT", "else") else None
                return IfStmt(cond, then_b, else_b)
            if tok.value == "switch":
                return self._parse_switch()
            if tok.value == "while":
                self.advance()
                self.expect("PUNCT", "(")
                cond = self._parse_expr()
                self.expect("PUNCT", ")")
                return WhileStmt(cond, self._parse_stmt())
            if tok.value == "for":
                return self._parse_for()
            if tok.value == "return":
                self.advance()
                if self.match("PUNCT", ";"):
                    return ReturnStmt(None)
                expr = self._parse_expr()
                self.expect("PUNCT", ";")
                return ReturnStmt(expr)
            if tok.value == "break":
                self.advance()
                self.expect("PUNCT", ";")
                return BreakStmt()
            if tok.value == "continue":
                self.advance()
                self.expect("PUNCT", ";")
                return ContinueStmt()
            if tok.value == "enum":
                return ExprStmt(Literal(self._parse_enum()))
            if self._looks_like_var_decl():
                tname, is_ptr, is_ref = self._parse_type_spec()
                ident = self.expect("IDENT").value
                return self._parse_var_decl_rest(tname, ident, is_ref, is_ptr)
        expr = self._parse_expr()
        self.expect("PUNCT", ";")
        return ExprStmt(expr)

    def _parse_switch(self) -> SwitchStmt:
        self.expect("IDENT", "switch")
        self.expect("PUNCT", "(")
        expr = self._parse_expr()
        self.expect("PUNCT", ")")
        self.expect("PUNCT", "{")
        cases: list[tuple[Any, list[Any]]] = []
        while not (self.peek().kind == "PUNCT" and self.peek().value == "}"):
            if self.match("IDENT", "case"):
                case_val = self._parse_expr()
                self.expect("OP", ":")
            elif self.match("IDENT", "default"):
                case_val = None
                self.expect("OP", ":")
            else:
                raise PixelScriptError(f"expected case/default inside switch, got {self.peek()}")
            body: list[Any] = []
            while not (self.peek().kind == "PUNCT" and self.peek().value == "}") and not (
                self.peek().kind == "IDENT" and self.peek().value in ("case", "default")
            ):
                body.append(self._parse_stmt())
            cases.append((case_val, body))
        self.expect("PUNCT", "}")
        return SwitchStmt(expr, cases)

    def _parse_for(self) -> ForStmt:
        self.expect("IDENT", "for")
        self.expect("PUNCT", "(")
        if self.match("PUNCT", ";"):
            init = None
        elif self._looks_like_var_decl():
            tname, is_ptr, is_ref = self._parse_type_spec()
            ident = self.expect("IDENT").value
            init = self._parse_var_decl_rest(tname, ident, is_ref, is_ptr)
        else:
            init = self._parse_expr()
            self.expect("PUNCT", ";")
        cond = None if (self.peek().kind == "PUNCT" and self.peek().value == ";") else self._parse_expr()
        self.expect("PUNCT", ";")
        post = None if (self.peek().kind == "PUNCT" and self.peek().value == ")") else self._parse_expr()
        self.expect("PUNCT", ")")
        return ForStmt(init, cond, post, self._parse_stmt())

    def _parse_expr(self):
        return self._parse_assign()

    def _parse_assign(self):
        left = self._parse_ternary()
        if self.peek().kind == "OP" and self.peek().value in ("=", "+=", "-=", "*=", "/=", "%=", "&=", "|=", "^="):
            op = self.advance().value
            return AssignOp(op, left, self._parse_assign())
        return left

    def _parse_ternary(self):
        cond = self._parse_logical_or()
        if self.match("OP", "?"):
            t_expr = self._parse_expr()
            self.expect("OP", ":")
            f_expr = self._parse_ternary()
            return TernaryOp(cond, t_expr, f_expr)
        return cond

    def _parse_logical_or(self):
        expr = self._parse_logical_and()
        while self.match("OP", "||"):
            expr = BinaryOp("||", expr, self._parse_logical_and())
        return expr

    def _parse_logical_and(self):
        expr = self._parse_bit_or()
        while self.match("OP", "&&"):
            expr = BinaryOp("&&", expr, self._parse_bit_or())
        return expr

    def _parse_bit_or(self):
        expr = self._parse_bit_xor()
        while self.match("OP", "|"):
            expr = BinaryOp("|", expr, self._parse_bit_xor())
        return expr

    def _parse_bit_xor(self):
        expr = self._parse_bit_and()
        while self.match("OP", "^"):
            expr = BinaryOp("^", expr, self._parse_bit_and())
        return expr

    def _parse_bit_and(self):
        expr = self._parse_equality()
        while self.match("OP", "&"):
            expr = BinaryOp("&", expr, self._parse_equality())
        return expr

    def _parse_equality(self):
        expr = self._parse_relational()
        while self.peek().kind == "OP" and self.peek().value in ("==", "!="):
            op = self.advance().value
            expr = BinaryOp(op, expr, self._parse_relational())
        return expr

    def _parse_relational(self):
        expr = self._parse_shift()
        while self.peek().kind == "OP" and self.peek().value in ("<", "<=", ">", ">="):
            op = self.advance().value
            expr = BinaryOp(op, expr, self._parse_shift())
        return expr

    def _parse_shift(self):
        expr = self._parse_additive()
        while self.peek().kind == "OP" and self.peek().value in ("<<", ">>"):
            op = self.advance().value
            expr = BinaryOp(op, expr, self._parse_additive())
        return expr

    def _parse_additive(self):
        expr = self._parse_multiplicative()
        while self.peek().kind == "OP" and self.peek().value in ("+", "-"):
            op = self.advance().value
            expr = BinaryOp(op, expr, self._parse_multiplicative())
        return expr

    def _parse_multiplicative(self):
        expr = self._parse_unary()
        while self.peek().kind == "OP" and self.peek().value in ("*", "/", "%"):
            op = self.advance().value
            expr = BinaryOp(op, expr, self._parse_unary())
        return expr

    def _looks_like_angle_cast(self) -> bool:
        if not (self.peek().kind == "OP" and self.peek().value == "<"):
            return False
        idx = self.pos + 1
        while idx < len(self.tokens) and self.tokens[idx].kind == "IDENT" and self.tokens[idx].value in TYPE_QUALIFIERS:
            idx += 1
        if idx >= len(self.tokens) or self.tokens[idx].kind != "IDENT":
            return False
        idx += 1
        while idx < len(self.tokens) and self.tokens[idx].kind == "OP" and self.tokens[idx].value in ("*", "&"):
            idx += 1
        return (idx + 1 < len(self.tokens)
                and self.tokens[idx].kind == "OP" and self.tokens[idx].value == ">"
                and self.tokens[idx + 1].kind == "PUNCT" and self.tokens[idx + 1].value == "(")

    def _parse_unary(self):
        if self.peek().kind == "OP" and self.peek().value in ("!", "~", "+", "-", "++", "--", "*", "&"):
            op = self.advance().value
            return UnaryOp(op, self._parse_unary(), postfix=False)
        return self._parse_postfix()

    def _parse_postfix(self):
        expr = self._parse_primary()
        while True:
            if self.match("PUNCT", "("):
                args = []
                if not (self.peek().kind == "PUNCT" and self.peek().value == ")"):
                    while True:
                        args.append(self._parse_expr())
                        if not self.match("PUNCT", ","):
                            break
                self.expect("PUNCT", ")")
                expr = CallExpr(expr, args)
            elif self.match("PUNCT", "."):
                member = self.expect("IDENT").value
                expr = MemberExpr(expr, member, is_arrow=False)
            elif self.match("OP", "->"):
                member = self.expect("IDENT").value
                expr = MemberExpr(expr, member, is_arrow=True)
            elif self.match("PUNCT", "["):
                idx = self._parse_expr()
                self.expect("PUNCT", "]")
                expr = IndexExpr(expr, idx)
            elif self.peek().kind == "OP" and self.peek().value in ("++", "--"):
                expr = UnaryOp(self.advance().value, expr, postfix=True)
            else:
                break
        return expr

    def _parse_primary(self):
        if self._looks_like_angle_cast():
            self.advance()  # '<'
            tname, _, _ = self._parse_type_spec()
            self.expect("OP", ">")
            self.expect("PUNCT", "(")
            inner = self._parse_expr()
            self.expect("PUNCT", ")")
            return CastExpr(tname, inner)
        tok = self.peek()
        if tok.kind in ("NUMBER", "STRING"):
            self.advance()
            return Literal(tok.value)
        if tok.kind == "IDENT":
            ident = self.advance().value
            if self.match("OP", "::"):
                member = self.expect("IDENT").value
                return ScopedIdent(ident, member)
            return Ident(ident)
        if self.match("PUNCT", "("):
            expr = self._parse_expr()
            self.expect("PUNCT", ")")
            return expr
        raise PixelScriptError(f"unexpected token {tok.kind} {tok.value!r} at {tok.pos}")


def parse_pixel_script(source: str) -> Program:
    """Parse preprocessed PixelScript source text into an AST Program."""
    return _Parser(tokenize(source)).parse_program()


# --- Runtime Values & Host Proxies ---

class ScriptString:
    """Mutable PixelScript string supporting += int/str concatenation and .c_str()."""

    def __init__(self, value: Any = ""):
        self.value = "" if value is None else str(value)

    def assign(self, value: Any):
        self.value = value.value if isinstance(value, ScriptString) else ("" if value is None else str(value))
        return self

    def append(self, value: Any):
        add = value.value if isinstance(value, ScriptString) else str(value)
        self.value += add
        return self

    def c_str(self) -> str:
        return self.value

    def __str__(self):
        return self.value

    def __eq__(self, other):
        if isinstance(other, ScriptString):
            return self.value == other.value
        return self.value == other


class ScriptVariant:
    """Nested dynamic map/scalar implementing PixelScript variant semantics."""

    def __init__(self, scalar: Any = None):
        self.scalar = scalar
        self.entries: dict[Any, ScriptVariant] = {}

    def ref(self, key: Any) -> "ScriptVariant":
        if key not in self.entries:
            self.entries[key] = ScriptVariant(0)
        return self.entries[key]

    def has(self, key: Any) -> bool:
        return key in self.entries

    def get(self, key: Any) -> "ScriptVariant":
        return self.entries.get(key, ScriptVariant(0))

    def push_back(self, value: Any) -> None:
        self.set(len(self.entries), value)

    def set(self, key: Any, value: Any) -> None:
        if isinstance(value, ScriptVariant):
            clone = ScriptVariant(value.scalar)
            clone.entries = dict(value.entries)
            self.entries[key] = clone
        else:
            self.entries[key] = ScriptVariant(value)

    def to_int(self) -> int:
        if isinstance(self.scalar, bool):
            return int(self.scalar)
        if isinstance(self.scalar, (int, float)):
            return int(self.scalar)
        if isinstance(self.scalar, str) and self.scalar:
            try:
                return int(self.scalar, 0)
            except ValueError:
                return 0
        return 0

    def to_str(self) -> str:
        return "" if self.scalar is None else str(self.scalar)

    def snapshot(self) -> Any:
        if self.entries:
            return {k: v.snapshot() for k, v in self.entries.items()}
        return self.scalar


class _ExcelLineProxy:
    def __init__(self, row):
        self.row = row

    def SafeGetStr(self, col: int, strict: bool = False) -> str:
        if col < 0 or col >= len(self.row.cells):
            return ""
        return self.row.cells[col].strip()

    def SafeGetInt(self, col: int, strict: bool = False) -> int:
        if col < 0 or col >= len(self.row.cells):
            return 0
        raw = self.row.cells[col].strip()
        if not raw:
            return 0
        return parse_int(raw)

    def _array_tokens(self, col: int) -> list[int]:
        if col < 0 or col >= len(self.row.cells):
            return []
        raw = self.row.cells[col].strip()
        if not raw:
            return []
        return [parse_int(tok) for tok in raw.split("*") if tok != ""]

    def GetArraySize(self, col: int) -> int:
        return len(self._array_tokens(col))

    def SafeGetArrayInt(self, col: int, index: int, strict: bool = False) -> int:
        tokens = self._array_tokens(col)
        if 0 <= index < len(tokens):
            return tokens[index]
        return 0


class _StateMngProxy:
    def __init__(self, player_data: dict[str, Any], host: "WorldScriptHost", player_gid: int):
        self._player = player_data
        self._host = host
        self._gid = player_gid

    def _state_set(self) -> set[int]:
        states = self._player.setdefault("states", set())
        if not isinstance(states, set):
            states = set(states)
            self._player["states"] = states
        return states

    def GetStateGroup(self, group_id: int):
        sid = int(group_id) & 0xFFFF
        return {"group_id": sid} if sid in self._state_set() else None

    def AddStateGroup(self, group_id: int, src_only_id: int = 0, duration: int = 0) -> bool:
        sid = int(group_id) & 0xFFFF
        self._state_set().add(sid)
        self._host.state_additions.append({
            "player_gid": self._gid,
            "group_id": sid,
            "src_only_id": int(src_only_id),
            "duration": int(duration),
        })
        return True

    def DelStateGroupByGroupID(self, group_id: int) -> None:
        sid = int(group_id)
        self._host.state_deletions.append(sid)
        self._state_set().discard(sid)


class _ItemMngProxy:
    def __init__(self, host: "WorldScriptHost", player_gid: int):
        self._host = host
        self._gid = player_gid

    def Script_ClearBox(self, box_id: int) -> None:
        self._host.box_clears.append({"player_gid": self._gid, "box_id": int(box_id)})

    def Script_AddItem(self, item_id: int, count: int = 1, log_type: int = 0) -> bool:
        self._host.item_adds.append({
            "player_gid": self._gid,
            "item_id": int(item_id),
            "count": int(count),
            "log_type": int(log_type),
        })
        return True

    def GetItemNumFromExcelID(self, item_id: int, box: int) -> int:
        return self._host.players[self._gid]["item_use_inventory"].count(item_id, box)

    def AddVarItems(self, items: ScriptVariant, box: int) -> bool:
        values = [items.get(index).to_int() for index in range(len(items.entries))]
        return self._host.players[self._gid]["item_use_inventory"].add(values, box)

    def Script_DelItemFromExcel(self, item_id: int, count: int, box: int) -> bool:
        return self._host.players[self._gid]["item_use_inventory"].remove_template(item_id, count, box)


class _PlayerMngProxy:
    def __init__(self, host: "WorldScriptHost", gid: int, data: dict[str, Any]):
        self._host = host
        self._gid = gid
        self._data = data

    def GetGID(self) -> int:
        return self._gid

    def GetDataMng(self):
        return self

    GetAutoID = GetGID

    def GetScnAutoID(self) -> int:
        return int(self._data.get("scene_id", 0))

    def GetPosX(self) -> float:
        return float(self._data.get("x", 0.0))

    def GetPosZ(self) -> float:
        return float(self._data.get("z", 0.0))

    def GetPlayerGID(self) -> int:
        return self._gid

    def GetOnlyID(self) -> int:
        return int(self._data.get("only_id", self._gid))

    def GetName(self) -> str:
        return self._data.get("name", f"Player{self._gid}")

    def GetAreaExcelID(self) -> int:
        return int(self._data.get("area_excel_id", 0))

    def GetAtb(self, atb_id: int) -> int:
        atbs = self._data.get("atbs", {})
        if int(atb_id) in atbs:
            return int(atbs[int(atb_id)])
        return int(atbs.get(str(int(atb_id)), 0))

    def GetDWordTemp(self, slot: int) -> int:
        temps = self._data.get("dword_temp", {})
        if int(slot) in temps:
            return int(temps[int(slot)])
        return int(temps.get(str(int(slot)), 0))

    def SetDWordTemp(self, slot: int, value: int) -> None:
        slot_i, val_i = int(slot), int(value)
        temps = self._data.setdefault("dword_temp", {})
        temps[slot_i] = val_i
        self._host.player_temp_writes.append({"player_gid": self._gid, "slot": slot_i, "value": val_i, "width": 32})

    def GetDWordFlag(self, slot: int) -> int:
        flags = self._data.get("dword_flags", {})
        index = int(slot)
        return int(flags.get(index, flags.get(str(index), 0)))

    def SetDWordFlag(self, slot: int, value: int) -> bool:
        index, new_value = int(slot), int(value)
        if not 0 <= index < 256 or not 0 <= new_value < 2**32:
            return False
        if self.GetDWordFlag(index) == new_value:
            return False
        self._data.setdefault("dword_flags", {})[index] = new_value
        update = {"player_gid": self._gid, "slot": index, "value": new_value}
        self._host.player_flag_writes.append(update)
        self._host.outbound.append(("flag", update))
        return True

    def GetQWordTemp(self, slot: int) -> int:
        temps = self._data.get("qword_temp", {})
        if int(slot) in temps:
            return int(temps[int(slot)])
        return int(temps.get(str(int(slot)), 0))

    def SetQWordTemp(self, slot: int, value: int) -> None:
        slot_i, val_i = int(slot), int(value)
        temps = self._data.setdefault("qword_temp", {})
        temps[slot_i] = val_i
        self._host.player_temp_writes.append({"player_gid": self._gid, "slot": slot_i, "value": val_i, "width": 64})

    def GetStateMng(self) -> _StateMngProxy:
        return _StateMngProxy(self._data, self._host, self._gid)

    def SendShowJm(self, cmd: int, p1: int = 0, p2: int = 0, p3: int = 0) -> None:
        packet = {
            "player_gid": self._gid,
            "cmd": int(cmd),
            "args": [int(p1), int(p2), int(p3)],
        }
        self._host.ui_packets.append(packet)
        self._host.outbound.append(("ui", packet))

    def ChgSvr(self, target_server_index: int) -> None:
        self._host.server_changes.append({
            "player_gid": self._gid,
            "target_server_index": int(target_server_index),
        })

    def SubMoney(self, delta: int, trade_id: Any, log_type: int, log_sub: int, remark: str, bound_flag: int) -> bool:
        allowed = bool(self._data.get("allow_sub_money", True))
        self._host.money_ops.append({
            "player_gid": self._gid,
            "delta": int(delta),
            "log_type": int(log_type),
            "log_sub": int(log_sub),
            "bound_flag": int(bound_flag),
            "succeeded": allowed,
        })
        return allowed


class _ChaMngProxy:
    def __init__(self, gid: int):
        self._gid = gid

    def GetPlayerGID(self) -> int:
        return self._gid


class _PlayerChaProxy:
    def __init__(self, host: "WorldScriptHost", gid: int, data: dict[str, Any]):
        self._host = host
        self._gid = gid
        self._data = data

    def GetAutoID(self) -> int:
        return self._gid

    def IsDead(self) -> bool:
        return bool(self._data.get("dead", False))

    def SetDead(self, dead: Any = True, *args) -> None:
        self._data["dead"] = bool(dead)

    def GetPosX(self) -> float:
        return float(self._data.get("x", 0.0))

    def GetPosZ(self) -> float:
        return float(self._data.get("z", 0.0))

    def GetChaDataMng(self) -> _PlayerMngProxy:
        return _PlayerMngProxy(self._host, self._gid, self._data)

    GetDataMng = GetChaDataMng

    def SetMoveStatus(self, mode: int, x: float, z: float, area_id: int, yaw: float, dist: float) -> bool:
        self._host.moves.append({
            "player_gid": self._gid,
            "mode": int(mode),
            "x": float(x),
            "z": float(z),
            "area_id": int(area_id),
            "yaw": float(yaw),
            "dist": float(dist),
        })
        return True


class _AreaPos:
    def __init__(self):
        self.fX = 0.0
        self.fZ = 0.0
        self.qwAreaID = 0


class _ScnObjMngProxy:
    def __init__(self, host: "WorldScriptHost", scn_id: int, entry: dict[str, Any]):
        self._host = host
        self._scn_id = scn_id
        self._entry = entry
        self._iter_gids: list[int] = []
        self._iter_index = 0

    def GetNoDeadAliasNpcNum(self, alias: str) -> int:
        counts = self._entry.get("alive_alias_counts", {})
        return int(counts.get(str(alias), 0))

    def GetServerCha(self, object_id: int):
        nid = int(object_id)
        npc = self._host.npcs.get(nid)
        if npc is None or npc.get("scene_id") != self._scn_id:
            return None
        return _PlayerChaProxy(self._host, nid, npc)

    def FindAliasNpc(self, alias: str):
        for nid, npc in self._host.npcs.items():
            if npc.get("alias") == alias and npc.get("scene_id") == self._scn_id:
                return self.GetServerCha(nid)
        return None

    def GetFirstPlayerCha(self):
        explicit = self._entry.get("player_gids")
        if explicit is not None:
            self._iter_gids = [int(g) for g in explicit if int(g) in self._host.players]
        else:
            self._iter_gids = [gid for gid, p in self._host.players.items()
                               if p.get("scene_id", self._scn_id) == self._scn_id]
        self._iter_index = 0
        return self.GetNextPlayerCha()

    def GetNextPlayerCha(self):
        if self._iter_index >= len(self._iter_gids):
            return None
        gid = self._iter_gids[self._iter_index]
        self._iter_index += 1
        return _PlayerChaProxy(self._host, gid, self._host.players[gid])


class _ScnUnitProxy:
    def __init__(self, host: "WorldScriptHost", scn_id: int, entry: dict[str, Any]):
        self._host = host
        self._scn_id = scn_id
        self._entry = entry

    def GetExcelID(self) -> int:
        return int(self._entry.get("scene_excel_id", self._scn_id))

    def GetObjMngS(self):
        return _ScnObjMngProxy(self._host, self._scn_id, self._entry)

    def GetDWordTemp(self, slot: int) -> int:
        temp_state = self._entry["temp_state"]
        if hasattr(temp_state, "read_word"):
            val = temp_state.read_word(int(slot))
            return 0 if val is None else int(val)
        return int(temp_state.get(int(slot), 0))

    def SetDWordTemp(self, slot: int, value: int) -> None:
        slot_i, val_i = int(slot), int(value)
        temp_state = self._entry["temp_state"]
        if hasattr(temp_state, "set_word"):
            temp_state.set_word(slot_i, val_i)
        else:
            temp_state[slot_i] = val_i
        self._host.temp_writes.append({"scene_id": self._scn_id, "slot": slot_i, "value": val_i})

    def GetVariant(self) -> ScriptVariant:
        return self._entry["variant"]

    def AddNpcByRefresh(self, area_excel_id: int, cha_id: int, count: int) -> None:
        self._host.npc_spawns.append({
            "scene_id": self._scn_id,
            "area_excel_id": int(area_excel_id),
            "cha_id": int(cha_id),
            "count": int(count),
        })

    def Script_GetPortal(self, point_name: str, pos: Any) -> bool:
        portals = self._entry.get("portals", {})
        key = point_name.c_str() if hasattr(point_name, "c_str") else str(point_name)
        if key in portals:
            info = portals[key]
            pos.fX = float(info.get("x", 0.0))
            pos.fZ = float(info.get("z", 0.0))
            pos.qwAreaID = int(info.get("area_id", 0))
            return True
        return False


class _UtilityData:
    def __init__(self, host: "WorldScriptHost"):
        self._host = host
        self._scn: _ScnUnitProxy | None = None
        self._scn_obj: _ScnObjMngProxy | None = None
        self._cha: _ChaMngProxy | None = None
        self._player_mng: _PlayerMngProxy | None = None
        self._player: _PlayerChaProxy | None = None
        self._npc: _PlayerChaProxy | None = None
        self._npc_mng: _PlayerMngProxy | None = None
        self._item_mng: _ItemMngProxy | None = None
        self._line: _ExcelLineProxy | None = None
        self._player_gid: int = 0

    def CheckScn(self, scn_id: int) -> bool:
        scn = self._host.get_scene(int(scn_id))
        if scn is None:
            return False
        self._scn = scn
        self._scn_obj = _ScnObjMngProxy(self._host, scn._scn_id, scn._entry)
        return True

    def TryScn(self, scn_id: int) -> bool:
        return self.CheckScn(scn_id)

    def CheckScnNpc(self, scn_id: int, npc_id: int) -> bool:
        if not self.CheckScn(scn_id):
            return False
        nid = int(npc_id)
        ndata = self._host.npcs.get(nid)
        if ndata is None:
            ndata = (self._scn._entry.get("npcs") or {}).get(nid)
        if ndata is None:
            return False
        self._npc = _PlayerChaProxy(self._host, nid, ndata)
        self._npc_mng = _PlayerMngProxy(self._host, nid, ndata)
        self._cha = _ChaMngProxy(nid)
        return True

    def CheckPlayerGID(self, player_gid: int) -> bool:
        gid = int(player_gid)
        pdata = self._host.players.get(gid)
        if pdata is None or not pdata.get("loaded", True):
            return False
        self._player_gid = gid
        self._player_mng = _PlayerMngProxy(self._host, gid, pdata)
        self._player = _PlayerChaProxy(self._host, gid, pdata)
        self._item_mng = _ItemMngProxy(self._host, gid)
        self._cha = _ChaMngProxy(gid)
        return True

    def TryPlayerGID(self, player_gid: int) -> bool:
        return self.CheckPlayerGID(player_gid)

    def TryScnCha(self, scn_id: int, src_cha_id: int) -> bool:
        if not self.CheckScn(scn_id):
            return False
        cha_id = int(src_cha_id)
        gid = self._host.cha_to_player.get(cha_id, cha_id if cha_id in self._host.players else None)
        if gid is None:
            return False
        self._cha = _ChaMngProxy(gid)
        return True

    def CheckLine(self, table_id: int, row_key: int) -> bool:
        line = self._host.get_excel_line(int(table_id), int(row_key))
        if line is None:
            return False
        self._line = line
        return True

    def TryLine(self, table_id: int, row_key: int) -> bool:
        return self.CheckLine(table_id, row_key)

    def GetScnUnit(self):
        return self._scn

    def GetObjMng(self):
        return self._scn_obj

    def GetObjMngS(self):
        return self._scn_obj

    def GetChaMng(self):
        return self._cha

    def GetPlayerMng(self):
        return self._player_mng

    def GetDataMng(self):
        return self._player_mng or self._npc_mng

    def GetPlayerUnit(self):
        return self._player_mng

    def GetPlayer(self):
        return self._player

    def GetServerCha(self):
        return self._player or self._npc

    def GetNpc(self):
        return self._npc

    def GetNpcMng(self):
        return self._npc_mng

    def GetItemMng(self):
        return self._item_mng

    def GetLine(self):
        return self._line

    def GetPlayerGID(self) -> int:
        return self._player_gid


class _ScriptManagerProxy:
    def __init__(self, host: "WorldScriptHost"):
        self._host = host
        self._active_dlg: dict[str, Any] | None = None

    def OutputMsg(self, talk_id: int, channel: int, send_mode: int, target: int, *fmt_args) -> None:
        message = {
            "talk_id": int(talk_id),
            "channel": int(channel),
            "send_mode": int(send_mode),
            "target": int(target),
            "args": list(fmt_args),
        }
        self._host.messages.append(message)
        self._host.outbound.append(("text", message))

    def BeginDlg(self, talk_id: int, npc_id: int) -> None:
        self._active_dlg = {
            "talk_id": int(talk_id),
            "npc_id": int(npc_id),
            "selections": [],
            "closed_for_player": None,
            "flag": None,
        }

    def AddSelDlg(self, button_talk_id: int, sel_arg: int, callback: str) -> None:
        if self._active_dlg is None:
            self._active_dlg = {"talk_id": None, "npc_id": None, "selections": [], "closed_for_player": None, "flag": None}
        self._active_dlg["selections"].append({
            "button_talk_id": int(button_talk_id),
            "arg": int(sel_arg),
            "callback": str(callback),
        })

    def EndDlg(self, player_gid: int, flag: int = 0) -> None:
        dlg = self._active_dlg or {"talk_id": None, "npc_id": None, "selections": []}
        dlg["closed_for_player"] = int(player_gid)
        dlg["flag"] = int(flag)
        self._host.dialogs.append(dlg)
        self._active_dlg = None

    def EndTalk(self, player_gid: int) -> None:
        self._host.dialogs.append({"action": "end_talk", "player_gid": int(player_gid)})

    def GetCurScriptID(self) -> int:
        return int(self._host.current_script_id)


class WorldScriptHost:
    """Connects executed PixelScript callbacks to TableManager, scenes, players, and effect logs."""

    def __init__(
        self,
        tables: Any = None,
        *,
        dynamic_tables: Any = None,
        scenes: dict[int, dict[str, Any]] | None = None,
        players: dict[int, dict[str, Any]] | None = None,
        npcs: dict[int, dict[str, Any]] | None = None,
        cha_to_player: dict[int, int] | None = None,
        server_index: int = 1,
        current_script_key: str = "",
        current_script_id: int = 0,
        current_time: int = 0,
        tick_count: int = 0,
        constants: dict[str, Any] | None = None,
    ):
        self.tables = tables
        self.dynamic_tables = dynamic_tables
        self.scenes: dict[int, dict[str, Any]] = {}
        for sid, cfg in (scenes or {}).items():
            entry = dict(cfg)
            entry.setdefault("temp_state", {})
            entry.setdefault("variant", ScriptVariant())
            self.scenes[int(sid)] = entry
        self.players: dict[int, dict[str, Any]] = {int(k): dict(v) for k, v in (players or {}).items()}
        self.npcs: dict[int, dict[str, Any]] = {int(k): dict(v) for k, v in (npcs or {}).items()}
        self.cha_to_player: dict[int, int] = {int(k): int(v) for k, v in (cha_to_player or {}).items()}
        self.server_index = int(server_index)
        self.current_script_key = current_script_key
        self.current_script_id = int(current_script_id)
        self.current_time = int(current_time)
        self.tick_count = int(tick_count)
        self.constants = {**DEFAULT_BUILTIN_CONSTANTS, **(constants or {})}

        self.timers: list[dict[str, Any]] = []
        self.timer_removals: list[Any] = []
        self.messages: list[dict[str, Any]] = []
        self.outbound: list[tuple[str, dict[str, Any]]] = []
        self.dialogs: list[dict[str, Any]] = []
        self.ui_packets: list[dict[str, Any]] = []
        self.run_scripts: list[dict[str, Any]] = []
        self.cha_logs: list[dict[str, Any]] = []
        self.printf_logs: list[str] = []
        self.error_logs: list[dict[str, Any]] = []
        self.server_changes: list[dict[str, Any]] = []
        self.scene_changes: list[dict[str, Any]] = []
        self.money_ops: list[dict[str, Any]] = []
        self.state_additions: list[dict[str, Any]] = []
        self.state_deletions: list[int] = []
        self.box_clears: list[dict[str, int]] = []
        self.item_adds: list[dict[str, Any]] = []
        self.temp_writes: list[dict[str, int]] = []
        self.player_temp_writes: list[dict[str, Any]] = []
        self.player_flag_writes: list[dict[str, Any]] = []
        self.npc_spawns: list[dict[str, int]] = []
        self.moves: list[dict[str, Any]] = []
        self.foreach_calls: list[dict[str, Any]] = []
        self.external_calls: list[dict[str, Any]] = []
        self.g_pScriptMng = _ScriptManagerProxy(self)

    def get_scene(self, scn_id: int) -> _ScnUnitProxy | None:
        entry = self.scenes.get(scn_id)
        return _ScnUnitProxy(self, scn_id, entry) if entry is not None else None

    @staticmethod
    def _lookup_row(manager: Any, table_id: int, row_key: int) -> _ExcelLineProxy | None:
        if manager is None:
            return None
        try:
            row = manager.table(table_id).row(row_key)
        except (MissingTable, MissingRow, AmbiguousRow):
            return None
        return _ExcelLineProxy(row)

    def get_excel_line(self, table_id: int, row_key: int) -> _ExcelLineProxy | None:
        return self._lookup_row(self.tables, table_id, row_key)

    def get_dynamic_line(self, table_id: int, row_key: int) -> _ExcelLineProxy | None:
        return self._lookup_row(self.dynamic_tables, table_id, row_key)

    def new_utility_data(self) -> _UtilityData:
        return _UtilityData(self)

    def builtins(self) -> dict[str, Any]:
        def add_timer(module, func_name, delay_steps, *args):
            self.timers.append({
                "module": self.current_script_key if module is None else str(module),
                "function": str(func_name),
                "delay_steps": int(delay_steps),
                "args": list(args),
            })

        def rem_timer(timer_id, *args):
            self.timer_removals.append({"timer_id": timer_id, "args": list(args)})
            return True

        def run_script(script_key, func_name, *args):
            self.run_scripts.append({
                "script_key": str(script_key),
                "function": str(func_name),
                "args": list(args),
            })
            return 0

        def output_cha_log(player_mng, text):
            gid = player_mng.GetGID() if hasattr(player_mng, "GetGID") else None
            self.cha_logs.append({"player_gid": gid, "text": str(text)})

        def g_printf(fmt, *args):
            self.printf_logs.append(f"{fmt} {list(args)}" if args else str(fmt))

        def get_define_str(row_key):
            line = self.get_excel_line(23, int(row_key))
            return line.SafeGetStr(1, False) if line is not None else ""

        def get_dynamic_define_int(row_key):
            line = self.get_dynamic_line(22, int(row_key))
            return line.SafeGetInt(1, False) if line is not None else 0

        def get_player(gid):
            pdata = self.players.get(int(gid))
            return _PlayerChaProxy(self, int(gid), pdata) if pdata is not None else None

        def chg_scn(player_gid, scn_excel_id, *rest):
            self.scene_changes.append({"player_gid": int(player_gid), "scene_excel_id": int(scn_excel_id), "args": list(rest)})
            return True

        def strcmp_fn(a, b):
            sa, sb = str(a), str(b)
            return 0 if sa == sb else (-1 if sa < sb else 1)

        return {
            **self.constants,
            "g_pScriptMng": self.g_pScriptMng,
            "G_GetExcelLine": self.get_excel_line,
            "G_GetDist": lambda x, z, target_x, target_z: math.hypot(x - target_x, z - target_z),
            "G_GetDynamicLine": lambda tid, key: self.get_dynamic_line(int(tid), int(key)),
            "G_GetDefineStr": get_define_str,
            "G_GetDynamicDefineInt": get_dynamic_define_int,
            "G_RunScript": run_script,
            "G_AddTimerFunc1": add_timer,
            "G_AddTimerFunc2": add_timer,
            "G_AddTimerFunc3": add_timer,
            "G_AddTimerFunc4": add_timer,
            "G_RemTimerFunc": rem_timer,
            "G_GetServerIndex": lambda: self.server_index,
            "G_GetCurrentTime": lambda: self.current_time,
            "G_GetTickCount": lambda: self.tick_count,
            "G_IntToInt64": lambda v: int(v),
            "G_IsInt64EqualInt64": lambda a, b: int(a) == int(b),
            "G_Rand": lambda n: 0,
            "G_GetPlayer": get_player,
            "G_GetScn": lambda sid: self.get_scene(int(sid)),
            "G_ChgScn": chg_scn,
            "G_Printf": g_printf,
            "G_OutputErrorInt1": lambda msg, v=0: self.error_logs.append({"message": str(msg), "values": [int(v)]}),
            "G_OutputError": lambda msg: self.error_logs.append({"message": str(msg), "values": []}),
            "G_OutputErrorInt2": lambda msg, v1=0, v2=0: self.error_logs.append({"message": str(msg), "values": [int(v1), int(v2)]}),
            "G_OutputScriptChaLog": output_cha_log,
            "string": lambda v="": ScriptString(v),
            "G_Itoa": lambda v: str(int(v)),
            "G_Strcmp": strcmp_fn,
        }

    def receipt(self) -> dict[str, Any]:
        scene_slots = {}
        for sid, entry in self.scenes.items():
            ts = entry["temp_state"]
            if hasattr(ts, "words"):
                slots = {idx: val for idx, val in enumerate(ts.words or ()) if val}
            else:
                slots = {int(k): int(v) for k, v in ts.items() if v}
            scene_slots[sid] = slots
        return {
            "scene_slots": scene_slots,
            "scene_variants": {sid: entry["variant"].snapshot() for sid, entry in self.scenes.items()
                               if entry["variant"].snapshot() is not None},
            "timers": list(self.timers),
            "timer_removals": list(self.timer_removals),
            "messages": list(self.messages),
            "dialogs": list(self.dialogs),
            "ui_packets": list(self.ui_packets),
            "run_scripts": list(self.run_scripts),
            "cha_logs": list(self.cha_logs),
            "printf_logs": list(self.printf_logs),
            "error_logs": list(self.error_logs),
            "server_changes": list(self.server_changes),
            "scene_changes": list(self.scene_changes),
            "money_ops": list(self.money_ops),
            "state_additions": list(self.state_additions),
            "state_deletions": list(self.state_deletions),
            "box_clears": list(self.box_clears),
            "item_adds": list(self.item_adds),
            "temp_writes": list(self.temp_writes),
            "player_temp_writes": list(self.player_temp_writes),
            "player_flag_writes": list(self.player_flag_writes),
            "npc_spawns": list(self.npc_spawns),
            "moves": list(self.moves),
            "foreach_calls": list(self.foreach_calls),
            "external_calls": list(self.external_calls),
        }


class PixelScriptVM:
    """Tree-walking interpreter for parsed PixelScript programs."""

    def __init__(self, program: Program, host: WorldScriptHost | None = None, *, max_steps: int = 100_000):
        self.program = program
        self.host = host or WorldScriptHost()
        self.max_steps = max_steps
        self._steps = 0
        self.enum_scopes: dict[str, dict[str, int]] = {}
        self.globals: dict[str, Any] = dict(self.host.builtins())
        self._register_foreach_builtins()
        self._init_globals()

    def _register_foreach_builtins(self):
        def _iter_scene_players(scn_unit):
            scn_id = scn_unit._scn_id
            entry = scn_unit._entry
            explicit = entry.get("player_gids")
            if explicit is not None:
                gids = [int(g) for g in explicit if int(g) in self.host.players]
            else:
                gids = [gid for gid, p in self.host.players.items() if p.get("scene_id", scn_id) == scn_id]
            return [(gid, _PlayerMngProxy(self.host, gid, self.host.players[gid])) for gid in gids]

        def _iter_scene_npcs(scn_unit, alias):
            scn_id = scn_unit._scn_id
            matched = []
            for nid, ndata in self.host.npcs.items():
                if ndata.get("scene_id", scn_id) == scn_id and (not alias or ndata.get("alias") == str(alias)):
                    matched.append((nid, _PlayerMngProxy(self.host, nid, ndata)))
            return matched

        def _dispatch_foreach(kind, scn_unit, func_name, items, extra_params):
            self.host.foreach_calls.append({
                "kind": kind,
                "scene_id": scn_unit._scn_id if scn_unit is not None else None,
                "function": str(func_name),
                "matched_count": len(items),
                "params": list(extra_params),
            })
            fn = self.program.functions.get(str(func_name))
            if fn is None or scn_unit is None:
                return len(items)
            for _, entity_mng in items:
                if extra_params and len(fn.params) >= len(extra_params) + 2:
                    call_args = [*extra_params, scn_unit, entity_mng]
                elif len(fn.params) == 2:
                    call_args = [scn_unit, entity_mng]
                else:
                    call_args = [entity_mng]
                self._invoke_function(fn, call_args[:len(fn.params)])
            return len(items)

        self.globals["G_ForEach_AllScnPlayer"] = lambda scn, fn: _dispatch_foreach(
            "all_scn_player", scn, fn, _iter_scene_players(scn) if scn else [], ())
        self.globals["G_ForEach_AllScnPlayerParameter"] = lambda scn, fn, *p: _dispatch_foreach(
            "all_scn_player_param", scn, fn, _iter_scene_players(scn) if scn else [], p)
        self.globals["G_ForEach_AllAliasNpc"] = lambda scn, alias, fn: _dispatch_foreach(
            "all_alias_npc", scn, fn, _iter_scene_npcs(scn, alias) if scn else [], ())
        self.globals["G_ForEach_AllAliasNpcParameter"] = lambda scn, alias, fn, *p: _dispatch_foreach(
            "all_alias_npc_param", scn, fn, _iter_scene_npcs(scn, alias) if scn else [], p)

    def _init_globals(self):
        for enum_name, entries in self.program.enums:
            next_val = 0
            scoped = self.enum_scopes.setdefault(enum_name, {}) if enum_name else None
            for name, expr in entries:
                if expr is not None:
                    next_val = int(self._eval_expr(expr, self.globals))
                self.globals[name] = next_val
                if scoped is not None:
                    scoped[name] = next_val
                next_val += 1
        for decl in self.program.globals:
            for name, init_expr, _, _, dims in decl.items:
                self.globals[name] = self._eval_var_init(decl.type_name, dims, init_expr, self.globals)

    def _eval_var_init(self, type_name: str, dims: tuple[Any, ...], init_expr: Any, scopes: Any) -> Any:
        if dims:
            dim_sizes = [None if d is None else max(0, int(self._eval_expr(d, scopes))) for d in dims]
            return self._build_array(type_name, dim_sizes, init_expr, scopes)
        if init_expr is not None:
            val = self._eval_expr(init_expr, scopes)
            if type_name == "string" and not isinstance(val, ScriptString):
                val = ScriptString(val)
            return val
        return self._default_value(type_name)

    def _build_array(self, type_name: str, dim_sizes: list[int | None], init_expr: Any, scopes: Any) -> list[Any]:
        size = dim_sizes[0]
        rest = dim_sizes[1:]
        if isinstance(init_expr, InitList):
            items = init_expr.items
            target_len = len(items) if size is None else size
            out = []
            for idx in range(target_len):
                elem_init = items[idx] if idx < len(items) else None
                if rest:
                    out.append(self._build_array(type_name, rest, elem_init, scopes))
                elif elem_init is not None:
                    val = self._eval_expr(elem_init, scopes)
                    if type_name == "string" and not isinstance(val, ScriptString):
                        val = ScriptString(val)
                    out.append(val)
                else:
                    out.append(self._default_value(type_name))
            return out
        target_len = 0 if size is None else size
        if rest:
            return [self._build_array(type_name, rest, None, scopes) for _ in range(target_len)]
        return [self._default_value(type_name) for _ in range(target_len)]

    def _default_value(self, type_name: str) -> Any:
        if type_name == "variant":
            return ScriptVariant()
        if type_name == "string":
            return ScriptString("")
        if type_name == "UtilityData":
            return self.host.new_utility_data()
        if type_name == "SAreaPos":
            return _AreaPos()
        if type_name == "bool":
            return False
        if type_name in ("float", "double"):
            return 0.0
        return 0

    def call(self, function_name: str, *args) -> Any:
        self._steps = 0
        fn = self.program.functions.get(function_name)
        if fn is None:
            raise PixelScriptError(f"function not found: {function_name}")
        return self._invoke_function(fn, list(args))

    def _tick(self):
        self._steps += 1
        if self._steps > self.max_steps:
            raise PixelScriptError(f"execution exceeded max_steps ({self.max_steps})")

    def _invoke_function(self, fn: FunctionDef, arg_values: list[Any]) -> Any:
        if len(arg_values) != len(fn.params):
            raise PixelScriptError(f"{fn.name} expected {len(fn.params)} args, got {len(arg_values)}")
        local_env: dict[str, Any] = {}
        for param, val in zip(fn.params, arg_values):
            local_env[param.name] = val
        try:
            self._exec_stmts(fn.body, [local_env])
        except _ReturnSignal as sig:
            return sig.value
        return None

    def _lookup_scope(self, name: str, scopes: list[dict[str, Any]]) -> dict[str, Any]:
        for scope in reversed(scopes):
            if name in scope:
                return scope
        if name in self.globals:
            return self.globals
        raise PixelScriptError(f"undefined identifier: {name}")

    def _exec_stmts(self, stmts: list[Any], scopes: list[dict[str, Any]]) -> None:
        for stmt in stmts:
            self._exec_stmt(stmt, scopes)

    def _exec_stmt(self, stmt: Any, scopes: list[dict[str, Any]]) -> None:
        self._tick()
        if isinstance(stmt, Block):
            inner = {}
            scopes.append(inner)
            try:
                self._exec_stmts(stmt.stmts, scopes)
            finally:
                scopes.pop()
            return
        if isinstance(stmt, VarDecl):
            cur = scopes[-1]
            for name, init_expr, _, _, dims in stmt.items:
                cur[name] = self._eval_var_init(stmt.type_name, dims, init_expr, scopes)
            return
        if isinstance(stmt, ExprStmt):
            self._eval_expr(stmt.expr, scopes)
            return
        if isinstance(stmt, IfStmt):
            if self._truthy(self._eval_expr(stmt.cond, scopes)):
                self._exec_stmt(stmt.then_branch, scopes)
            elif stmt.else_branch is not None:
                self._exec_stmt(stmt.else_branch, scopes)
            return
        if isinstance(stmt, SwitchStmt):
            val = self._eval_expr(stmt.expr, scopes)
            matched = False
            try:
                for idx, (case_expr, body) in enumerate(stmt.cases):
                    if case_expr is not None and val == self._eval_expr(case_expr, scopes):
                        matched = True
                        for _, rem_body in stmt.cases[idx:]:
                            self._exec_stmts(rem_body, scopes)
                        break
                if not matched:
                    for idx, (case_expr, _) in enumerate(stmt.cases):
                        if case_expr is None:
                            for _, rem_body in stmt.cases[idx:]:
                                self._exec_stmts(rem_body, scopes)
                            break
            except _BreakSignal:
                return
            return
        if isinstance(stmt, WhileStmt):
            while self._truthy(self._eval_expr(stmt.cond, scopes)):
                self._tick()
                try:
                    self._exec_stmt(stmt.body, scopes)
                except _ContinueSignal:
                    continue
                except _BreakSignal:
                    break
            return
        if isinstance(stmt, ForStmt):
            loop_scope: dict[str, Any] = {}
            scopes.append(loop_scope)
            try:
                if stmt.init is not None:
                    if isinstance(stmt.init, VarDecl):
                        self._exec_stmt(stmt.init, scopes)
                    else:
                        self._eval_expr(stmt.init, scopes)
                while stmt.cond is None or self._truthy(self._eval_expr(stmt.cond, scopes)):
                    self._tick()
                    try:
                        self._exec_stmt(stmt.body, scopes)
                    except _ContinueSignal:
                        pass
                    except _BreakSignal:
                        break
                    if stmt.post is not None:
                        self._eval_expr(stmt.post, scopes)
            finally:
                scopes.pop()
            return
        if isinstance(stmt, ReturnStmt):
            val = self._eval_expr(stmt.expr, scopes) if stmt.expr is not None else None
            raise _ReturnSignal(val)
        if isinstance(stmt, BreakStmt):
            raise _BreakSignal()
        if isinstance(stmt, ContinueStmt):
            raise _ContinueSignal()
        raise PixelScriptError(f"unsupported statement node: {stmt!r}")

    @staticmethod
    def _truthy(val: Any) -> bool:
        return bool(val)

    def _eval_expr(self, expr: Any, scopes: list[dict[str, Any]] | dict[str, Any]) -> Any:
        scope_list = [scopes] if isinstance(scopes, dict) else scopes
        if isinstance(expr, Literal):
            return expr.value
        if isinstance(expr, Ident):
            scope = self._lookup_scope(expr.name, scope_list)
            return scope[expr.name]
        if isinstance(expr, ScopedIdent):
            scoped = self.enum_scopes.get(expr.scope_name, {})
            if expr.member in scoped:
                return scoped[expr.member]
            if expr.member in self.globals:
                return self.globals[expr.member]
            raise PixelScriptError(f"undefined scoped identifier: {expr.scope_name}::{expr.member}")
        if isinstance(expr, InitList):
            return [self._eval_expr(item, scope_list) for item in expr.items]
        if isinstance(expr, CastExpr):
            val = self._eval_expr(expr.expr, scope_list)
            return self._apply_cast(expr.target_type, val)
        if isinstance(expr, UnaryOp):
            return self._eval_unary(expr, scope_list)
        if isinstance(expr, BinaryOp):
            return self._eval_binary(expr, scope_list)
        if isinstance(expr, AssignOp):
            return self._eval_assign(expr, scope_list)
        if isinstance(expr, TernaryOp):
            branch = expr.true_expr if self._truthy(self._eval_expr(expr.cond, scope_list)) else expr.false_expr
            return self._eval_expr(branch, scope_list)
        if isinstance(expr, MemberExpr):
            obj = self._eval_expr(expr.obj, scope_list)
            if obj is None:
                raise PixelScriptError(f"null dereference accessing .{expr.member}")
            if isinstance(obj, str) and expr.member == "c_str":
                return lambda s=obj: s
            return getattr(obj, expr.member)
        if isinstance(expr, IndexExpr):
            obj = self._eval_expr(expr.obj, scope_list)
            idx = self._eval_expr(expr.index, scope_list)
            return obj[idx]
        if isinstance(expr, CallExpr):
            return self._eval_call(expr, scope_list)
        raise PixelScriptError(f"unsupported expression node: {expr!r}")

    @staticmethod
    def _apply_cast(target_type: str, val: Any) -> Any:
        if target_type == "uint16":
            return int(val) & 0xFFFF
        if target_type == "uint8":
            return int(val) & 0xFF
        if target_type in ("uint32", "DWORD"):
            return int(val) & 0xFFFFFFFF
        if target_type in ("int", "int64", "uint64", "short", "long"):
            return int(val)
        if target_type == "bool":
            return bool(val)
        if target_type in ("float", "double"):
            return float(val)
        if target_type == "string":
            return ScriptString(val)
        return val

    def _resolve_lvalue(self, target: Any, scopes: list[dict[str, Any]]):
        if isinstance(target, Ident):
            scope = self._lookup_scope(target.name, scopes)
            return lambda: scope[target.name], lambda val: scope.__setitem__(target.name, val)
        if isinstance(target, IndexExpr):
            container = self._eval_expr(target.obj, scopes)
            idx = self._eval_expr(target.index, scopes)
            return lambda: container[idx], lambda val: container.__setitem__(idx, val)
        if isinstance(target, MemberExpr):
            obj = self._eval_expr(target.obj, scopes)
            if obj is None:
                raise PixelScriptError(f"null dereference assigning .{target.member}")
            return lambda: getattr(obj, target.member), lambda val: setattr(obj, target.member, val)
        raise PixelScriptError(f"invalid lvalue target: {target!r}")

    @staticmethod
    def _apply_compound(op: str, cur: Any, rhs: Any) -> Any:
        if op == "+=":
            return cur + rhs
        if op == "-=":
            return cur - rhs
        if op == "*=":
            return cur * rhs
        if op == "/=":
            return int(cur / rhs) if isinstance(cur, int) and isinstance(rhs, int) else cur / rhs
        if op == "%=":
            return cur % rhs
        if op == "&=":
            return cur & rhs
        if op == "|=":
            return cur | rhs
        if op == "^=":
            return cur ^ rhs
        raise PixelScriptError(f"unsupported assignment operator: {op}")

    def _eval_unary(self, expr: UnaryOp, scopes: list[dict[str, Any]]) -> Any:
        if expr.op in ("++", "--"):
            getter, setter = self._resolve_lvalue(expr.expr, scopes)
            old_val = getter()
            new_val = old_val + 1 if expr.op == "++" else old_val - 1
            setter(new_val)
            return old_val if expr.postfix else new_val
        val = self._eval_expr(expr.expr, scopes)
        if expr.op == "!":
            return not bool(val)
        if expr.op == "~":
            return ~int(val)
        if expr.op == "-":
            return -val
        if expr.op == "+":
            return +val
        return val

    def _eval_binary(self, expr: BinaryOp, scopes: list[dict[str, Any]]) -> Any:
        if expr.op == "&&":
            return bool(self._eval_expr(expr.left, scopes)) and bool(self._eval_expr(expr.right, scopes))
        if expr.op == "||":
            return bool(self._eval_expr(expr.left, scopes)) or bool(self._eval_expr(expr.right, scopes))
        left = self._eval_expr(expr.left, scopes)
        right = self._eval_expr(expr.right, scopes)
        op = expr.op
        if op == "+":
            if isinstance(left, ScriptString) or isinstance(right, ScriptString):
                return ScriptString(str(left) + str(right))
            return left + right
        if op == "-":
            return left - right
        if op == "*":
            return left * right
        if op == "/":
            return int(left / right) if isinstance(left, int) and isinstance(right, int) else left / right
        if op == "%":
            return left % right
        if op == "<<":
            return left << right
        if op == ">>":
            return left >> right
        if op == "&":
            return left & right
        if op == "|":
            return left | right
        if op == "^":
            return left ^ right
        if op == "==":
            return left == right
        if op == "!=":
            return left != right
        if op == "<":
            return left < right
        if op == "<=":
            return left <= right
        if op == ">":
            return left > right
        if op == ">=":
            return left >= right
        raise PixelScriptError(f"unsupported binary operator: {op}")

    def _eval_assign(self, expr: AssignOp, scopes: list[dict[str, Any]]) -> Any:
        getter, setter = self._resolve_lvalue(expr.target, scopes)
        cur = getter()
        rhs = self._eval_expr(expr.value, scopes)
        if expr.op == "=":
            if isinstance(cur, ScriptString):
                cur.assign(rhs)
                return cur
            setter(rhs)
            return rhs
        if expr.op == "+=" and isinstance(cur, ScriptString):
            cur.append(rhs)
            return cur
        new_val = self._apply_compound(expr.op, cur, rhs)
        setter(new_val)
        return new_val

    def _eval_call(self, expr: CallExpr, scopes: list[dict[str, Any]]) -> Any:
        args = [self._eval_expr(a, scopes) for a in expr.args]
        if isinstance(expr.callee, Ident):
            name = expr.callee.name
            if name in self.program.functions:
                return self._invoke_function(self.program.functions[name], args)
            for scope in reversed(scopes):
                if name in scope and callable(scope[name]):
                    return scope[name](*args)
            if name in self.globals and callable(self.globals[name]):
                return self.globals[name](*args)
            # Record unresolved external helper function cleanly instead of crashing
            self.host.external_calls.append({"function": name, "args": args})
            return 0
        callee = self._eval_expr(expr.callee, scopes)
        if not callable(callee):
            raise PixelScriptError(f"object is not callable: {callee!r}")
        return callee(*args)


def execute_script(
    mount: Any,
    script_path: str,
    function_name: str,
    args: tuple[Any, ...] | list[Any] = (),
    *,
    host: WorldScriptHost | None = None,
    defines: dict[str, str] | None = None,
    max_steps: int = 100_000,
) -> dict[str, Any]:
    """Preprocess, parse, and run one PixelScript function and return its side-effect receipt."""
    preprocessed = preprocess_script(mount, script_path, defines=defines)
    program = parse_pixel_script(preprocessed["source"])
    vm = PixelScriptVM(program, host=host, max_steps=max_steps)
    ret = vm.call(function_name, *args)
    return {
        "entry": preprocessed["entry"],
        "included_files": preprocessed["included_files"],
        "function": function_name,
        "args": list(args),
        "return_value": ret,
        "effects": vm.host.receipt(),
    }


def audit_script_corpus(scripts_mapping: Any, *, max_samples_per_error: int = 5) -> dict[str, Any]:
    """Preprocess and parse every .c script in a mounted script namespace and summarize coverage."""
    if isinstance(scripts_mapping, dict):
        c_paths = sorted(p for p in scripts_mapping if p.lower().endswith(".c"))
    else:
        c_paths = sorted(p for p in scripts_mapping.names("script") if p.lower().endswith(".c"))
        scripts_mapping = {
            p: scripts_mapping.read("script", p).data.decode("gb18030", errors="replace")
            for p in scripts_mapping.names("script")
            if p.lower().endswith((".c", ".h"))
        }
    parsed_ok = 0
    total_functions = 0
    error_counts: dict[str, int] = {}
    error_samples: dict[str, list[dict[str, str]]] = {}
    for path in c_paths:
        try:
            pp = preprocess_script(scripts_mapping, path)
            prog = parse_pixel_script(pp["source"])
            parsed_ok += 1
            total_functions += len(prog.functions)
        except Exception as exc:
            msg = str(exc)
            bucket = msg.split(" at ", 1)[0]
            error_counts[bucket] = error_counts.get(bucket, 0) + 1
            samples = error_samples.setdefault(bucket, [])
            if len(samples) < max_samples_per_error:
                samples.append({"path": path, "error": msg[:160]})
    total = len(c_paths)
    failed = total - parsed_ok
    ordered_buckets = [
        {"error_bucket": bucket, "count": cnt, "samples": error_samples[bucket]}
        for bucket, cnt in sorted(error_counts.items(), key=lambda kv: (-kv[1], kv[0]))
    ]
    return {
        "scope": "offline_pixel_script_corpus_audit",
        "total_c_scripts": total,
        "parsed_ok": parsed_ok,
        "parse_failed": failed,
        "parse_rate_pct": round(parsed_ok * 100.0 / total, 2) if total else 0.0,
        "total_functions": total_functions,
        "error_buckets": ordered_buckets,
        "host_api_coverage": audit_host_api_coverage(scripts_mapping),
    }


def _collect_implemented_methods() -> frozenset[str]:
    proxy_classes = (
        _ExcelLineProxy, _StateMngProxy, _ItemMngProxy, _PlayerMngProxy,
        _ChaMngProxy, _PlayerChaProxy, _ScnObjMngProxy, _ScnUnitProxy,
        _UtilityData, _ScriptManagerProxy, ScriptString, ScriptVariant,
    )
    methods: set[str] = set()
    for cls in proxy_classes:
        for name, attr in vars(cls).items():
            if not name.startswith("_") and callable(attr):
                methods.add(name)
    return frozenset(methods)


def _walk_host_calls(node: Any, defined_funcs: set[str], g_calls: dict[str, int], m_calls: dict[str, int]) -> None:
    if node is None or isinstance(node, (int, float, str, bool)):
        return
    if isinstance(node, CallExpr):
        if isinstance(node.callee, Ident):
            if node.callee.name not in defined_funcs:
                g_calls[node.callee.name] = g_calls.get(node.callee.name, 0) + 1
        elif isinstance(node.callee, MemberExpr):
            m_calls[node.callee.member] = m_calls.get(node.callee.member, 0) + 1
    if isinstance(node, (list, tuple)):
        for item in node:
            _walk_host_calls(item, defined_funcs, g_calls, m_calls)
    elif isinstance(node, dict):
        for item in node.values():
            _walk_host_calls(item, defined_funcs, g_calls, m_calls)
    elif hasattr(node, "__dict__"):
        for item in node.__dict__.values():
            _walk_host_calls(item, defined_funcs, g_calls, m_calls)


def audit_host_api_coverage(scripts_mapping: Any, *, top_unbound: int = 15) -> dict[str, Any]:
    """Count global host calls and member method calls covered by WorldScriptHost / PixelScriptVM."""
    if isinstance(scripts_mapping, dict):
        c_paths = sorted(p for p in scripts_mapping if p.lower().endswith(".c"))
    else:
        c_paths = sorted(p for p in scripts_mapping.names("script") if p.lower().endswith(".c"))
        scripts_mapping = {
            p: scripts_mapping.read("script", p).data.decode("gb18030", errors="replace")
            for p in scripts_mapping.names("script")
            if p.lower().endswith((".c", ".h"))
        }
    g_calls: dict[str, int] = {}
    m_calls: dict[str, int] = {}
    for path in c_paths:
        try:
            prog = parse_pixel_script(preprocess_script(scripts_mapping, path)["source"])
        except Exception:
            continue
        _walk_host_calls(prog, set(prog.functions.keys()), g_calls, m_calls)

    bound_globals = set(WorldScriptHost().builtins().keys()) | {
        "G_ForEach_AllScnPlayer", "G_ForEach_AllScnPlayerParameter",
        "G_ForEach_AllAliasNpc", "G_ForEach_AllAliasNpcParameter",
    }
    bound_methods = _collect_implemented_methods()

    def _summarize(counts: dict[str, int], bound_set: set[str] | frozenset[str]):
        total_calls = sum(counts.values())
        bound_calls = sum(cnt for name, cnt in counts.items() if name in bound_set)
        unbound = [
            {"name": name, "count": cnt}
            for name, cnt in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
            if name not in bound_set
        ][:top_unbound]
        return {
            "total_calls": total_calls,
            "bound_calls": bound_calls,
            "bound_rate_pct": round(bound_calls * 100.0 / total_calls, 2) if total_calls else 0.0,
            "distinct_total": len(counts),
            "distinct_bound": sum(1 for name in counts if name in bound_set),
            "top_unbound": unbound,
        }

    return {
        "global_calls": _summarize(g_calls, bound_globals),
        "method_calls": _summarize(m_calls, bound_methods),
    }
