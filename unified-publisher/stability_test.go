package main

import (
	"context"
	"github.com/pion/rtp"
	"io"
	"os"
	"path/filepath"
	"testing"
	"time"

	"github.com/annihilatorrrr/gotgcall/wrtc/native"
	pionmedia "github.com/pion/webrtc/v4/pkg/media"
)

type slowVideoSocket struct{}

func (s slowVideoSocket) WriteRTP(h *rtp.Header, p []byte) (int, error) {
	time.Sleep(250 * time.Millisecond)
	return len(p), nil
}
func TestAudioDeadlinesSurviveBlockedVideoSocket(t *testing.T) {
	t.Setenv("DIRECT_CODEC", "h264")
	audio := (&timedInput{reader: &delayedFrames{count: 120, duration: 20 * time.Millisecond, data: []byte{0xf8, 0xff, 0xfe}}}).start(32)
	video := (&timedInput{reader: &delayedFrames{count: 6, duration: 200 * time.Millisecond, data: []byte{0, 0, 0, 1, 0x65, 1}}}).start(3)
	peer := fakePeer{native.NewTrack(native.KindAudio, 123), native.NewTrack(native.KindVideo, 456)}
	sink := &clockSink{}
	peer.a.AttachWriteStream(sink)
	peer.v.AttachWriteStream(slowVideoSocket{})
	if err := playInputs(command{}, peer, peer, make(chan command), make(chan os.Signal), make(chan struct{}), audio, video); err != nil {
		t.Fatal(err)
	}
	if len(sink.arrival) < 40 {
		t.Fatal("audio starved behind video socket")
	}
	for i := 1; i < len(sink.arrival); i++ {
		if gap := sink.arrival[i].Sub(sink.arrival[i-1]); gap > 150*time.Millisecond {
			t.Fatalf("video socket blocked audio for %s", gap)
		}
	}
}

type delayedFrames struct {
	count, index    int
	delay, duration time.Duration
	data            []byte
}

func (r *delayedFrames) Next(ctx context.Context) (pionmedia.Sample, error) {
	if r.index >= r.count {
		return pionmedia.Sample{}, io.EOF
	}
	time.Sleep(r.delay)
	r.index++
	return pionmedia.Sample{Data: r.data, Duration: r.duration}, nil
}
func (r *delayedFrames) Close() error { return nil }
func TestAudioDeadlinesSurviveBlockedVideoRead(t *testing.T) {
	t.Setenv("DIRECT_CODEC", "h264")
	audio := (&timedInput{reader: &delayedFrames{count: 120, duration: 20 * time.Millisecond, data: []byte{0xf8, 0xff, 0xfe}}}).start(32)
	video := (&timedInput{reader: &delayedFrames{count: 6, delay: 250 * time.Millisecond, duration: 200 * time.Millisecond, data: []byte{0, 0, 0, 1, 0x65, 1}}}).start(3)
	peer := fakePeer{native.NewTrack(native.KindAudio, 123), native.NewTrack(native.KindVideo, 456)}
	sink := &clockSink{}
	peer.a.AttachWriteStream(sink)
	if err := playInputs(command{}, peer, peer, make(chan command), make(chan os.Signal), make(chan struct{}), audio, video); err != nil {
		t.Fatal(err)
	}
	if len(sink.arrival) < 40 {
		t.Fatal("audio starved behind video reader")
	}
	for i := 1; i < len(sink.arrival); i++ {
		if gap := sink.arrival[i].Sub(sink.arrival[i-1]); gap > 150*time.Millisecond {
			t.Fatalf("video blocked audio for %s", gap)
		}
		if ticks := sink.stamps[i] - sink.stamps[i-1]; ticks != 960 {
			t.Fatalf("continuous Opus clock changed by %d ticks", ticks)
		}
	}
}
func TestOpusClockRemovesContainerJitterKeepsRealGap(t *testing.T) {
	file := filepath.Join(t.TempDir(), "clock.csv")
	if err := os.WriteFile(file, []byte("0.001,0.019\n0.020,0.021\n0.042,0.019\n0.061,0.019\n0.081,0.020\n0.241,0.020\n"), 0600); err != nil {
		t.Fatal(err)
	}
	f, err := os.Open(file)
	if err != nil {
		t.Fatal(err)
	}
	clock := withOpusClock(&delayedFrames{count: 6, duration: 20 * time.Millisecond, data: []byte{0xf8, 0xff, 0xfe}}, f)
	defer clock.Close()
	for index, want := range []time.Duration{1, 21, 41, 61, 81, 241} {
		sample, err := clock.Next(context.Background())
		if err != nil {
			t.Fatal(err)
		}
		if pts := clock.(interface{ Timestamp() time.Duration }).Timestamp(); pts != want*time.Millisecond {
			t.Fatalf("packet %d PTS %s", index, pts)
		}
		if sample.Duration != 20*time.Millisecond {
			t.Fatal("container rounding replaced exact Opus duration")
		}
	}
}
