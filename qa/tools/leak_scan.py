"""يحصر except Exception/bare التي يصل نص استثنائها إلى المستخدم (رد JSON أو messages أو HttpResponse)."""
import ast, sys, pathlib
BROAD = {'Exception', 'BaseException'}
SINKS = ('JsonResponse', '_json_error', 'json_error', 'HttpResponse', 'error', 'warning', 'render', 'Response', '_err', 'fail')
def broad(h):
    t = h.type
    if t is None: return True
    names = [t] if not isinstance(t, ast.Tuple) else t.elts
    return any(isinstance(n, ast.Name) and n.id in BROAD or isinstance(n, ast.Attribute) and n.attr in BROAD for n in names)
root = pathlib.Path(sys.argv[1])
for f in sorted(root.rglob('*.py')):
    if 'tests' in f.name or '/migrations/' in str(f) or '/.env/' in str(f): continue
    try: tree = ast.parse(f.read_text(encoding='utf-8'))
    except Exception: continue
    for node in ast.walk(tree):
        if isinstance(node, ast.ExceptHandler) and node.name and broad(node):
            for sub in node.body:
                for n in ast.walk(sub):
                    if isinstance(n, (ast.Return, ast.Call)):
                        uses = any(isinstance(x, ast.Name) and x.id == node.name for x in ast.walk(n))
                        if not uses: continue
                        if isinstance(n, ast.Call):
                            fn = n.func.attr if isinstance(n.func, ast.Attribute) else getattr(n.func, 'id', '')
                            if fn not in SINKS: continue
                            if isinstance(n.func, ast.Attribute) and isinstance(n.func.value, ast.Name) and n.func.value.id in ('logger', 'log', 'logging'): continue
                        print(f'{f.relative_to(root)}:{n.lineno}')
                        break
