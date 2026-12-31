"""Run every kit test in eight parts at once. Usage: python3.11 -B run-tests.py"""
import subprocess
import sys
import time
import unittest
from pathlib import Path
kit = Path(__file__).resolve().parent / "kit"
sys.path.insert(0, str(kit))
ids = []
def walk(suite):
    for t in suite:
        walk(t) if isinstance(t, unittest.TestSuite) else ids.append(t.id())
walk(unittest.defaultTestLoader.discover(str(kit), pattern="test_*.py"))
start = time.time()
parts = [subprocess.Popen([sys.executable, "-B", "-m", "unittest", *ids[i::8]], cwd=kit, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True) for i in range(8)]
bad = 0
for p in parts:
    out = p.communicate()[0]
    print(out.strip().splitlines()[-1], "rc", p.returncode)
    if p.returncode:
        bad = 1
        print(out[-2500:])
print(len(ids), "tests,", round(time.time() - start), "seconds")
sys.exit(bad or not ids)
