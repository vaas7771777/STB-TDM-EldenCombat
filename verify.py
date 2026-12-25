"""Verify the shipped MO2 files using Python 3 and the standard library."""
from hashlib import sha256
from pathlib import Path
import sys

root = Path(__file__).resolve().parent
expected = {}
for line in (root / "SHA256SUMS").read_text(encoding="utf-8").splitlines():
    digest, path = line.split("  ", 1)
    if path in expected:
        sys.exit(f"Duplicate manifest entry: {path}")
    expected[path] = digest
actual = {p.relative_to(root).as_posix(): p for p in (root / "mods").rglob("*") if p.is_file()}
errors = []
for name in sorted(actual.keys() | expected.keys()):
    if name not in actual:
        errors.append(f"Missing: {name}")
    elif name not in expected:
        errors.append(f"Unexpected: {name}")
    elif sha256(actual[name].read_bytes()).hexdigest() != expected[name]:
        errors.append(f"Changed: {name}")
if errors or not actual:
    sys.exit("\n".join(errors) or "No files found")
print(f"Verified {len(actual)} files.")
