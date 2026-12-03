# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# See LICENSE at the repository root.

"""WGPU geometry-processor ISA: encoding, assembler and bit-exact semantics.

The geometry processor (GP) is a tiny fixed-point machine that runs the
vertex shader and the triangle-setup program. Both are ordinary programs in
one ROM, so the hardware only needs one arithmetic datapath -- and the
generator emits only the parts of that datapath the programs actually use
(see :func:`ProgramImage.usage`).

Instruction word (32 bits)::

    [31:26] op   [25:19] d   [18:12] a   [11:5] b   [4:0] sh     (R form)
    [31:26] op   [25:19] d   [18:12] a   [11:0] imm12            (I form)

Registers are 32-bit two's complement; ``r0`` always reads as zero.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass, field
import re

OPCODES: dict[str, int] = {
    "NOP": 0,
    "ADD": 1,
    "SUB": 2,
    "MUL": 3,
    "MAD": 4,
    "MIN": 5,
    "MAX": 6,
    "DIV": 7,
    "ADDI": 8,
    "ANDI": 9,
    "SHRI": 10,
    "SHLI": 11,
    "OUT": 12,
    "CULL": 13,
    "END": 14,
}
OPNAMES = {v: k for k, v in OPCODES.items()}

REG_COUNT = 128
PROG_WORDS = 512
OUT_PORTS = 256

_MASK32 = 0xFFFFFFFF


class GpuAsmError(ValueError):
    """Raised for malformed WGPU assembly."""


def s32(value: int) -> int:
    """Wrap an integer to signed 32 bits."""
    value &= _MASK32
    return value - (1 << 32) if value & 0x80000000 else value


def sext(value: int, bits: int) -> int:
    value &= (1 << bits) - 1
    return value - (1 << bits) if value & (1 << (bits - 1)) else value


def fx_div(a: int, b: int) -> int:
    """DIV semantics: trunc((a << 16) / b), saturated to s32, ``x/0 == 0``."""
    if b == 0:
        return 0
    q = (abs(a) << 16) // abs(b)
    if (a < 0) != (b < 0):
        q = -q
    return max(-(1 << 31), min((1 << 31) - 1, q))


@dataclass(frozen=True)
class Instr:
    op: str
    d: int = 0
    a: int = 0
    b: int = 0
    sh: int = 0
    imm: int = 0

    def encode(self) -> int:
        code = OPCODES[self.op] << 26
        if self.op in ("ADD", "SUB", "MIN", "MAX", "DIV"):
            return code | (self.d << 19) | (self.a << 12) | (self.b << 5)
        if self.op in ("MUL", "MAD"):
            return code | (self.d << 19) | (self.a << 12) | (self.b << 5) | (self.sh & 0x1F)
        if self.op in ("ADDI", "ANDI", "SHRI", "SHLI"):
            return code | (self.d << 19) | (self.a << 12) | (self.imm & 0xFFF)
        if self.op == "OUT":
            return code | (self.a << 12) | (self.imm & 0xFF)
        if self.op == "CULL":
            return code | (self.a << 12)
        return code


@dataclass
class ProgramImage:
    """An assembled ROM image plus its entry-point table."""

    instrs: list[Instr]
    entries: dict[str, int]
    source_names: list[str] = field(default_factory=list)

    def words(self) -> list[int]:
        return [ins.encode() for ins in self.instrs]

    def usage(self) -> dict:
        """What the datapath must implement -- drives structural pruning."""
        ops = sorted({ins.op for ins in self.instrs}, key=lambda n: OPCODES[n])
        mul_shifts = sorted({ins.sh for ins in self.instrs if ins.op in ("MUL", "MAD")})
        shr = sorted({ins.imm & 0x1F for ins in self.instrs if ins.op == "SHRI"})
        shl = sorted({ins.imm & 0x1F for ins in self.instrs if ins.op == "SHLI"})
        ports = sorted({ins.imm & 0xFF for ins in self.instrs if ins.op == "OUT"})
        return {
            "ops": ops,
            "mul_shifts": mul_shifts,
            "shri_amounts": shr,
            "shli_amounts": shl,
            "out_ports": ports,
            "words": len(self.instrs),
        }


_ARG_FORMS: dict[str, tuple[str, ...]] = {
    "NOP": (),
    "END": (),
    "ADD": ("d", "a", "b"),
    "SUB": ("d", "a", "b"),
    "MIN": ("d", "a", "b"),
    "MAX": ("d", "a", "b"),
    "DIV": ("d", "a", "b"),
    "MUL": ("d", "a", "b", "sh"),
    "MAD": ("d", "a", "b", "sh"),
    "ADDI": ("d", "a", "imm"),
    "ANDI": ("d", "a", "imm"),
    "SHRI": ("d", "a", "amt"),
    "SHLI": ("d", "a", "amt"),
    "OUT": ("port", "a"),
    "CULL": ("a",),
}

_SAFE_NODES = (
    ast.Expression,
    ast.BinOp,
    ast.UnaryOp,
    ast.Constant,
    ast.Name,
    ast.Add,
    ast.Sub,
    ast.Mult,
    ast.USub,
    ast.UAdd,
    ast.LShift,
    ast.Load,
)


def _eval_const(text: str, symbols: dict[str, int], where: str) -> int:
    try:
        tree = ast.parse(text.strip(), mode="eval")
    except SyntaxError as exc:
        raise GpuAsmError(f"{where}: bad expression {text!r}") from exc
    for node in ast.walk(tree):
        if not isinstance(node, _SAFE_NODES):
            raise GpuAsmError(f"{where}: unsupported expression {text!r}")
        if isinstance(node, ast.Name) and node.id not in symbols:
            raise GpuAsmError(f"{where}: unknown symbol {node.id!r}")
        if isinstance(node, ast.Constant) and not isinstance(node.value, int):
            raise GpuAsmError(f"{where}: non-integer constant in {text!r}")
    return int(eval(compile(tree, "<wgpu-asm>", "eval"), {"__builtins__": {}}, dict(symbols)))


_REG_RE = re.compile(r"^r(\d+)$")


def assemble(sources: list[tuple[str, str]], symbols: dict[str, int] | None = None) -> ProgramImage:
    """Assemble ``[(name, text), ...]`` into one ROM image.

    Directives: ``.alias name rN`` and ``.equ NAME expr``. ``label:`` marks an
    entry point. Immediates accept integer expressions over symbols.
    """
    syms = dict(symbols or {})
    aliases: dict[str, int] = {}
    instrs: list[Instr] = []
    entries: dict[str, int] = {}

    def reg(token: str, where: str) -> int:
        token = token.strip()
        if token in aliases:
            return aliases[token]
        m = _REG_RE.match(token)
        if not m:
            raise GpuAsmError(f"{where}: unknown register {token!r}")
        idx = int(m.group(1))
        if not 0 <= idx < REG_COUNT:
            raise GpuAsmError(f"{where}: register {token} out of range")
        return idx

    for name, text in sources:
        for lineno, raw in enumerate(text.splitlines(), start=1):
            where = f"{name}:{lineno}"
            line = raw.split(";", 1)[0].strip()
            if not line:
                continue
            if line.startswith(".alias"):
                parts = line.split()
                if len(parts) != 3:
                    raise GpuAsmError(f"{where}: .alias needs <name> <reg>")
                aliases[parts[1]] = reg(parts[2], where)
                continue
            if line.startswith(".equ"):
                body = line[len(".equ"):].strip()
                if "=" in body:
                    key, expr = body.split("=", 1)
                else:
                    key, expr = body.split(None, 1)
                syms[key.strip()] = _eval_const(expr, syms, where)
                continue
            if line.endswith(":"):
                label = line[:-1].strip()
                if label in entries:
                    raise GpuAsmError(f"{where}: duplicate label {label!r}")
                entries[label] = len(instrs)
                continue
            mnemonic, _, rest = line.partition(" ")
            op = mnemonic.upper()
            if op not in _ARG_FORMS:
                raise GpuAsmError(f"{where}: unknown mnemonic {mnemonic!r}")
            args = [a.strip() for a in rest.split(",")] if rest.strip() else []
            form = _ARG_FORMS[op]
            if len(args) != len(form):
                raise GpuAsmError(f"{where}: {op} expects {len(form)} operands, got {len(args)}")
            fields: dict[str, int] = {}
            for kind, arg in zip(form, args):
                if kind in ("d", "a", "b"):
                    fields[kind] = reg(arg, where)
                elif kind == "sh":
                    value = _eval_const(arg, syms, where)
                    if not 0 <= value <= 31:
                        raise GpuAsmError(f"{where}: multiply shift {value} outside 0..31")
                    fields["sh"] = value
                elif kind == "amt":
                    value = _eval_const(arg, syms, where)
                    if not 0 <= value <= 31:
                        raise GpuAsmError(f"{where}: shift amount {value} outside 0..31")
                    fields["imm"] = value
                elif kind == "imm":
                    value = _eval_const(arg, syms, where)
                    if not -2048 <= value <= 2047:
                        raise GpuAsmError(f"{where}: immediate {value} outside s12")
                    fields["imm"] = value
                elif kind == "port":
                    value = _eval_const(arg, syms, where)
                    if not 0 <= value < OUT_PORTS:
                        raise GpuAsmError(f"{where}: OUT port {value} outside 0..255")
                    fields["imm"] = value
            instrs.append(Instr(op=op, **fields))
    if len(instrs) > PROG_WORDS:
        raise GpuAsmError(f"program image has {len(instrs)} words; ROM holds {PROG_WORDS}")
    return ProgramImage(instrs=instrs, entries=entries, source_names=[n for n, _ in sources])


def decode(word: int) -> Instr:
    op = OPNAMES.get((word >> 26) & 0x3F, "NOP")
    d = (word >> 19) & 0x7F
    a = (word >> 12) & 0x7F
    b = (word >> 5) & 0x7F
    if op in ("ADDI", "ANDI"):
        return Instr(op, d=d, a=a, imm=sext(word, 12))
    if op in ("SHRI", "SHLI"):
        return Instr(op, d=d, a=a, imm=word & 0x1F)
    if op == "OUT":
        return Instr(op, a=a, imm=word & 0xFF)
    if op == "CULL":
        return Instr(op, a=a)
    if op in ("MUL", "MAD"):
        return Instr(op, d=d, a=a, b=b, sh=word & 0x1F)
    if op in ("ADD", "SUB", "MIN", "MAX", "DIV"):
        return Instr(op, d=d, a=a, b=b)
    return Instr(op)


class GeometryProcessor:
    """Bit-exact software model of ``wgpu_gp``."""

    MAX_STEPS = 4096

    def __init__(self, image: ProgramImage) -> None:
        self.image = image
        self.regs = [0] * REG_COUNT
        self.acc = 0
        self.steps = 0

    def write_reg(self, idx: int, value: int) -> None:
        self.regs[idx & (REG_COUNT - 1)] = s32(value)

    def _r(self, idx: int) -> int:
        return 0 if idx == 0 else self.regs[idx]

    def run(self, entry: int, out) -> str:
        """Run from ``entry``; ``out(port, value)`` receives OUT writes.

        Returns ``"end"`` or ``"cull"``.
        """
        pc = entry
        instrs = self.image.instrs
        for _ in range(self.MAX_STEPS):
            ins = instrs[pc] if pc < len(instrs) else Instr("NOP")
            pc = (pc + 1) % PROG_WORDS
            self.steps += 1
            op = ins.op
            a = self._r(ins.a)
            b = self._r(ins.b)
            if op == "END":
                return "end"
            if op == "CULL":
                if a <= 0:
                    return "cull"
                continue
            if op == "OUT":
                out(ins.imm & 0xFF, a)
                continue
            if op == "NOP":
                continue
            if op == "ADD":
                res = a + b
            elif op == "SUB":
                res = a - b
            elif op == "MIN":
                res = min(a, b)
            elif op == "MAX":
                res = max(a, b)
            elif op == "DIV":
                res = fx_div(a, b)
            elif op == "MUL":
                res = s32((a * b) >> ins.sh)
                self.acc = res
            elif op == "MAD":
                res = s32(self.acc + s32((a * b) >> ins.sh))
                self.acc = res
            elif op == "ADDI":
                res = a + ins.imm
            elif op == "ANDI":
                res = a & ins.imm
            elif op == "SHRI":
                res = a >> (ins.imm & 0x1F)
            elif op == "SHLI":
                res = a << (ins.imm & 0x1F)
            else:  # pragma: no cover - exhaustive above
                raise AssertionError(op)
            self.regs[ins.d] = s32(res)
        raise RuntimeError("geometry program did not terminate (missing END?)")
