# How to use Popcorn Factory

Popcorn Factory turns a written plan into finished software. Head Dot hands out the parts, six Dot agents build them, and a script with no AI in it (the gate) decides what counts.

`factory/README.md` explains how the line works inside. This page is for the person who wants something built.

## What you need

- Your own copy of this repo, with a branch named `factory/popcorn-line`.
- A Slack chat with Dot. Dot must be able to read and push to this repo.
- A computer that is awake, with Python 3.11 or newer, Git, and its own copy of this repo signed in to push. The gate and the reminder helper run there.

## 1. Write the plan

Make a folder `factory/builds/<your-build>/` with:

- `SPEC.md`: what each part must do, in plain words, with an example of what goes in and what comes out. The agents see only what is in this repo, so leave nothing in chat.
- `tests/`: the checks for each part, written before the build starts. Run them first and see them fail.

Use a real example of any file the program will read. If you invent the example, the tests can pass and the program can still fail on the real thing. Take private names and numbers out of it first.

Never put a password, key, private path or real person's details in the plan. It goes to every agent.

## 2. Cut it into tasks

Add one row for each part to the `tasks` list in `factory/tasks.json`:

```json
{
  "id": "hello-greet",
  "title": "Say hello to a name",
  "needs": [],
  "spec": "factory/builds/hello/SPEC.md",
  "files": ["factory/builds/hello/greet.py"],
  "done": "python3 -B -m unittest factory/builds/hello/tests/test_greet.py",
  "before_task": [
    "1. FIRST PRINCIPLES: the spec says greet takes one name and returns one line of text.",
    "2. WHY: greetings are typed by hand today, and names get misspelled.",
    "3. WHAT EXISTS: nothing in this repo greets anyone.",
    "4. RESEARCH: the Python docs on formatted strings cover all of it.",
    "5. SYSTEMS READ: Python 3.11 on a Mac. It touches no other system.",
    "6. HOW-IT-WORKS FILE: factory/builds/hello/SPEC.md",
    "7. VALUE ENGINEERING: one small file. Other languages were left out.",
    "8. PRE-MORTEM: an empty name could print a broken line. A test covers it.",
    "9. SMALLEST WAY: one function, no new packages.",
    "10. LANGUAGE: Python, because the rest of the build uses it.",
    "11. PLAN: factory/builds/hello/SPEC.md",
    "12. PROOF OF DONE: the done command passes. To undo it, remove greet.py."
  ]
}
```

- `id`: small letters, numbers and dashes. Never used before.
- `needs`: the ids that must pass first. An empty list means it can start now.
- `files`: the only files this task may change. Give each file one owner.
- `done`: the command that proves it works. It runs from the top of the repo and must finish within 5 minutes. Write it so it needs no internet. If a task needs libraries the tester lacks, put a task before it in which Dot fetches them into the repo (`factory/bot/template/CLAUDE.md` has the exact rule).

- `before_task`: twelve answers, written before any code. The bot in `factory/bot/` refuses a plan if any part does not have exactly twelve, each on one line with nothing left empty. It counts the lines; it cannot tell whether an answer is true. If you run the gate by hand without the bot, you can leave this out.

The twelve answers are:

| Line | What to write |
|---|---|
| 1. First principles | The facts you checked, and the rule the result must meet. |
| 2. Why | The real cause this part fixes. |
| 3. What exists | What is already built that does this. |
| 4. Research | What others did, and where you read it. |
| 5. Systems read | What this part touches, and what it runs on. |
| 6. How-it-works file | The file that explains those systems. |
| 7. Value engineering | What it costs, what it is worth, and what you cut. |
| 8. Pre-mortem | How it could fail, and what stops that. |
| 9. Smallest way | The least that fully solves it. |
| 10. Language | Which one, and why. |
| 11. Plan | Where the plan is. |
| 12. Proof of done | The check that proves it, and how to undo it. |

Many small tasks that do not wait on each other go fastest. End with one task that tests the whole thing together.

Ask an AI from a different company than the builder to read the plan and tests. Fix what it finds. Then put the plan on the branch `factory/popcorn-line`. Never use `main` for this.

## 3. Start the gate

Dot's work counts only after the gate has judged it. From the copy of the repo, on the branch `factory/popcorn-line`:

```
python3 factory/gate.py poll --repo .
```

This checks everything waiting, once. Run it again every few minutes while a build is going. If nobody runs the gate, nothing passes.

The reminder helper can run the gate for you and nudge Dot when it stops. It is in `factory/helper/`, and `factory/helper/README.md` says how to set it up. It needs a Mac with the Slack app open. Start it just before you answer GO in step 4. It can also tell you the moment a job needs a person. If you do not use it, run the gate by hand.

There is also an alarm, `factory/helper/line_guard.py`, for code that lands on `factory/popcorn-line` without passing the gate. It tells you; it does not block. It sees only what the gate's copy of the repo has fetched, so run it while the gate runs. Before you push a plan yourself, approve that commit, or the alarm will name it. `factory/helper/LINE-GUARD.md` has the commands.

## 4. Start Dot

Type this in your chat with Dot:

> There are new tasks on the Popcorn factory line. Read `factory/README.md` and `factory/tasks.json` on the branch `factory/popcorn-line`. Before you start any helper, read the plan back to me here: the task ids you will start, what will be built, and what you will not build. Then wait for my GO.

Compare Dot's answer with what you asked for. Look for anything extra, anything missing, and anything changed. If it is wrong, say what is wrong and ask for the read-back again. If the plan itself is wrong, fix the plan first.

When it is right, start the gate and the reminder helper, then send:

> GO for the Popcorn factory line. Follow `factory/README.md` until every task has a PASSED verdict.

This is an instruction to Dot, not a lock. If a `dot/` branch appears before your GO, Dot started early.

## 5. While it builds

Look in `factory/verdicts/`. There is one file for each task the gate has judged.

| Word | What it means | What to do |
|---|---|---|
| `PASSED` | The part is on the line. | Nothing. |
| `REFUSED` | A check failed. The file says why. | Nothing yet. The agent fixes it and pushes again. |
| `PARKED` | Two different tries failed. The gate stopped trying. | Read the reasons. The plan is often what is wrong. Fix it. Then delete that verdict file on `factory/popcorn-line`, commit, and push. Deleting it only on your own computer changes nothing. |

**If it goes quiet.** Dot sometimes stops with work left. With the reminder helper running, one short reminder goes into your chat with Dot when:

- a task has been ready for 20 minutes with nothing pushed for it, and the whole line has been quiet for 10 minutes, or
- a refused task has had no new push for 15 minutes.

It sends at most 4 an hour and 20 in one run. Without the helper, send Dot the GO message from step 4 again.

Do not keep reminding. If one reminder changes nothing, find out why first.

## 6. Know when it is finished

It is finished when both of these are true:

1. Every task has a `PASSED` verdict.
2. `factory/verdicts/_assembly.json` says `"status": "PASSED"`. That means all the parts were put together and every check ran again.

The finished code is on the branch `factory/assembled`. Dot saying "done" does not count.

Before you use it, try it on something real, and have an AI from a different company review the code. Passing tests only prove what the tests check.

## If you need to change something later

A task that has passed is closed. To fix or extend it, add a new task with a new id that lists the old one in `needs`. Put its tests in a new file. The old tests still run, so they must stay true.
