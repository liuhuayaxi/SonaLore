"""Check the exact runtime without importing model code or loading weights."""
from importlib.metadata import version, PackageNotFoundError
from pathlib import Path
import re
import sys

root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(root))
from sonalore_app.model_setup import requirements_path


def applies(marker):
    """Evaluate the lock's `sys_platform ==/!= "..."` markers without packaging."""
    match = re.fullmatch(r'\s*sys_platform\s*(==|!=)\s*"([^"]+)"\s*', marker)
    if not match:
        return True
    return (sys.platform == match[2]) == (match[1] == '==')


mismatches = []
for line in requirements_path().read_text().splitlines():
    line = line.strip()
    if not line or line.startswith(('#', '-')):
        continue
    requirement, _, marker = line.partition(';')
    if marker and not applies(marker):
        continue
    name, expected = (part.strip() for part in requirement.split('==', 1))
    try:
        actual = version(name)
    except PackageNotFoundError:
        actual = 'missing'
    if actual != expected:
        mismatches.append(f'{name}: {actual}, expected {expected}')
if mismatches:
    print('\n'.join(mismatches), file=sys.stderr)
sys.exit(bool(mismatches))
