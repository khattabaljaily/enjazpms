import ast, re, sys, pathlib
root = pathlib.Path(sys.argv[1]); skip = set(sys.argv[2:])
BROAD = {'Exception', 'BaseException'}
def broad(h):
    t = h.type
    if t is None: return True
    names = [t] if not isinstance(t, ast.Tuple) else t.elts
    return any((isinstance(n, ast.Name) and n.id in BROAD) or (isinstance(n, ast.Attribute) and n.attr in BROAD) for n in names)
total = 0
for f in sorted(root.rglob('*.py')):
    rel = str(f.relative_to(root))
    if 'tests' in f.name or '/migrations/' in rel or rel in skip or rel == 'core/errors.py': continue
    src = f.read_text(encoding='utf-8'); lines = src.split('\n')
    try: tree = ast.parse(src)
    except Exception: continue
    changed = 0
    for node in ast.walk(tree):
        if not (isinstance(node, ast.ExceptHandler) and node.name and broad(node)): continue
        v = re.escape(node.name)
        for i in range(node.body[0].lineno - 1, node.end_lineno):
            line = lines[i]
            if re.search(r'(logger|logging|_logger|log)\.|getLogger|print\(', line): continue
            new = line
            # f'نص: {str(e)}' أو f'نص: {e}' كاملة ⇒ public_error(e)
            new = re.sub(r"f(['\"])([^'\"{]*)\{(?:str\()?" + v + r"\)?\}\1", r"public_error(" + node.name + ")", new)
            new = re.sub(r"\bstr\(" + v + r"\) or (['\"][^'\"]*['\"])", r"public_error(" + node.name + r", \1)", new)
            new = re.sub(r"\bstr\(" + v + r"\)", "public_error(" + node.name + ")", new)
            if new != line:
                lines[i] = new; changed += 1
    if changed:
        out = '\n'.join(lines)
        if 'from apps.core.errors import public_error' not in out:
            m = re.search(r'^(import |from )', out, re.M)
            out = out[:m.start()] + 'from apps.core.errors import public_error  # رسائل خطأ بلا نص تقني (KT-11)\n' + out[m.start():]
        f.write_text(out, encoding='utf-8'); total += changed
        print(changed, rel)
print('total', total)
