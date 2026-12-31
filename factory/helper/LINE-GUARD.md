Line guard · Python 3.11 and Git

line_guard.py approve --approved FILE SHA...
line_guard.py check --checkout DIR --approved FILE --since SHA
Add --line BRANCH to override factory/popcorn-line.
Add --loop SECONDS to keep checking until there is an alarm or error.

Use full commit IDs and a known-good baseline present in the reflog.
Keep FILE on this computer under planner control. Start with an empty
file or create it with approve. Approve each intended commit before pushing.

Point DIR at the gate's checkout with a files-format remote-tracking reflog.
Check reads the checkout. The gate's own fetches or pulls record outside pushes.
Times in alarms are commit times. History rewrites always alarm.

Add --signers FILE when the gate runs on another computer. FILE is a Git
allowed-signers file with that gate's public key. Its signed commits are
trusted; unsigned or wrongly signed ones still alarm.

Exit 0 means clean. Exit 3 means an alarm. Exit 4 means it cannot tell.
It tells, it does not block. It sees only updates recorded in that checkout.
Keep the checkout and approval file trusted, and keep the baseline in the log.
