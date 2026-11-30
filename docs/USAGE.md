# Usage and controls

## Prepare and store

1. Owner opens **Connect Colab** in the bot's private chat and manually runs the generated script in a compatible T4 notebook.
2. Once connected, forward a Telegram video/document to the bot.
3. The notebook downloads directly from Telegram; the original does not travel through the VPS.
4. Send optional UTF-8/UTF-16 `.srt`/`.ass` subtitles (up to 5 MB) or press Skip within the displayed timeout.
5. The notebook prepares a single MKV and uploads it to the VPS. Library holds up to 15 videos; delete entries manually when finished.

All source languages are preserved as AAC/Opus pairs. The H.264 video is encoded once on the GPU; subtitle shaping/rendering and audio processing use CPU where needed. Compatible video with skipped subtitles may be copied. Audio may still need preparation when video is copied.

**Quality profiles**: Low targets roughly the original size, Normal targets about 135% with a 150% ceiling, High targets about 180% with a 200% ceiling. A 1,990,000,000-byte safety cap takes priority. Duration, number of languages, audio bitrate floors and codec complexity may make a budget impossible; the bot reports this rather than silently discarding tracks. Quality cannot be guaranteed identical after lossy encoding.

Re-encode mode can be changed between jobs. It does not rewrite existing library files or modify an active encode. The notebook remains ready for the next video until its finite session limits expire.

## Stream a saved video

Select **Library → video → Stream** and your desired mode. RTMP is a broadcast; Watch Together shares video and movie sound in a normal group call where members can talk. The selected stream replaces an existing group video chat. Keep the streaming account off the same call on its PC/mobile to avoid displacing the publisher.

Live panels provide Audio Track, Pause/Play, ±10 seconds, Stop and Refresh. Each stream has its own audio selection. RTMP may buffer changes; seeking starts near a keyframe. A displaced Watch Together publisher pauses at its retained position; after leaving the same streaming account's PC/mobile call, an authorized admin can resume. Paused recovery expires after 30 minutes. An ordinary member joining is not a pause trigger.

Owner controls are private. Add selected current group admins with `/admins` or `/add_admin` in the bot's private chat. Group chat messages and commands remain silent except authorized `/status`, which republishes the live panel. A listed controller must still be a current admin of the selected group.

## Direct import

Send `/direct_video` privately, forward a video, then select RTMP or Watch Together after download. Imported files have a `[direct]` library tag. This is experimental: it copies packets, does not burn subtitles and does not automatically convert incompatible codecs. A correctly prepared unified MKV exported from this project can be imported again.

## Export documents back to Telegram

Set `DATABASE_GROUP_ID` in your private `.env`, restart the bot, and add the bot to that group/channel with posting permission. For an interactive command menu, use a group/supergroup where the paired owner can send commands.

In that configured group, the paired owner sends `/vps_telegram` and selects a library video. The bot uploads it as a document with original caption/entities and thumbnail when available, with progress and ETA. The command is ignored in other groups and private chat. Videos over the upload safety limit are retained on disk and rejected for export. Uploading a file prevents deleting the same entry until the upload ends.
