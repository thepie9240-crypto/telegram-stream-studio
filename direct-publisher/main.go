// SPDX-License-Identifier: GPL-3.0-only
// Pre-encoded VP8/Opus over SRTP with a shared absolute media clock.
package main

import (
	"bufio"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"github.com/annihilatorrrr/gotgcall/media"
	"github.com/annihilatorrrr/gotgcall/wrtc"
	"io"
	"os"
	"os/signal"
	"sync"
	"sync/atomic"
	"syscall"
	"time"
"strconv"
pionmedia "github.com/pion/webrtc/v4/pkg/media"
"github.com/pion/webrtc/v4/pkg/media/h264reader"
)

var outMu sync.Mutex

func emit(event string, fields map[string]any) {
	outMu.Lock()
	defer outMu.Unlock()
	if fields == nil {
		fields = map[string]any{}
	}
	fields["event"] = event
	_ = json.NewEncoder(os.Stdout).Encode(fields)
}

type command struct {
	Type   string `json:"type"`
	Remote string `json:"remote"`
	Audio  string `json:"audio"`
	Video  string `json:"video"`
}

// Keep one media origin even after an overrun, preventing cumulative A/V drift.
func sendSamples(ctx context.Context, reader media.FrameReader, writer media.Writer,
	start time.Time, position *atomic.Int64) error {
	elapsed := time.Duration(0)
	timer := time.NewTimer(time.Hour)
	timer.Stop()
	defer timer.Stop()
	wait := func() error {
		delay := time.Until(start.Add(elapsed))
		if delay <= 0 {
			return ctx.Err()
		}
		timer.Reset(delay)
		select {
		case <-timer.C:
			return nil
		case <-ctx.Done():
			return ctx.Err()
		}
	}
	for {
		sample, err := reader.Next(ctx)
		if errors.Is(err, io.EOF) {
			return wait()
		}
		if err != nil {
			return err
		}
		if err = wait(); err != nil {
			return err
		}
		if err = writer.WriteSample(sample); err != nil {
			return err
		}
		elapsed += sample.Duration
		position.Store(int64(elapsed))
	}
}

