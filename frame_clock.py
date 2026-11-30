"""Bounded packet timestamp pipe; no decode, encode or full-video pre-scan."""
import subprocess,sys,math

def main():
    source,offset,destination=sys.argv[1:]
    with open(destination,'w',buffering=1) as output:
        process=subprocess.Popen(['ffprobe','-v','error','-read_intervals',offset+'%',
            '-select_streams','v:0','-show_packets','-show_entries','packet=pts_time,duration_time',
            '-of','csv=p=0',source],stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,text=True)
        try:
            for line in process.stdout:
                parts=line.strip().split(',')
                try:
                    pts=float(parts[0]);duration=float(parts[1]) if len(parts)>1 and parts[1]!='N/A' else 0
                except ValueError:continue
                if math.isfinite(pts) and math.isfinite(duration):output.write(f'{pts:.9f},{duration:.9f}\n')
            if process.wait():raise RuntimeError('Packet timing probe failed')
        finally:
            if process.poll() is None:process.terminate();process.wait()
if __name__=='__main__':main()
