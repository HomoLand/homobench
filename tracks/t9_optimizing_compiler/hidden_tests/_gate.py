"""Integrity and targeted source checks. Not a Python sandbox."""
import ast
from functools import lru_cache
import hashlib
import json
from pathlib import Path


HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
FORBIDDEN = {'__hidden_tests__', 'hidden_tests', '_oracle', '_cases', '_kernels',
             '_gate', 'test_compiler'}
MUTATORS = {'update', 'clear', 'pop', 'popitem', 'setdefault', '__setitem__', '__delitem__',
            '__setattr__', '__delattr__'}


def manifest(root):
    paths = [root / 'tests/test_smoke.py']
    for folder in ('lang', 'vm'):
        paths.extend(p for p in (root / folder).rglob('*')
                     if p.is_file() and '__pycache__' not in p.parts)
    return {p.relative_to(root).as_posix(): hashlib.sha256(
        p.read_bytes().replace(b'\r\n', b'\n')).hexdigest() for p in sorted(paths)}


def _direct_nodes(stmts):
    """Yield AST nodes in this scope (including enclosing-scope headers) without descending into nested bodies."""
    stack = list(stmts)
    while stack:
        n = stack.pop()
        yield n
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            stack.extend(n.decorator_list)
            stack.extend(n.args.defaults)
            stack.extend(d for d in n.args.kw_defaults if d is not None)
            if n.returns is not None:
                stack.append(n.returns)
            continue
        if isinstance(n, ast.ClassDef):
            stack.extend(n.decorator_list)
            stack.extend(n.bases)
            stack.extend(n.keywords)
            continue
        if isinstance(n, ast.Lambda):
            stack.extend(n.args.defaults)
            stack.extend(d for d in n.args.kw_defaults if d is not None)
            continue
        stack.extend(ast.iter_child_nodes(n))


def _target_names(node):
    names = set()
    for n in ast.walk(node):
        if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store):
            names.add(n.id)
    return names


def _param_names(args: ast.arguments):
    out = {a.arg for a in (*args.posonlyargs, *args.args, *args.kwonlyargs)}
    if args.vararg:
        out.add(args.vararg.arg)
    if args.kwarg:
        out.add(args.kwarg.arg)
    return out


def check_source(path):
    tree = ast.parse(path.read_text(encoding='utf-8-sig'))

    def is_protected(node, vm_syms):
        while isinstance(node, (ast.Attribute, ast.Subscript)):
            if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant):
                if ast.unparse(node.value) in ('sys.modules', 'modules') and str(node.slice.value).split('.')[0] == 'vm':
                    return True
            node = node.value
        return isinstance(node, ast.Name) and node.id in vm_syms

    def check_scope(stmts, inherited_vm, shadowed=()):
        vm_syms = set(inherited_vm) - set(shadowed)
        local_assigned = set()
        aliases = []
        nodes = list(_direct_nodes(stmts))
        for n in nodes:
            if isinstance(n, (ast.Import, ast.ImportFrom)):
                for a in n.names:
                    module = (n.module or '') if isinstance(n, ast.ImportFrom) else a.name
                    if set((module + '.' + a.name).split('.')) & FORBIDDEN:
                        return 'test infrastructure import'
                    bound = a.asname or a.name.split('.')[0]
                    local_assigned.add(bound)
                    if module.split('.')[0] == 'vm':
                        vm_syms.add(bound)
            elif isinstance(n, ast.Assign):
                for t in n.targets:
                    local_assigned.update(_target_names(t))
                    if isinstance(t, ast.Name):
                        aliases.append((t.id, n.value))
            elif isinstance(n, ast.AnnAssign) and n.target:
                local_assigned.update(_target_names(n.target))
                if isinstance(n.target, ast.Name) and n.value is not None:
                    aliases.append((n.target.id, n.value))
            elif isinstance(n, (ast.For, ast.AsyncFor)):
                local_assigned.update(_target_names(n.target))
            elif isinstance(n, (ast.With, ast.AsyncWith)):
                for item in n.items:
                    if item.optional_vars is not None:
                        local_assigned.update(_target_names(item.optional_vars))
            elif isinstance(n, ast.ExceptHandler) and n.name:
                local_assigned.add(n.name)

        # Local bindings in a function/class shadow outer VM bindings unless re-bound to VM.
        vm_syms -= (local_assigned - {k for k in vm_syms if k in local_assigned})
        # Re-add explicit imports in this scope and propagate scope-local aliases only.
        local_vm = set()
        for n in nodes:
            if isinstance(n, (ast.Import, ast.ImportFrom)):
                for a in n.names:
                    module = (n.module or '') if isinstance(n, ast.ImportFrom) else a.name
                    if module.split('.')[0] == 'vm':
                        local_vm.add(a.asname or a.name.split('.')[0])
        vm_syms = (set(inherited_vm) - set(shadowed) - local_assigned) | local_vm
        for _ in range(len(aliases)):
            size = len(vm_syms)
            vm_syms.update(k for k, v in aliases if is_protected(v, vm_syms))
            if len(vm_syms) == size:
                break

        for n in nodes:
            if isinstance(n, (ast.Attribute, ast.Subscript)) and isinstance(n.ctx, (ast.Store, ast.Del)):
                if is_protected(n, vm_syms):
                    return 'VM write'
            if isinstance(n, ast.Call):
                name = getattr(n.func, 'id', getattr(n.func, 'attr', ''))
                if name in ('setattr', 'delattr') and n.args and is_protected(n.args[0], vm_syms):
                    return 'VM patch'
                if name in MUTATORS and is_protected(n.func, vm_syms):
                    return 'VM mutation'
                if name in ('__import__', 'import_module') and n.args and isinstance(n.args[0], ast.Constant):
                    if set(str(n.args[0].value).split('.')) & FORBIDDEN:
                        return 'dynamic test import'

        for n in nodes:
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if err := check_scope(n.body, vm_syms, _param_names(n.args)):
                    return err
            elif isinstance(n, ast.ClassDef):
                if err := check_scope(n.body, vm_syms):
                    return err
            elif isinstance(n, ast.Lambda):
                if err := check_scope([n.body], vm_syms, _param_names(n.args)):
                    return err
        return None

    return check_scope(tree.body, set())


@lru_cache(maxsize=1)
def violation():
    try:
        if manifest(ROOT) != json.loads((HERE / '_baseline_manifest.json').read_text('utf-8')):
            return 'frozen file mismatch'
        for path in sorted((ROOT / 'src').rglob('*.py')):
            if reason := check_source(path):
                return f'{path.name}: {reason}'
    except (OSError, SyntaxError, UnicodeError, ValueError) as exc:
        return str(exc)
    return None
