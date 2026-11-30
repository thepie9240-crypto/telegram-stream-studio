package main

import (
	"bytes"
	"fmt"
	"math"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/annihilatorrrr/gotgcall/wrtc/native"
	"github.com/pion/rtcp"
	"github.com/pion/rtp"
	"github.com/pion/srtp/v3"
	pionmedia "github.com/pion/webrtc/v4/pkg/media"
)

type clockSink struct {
	mu      sync.Mutex
	stamps  []uint32
	arrival []time.Time
	reports []*rtcp.SenderReport
	cname   string
	tx, rx  *srtp.Context
}

func (s *clockSink) WriteRTP(h *rtp.Header, payload []byte) (int, error) {
	if !h.Padding && len(payload) > 0 {
		s.mu.Lock()
		s.stamps = append(s.stamps, h.Timestamp)
		s.arrival = append(s.arrival, time.Now())
		s.mu.Unlock()
	}
	return len(payload), nil
}
func (s *clockSink) WriteRTCP(packets []rtcp.Packet) error {
	// Exercise the actual wire representation, not just the report fields.
	raw, err := rtcp.Marshal(packets)
	if err != nil {
		return err
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.tx == nil {
		// Test-only keys; exercise authenticated compound SRTCP as on the wire.
		s.tx, err = srtp.CreateContext([]byte("0123456789abcdef"), []byte("0123456789abcd"), srtp.ProtectionProfileAes128CmHmacSha1_80)
		if err != nil {
			return err
		}
		s.rx, err = srtp.CreateContext([]byte("0123456789abcdef"), []byte("0123456789abcd"), srtp.ProtectionProfileAes128CmHmacSha1_80)
		if err != nil {
			return err
		}
	}
	wire, err := s.tx.EncryptRTCP(nil, raw, nil)
	if err != nil {
		return err
	}
	plain, err := s.rx.DecryptRTCP(nil, wire, nil)
	if err != nil {
		return err
	}
	if !bytes.Equal(plain, raw) {
		return fmt.Errorf("SRTCP round trip changed timing report")
	}
	decoded, err := rtcp.Unmarshal(plain)
	if err != nil {
		return err
	}
	for _, p := range decoded {
		switch p := p.(type) {
		case *rtcp.SenderReport:
			s.reports = append(s.reports, p)
		case *rtcp.SourceDescription:
			for _, c := range p.Chunks {
				for _, i := range c.Items {
					if i.Type == rtcp.SDESCNAME {
						s.cname = i.Text
					}
				}
			}
		}
	}
	return nil
}
func ntpTime(ntp uint64) float64 {
	return float64(ntp>>32) - 2208988800 + float64(uint32(ntp))/4294967296
}
func TestCommonRTPClockPreservesOffsetsGapsAndLongTimestamps(t *testing.T) {
	t.Setenv("DIRECT_CODEC", "h264")
	origin := time.Now().Add(-time.Second)
	a, v := native.NewTrack(native.KindAudio, 123), native.NewTrack(native.KindVideo, 456)
	as, vs := &clockSink{}, &clockSink{}
	a.AttachWriteStream(as)
	v.AttachWriteStream(vs)
	a.SetMediaClock(origin, "same-presentation")
	v.SetMediaClock(origin, "same-presentation")
	points := []time.Duration{-7 * time.Millisecond, 13 * time.Millisecond, 370 * time.Millisecond, 1001 * time.Millisecond, 10*time.Second + 123*time.Millisecond, 3600*time.Second + time.Millisecond}
	for _, p := range points {
		if err := a.WriteSampleAt(pionmedia.Sample{Data: []byte{0xf8, 0xff, 0xfe}, Duration: 20 * time.Millisecond}, p); err != nil {
			t.Fatal(err)
		}
		if err := v.WriteSampleAt(pionmedia.Sample{Data: []byte{0, 0, 0, 1, 0x65, 1}, Duration: time.Second / 24}, p); err != nil {
			t.Fatal(err)
		}
	}
	reportAt := origin.Add(3601 * time.Second)
	if err := a.SendClockReport(reportAt); err != nil {
		t.Fatal(err)
	}
	if err := v.SendClockReport(reportAt); err != nil {
		t.Fatal(err)
	}
	for index, p := range points {
		var times []float64
		for i, s := range []*clockSink{as, vs} {
			rate := 48000.0
			if i == 1 {
				rate = 90000
			}
			r := s.reports[len(s.reports)-1]
			actual := ntpTime(r.NTPTime) + float64(int32(s.stamps[index]-r.RTPTime))/rate
			expected := float64(origin.UnixNano())/1e9 + p.Seconds()
			tolerance := .000025
			if i == 0 {
				tolerance = .0013
			}
			if math.Abs(actual-expected) > tolerance {
				t.Fatalf("source PTS lost: stream %d PTS %s error %.6fs", i, p, actual-expected)
			}
			times = append(times, actual)
		}
		if math.Abs(times[0]-times[1]) > .0013 {
			t.Fatal("different audio/video presentation clocks")
		}
	}
	if as.cname != vs.cname || as.cname == "" {
		t.Fatal("missing common RTCP CNAME")
	}
}

func TestRealTeePacketsKeepOffsetsAfterSeekAndTrackSwitch(t *testing.T) {
	t.Setenv("DIRECT_CODEC", "h264")
	t.Setenv("DIRECT_FPS", "24")
	dir := t.TempDir()
	source := filepath.Join(dir, "multi.mkv")
	fixture := []string{"-v", "error", "-f", "lavfi", "-i", "color=s=128x96:r=24:d=6", "-f", "lavfi", "-i", "sine=frequency=440:duration=5.63", "-f", "lavfi", "-i", "sine=frequency=880:duration=6",
		"-filter_complex", "[1:a]asetpts=PTS+0.37/TB[delayed]", "-map", "0:v", "-map", "[delayed]", "-map", "2:a", "-c:v", "libx264", "-preset", "ultrafast", "-threads", "1", "-bf", "0", "-g", "48", "-c:a", "libopus", "-frame_duration:a:0", "10", "-frame_duration:a:1", "60", source}
	if out, err := exec.Command("ffmpeg", fixture...).CombinedOutput(); err != nil {
		t.Fatalf("fixture: %v %s", err, out)
	}
	extract := func(index int, offset float64) command {
		prefix := filepath.Join(dir, fmt.Sprintf("%d-%.2f", index, offset))
		c := command{Audio: prefix + ".ogg", AudioTiming: prefix + "-a.crc", Video: prefix + ".h264", Timing: prefix + "-v.crc", Offset: offset, Track: index - 1}
		args := []string{"-v", "error", "-copyts", "-ss", fmt.Sprint(offset), "-i", source, "-map", fmt.Sprintf("0:%d", index), "-vn", "-c:a", "copy", "-f", "tee", "[f=ogg:page_duration=20000]" + c.Audio + "|[f=framecrc]" + c.AudioTiming,
			"-map", "0:v:0", "-an", "-c:v", "copy", "-bsf:v", "h264_mp4toannexb,h264_metadata=aud=insert", "-f", "tee", "[f=h264]" + c.Video + "|[f=framecrc]" + c.Timing}
		if out, err := exec.Command("ffmpeg", args...).CombinedOutput(); err != nil {
			t.Fatalf("tee: %v %s", err, out)
		}
		return c
	}
	initial, alternate := extract(1, 2), extract(2, 2)
	// Source audio intentionally starts 370ms later and the packet durations
	// differ (10 vs 60ms). A seek must not reset either stream's PTS to -ss.
	r, err := openAudio(initial)
	if err != nil {
		t.Fatal(err)
	}
	if err = r.load(); err != nil {
		t.Fatal(err)
	}
	if r.pts < 300*time.Millisecond || r.pts > 500*time.Millisecond {
		t.Fatalf("seek discarded source PTS: %s", r.pts)
	}
	if err = r.skipBefore(2500 * time.Millisecond); err != nil {
		t.Fatal(err)
	}
	if r.pts > 2500*time.Millisecond || r.pts+r.next.Duration <= 2500*time.Millisecond {
		t.Fatalf("wrong packet selected: %s", r.pts)
	}
	r.close()
	peer := fakePeer{native.NewTrack(native.KindAudio, 123), native.NewTrack(native.KindVideo, 456)}
	as, vs := &clockSink{}, &clockSink{}
	peer.a.AttachWriteStream(as)
	peer.v.AttachWriteStream(vs)
	commands := make(chan command)
	done := make(chan error, 1)
	initial.StartAt = 2.5
	go func() {
		done <- controlledPlayback(initial, peer, peer, commands, make(chan os.Signal), make(chan struct{}))
	}()
	time.Sleep(450 * time.Millisecond)
	alternate.Type = "audio"
	commands <- alternate
	time.Sleep(400 * time.Millisecond)
	commands <- command{Type: "pause", Paused: true}
	time.Sleep(250 * time.Millisecond)
	commands <- command{Type: "pause", Paused: false}
	time.Sleep(400 * time.Millisecond)
	commands <- command{Type: "stop"}
	if err = <-done; err != nil {
		t.Fatal(err)
	}
	for i, s := range []*clockSink{as, vs} {
		if len(s.stamps) < 10 || len(s.reports) == 0 {
			t.Fatal("missing actual RTP/RTCP output")
		}
		rate := 48000.0
		if i == 1 {
			rate = 90000
		}
		for j := 1; j < len(s.stamps); j++ {
			delta := float64(int32(s.stamps[j]-s.stamps[j-1])) / rate
			if delta < 0 || delta > .4 {
				t.Fatalf("track %d jumped by %.4fs after switch/pause", i, delta)
			}
		}
		// RTP progression must follow elapsed wall time, including the pause.
		// Ignore the initial preceding-keyframe dependency burst on resume.
		first := 0
		for first < len(s.stamps)-1 && s.arrival[first].Sub(s.arrival[0]) < 200*time.Millisecond {
			first++
		}
		last := len(s.stamps) - 1
		drift := float64(int32(s.stamps[last]-s.stamps[first]))/rate - s.arrival[last].Sub(s.arrival[first]).Seconds()
		if math.Abs(drift) > .09 {
			t.Fatalf("stream %d packet clock drift %.4fs", i, drift)
		}
	}
}

func TestDelayedShortAudioStaysOnVideoTimeline(t *testing.T) {
	t.Setenv("DIRECT_CODEC", "h264")
	t.Setenv("DIRECT_FPS", "24")
	dir := t.TempDir()
	source := filepath.Join(dir, "delayed.mkv")
	args := []string{"-v", "error", "-f", "lavfi", "-i", "color=s=128x96:r=24:d=2", "-f", "lavfi", "-i", "sine=duration=0.2",
		"-filter_complex", "[1:a]asetpts=PTS+0.5/TB[a]", "-map", "0:v", "-map", "[a]", "-c:v", "libx264", "-preset", "ultrafast", "-bf", "0", "-threads", "1", "-c:a", "libopus", source}
	if out, err := exec.Command("ffmpeg", args...).CombinedOutput(); err != nil {
		t.Fatalf("fixture: %v %s", err, out)
	}
	c := command{Audio: filepath.Join(dir, "a.ogg"), AudioTiming: filepath.Join(dir, "a.crc"), Video: filepath.Join(dir, "v.h264"), Timing: filepath.Join(dir, "v.crc")}
	args = []string{"-v", "error", "-copyts", "-i", source, "-map", "0:a", "-vn", "-c:a", "copy", "-f", "tee", "[f=ogg:page_duration=20000]" + c.Audio + "|[f=framecrc]" + c.AudioTiming,
		"-map", "0:v", "-an", "-c:v", "copy", "-bsf:v", "h264_mp4toannexb,h264_metadata=aud=insert", "-f", "tee", "[f=h264]" + c.Video + "|[f=framecrc]" + c.Timing}
	if out, err := exec.Command("ffmpeg", args...).CombinedOutput(); err != nil {
		t.Fatalf("extract: %v %s", err, out)
	}
	peer := fakePeer{native.NewTrack(native.KindAudio, 123), native.NewTrack(native.KindVideo, 456)}
	as, vs := &clockSink{}, &clockSink{}
	peer.a.AttachWriteStream(as)
	peer.v.AttachWriteStream(vs)
	began := time.Now()
	if err := controlledPlayback(c, peer, peer, make(chan command), make(chan os.Signal), make(chan struct{})); err != nil {
		t.Fatal(err)
	}
	if elapsed := time.Since(began).Seconds(); elapsed < 1.9 || elapsed > 2.7 {
		t.Fatalf("short audio ended or stalled video: %.3fs", elapsed)
	}
	project := func(s *clockSink, rate float64) float64 {
		r := s.reports[0]
		return ntpTime(r.NTPTime) + float64(int32(s.stamps[0]-r.RTPTime))/rate
	}
	if delta := project(as, 48000) - project(vs, 90000); math.Abs(delta-.494) > .002 {
		t.Fatalf("original audio offset lost: %.6fs", delta)
	}
	// An audio packet beginning AFTER the final video frame must not be
	// emitted early when the scheduler's next timer denotes video EOF.
	clock, err := os.ReadFile(c.AudioTiming)
	if err != nil {
		t.Fatal(err)
	}
	lines := strings.Split(string(clock), "\n")
	for index, line := range lines {
		if line == "" || strings.HasPrefix(line, "#") {
			continue
		}
		fields := strings.Split(line, ",")
		for _, column := range []int{1, 2} {
			value, e := strconv.ParseInt(strings.TrimSpace(fields[column]), 10, 64)
			if e != nil {
				t.Fatal(e)
			}
			fields[column] = fmt.Sprint(value + 96000)
		}
		lines[index] = strings.Join(fields, ",")
	}
	if err = os.WriteFile(c.AudioTiming, []byte(strings.Join(lines, "\n")), 0600); err != nil {
		t.Fatal(err)
	}
	peer = fakePeer{native.NewTrack(native.KindAudio, 123), native.NewTrack(native.KindVideo, 456)}
	late := &clockSink{}
	peer.a.AttachWriteStream(late)
	if err = controlledPlayback(c, peer, peer, make(chan command), make(chan os.Signal), make(chan struct{})); err != nil {
		t.Fatal(err)
	}
	if len(late.stamps) != 0 {
		t.Fatal("audio beyond video EOF sent early")
	}
}
