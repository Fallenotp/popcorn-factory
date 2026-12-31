# Linux tester

Run the tests from the repository root.

```
python3.11 -B -m unittest discover -s factory/tester
```

Each project has its own checkout. Keep the project list, signing material and allowed hosts outside Git. The installer replaces system services. Read `install.sh` and prepare the service account before using it on a dedicated machine.

The optional Rust tools require the exact project, origin and line in `wall_tools.py`. The installer checks the archives listed in `pins.json`. Supply your own vendor archive and verify it against your lock file with `verify_vendor.py`. Keep the toolchain and seed outside Git. The tester verifies their digests before use.

A retry after a tester fault requires the exact branch, commit and digest of the prior refusal. It preserves the original signed refusal in Git history.

The sample uses fictional projects. Set `POPCORN_SIGNING_KEY` in the private environment file named by the tester service. Configure each project's own SSH identity for separate repository access. The sample retry stays disabled until you set both pins in `gate.py` for a verified tester fault.
