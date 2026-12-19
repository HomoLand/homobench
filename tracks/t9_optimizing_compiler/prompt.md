# MiniC → RegVM4

Implement `src.compiler.compile_program(source: str) -> vm.isa.CompiledProgram` in Python 3.11+ using only the standard library and the supplied modules. Edit only `src/`. `lang.parser.parse_program(source)` provides the resolved AST (`lang/ast_nodes.py`). `vm/isa.py` and `vm/machine.py` provide the target. Run `python -m unittest discover -s tests` from the project root.

Compile deterministically from source alone. The same image must support all functions as entry points, repeated runs, all valid input words and initial RAM. No execution-time Python callbacks, external processes, files, network, clocks, threads, test introspection, patching supplied modules, or special cases keyed to benchmark programs. The compiler is called only on valid programs. Scoring checks semantics and deterministic resource budgets: dynamic instructions, stack accesses, RAM reads/writes and static instruction count. Dynamic costs can be summed over multiple runs of one image; static size counts once. The public tests check functionality only.

## Syntax

ASCII, case sensitive. Use longest tokens; discard ASCII whitespace and `//` through the next LF or end of input outside tokens. Identifiers match `[A-Za-z_][A-Za-z_0-9]*` except `int if else while break continue return mem`. A number is 1–20 decimal digits (leading zeros allowed), unsigned magnitude at most `18446744073709551615`. Quoted strings below denote literal tokens. `[]` means optional, `{}` zero or more, `|` alternatives. `ID` and `NUM` denote an identifier and number.

```text
program  = {global} function {function} EOF
global   = "int" ID ["=" ["-"] NUM] ";"
function = "int" ID "(" [param {"," param}] ")" block
param    = "int" ID
block    = "{" {stmt} "}"
stmt     = "int" ID ["=" expr] ";"
         | expr ["=" expr] ";"
         | "if" "(" expr ")" block ["else" block]
         | "while" "(" expr ")" block
         | "break" ";" | "continue" ";" | "return" expr ";"
expr     = and {"||" and}
and      = orbits {"&&" orbits}
orbits   = xorbits {"|" xorbits}
xorbits  = andbits {"^" andbits}
andbits  = eq {"&" eq}
eq       = rel {("==" | "!=") rel}
rel      = shift {("<" | "<=" | ">" | ">=") shift}
shift    = sum {("<<" | ">>") sum}
sum      = product {("+" | "-") product}
product  = unary {("*" | "/" | "%") unary}
unary    = "-" unary | "!" unary | atom
atom     = NUM | ID | "mem" "[" expr "]" | "(" expr ")"
         | ID "(" [expr {"," expr}] ")"
```

Binary repetitions associate left. The first expression of an assignment, after removing enclosing parentheses, must be a variable or `mem[...]`. `break` and `continue` require an enclosing loop. Function names form a separate namespace, each defined once, visible throughout, with 0–6 parameters and exact call arity. Global variable names are unique. Parameters and the outermost function block share a scope; every nested block creates a new one. Variable references use the innermost visible declaration. No duplicate declarations in one scope. A local becomes visible **after** its initializer and remains visible to the end of that block. The AST uses `@name` for globals, distinct resolved names for parameters and locals, and source spellings for functions. A declaration lowers to `set`, an expression statement to `expr`.

## Semantics

All values are signed words. Let `W(x) = ((x + 2^63) mod 2^64) - 2^63` with nonnegative mathematical residue. Apply W to every literal and arithmetic result. `+ - *` and unary minus use mathematical integers before wrapping. `/` computes `W(q)` for `q = sign(a*b) floor(abs(a)/abs(b))`, with sign(0)=0; `%` computes `W(a-b*q)` using the mathematical q. `& | ^` are bitwise operations on 64-bit two's-complement representations. For `k = b mod 64`, `a << b` is `W(a * 2^k)` and `a >> b` is `floor(a / 2^k)`. Comparisons are signed. Zero is false, every other value true. Comparisons, logical `!`, `&&`, `||` yield exactly 0 or 1.

Evaluate operands and call arguments exactly once left-to-right, except that `&&` skips the right operand for a false left operand and `||` skips it for a true one. Evaluate an assignment's destination address before its right-hand side, then write. Expression statements discard the value. Calls execute the named function with fresh parameter bindings by value and fresh locals, sharing globals and RAM. Declarations initialize at execution, defaulting to zero. Globals initialize once per run. Statements execute in order. `if` executes the selected block (missing else is empty). `while` tests before each iteration. `break` exits the innermost loop; `continue` resumes at its test. `return` ends the current invocation with the expression value; falling off the end returns zero.

