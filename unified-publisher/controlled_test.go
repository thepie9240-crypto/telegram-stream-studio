package main

import (
	"encoding/json"
	"github.com/annihilatorrrr/gotgcall/wrtc/native"
	"os"
	"os/exec"
	"path/filepath"
	"testing"
	"time"
)

func TestPipeHarness(t *testing.T) {
	if os.Getenv("WATCH_PIPE_TEST") != "1" {
		t.Skip("local pipe integration only")
	}
	commands := make(chan command)
	inputEnd := make(chan struct{})
	go func() {
		defer close(inputEnd)
		d := json.NewDecoder(os.Stdin)
		for {
			var c command
			if d.Decode(&c) != nil {
				return
			}
			commands <- c
		}
	}()
	emit("ready", nil)
	initial := <-commands
	peer := fakePeer{native.NewTrack(native.KindAudio, 1111), native.NewTrack(native.KindVideo, 2222)}
	if e := controlledPlayback(initial, peer, peer, commands, make(chan os.Signal), inputEnd); e != nil {
		t.Fatal(e)
	}
}

type fakePeer struct{ a, v *native.Track }

func (p fakePeer) AudioTrack() *native.Track { return p.a }
func (p fakePeer) VideoTrack() *native.Track { return p.v }
func TestPauseSeekResumeAndAudioAreAcknowledged(t *testing.T) {
	t.Setenv("DIRECT_CODEC", "h264")
	dir := t.TempDir()
	v := filepath.Join(dir, "v.h264")
	a := filepath.Join(dir, "a.ogg")
	out, e := exec.Command("ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=s=128x96:r=30:d=20", "-f", "lavfi", "-i", "sine=duration=20", "-map", "0:v", "-an", "-c:v", "libx264", "-preset", "ultrafast", "-threads", "1", "-g", "60", "-bsf:v", "h264_metadata=aud=insert", "-f", "h264", v, "-map", "1:a", "-vn", "-c:a", "libopus", "-frame_duration", "20", "-page_duration", "20000", a).CombinedOutput()
	if e != nil {
		t.Fatalf("fixture: %v %s", e, out)
	}
	original := os.Stdout
	r, w, _ := os.Pipe()
	os.Stdout = w
	defer func() { os.Stdout = original; w.Close(); r.Close() }()
	events := make(chan map[string]any, 128)
	go func() {
		decoder := json.NewDecoder(r)
		for {
			var m map[string]any
			if decoder.Decode(&m) != nil {
				return
			}
			events <- m
		}
	}()
	commands := make(chan command)
	done := make(chan error, 1)
	peer := fakePeer{native.NewTrack(native.KindAudio, 1111), native.NewTrack(native.KindVideo, 2222)}
	go func() {
		done <- controlledPlayback(command{Audio: a, Video: v, Track: 1, Offset: 2, StartAt: 2.5}, peer, peer, commands, make(chan os.Signal), make(chan struct{}))
	}()
	wait := func(event string, id int) map[string]any {
		timeout := time.After(3 * time.Second)
		for {
			select {
			case m := <-events:
				if m["event"] == event && (id == 0 || m["id"] == float64(id)) {
					return m
				}
			case <-timeout:
				t.Fatalf("missing %s ack %d", event, id)
				return nil
			}
		}
	}
	first := wait("live", 0)
	if first["track"] != float64(1) {
		t.Fatal("initial English track changed without input")
	}
	if first["position"] != float64(2.5) || first["audio_position"].(float64) < 2.5 {
		t.Fatal("resume lost its saved bookmark")
	}
	time.Sleep(150 * time.Millisecond)
	commands <- command{Type: "pause", Paused: true, ID: 1}
	paused := wait("control_ack", 1)
	position := paused["position"].(float64)
	time.Sleep(500 * time.Millisecond)
	live := wait("live", 0)
	for live["paused"] != true {
		live = wait("live", 0)
	}
	if delta := live["position"].(float64) - position; delta > .05 {
		t.Fatalf("paused clock moved %f", delta)
	}
	commands <- command{Type: "seek", ID: 2, Audio: a, Video: v, Offset: 0, Track: 1}
	seek := wait("control_ack", 2)
	if seek["position"] != float64(0) || seek["paused"] != true {
		t.Fatal("seek lost pause state or was clamped to resume bookmark")
	}
	commands <- command{Type: "pause", ID: 3, Paused: false}
	wait("control_ack", 3)
	commands <- command{Type: "audio", ID: 4, Audio: a, Offset: 0, Track: 0}
	change := wait("audio_changed", 4)
	if change["track"] != float64(0) {
		t.Fatal("wrong audio")
	}
	commands <- command{Type: "stop"}
	select {
	case e := <-done:
		if e != nil {
			t.Fatal(e)
		}
	case <-time.After(time.Second):
		t.Fatal("stop blocked")
	}
}
