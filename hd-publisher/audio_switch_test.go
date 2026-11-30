package main

import (
	"bytes"
	"context"
	"github.com/annihilatorrrr/gotgcall/media"
	pm "github.com/pion/webrtc/v4/pkg/media"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"sync/atomic"
	"testing"
	"time"
)

type fakeAudio struct{ n, limit int }

func (f *fakeAudio) Next(ctx context.Context) (pm.Sample, error) {
	if f.n >= f.limit {
		return pm.Sample{}, io.EOF
	}
	v := byte(f.n)
	f.n++
	return pm.Sample{Data: []byte{v}, Duration: 20 * time.Millisecond}, nil
}
func (f *fakeAudio) Close() error { return nil }

type audioRecorder struct {
	samples [][]byte
	hook    func(int)
}

func (w *audioRecorder) WriteSample(s pm.Sample) error {
	w.samples = append(w.samples, append([]byte(nil), s.Data...))
	if w.hook != nil {
		w.hook(len(w.samples))
	}
	return nil
}

func TestFailedSwitchKeepsPendingSample(t *testing.T) {
	req := make(chan audioRequest, 1)
	var pos atomic.Int64
	go func() {
		time.Sleep(10 * time.Millisecond)
		req <- audioRequest{path: "/nonexistent/audio.ogg", track: 1}
	}()
	writer := &audioRecorder{}
	err := switchingAudio(context.Background(), &fakeAudio{limit: 3}, writer, time.Now(), &pos, req)
	if err != nil || len(writer.samples) != 3 || !bytes.Equal(writer.samples[1], []byte{1}) || pos.Load() != int64(60*time.Millisecond) {
		t.Fatalf("samples lost on failure: %v %#v %d", err, writer.samples, pos.Load())
	}
}

func TestSwitchSeeksAudioWithoutResettingClock(t *testing.T) {
	path := filepath.Join(t.TempDir(), "audio.ogg")
	command := exec.Command("ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=880:duration=1", "-c:a", "libopus", "-frame_duration", "20", "-page_duration", "20000", "-ac", "2", "-ar", "48000", path)
	if out, err := command.CombinedOutput(); err != nil {
		t.Fatalf("fixture: %v %s", err, out)
	}
	file, _ := os.Open(path)
	reader, err := media.NewOpusFrameReader(file)
	if err != nil {
		t.Fatal(err)
	}
	defer reader.Close()
	var expected pm.Sample
	for i := 0; i <= 10; i++ {
		expected, err = reader.Next(context.Background())
		if err != nil {
			t.Fatal(err)
		}
	}
	expected.Data = append([]byte(nil), expected.Data...)
	req := make(chan audioRequest, 1)
	var pos atomic.Int64
	writer := &audioRecorder{hook: func(n int) {
		if n == 10 {
			req <- audioRequest{path: path, track: 1}
		}
	}}
	start := time.Now()
	err = switchingAudio(context.Background(), &fakeAudio{limit: 50}, writer, start, &pos, req)
	if err != nil {
		t.Fatal(err)
	}
	if !bytes.Equal(writer.samples[10], expected.Data) {
		t.Fatal("new track was not sought to the existing media position")
	}
	if pos.Load() < int64(time.Second) || time.Since(start) < 900*time.Millisecond {
		t.Fatal("audio clock was reset or played without pacing")
	}
}
