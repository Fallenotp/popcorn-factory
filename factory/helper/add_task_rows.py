"""Append task rows to factory/tasks.json (skips ids already there). usage: add_task_rows.py TASKS_JSON ROWS_JSON"""
import json
import sys

tasks_path, rows_path = sys.argv[1], sys.argv[2]
doc = json.load(open(tasks_path))
have = {t["id"] for t in doc["tasks"]}
new = [r for r in json.load(open(rows_path)) if r["id"] not in have]
doc["tasks"].extend(new)
with open(tasks_path, "w") as fh:
    json.dump(doc, fh, indent=1)
    fh.write("\n")
ids = {t["id"] for t in doc["tasks"]}
missing = [(t["id"], n) for t in doc["tasks"] for n in t.get("needs", []) if n not in ids]
print("added", len(new), "total", len(doc["tasks"]), "needs that do not exist:", missing)
