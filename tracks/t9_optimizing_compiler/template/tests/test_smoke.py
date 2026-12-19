import unittest

from src.compiler import compile_program
from vm.machine import RegVM4


class Smoke(unittest.TestCase):
    def test_arithmetic(self):
        p = compile_program('int main(int a){if(a>4){return a*3-1;}else{return a+2;}}')
        self.assertEqual(RegVM4.run(p, args=(8,)).value, 23)
        self.assertEqual(RegVM4.run(p, args=(1,)).value, 3)

    def test_sum(self):
        p = compile_program('int main(int n){int s; while(n){s=s+n; n=n-1;} return s;}')
        self.assertEqual(RegVM4.run(p, args=(10,)).value, 55)

    def test_fibonacci(self):
        p = compile_program('int fib(int n){if(n<2){return n;} return fib(n-1)+fib(n-2);}')
        self.assertEqual(RegVM4.run(p, entry='fib', args=(9,)).value, 34)

    def test_memory(self):
        p = compile_program('int main(){mem[3]=mem[2]+1; return mem[3];}')
        result = RegVM4.run(p, init_mem={2: 40})
        self.assertEqual((result.value, result.mem[3]), (41, 41))
