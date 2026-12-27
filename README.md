# Popcorn Factory

**You write down what you want built. A team of AI helpers builds it, and a strict checker makes sure it really works.**

You don't have to watch them. You get finished code, or a clear note saying what went wrong.

| | |
|---|---|
| **[Look at the page](https://fallenotp.github.io/popcorn-factory/)** | Pictures, and a small game where you see what the gate does. Works on a phone. |
| **[Try it](START-HERE.md)** | One command on your computer. No account and no AI. Takes about a minute. |
| **[See the new screens](https://fallenotp.github.io/popcorn-factory/app/)** | A preview of the control screens we're designing. The job in it is made up, and nothing you press there starts real work. |

<p align="center"><img src="images/moving/how-it-builds.svg" width="420" alt="A plan moves down six steps. You write a plan, Dot says it back, and helpers build the parts, drawn as corn. Each part goes through the gate and pops into popcorn when it passes. One is refused, gets fixed and then passes. A hand takes some popcorn from the box: that is a second AI checking the result."></p>

## What is it

Think of a small factory that makes software.

- **You** bring the order: what you want, and how you'll know it works.
- **Dot** is the foreman. Dot is OpenAI's AI agent, and you talk to it in Slack. It hands out the work.
- **The helpers** are the workers. Each one gets one small part.
- **The gate** is the inspector. It is a plain script with no AI in it, so nobody can talk it into a pass.
- **The bot** runs the whole order for you, from your plan to "Done."

The big idea: **an AI saying "it's done" doesn't count. Only a passed test counts.**

## What can it do?

- Split one plan into small parts and build several at the same time.
- Make Dot say the plan back before anyone starts, so mix-ups are caught early.
- Send a bad part back with the exact reason, so it can be fixed.
- Stop a helper from changing files that aren't part of its job.
- Remind Dot when the work goes quiet.
- Put all the parts together and test the whole thing again.
- Ask an AI from a different company to look for mistakes.
- Order its own repair when that check finds a problem.
- Film a finished web page, so you can see it working.
- Stop and tell you when it's stuck, instead of trying forever.

It suits small programs, tools and web pages: anything where a test can say "yes, this works" or "no, it doesn't."

## Is it for you?

| It's a good fit if | Skip it if |
|---|---|
| You can say how you'll know it works | You're still working out what you want |
| The job splits into small parts | It's a one-minute change |
| You want proof, not promises | "Does it look nice?" is the only test |
| You already use Dot, Slack and GitHub | You don't want to set up those three |
| You have a Mac that can stay awake | You want a one-click app |

**What it costs:** the gate runs on your own computer and uses no AI. Dot, and the second AI that checks the work, need your own accounts.

## How it works, step by step

Green is a step. Yellow is a question. Orange is a fix. Red means it stops and tells you.

<p align="center">
<img src="images/flow-1-plan.svg" width="400" alt="Chart 1. You write down what you want. The bot looks over the plan. If the plan is not clear and safe, it gets fixed and looked at again. The bot asks Dot to say it back. If Dot gets it wrong, the bot says what is wrong and asks again. If Dot gets it right, the bot tells Dot to start.">
<img src="images/flow-2-build.svg" width="400" alt="Chart 2. The helpers build the parts. The gate tests each part. On a first miss, the helper fixes the part and the gate tests it again. On a second miss, we stop and tell you. When every part has passed, the gate puts the parts together.">
<img src="images/flow-3-check.svg" width="400" alt="Chart 3. Every test runs again. If the parts do not work together, the bot plans a repair and goes back to box 2. If they do, a second AI looks for mistakes. If the work is good, it is done. If not, the bot plans a repair, up to three times. After that, we stop and tell you.">
</p>

## Meet the gate

Every part must answer five questions. One "no" and it goes back.

<p align="center"><img src="images/the-gate.svg" width="400" alt="The gate asks: is this part in the plan, are the parts it needs finished, did it change only its own files, does it fit with the other parts, and does its test pass? The first try changed a file it did not own and is sent back. The second try passes."></p>

## Where the pieces live

Nothing important is kept in chat. The plan, the results and the finished code are all on GitHub, so every helper sees the same thing.

<p align="center"><img src="images/moving/where-the-pieces-live.svg" width="420" alt="Slack carries the talking and GitHub holds the work. Your computer holds the bot and the gate. Slack holds your chat with Dot. GitHub is a shelf with the plan, the parts and the finished code. Dot and its helpers work on Dot's own computers."></p>

## Ways to connect

Whichever way you come in, the same gate checks the work.

| Way in | Today |
|---|---|
| Slack | Works. You talk to Dot. |
| Terminal | Works. Set commands such as `status` and `stop`, from [`factory/bot/kit/popcorn_door.py`](factory/bot/kit/popcorn_door.py). |
| Orca | Works. You give your plan to the bot in a chat. |
| Any AI that can push to GitHub | It can build parts, because the gate never asks who wrote them. Only Dot has been tried, and starting a job still goes through Dot. |
| Chat with Dot from the terminal | Not built yet. |
| MCP, for other AI apps and code editors | Not built yet. |

---

# The details

Everything below is for the person setting it up.

## What you need

| Thing | What for |
|---|---|
| Your own copy of this repo | Holds the plan, the results and the finished code |
| Dot, in a Slack chat, able to read and push to your copy | Hands out and does the building |
| Python 3.11 or newer, and Git | Runs the gate |
| A Mac with the Slack app open, and `cua-driver` | Only for the reminder and the bot, which type into Slack for you |
| An AI from another company, as a command you can run | Only for the bot's last check |

## Two ways to run it

**By hand.** You type two messages to Dot and run the gate yourself. Start here.

**With the bot.** The bot does those steps, waits, reviews and repairs. It needs more setup, and three pieces it uses are not in this repo: a command that asks the second AI for a review, the general guard that limits what the bot may do, and your own settings file. [The bot's page](factory/bot/README.md) lists them.

## Try the gate in two minutes

The repo comes with a small example: a temperature converter in three parts. The tests are written. The code isn't, because that's the helpers' job.

1. Make your own copy of this repo on GitHub and clone it.
2. Make the branch the factory works on:

   ```
   git switch -c factory/popcorn-line
   git push -u origin factory/popcorn-line
   ```

3. Play helper. Make a branch for the first part, and leave the work out on purpose:

   ```
   git switch -c dot/tc-convert
   echo "# not done yet" > factory/builds/tempconv/tempconv/convert.py
   git add -A
   git commit -m "Try part one"
   git push origin dot/tc-convert
   git switch factory/popcorn-line
   ```

4. Run the gate, then read what it decided:

   ```
   python3 factory/gate.py poll --repo .
   git pull
   cat factory/verdicts/tc-convert.json
   ```

It says `REFUSED` and gives the reason. Before you use this copy with Dot, [clear away the practice part](START-HERE.md#3-have-dot-build-something). To have Dot build the real thing, follow [How to use Popcorn Factory](factory/HOW-TO-USE-POPCORN.md).

## What a plan looks like

A plan is one folder and a few rows. The folder holds `SPEC.md`, which says what each part must do, and `tests/`, written before the build starts. Each part is one row in [`factory/tasks.json`](factory/tasks.json):

```json
{
  "id": "tc-convert",
  "title": "Convert Celsius and Fahrenheit",
  "needs": [],
  "files": ["factory/builds/tempconv/tempconv/convert.py"],
  "done": "the command that proves it works"
}
```

`needs` lists the parts that must pass first. `files` lists the only files this part may change.

## What the gate decides

| Word | Meaning |
|---|---|
| `PASSED` | The part met every rule. It is kept. |
| `REFUSED` | Something failed. The file says what. The helper can fix it and push again. |
| `PARKED` | Two different tries failed. The gate stops and waits for a person. |

When every part has passed, the gate joins them, runs all the tests again, and puts the result on the branch `factory/assembled`. Your `main` branch isn't touched.

The rules are read from the line branch, never from a helper's branch, so a helper can't loosen its own rules.

## Good to know

- **It is only as good as the tests.** The gate proves what the tests check, and nothing more. Try the result yourself before you rely on it.
- **The gate runs the helpers' code on your computer.** On a Mac it blocks the internet during a test, but it isn't fully sealed off. Only let agents you trust push to your copy.
- **The gate must be running.** If nobody runs it, nothing passes.
- **Dot can start early.** Waiting for your GO is an instruction, not a lock.
- **Keep secrets out of the plan.** Every helper can read it.

## Find your way around

| Place | What's there |
|---|---|
| [`factory/HOW-TO-USE-POPCORN.md`](factory/HOW-TO-USE-POPCORN.md) | The full guide, from plan to finished code |
| [`factory/README.md`](factory/README.md) | What head Dot follows |
| [`factory/AGENTS.md`](factory/AGENTS.md) | What each helper follows |
| [`factory/gate.py`](factory/gate.py) | The gate |
| [`factory/helper/`](factory/helper/README.md) | The reminder and the alarm |
| [`factory/bot/`](factory/bot/README.md) | The bot |
| [`factory/builds/`](factory/builds) | One folder for each thing being built |
| [`PLAYBOOK.md`](PLAYBOOK.md) | Popcorn's playbook: general advice for running a team of coding agents with any AI |

## Licence

[MIT](LICENSE). You can use it, change it and share it. Keep the licence note with it.

Two things keep their own licences: the popcorn photos on the web page (credits are at the bottom of [the page](https://fallenotp.github.io/popcorn-factory/)) and the Jost font ([its licence](docs/pictures/Jost-OFL.txt)).
