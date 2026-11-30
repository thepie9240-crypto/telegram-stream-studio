# Install on your own VPS

Supported target: Ubuntu 24.04 LTS, Python 3.12+, amd64 or arm64, with systemd and OpenSSH. Use a regular account with sudo access. A GPU is needed in the preparation notebook, not the VPS. Keep this checkout outside any web server's public directory.

## 1. Get the source and dependencies

```bash
sudo apt-get update
sudo apt-get install -y git
git clone https://github.com/thepie9240-crypto/telegram-stream-studio.git
cd telegram-stream-studio
bash scripts/install.sh
```

The install script installs FFmpeg and Python dependencies, creates `.venv`, then builds all three native publishers. If needed it downloads Go 1.26.4 into ignored `.tools/go`, checks the SHA-256 published by go.dev, and compiles locally. Go builds are limited to two workers to reduce memory pressure. A 1 GB VPS may need swap while building; do not run several builds simultaneously.

Install an actively supported Node.js release from the [official distribution](https://nodejs.org/en/download), then PM2:

```bash
node --version
sudo npm install -g pm2
pm2 --version
```

If Node is managed under your user account, install PM2 without sudo and make sure it is in that user's PATH.

## 2. Create private credentials

Get a bot token from [BotFather](https://t.me/BotFather), and your own API ID/hash from [my.telegram.org](https://my.telegram.org). Do not reuse credentials from screenshots, issues or other deployments.

```bash
.venv/bin/python scripts/configure.py
```

The prompt creates `.env` with mode 600. It generates a new pairing secret and Fernet encryption key; it never prints your token or session. Enter your VPS public IP/DNS name and, optionally, your own database group/channel ID. Group IDs must use their signed Telegram form, typically starting with `-100` for supergroups/channels. `DATABASE_GROUP_ID=0` disables export.

`.env.example` documents each field. If you configure manually, generate `PAIRING_CODE` using `secrets.token_urlsafe(24)` and `CONFIG_KEY` using `Fernet.generate_key()`. Keep `.env` and `data/` together in a private backup. Replacing `CONFIG_KEY` makes existing encrypted settings unreadable.

## 3. Set up the restricted notebook connection

```bash
.venv/bin/python setup_colab_transfer.py
```

This creates a dedicated `colab-encode` SSH user, a locally generated transfer key, and forwarding-only SSH rules to `127.0.0.1:8768`. It validates SSH configuration before reload. Your existing VPS login is not the connection key sent to the notebook. This step requires sudo and reads the VPS Ed25519 host public key.

Allow incoming SSH on port 22 from the notebook network in both the host firewall and cloud security rules. Keep **8768 private**: never open it in a firewall or bind the bridge to a public address. The current bootstrap assumes SSH port 22. Do not run multiple installations sharing port 8768 or the same `colab-encode` account.

## 4. Start the bot and enable reboot recovery

```bash
.venv/bin/python scripts/doctor.py
pm2 start ecosystem.config.cjs --only telegram-stream-bot
pm2 save
pm2 startup
```

Run the exact sudo command printed by `pm2 startup` for your own user/home; then run `pm2 save` again. See [PM2 startup documentation](https://pm2.keymetrics.io/docs/usage/startup/). Do not start a separate root-owned PM2 daemon for this bot.

Install the optional watchdog and log rotation using paths/user detected from your checkout:

```bash
.venv/bin/python ops/install_service.py
.venv/bin/python service_guard.py --check
systemctl status telegram-stream-bot-guard.timer
```

The watchdog only manages the process named `telegram-stream-bot`. A deliberate `pm2 stop telegram-stream-bot` is respected. It does not restart other PM2 apps.

## 5. Pair your owner and connect a streaming account

Open your bot's **private chat** and send `/start ` followed by your `PAIRING_CODE` from your private `.env`. The first successful pairing fixes the control owner. No owner's ID is built into the source.

Generate a Telethon StringSession on your own computer in a private terminal:

```bash
python -m pip install Telethon==1.45.0
python create_session.py
```

The script prompts for API credentials, phone, login code and 2FA password. Codes and passwords stay in your terminal. It writes an ignored `PRIVATE_SESSION.txt`; paste its contents into **Settings → Set StringSession** in your own bot, then delete that file. Anyone with the session can access that Telegram account.

In **Settings → Set Group**, select your own group or enter its signed ID. The streaming account must belong to the group and be allowed to manage video chats. Add the bot to the group if you want live status panels there, with permission to send messages. The paired control owner and streaming user may be different accounts.

## 6. Prepare the first video

Open [Colab](https://colab.research.google.com/), select a T4 runtime, press **Connect Colab** in your bot, and run the private generated script in one cell. Wait for **CONNECTED** before forwarding a video. Add `.srt`/`.ass` subtitles or select Skip, then select the saved video under Library. The script contains temporary connection credentials: never publish a filled-in notebook.

## Optional legacy live transcoder

The current unified MKV path uses native Go publishers. Only the older live-transcoding fallback needs the separate Python call environment:

```bash
python3 -m venv .calls-venv
.calls-venv/bin/python -m pip install -r requirements-watch.txt
```

It has higher CPU/RAM requirements. Prefer notebook preparation on a small VPS. Vendor lock snapshots are retained as references to the tested deployment; install from the main requirements files for this public setup.
