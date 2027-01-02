# Planner

One job: make sure no part of a plan is lost.

- Reads: the folder with the whole plan, and `plans/MAP.json`.
- Does: gives every section an id made from its words, and names every section the map leaves out. No AI in it.
- Leaves: a list of faults, or `MAP OK`.
- Check by hand: `python3 plan_map.py check --plan DIR --map MAP.json`

Limit: it proves that every section has a job. It cannot prove that the job builds everything the section says. That is what the job's tests and the outside review are for.
