"""Stand-in for `hermes chat`: records sessions in a state DB, honours --resume.

The question drives it: `sleep=<s>` delays the answer, `exit=<n>` fails.
Usage: fake_hermes.py <state.db> --query-file F --in DIR [--resume ID]
"""
import os
import re
import sqlite3
import sys
import time
import uuid

args = sys.argv[2:]
opts = dict(zip(args[::2], args[1::2]))
with open(opts["--query-file"], encoding="utf-8") as f:
    question = f.read()

sid = opts.get("--resume")
if not sid:
    sid = uuid.uuid4().hex[:8]
    with sqlite3.connect(sys.argv[1], timeout=10) as con:
        con.execute("CREATE TABLE IF NOT EXISTS sessions (id, cwd, started_at)")
        con.execute("INSERT INTO sessions VALUES (?, ?, ?)", (sid, os.getcwd(), time.time()))

if m := re.search(r"exit=(\d+)", question):
    sys.exit(int(m.group(1)))
start = time.time()
if m := re.search(r"sleep=([\d.]+)", question):
    time.sleep(float(m.group(1)))
sys.stdout.reconfigure(encoding="utf-8")
print(f"☤ Hermes\nsid={sid} start={start} stop={time.time()} q={question}")
