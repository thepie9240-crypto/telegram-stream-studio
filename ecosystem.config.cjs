module.exports = {
  apps: [{
    name: 'telegram-stream-bot',
    cwd: __dirname,
    script: 'bot.py',
    interpreter: './.venv/bin/python',
    instances: 1,
    autorestart: true,
    restart_delay: 5000,
    exp_backoff_restart_delay: 1000,
    kill_timeout: 45000,
    max_memory_restart: '180M',
    time: true,
    env: { PYTHONUNBUFFERED: '1' },
    out_file: './logs/out.log',
    error_file: './logs/error.log',
    merge_logs: true,
  }]
};
