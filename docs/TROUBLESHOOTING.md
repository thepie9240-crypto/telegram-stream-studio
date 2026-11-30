# Troubleshooting and maintenance

Run `.venv/bin/python scripts/doctor.py` first. It reports configuration presence and installed tools without printing credentials.

| Symptom | Check |
| --- | --- |
| Bot does not start | `pm2 logs telegram-stream-bot --lines 30`; valid API ID, token and Fernet key; run as the same Linux user that owns the checkout |
| Cannot pair | Private chat only; use the exact generated `PAIRING_CODE`; an existing owner remains fixed |
| Colab cannot connect | SSH port 22 reachable, `setup_colab_transfer.py` completed, `COLAB_VPS_HOST` is your VPS address, current script not expired/used |
| Package setup stalls | Network/package mirrors; run a fresh notebook after resolving connectivity; bundled Sinhala fonts avoid apt font downloads |
| GPU check fails | Select a compatible NVIDIA runtime, verify `nvidia-smi` and FFmpeg NVENC; T4 availability is not guaranteed |
| Watch has no video | Build all publishers; prepare the current unified MKV; account/group permissions; Telegram client connection and network |
| Direct import refused | The source codec/profile/bit depth/audio is not compatible with that mode; use preparation instead |
| Audio change/seek takes time | Telegram buffer and nearest keyframe; do not repeatedly press controls; retain current prepared audio pairs |
| Same account displaced stream | Leave the call on that streaming account's phone/PC, then Play within the recovery window |
| Library full | Delete an unused entry; current limit is 15, including direct imports |
| Export silent | `/vps_telegram` is owner-only, only in `DATABASE_GROUP_ID`; restart after editing `.env`; check bot posting permission |

## Health and logs

```bash
pm2 status telegram-stream-bot
.venv/bin/python service_guard.py --check
cat data/health.json
systemctl status telegram-stream-bot-guard.timer
journalctl -u telegram-stream-bot-guard.service -n 20
```

Health snapshots update every 10 seconds. Match `pid` to the current PM2 PID and check `updated_at`; an old file is not current state. A historical `Watch recovery paused` log line does not prove an active paused stream. Logs rotate daily or at a scheduled logrotate check after exceeding 5 MB; seven rotations are retained.

The guard respects an intentional PM2 stop. For manual upgrades, use `touch data/maintenance.flag` to suppress guard recovery for up to 15 minutes. Stop or finish your own active jobs before upgrading. Then update source, reinstall changed dependencies, rebuild publishers, restart only this bot, and remove the maintenance flag.

```bash
touch data/maintenance.flag
pm2 stop telegram-stream-bot
# Back up .env + data privately; update source/dependencies/builds as needed.
pm2 startOrRestart ecosystem.config.cjs --only telegram-stream-bot
pm2 save
rm -f data/maintenance.flag
```

Never run `pm2 kill` or restart every PM2 application just to maintain this bot. Backups must include the matching encryption key and encrypted state, and must never be attached to a public issue. Do not delete `data/` to fix an error; it contains ownership, sessions and your media library.
