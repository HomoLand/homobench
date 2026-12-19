import json
from pathlib import Path
import unittest

from _cases import CORE, SAFETY
from _gate import violation
from _kernels import KERNELS
from _oracle import evaluate


LIMITS = json.loads(Path(__file__).with_name('_limits.json').read_text(encoding='utf-8'))


class CompilerTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNone(violation())

    def check_program(self, source, vectors, budgets):
        from lang.parser import parse_program
        from vm.isa import validate
        from vm.machine import RegVM4
        from src.compiler import compile_program

        syntax = parse_program(source)
        program = compile_program(source)
        validate(program)
        self.assertEqual(program.globals, tuple(syntax.globals.values()))
        self.assertEqual({k: f.arity for k, f in program.functions.items()},
                         {k: len(f.params) for k, f in syntax.functions.items()})
        totals = dict.fromkeys(budgets, 0)
        for args, mem in vectors:
            value, image = evaluate(syntax, args, mem)
            result = RegVM4.run(program, args=args, init_mem=mem)
            self.assertEqual(result.value, value, args)
            if result.mem != image:
                index = next(i for i, x in enumerate(image) if x != result.mem[i])
                self.fail(f'{args}: RAM[{index}] expected {image[index]}, got {result.mem[index]}')
            for metric in totals:
                if metric == 'code_size':
                    totals[metric] = result.code_size
                else:
                    totals[metric] += getattr(result, metric)
        for metric, cap in budgets.items():
            self.assertLessEqual(totals[metric], cap, metric)


def make_test(case, limits):
    def test(self):
        self.check_program(*case, limits)
    return test


for tier, cases in enumerate((CORE, SAFETY, KERNELS), 1):
    for name, case in cases.items():
        setattr(CompilerTests, f'test_t{tier}_{name}', make_test(case, LIMITS[name] if tier == 3 else {}))
