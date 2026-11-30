package main

import (
	"bufio"
	"context"
	"github.com/annihilatorrrr/gotgcall/wrtc/native"
	"github.com/pion/rtp"
	"github.com/pion/rtp/codecs"
	"github.com/pion/webrtc/v4/pkg/media/h264reader"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"testing"
	"time"
)

type decodeSink struct {
	t            *testing.T
	file         *os.File
	depacketizer codecs.H264Packet
	count        int
}

func (w *decodeSink) WriteRTP(h *rtp.Header, p []byte) (int, error) {
	if h.PayloadType != 104 {
		w.t.Fatalf("H264 incorrectly labeled as PT %d", h.PayloadType)
	}
	data, err := w.depacketizer.Unmarshal(p)
	if err != nil {
		return 0, err
	}
	w.count++
	_, err = w.file.Write(data)
	return len(p), err
}
func TestH264WireIsCorrectlyLabeledAndDecodable(t *testing.T) {
	t.Setenv("DIRECT_CODEC", "h264")
	dir := t.TempDir()
	source := filepath.Join(dir, "source.h264")
	received := filepath.Join(dir, "received.h264")
	out, err := exec.Command("ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=30:d=1", "-c:v", "libx264", "-preset", "ultrafast", "-threads", "1", "-bf", "0", "-bsf:v", "h264_metadata=aud=insert", "-f", "h264", source).CombinedOutput()
	if err != nil {
		t.Fatalf("fixture: %v %s", err, out)
	}
	input, _ := os.Open(source)
	defer input.Close()
	reader, _ := h264reader.NewReader(bufio.NewReaderSize(input, 256*1024))
	frames := &avcReader{reader: reader, duration: time.Second / 30}
	output, _ := os.Create(received)
	writer := &decodeSink{t: t, file: output}
	track := native.NewTrack(native.KindVideo, 123456)
	track.SetVideoPayloadType(104)
	track.AttachWriteStream(writer)
	count := 0
	for {
		sample, e := frames.Next(context.Background())
		if e == io.EOF {
			break
		}
		if e != nil {
			t.Fatal(e)
		}
		count++
		if e = track.WriteSampleAt(sample, time.Duration(count-1)*time.Second/30); e != nil {
			t.Fatal(e)
		}
	}
	output.Close()
	if count != 30 {
		t.Fatalf("access unit count %d expected 30", count)
	}
	if writer.count < 30 {
		t.Fatal("video RTP missing")
	}
	out, err = exec.Command("ffmpeg", "-v", "error", "-i", received, "-f", "null", "-").CombinedOutput()
	if err != nil || len(out) > 0 {
		t.Fatalf("receiver cannot decode H264: %v %s", err, out)
	}
}
