# Start here

Three steps. Stop after any of them. Each one shows you more than the last.

You need Git and Python 3.11 or newer ([get Python](https://www.python.org/downloads/)). The first step needs nothing else: no account and no AI.

## 1. See it work (about a minute)

```
git clone https://github.com/Fallenotp/popcorn-factory.git
cd popcorn-factory
python3 factory/try_it.py
```

It plays a helper building a small temperature converter. You will see the gate refuse an unfinished part, pass the finished ones, and put them together. It works in a temporary folder and cleans up after itself.

## 2. Try the gate on your own copy (about five minutes)

Press **Fork** at the top of this page on GitHub to get your own copy. A fork is public, so keep anything private out of it. Then follow [the smoke test](README.md#smoke-test-tempconv) with your copy.

## 3. Have Dot build something

This step needs Dot, OpenAI's AI agent, in a Slack chat, with permission to read and push to your copy on GitHub. Dot needs your own account, and it may cost you money.

1. Do step 2 first, so your copy has the branch `factory/popcorn-line`.
2. The temperature converter is already planned, so you can use it as your first job. Clear away your practice part first, or Dot will not start it:

   ```
   git switch factory/popcorn-line
   git pull
   git rm factory/verdicts/tc-convert.json
   git commit -m "Clear the practice part"
   git push
   git push origin --delete dot/tc-convert
   git branch -D dot/tc-convert
   ```

3. Follow [How to use Popcorn Factory](factory/HOW-TO-USE-POPCORN.md) from step 3. You type two messages to Dot and run the gate yourself.

The code Dot's helpers write runs on your computer when the gate tests it. Use a copy of the repo with nothing private in it.

To have all of this done for you, from a whole plan to the finished thing, give your AI [the setup instructions](SETUP-FOR-AGENTS.md) and tell it to follow every step.

## If something goes wrong

| What you see | What to do |
|---|---|
| `python3: command not found`, or it asks for a newer Python | Install Python 3.11 or newer, open a new terminal, and try again. |
| Nothing is judged | The gate only looks at branches on GitHub whose names start with `dot/`. Check that your push worked. |
| `REFUSED` | Read the reason in `factory/verdicts/`. That is the gate doing its job. |
| `PARKED` | Two different tries failed. Read both reasons. The plan is often what is wrong. |
| Anything else | [Open an issue](https://github.com/Fallenotp/popcorn-factory/issues) with what you typed and what it said. Leave out passwords, keys and private names. |
