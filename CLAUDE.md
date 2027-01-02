# Popcorn Factory

Popcorn takes a whole plan, cuts it into small jobs, has Dot build each one, and keeps going until all of it is built. This folder is all of Popcorn. The thing being built lives in its own repo, never here: this repo is public.

@AGENTS.md

## Where things live

| Folder | Its one job |
|---|---|
| `factory/planner/` | Cuts up the whole plan. Every section must be on the map |
| `factory/runner/` | Keeps Popcorn going with nobody feeding it |
| `factory/bot/` | The one command that checks, sends and reviews a job |
| `factory/helper/` | Talks to Dot and watches the branch |
| `factory/tester/` | Oracle: runs the tests and decides what passes |
| `factory/watch/` | Says so when the tester goes quiet |
| `factory/builds/` | One practice job |
| `docs/` | The public web page |

## Where to go

| If you want to | Open |
|---|---|
| See how a plan moves through | `CONTEXT.md` |
| Set it up for a person | `SETUP-FOR-AGENTS.md`, every step in order |
| Start it on a project | `factory/runner/CONTEXT.md` |
| Write or read a job | `factory/HOW-TO-USE-POPCORN.md` |
| Change what it may do by itself | `factory/runner/CONTRACT.md` |
