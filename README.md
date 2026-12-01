# Stream Studio

A self-hosted Telegram video library and group streaming bot, with interactive GPU preparation in a notebook and low-overhead playback from a Linux VPS.

**Bring your own bot, Telegram API credentials, streaming account and VPS.** This repository contains source code, tests and licensed fonts. It contains no operator sessions, credentials, media library, chat history or server state.

## Features

- **RTMP** live streaming and **Watch Together** screen sharing in a group video chat.
- One prepared **MKV**, one H.264 video stream, and paired **AAC / Opus** tracks for every source language. RTMP selects AAC; Watch Together selects Opus.
- Original resolution and FPS retained. Compatible video can be copied when subtitles are skipped; other video uses T4 NVENC.
- Optional Sinhala/English subtitle burn during the same encode. Bundled Noto Sinhala fonts and complex text shaping preserve Sinhala marks and clusters.
- High / Normal / Low quality profiles with size budgets and a Telegram upload safety cap. **Normal** is the default.
- **15-video library**, select/stream/delete menus, original captions/thumbnails, and optional document export to your own database group.
- Per-stream audio selection, Pause/Play, ±10-second seeking, private owner controls and approved group-admin controls.
- Save up to **3 streaming user accounts** and **5 streaming groups**. Select the active account or group from the owner-only inline Settings menus while idle; the bot owner remains separate.
- Add a private streaming group using its Telegram invite link (`https://t.me/+…` or `t.me/joinchat/…`); the selected streaming account joins through that link and is then checked for video-chat permission.
- Progress bars and estimated time in the notebook and bot. Preparation can run while another saved video streams.
- Experimental `/direct_video` imports without automatic re-encoding; choose RTMP or Watch Together after downloading.
- PM2 supervision, atomic encrypted state, crash-recoverable deletion, heartbeat watchdog and log rotation.

## Start here

1. Follow **[VPS installation](docs/INSTALL.md)** on Ubuntu 24.04 LTS with Python 3.12+.
2. Generate your private `.env`, configure the restricted Colab tunnel and start PM2.
3. Pair the owner in the bot's private chat. In Settings, add up to three streaming StringSessions and up to five target groups, then select the active pair.
4. Select **Connect Colab**, run the generated private script in a T4 notebook, then forward a video.
5. Upload subtitles or select Skip; after preparation, select the video from Library and start a stream.

Read [usage and permissions](docs/USAGE.md), [architecture](docs/ARCHITECTURE.md), [troubleshooting](docs/TROUBLESHOOTING.md) and [security](SECURITY.md). The optional [notebook template](Colab_GPU_Encode.ipynb) is empty; the bot generates your connection script locally.

## Requirements and practical limits

| Component | Requirement |
| --- | --- |
| VPS | Linux, SSH, FFmpeg, Python 3.12+, a regular user with sudo for initial installation |
| Native publishers | Built from included Go source; Go 1.26.4+; amd64/arm64 bootstrap supported |
| Supervisor | Node.js with PM2; systemd for optional watchdog and reboot recovery |
| Telegram | Your BotFather token, API ID/hash, and a user account able to manage video chats in your target group |
| Preparation | A manually opened compatible NVIDIA T4 notebook with NVENC support |

A small VPS can relay prepared packets; arbitrary live transcoding needs more CPU/RAM. Start with 2 GB RAM for a fresh install/build, or add sufficient swap on a 1 GB host. Encoding, transfer speed and delivered video quality depend on the source, network and Telegram clients. Re-encoding is lossy; preserving size cannot guarantee identical quality. Seeking follows keyframes and Telegram buffering, so it is not guaranteed to be frame-exact or instant.

Notebook sessions are finite: **10 jobs, 15 minutes idle, 3 hours total**. GPU resources are not guaranteed. Google restricts distributed workers on free managed Colab runtimes; use an eligible paid runtime with compute units or your own runtime where required. Review the [official Colab FAQ](https://research.google.com/colaboratory/faq.html) before choosing a runtime. This bot does not bypass runtime limits or run keep-alive tricks.

Use media you are entitled to stream. The bot starts the selected stream by replacing an existing video chat in the configured group. Use a dedicated streaming account so joining from its phone/desktop does not displace the sender.

## Development

```bash
.venv/bin/python -m pip install -r requirements-dev.txt
.venv/bin/python scripts/build_publishers.py --download-go --tests
.venv/bin/python scripts/run_tests.py
.venv/bin/python scripts/check_public_tree.py
```

The tests use generated credentials, local media fixtures and fake Telegram clients. They do not log in to a real Telegram account. Tests are intended for Linux and require FFmpeg and the compiled test harness. See [testing](docs/TESTING.md).

## License

GPL-3.0; see [LICENSE](LICENSE). Preserve the bundled dependency and font notices in [THIRD_PARTY.md](THIRD_PARTY.md). No prebuilt publisher executables are committed: build the included source for your own host.
