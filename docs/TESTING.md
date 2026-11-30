# Testing

Run on Linux with FFmpeg (libx264, AAC, libopus, libass and azmq), Python 3.12+ and Go 1.26.4+:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-dev.txt
.venv/bin/python scripts/build_publishers.py --download-go --tests
.venv/bin/python scripts/run_tests.py
.venv/bin/python scripts/check_public_tree.py
```

The build step runs native publisher tests and creates the ignored `control-test-linux` harness required by Python playback tests. Test fixtures generate their own short media samples. The test runner supplies fake credentials and a fresh encryption key, disables dotenv, and isolates state. It never needs a bot token or user StringSession.

Coverage includes quality/size budgets, original FPS/resolution, audio packet preservation and synchronization, remux/copy, Sinhala shaping, Colab cancellation and partial cleanup, task independence, owner/admin boundaries, direct import/export, pause/seek/recovery, library limit, atomic writes, transactional deletion, duplicate-process protection and orphaned paused-child cleanup.

Automated offline tests cannot establish T4 availability, Telegram delivery latency, current group permissions, or behavior on every Telegram client. Validate a short owned test clip in your own group after deployment.
