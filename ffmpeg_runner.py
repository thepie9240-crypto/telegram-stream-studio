"""Ensure FFmpeg exits even if the bot is killed by the OS / PM2."""
import ctypes
import os
import signal
import sys

parent = os.getppid()
libc = ctypes.CDLL(None, use_errno=True)
if libc.prctl(1, signal.SIGKILL, 0, 0, 0) != 0:  # Also kills a SIGSTOP-paused child.
    raise OSError(ctypes.get_errno(), 'Could not set parent death signal')
if os.getppid() != parent or parent == 1:
    sys.exit(1)
os.execvp(sys.argv[1], sys.argv[1:])