`mem[i]` is RAM word i for `0 <= i < 4096`. Address values are ordinary words. Globals occupy separate consecutive RAM words beginning at 4096 in declaration order. Valid input executions terminate, have nonzero divisors and in-range evaluated source addresses. Observable output is the return value and **every** final RAM word including globals.

## Image and execution API

Use `CompiledProgram(functions: dict[str, FunctionCode], globals: tuple[int, ...] = ())`. The dict contains exactly the source functions by name. The tuple contains exactly the signed initial global values in declaration order. `FunctionCode(arity: int, code: tuple[tuple, ...])` contains the source arity and a nonempty tuple of instructions. Each instruction is a tuple `(opcode, *operands)`; a zero-operand instruction is a singleton tuple. Use exact built-in types (no bool or subclasses) and the supplied dataclasses. `vm.isa.validate(program)` checks the entire image and raises `ValueError` for invalid encodings. Function names match the identifier pattern. Each function's last instruction must be `JMP`, `RET` or `HALT`.

`vm.machine.RegVM4.run(program, entry='main', args=(), init_mem=None, max_steps=150_000)` takes a defined entry name, tuple of signed words matching its arity, optional dict of indices 0..4095 to signed words and a nonnegative instruction limit. Every run starts at entry PC 0 with zero user RAM overlaid by `init_mem`, then the image's global words. It returns `vm.machine.Result(value, mem, instructions, spill_ops, mem_loads, mem_stores, code_size)`, with `mem` a tuple in address order. The default instruction limit applies per run. Attempting to take another step after the limit raises `vm.machine.StepLimitExceeded`. Faults are not valid results.

## ISA and ABI

`d`, `a`, `b` are register strings `R0`, `R1`, `R2`, `R3`; `i` is a signed word immediate. `s` is an integer slot 0..65535. `t` is an integer absolute zero-based instruction index in the **current** function. `f` is a function name string, `n` its integer arity. Each instruction reads operands before writing. Unless control transfers, PC increments by one. All arithmetic and logic below use exactly the source semantics. The complete opcode set is:

```text
MOVI d,i                 d = i
MOV d,a                  d = a
NEG d,a                  d = -a
NOT d,a                  d = !a
ADD SUB MUL DIV MOD      d,a,b : d = a op b for + - * / % respectively
BAND BOR BXOR SHL SHR    d,a,b : d = a op b for & | ^ << >> respectively
CMP_EQ CMP_NE CMP_LT CMP_LE CMP_GT CMP_GE
                         d,a,b : d = a op b for == != < <= > >= respectively
ADDI BANDI BORI BXORI SHLI SHRI CMP_EQI CMP_NEI CMP_LTI CMP_LEI CMP_GTI CMP_GEI
                         d,a,i : same as opcode without final I with b replaced by i
JMP t                    PC = t
JZ a,t                   PC = t if a == 0
JNZ a,t                  PC = t if a != 0
LOAD_MEM d,a             d = RAM[a]
STORE_MEM a,b            RAM[a] = b
LOAD_LOCAL d,s           d = frame[s]
STORE_LOCAL s,a          frame[s] = a
PUSH a                   append a to this frame's operand stack
POP d                    remove top word of this frame's operand stack into d
CALL f,n                 invoke f and resume at next PC on return
RET                      return R0
HALT                     same as RET, only in outermost frame
```

SP and FP are implicit, not operands. Each invocation begins with four zero registers, an empty operand stack, slots `0..arity-1` set to arguments in order and every other slot zero. `CALL` consumes the last n pushed words, oldest of those first (argument 0), preserving the remaining stack and caller slots. The callee starts at PC 0. All registers are caller-saved: on resumption `R0` is the result and `R1..R3` are zero. A return requires the current operand stack to be empty; returning from the outermost frame completes the run. Stack underflow, division by zero, RAM outside `0..4095+len(globals)` and illegal returns fault.

Each executed instruction, including transfers, counts one `instructions`. Each `LOAD_LOCAL`, `STORE_LOCAL`, `PUSH`, `POP` also counts one `spill_ops`. Implicit frame setup/teardown has no extra charge. Each `LOAD_MEM` counts one `mem_loads`, each `STORE_MEM` one `mem_stores`. `memory_ops` is the sum of those three traffic counters. `code_size` is the sum of all function code lengths, executed or not.
