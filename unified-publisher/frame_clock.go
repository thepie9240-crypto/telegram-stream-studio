package main

import (
	"bufio"
	"context"
	"fmt"
	"github.com/annihilatorrrr/gotgcall/media"
	pionmedia "github.com/pion/webrtc/v4/pkg/media"
	"io"
	"os"
	"strconv"
	"strings"
	"time"
)

type packetClockReader struct {
	base     media.FrameReader
	file     *os.File
	scan     *bufio.Scanner
	timebase float64
	stamp    time.Duration
	previous float64
	ready    bool
	opus     bool
	expected time.Duration
}

func withPacketClock(base media.FrameReader, path string) (media.FrameReader, error) {
	if path == "" {
		return base, nil
	}
	f, e := os.Open(path)
	if e != nil {
		return nil, e
	}
	return withClockFile(base, f), nil
}
func withClockFile(base media.FrameReader, file *os.File) media.FrameReader {
	if file == nil {
		return base
	}
	return &packetClockReader{base: base, file: file, scan: bufio.NewScanner(file)}
}
func withOpusClock(base media.FrameReader, file *os.File) media.FrameReader {
	r := withClockFile(base, file)
	if clock, ok := r.(*packetClockReader); ok {
		clock.opus = true
	}
	return r
}
func (r *packetClockReader) Close() error             { r.file.Close(); return r.base.Close() }
func (r *packetClockReader) Timestamp() time.Duration { return r.stamp }
func (r *packetClockReader) read() (float64, float64, error) {
	for r.scan.Scan() {
		line := strings.TrimSpace(r.scan.Text())
		if strings.HasPrefix(line, "#tb ") {
			parts := strings.SplitN(line, ":", 2)
			if len(parts) != 2 {
				return 0, 0, fmt.Errorf("invalid timebase")
			}
			fraction := strings.Split(strings.TrimSpace(parts[1]), "/")
			if len(fraction) != 2 {
				return 0, 0, fmt.Errorf("invalid timebase")
			}
			n, e := strconv.ParseFloat(fraction[0], 64)
			d, e2 := strconv.ParseFloat(fraction[1], 64)
			if e != nil || e2 != nil || n <= 0 || d <= 0 {
				return 0, 0, fmt.Errorf("invalid timebase")
			}
			r.timebase = n / d
			continue
		}
		if line == "" || strings.HasPrefix(line, "#") {
			continue
		}
		fields := strings.Split(line, ",")
		p, d, scale := 0, 1, 1.0 // Legacy pts_time,duration_time fixtures.
		if r.timebase > 0 {
			p, d, scale = 2, 3, r.timebase
		}
		if len(fields) <= d {
			return 0, 0, fmt.Errorf("missing packet timestamp")
		}
		pts, e := strconv.ParseFloat(strings.TrimSpace(fields[p]), 64)
		duration, e2 := strconv.ParseFloat(strings.TrimSpace(fields[d]), 64)
		if e != nil || e2 != nil {
			return 0, 0, fmt.Errorf("invalid packet timestamp")
		}
		return pts * scale, duration * scale, nil
	}
	if err := r.scan.Err(); err != nil {
		return 0, 0, err
	}
	return 0, 0, io.ErrUnexpectedEOF
}
func (r *packetClockReader) Next(ctx context.Context) (pionmedia.Sample, error) {
	sample, e := r.base.Next(ctx)
	if e != nil {
		return sample, e
	}
	pts, duration, e := r.read()
	if e != nil {
		return sample, fmt.Errorf("packet clock: %w", e)
	}
	if r.ready && pts < r.previous {
		return sample, fmt.Errorf("non-monotonic packet timestamps")
	}
	r.stamp = time.Duration(pts * float64(time.Second))
	if r.opus {
		// Matroska rounds timestamps to milliseconds. Keep contiguous Opus
		// packets on their exact TOC sample clock (not 960 +/- 48 ticks).
		// Real gaps and the initial per-language offset remain authoritative.
		delta := r.stamp - r.expected
		if r.ready && delta >= -2*time.Millisecond && delta <= 2*time.Millisecond {
			r.stamp = r.expected
		}
		r.expected = r.stamp + sample.Duration
	} else if duration > 0 {
		sample.Duration = time.Duration(duration * float64(time.Second))
	}
	r.previous, r.ready = pts, true
	// Preserve PTS offsets and gaps; never add rounded durations to find PTS.
	return sample, nil
}