func main() {
	if err := run(); err != nil {
		// Temporary ICE keys must never appear in logs.
		emit("error", map[string]any{"kind": fmt.Sprintf("%T", err)})
		os.Exit(1)
	}
}
func run() error {
	factory, err := wrtc.NewFactory(wrtc.FactoryOptions{CertPoolSize: 0, NetworkTypes: []wrtc.NetworkType{wrtc.NetworkTypeUDP4}})
	if err != nil {
		return err
	}
	defer factory.Close()
	microphone, err := wrtc.NewPeerConnection(factory, nil)
	if err != nil {
		return err
	}
	defer microphone.Close()
	screen, err := wrtc.NewPeerConnection(factory, nil)
	if err != nil {
		return err
	}
	defer screen.Close()
	commands := make(chan command)
	inputEnd := make(chan struct{})
	go func() {
		defer close(inputEnd)
		scanner := bufio.NewScanner(os.Stdin)
		scanner.Buffer(make([]byte, 4096), 2*1024*1024)
		for scanner.Scan() {
			var cmd command
			if json.Unmarshal(scanner.Bytes(), &cmd) != nil {
				return
			}
			commands <- cmd
		}
	}()
	signals := make(chan os.Signal, 1)
	signal.Notify(signals, syscall.SIGINT, syscall.SIGTERM)
	defer signal.Stop(signals)
	read := func() (command, error) {
		select {
		case cmd := <-commands:
			return cmd, nil
		case <-signals:
			return command{}, io.EOF
		case <-inputEnd:
			return command{}, io.EOF
		case <-time.After(90 * time.Second):
			return command{}, fmt.Errorf("signalling timeout")
		}
	}
	params, err := microphone.LocalParams()
	if err != nil {
		return err
	}
	emit("main_params", map[string]any{"params": params})
	cmd, err := read()
	if err != nil {
		return err
	}
	if cmd.Type != "main_remote" {
		return fmt.Errorf("wrong main command")
	}
	if err = microphone.Connect(cmd.Remote); err != nil {
		return err
	}
	params, err = screen.LocalParams()
	if err != nil {
		return err
	}
	emit("screen_params", map[string]any{"params": params})
	cmd, err = read()
	if err != nil {
		return err
	}
	if cmd.Type != "screen_remote" {
		return fmt.Errorf("wrong screen command")
	}
	if err = screen.Connect(cmd.Remote); err != nil {
		return err
	}
	emit("ready", nil)
	cmd, err = read()
	if err != nil {
		return err
	}
	if cmd.Type != "play" {
		return fmt.Errorf("missing source")
	}
	audioFile, err := os.Open(cmd.Audio)
	if err != nil {
		return err
	}
	defer audioFile.Close()
	videoFile, err := os.Open(cmd.Video)
	if err != nil {
		return err
	}
	defer videoFile.Close()
	audio, err := media.NewOpusFrameReader(audioFile)
	if err != nil {
		return err
	}
	defer audio.Close()
	var video media.FrameReader
 if os.Getenv("DIRECT_CODEC")=="h264" {
   var reader *h264reader.H264Reader
   reader,err=h264reader.NewReader(videoFile)
   fps,_:=strconv.ParseFloat(os.Getenv("DIRECT_FPS"),64)
   if fps<=0 {return fmt.Errorf("bad frame rate")}
   video=&avcReader{reader:reader,duration:time.Duration(float64(time.Second)/fps)}
 } else {fps,_:=strconv.Atoi(os.Getenv("DIRECT_FPS_INT")); if fps<=0 {fps=30}; video,err=media.NewVP8FrameReader(videoFile, fps)}
	if err != nil {
		return err
	}
	defer video.Close()
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	start := time.Now().Add(50 * time.Millisecond)
	var aPosition, vPosition atomic.Int64
	results := make(chan error, 2)
	go func() { results <- sendSamples(ctx, audio, microphone.AudioTrack(), start, &aPosition) }()
	go func() { results <- sendSamples(ctx, video, screen.VideoTrack(), start, &vPosition) }()
	ticker := time.NewTicker(2 * time.Second)
	defer ticker.Stop()
	emit("live", map[string]any{"position": 0, "audio_position": 0})
	finished := 0
	for {
		select {
		case <-ticker.C:
			emit("live", map[string]any{"position": float64(vPosition.Load()) / 1e9, "audio_position": float64(aPosition.Load()) / 1e9})
		case err := <-results:
			if err != nil && !errors.Is(err, context.Canceled) {
				return err
			}
			finished++
			if finished == 2 {
				emit("ended", nil)
				return nil
			}
		case <-signals:
			emit("stopped", nil)
			return nil
		case <-inputEnd:
			return nil
		case cmd := <-commands:
			if cmd.Type == "stop" {
				emit("stopped", nil)
				return nil
			}
		}
	}
}

// Access-unit delimiters are inserted losslessly by h264_metadata, never encoding.
type avcReader struct {reader *h264reader.H264Reader; data []byte; duration time.Duration; eof bool}
func (r *avcReader) Close()error{return nil}
func(r *avcReader) Next(ctx context.Context)(pionmedia.Sample,error){
 for {
  if err:=ctx.Err();err!=nil{return pionmedia.Sample{},err}
  if r.eof {return pionmedia.Sample{},io.EOF}
  nal,err:=r.reader.NextNAL()
  if err!=nil {
   if !errors.Is(err,io.EOF){return pionmedia.Sample{},err}
   r.eof=true
   if len(r.data)==0{return pionmedia.Sample{},io.EOF}
   result:=r.data;r.data=nil;return pionmedia.Sample{Data:result,Duration:r.duration},nil
  }
  if len(r.data)>32*1024*1024{return pionmedia.Sample{},fmt.Errorf("oversized access unit")}
  if uint8(nal.UnitType)==9 && len(r.data)>0 {
    result:=r.data;r.data=append([]byte{0,0,0,1},nal.Data...)
    return pionmedia.Sample{Data:result,Duration:r.duration},nil
  }
  r.data=append(r.data,0,0,0,1);r.data=append(r.data,nal.Data...)
 }
}
