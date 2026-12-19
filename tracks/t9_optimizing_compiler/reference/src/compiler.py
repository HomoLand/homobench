from lang.parser import parse_program
from vm.isa import CompiledProgram

from .codegen import generate
from .ir import Graph
from .opt import optimize


def compile_program(source: str) -> CompiledProgram:
    program = parse_program(source)
    functions = {}
    for name, fn in program.functions.items():
        graph = Graph(program, fn)
        optimize(graph)
        functions[name] = generate(graph, len(fn.params))
    return CompiledProgram(functions, tuple(program.globals.values()))
