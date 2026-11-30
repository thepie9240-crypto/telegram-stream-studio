"""Measured per-stage remaining time, shared by notebook and bot."""
import math

def remaining(current,total,elapsed,*,speed=None):
    try:
        current,total,elapsed=float(current),float(total),float(elapsed)
        if not all(math.isfinite(x) for x in (current,total,elapsed)) or total<=0:return None
        if current>=total:return 0.
        try:rate=float(str(speed).rstrip('x'))
        except (TypeError,ValueError):rate=current/elapsed if elapsed>0 else 0
        if not math.isfinite(rate) or rate<=0:return None
        return max(0,(total-current)/rate)
    except (TypeError,ValueError):return None

def clock(seconds):
    if seconds is None:return 'Estimating…'
    seconds=max(0,int(math.ceil(seconds)))
    return f'{seconds//3600:02}:{seconds//60%60:02}:{seconds%60:02}'
