package main

import (
	"bufio"
	"context"
	"fmt"
	"io"
	"os"
	"strconv"
	"sync"
	"sync/atomic"
	"time"

	"github.com/annihilatorrrr/gotgcall/media"
	"github.com/annihilatorrrr/gotgcall/wrtc/native"
	pionmedia "github.com/pion/webrtc/v4/pkg/media"
	"github.com/pion/webrtc/v4/pkg/media/h264reader"
)

type controlPeer interface {
	AudioTrack() *native.Track
	VideoTrack() *native.Track
}

type timedInput struct {
	reader             media.FrameReader
	file               *os.File
	next               *pionmedia.Sample
	pts, fallback, end time.Duration
	eof                bool
	packets            chan inputPacket
	stop, done         chan struct{}
	once               sync.Once
}

type inputPacket struct {
	sample pionmedia.Sample
	pts    time.Duration
	err    error
}
type videoPacket struct {
	sample     pionmedia.Sample
	pts        time.Duration
	generation uint64
}

// Bounded lookahead isolates disk/demux/CRC reads. A stalled video FIFO must
// never block the audio deadline in the shared presentation scheduler.
func (s *timedInput) start(capacity int) *timedInput {
	s.packets = make(chan inputPacket, capacity)
	s.stop = make(chan struct{})
	s.done = make(chan struct{})
	go func() {
		defer close(s.done)
		fallback := s.fallback
		for {
			sample, err := s.reader.Next(context.Background())
			pts := fallback
			if clock, ok := s.reader.(interface{ Timestamp() time.Duration }); ok {
				pts = clock.Timestamp()
			}
			fallback = pts + sample.Duration
			// Ogg packets alias the page buffer, which Next reuses.
			sample.Data = append([]byte(nil), sample.Data...)
			select {
			case s.packets <- inputPacket{sample, pts, err}:
			case <-s.stop:
				return
			}
			if err != nil {
				return
			}
		}
	}()
	return s
}

func (s *timedInput) close() {
	s.once.Do(func() {
		close(s.stop)
		s.reader.Close()
		if s.file != nil {
			s.file.Close()
		}
		<-s.done
	})
}
func (s *timedInput) accept(p inputPacket) error {
	if p.err == io.EOF {
		s.eof = true
		return nil
	}
	if p.err != nil {
		return p.err
	}
	s.pts = p.pts
	s.next = &p.sample
	return nil
}
func (s *timedInput) load() error {
	if s.eof || s.next != nil {
		return nil
	}
	return s.accept(<-s.packets)
}
func (s *timedInput) poll() error {
	if s.eof || s.next != nil {
		return nil
	}
	select {
	case p := <-s.packets:
		return s.accept(p)
	default:
		return nil
	}
}
func (s *timedInput) available() <-chan inputPacket {
	if s.eof || s.next != nil {
		return nil
	}
	return s.packets
}
func (s *timedInput) skipBefore(target time.Duration) error {
	for {
		if err := s.load(); err != nil {
			return err
		}
		if s.next == nil || s.pts+s.next.Duration > target {
			return nil
		}
		s.next = nil
	}
}
func (s *timedInput) skipStartingBefore(target time.Duration) error {
	for {
		if err := s.load(); err != nil {
			return err
		}
		if s.next == nil || s.pts >= target {
			return nil
		}
		s.next = nil
	}
}
func clockFile(path string) (*os.File, error) {
	if path == "" {
		return nil, nil
	}
	return os.Open(path)
}
func openAudio(cmd command) (*timedInput, error) {
	f, err := os.Open(cmd.Audio)
	if err != nil {
		return nil, err
	}
	// tee opens BOTH output FIFOs before it writes the Ogg header.
	clock, err := clockFile(cmd.AudioTiming)
	if err != nil {
		f.Close()
		return nil, err
	}
	r, err := media.NewOpusFrameReader(f)
	if err != nil {
		f.Close()
		if clock != nil {
			clock.Close()
		}
		return nil, err
	}
	return (&timedInput{reader: withOpusClock(r, clock), fallback: seconds(cmd.Offset)}).start(32), nil
}
func openVideo(cmd command) (*timedInput, error) {
	f, err := os.Open(cmd.Video)
	if err != nil {
		return nil, err
	}
	clock, err := clockFile(cmd.Timing)
	if err != nil {
		f.Close()
		return nil, err
	}
	r, err := h264reader.NewReader(bufio.NewReaderSize(f, 256*1024))
	if err != nil {
		f.Close()
		if clock != nil {
			clock.Close()
		}
		return nil, err
	}
	fps, err := strconv.ParseFloat(os.Getenv("DIRECT_FPS"), 64)
	if err != nil || fps <= 0 {
		fps = 30
	}
	return (&timedInput{reader: withClockFile(&avcReader{reader: r, duration: time.Duration(float64(time.Second) / fps)}, clock), file: f, fallback: seconds(cmd.Offset)}).start(3), nil
}
func seconds(n float64) time.Duration { return time.Duration(n * float64(time.Second)) }

func controlledPlayback(initial command, microphone, screen controlPeer, commands <-chan command, signals <-chan os.Signal, inputEnd <-chan struct{}) error {
	audio, err := openAudio(initial)
	if err != nil {
		return err
	}
	video, err := openVideo(initial)
	if err != nil {
		audio.close()
		return err
	}
	return playInputs(initial, microphone, screen, commands, signals, inputEnd, audio, video)
}
func playInputs(initial command, microphone, screen controlPeer, commands <-chan command, signals <-chan os.Signal, inputEnd <-chan struct{}, audio, video *timedInput) error {
	var err error
	defer func() { audio.close(); video.close() }()
	floor := seconds(initial.Offset)
	if initial.StartAt > initial.Offset {
		floor = seconds(initial.StartAt)
	}
	if err = audio.skipBefore(floor); err != nil {
		return err
	}
	if err = video.load(); err != nil {
		return err
	}
	// One clock for source PTS, packet pacing and the audio/video RTCP reports.
	origin := time.Now().Add(30*time.Millisecond - floor)
	clockOrigin := origin
	rtpShift := time.Duration(0)
	cname := fmt.Sprintf("stream-studio-%d", microphone.AudioTrack().SSRC())
	microphone.AudioTrack().SetMediaClock(clockOrigin, cname)
	screen.VideoTrack().SetMediaClock(clockOrigin, cname)
	// Large video access units can require many UDP writes. Send them on a
	// bounded worker so a slow video socket cannot miss an Opus deadline.
	videoQueue := make(chan videoPacket, 3)
	videoAck := make(chan error, 3)
	videoStop := make(chan struct{})
	var generation atomic.Uint64
	inflight := 0
	defer func() { generation.Add(1); close(videoStop) }()
	go func() {
		for {
			select {
			case <-videoStop:
				return
			case packet := <-videoQueue:
				var e error
				if packet.generation == generation.Load() {
					e = screen.VideoTrack().WriteSampleAt(packet.sample, packet.pts)
				}
				select {
				case videoAck <- e:
				case <-videoStop:
					return
				}
			}
		}
	}()
	paused := false
	var pausedAt time.Time
	track := initial.Track
	ticker := time.NewTicker(250 * time.Millisecond)
	defer ticker.Stop()
	timer := time.NewTimer(0)
	defer timer.Stop()
	position := func() time.Duration {
		now := time.Now()
		if paused {
			now = pausedAt
		}
		p := now.Sub(origin)
		if p < floor {
			return floor
		}
		return p
	}
	live := func() {
		a := audio.end
		if a < floor {
			a = floor
		}
		emit("live", map[string]any{"position": position().Seconds(), "audio_position": a.Seconds(), "paused": paused, "track": track})
	}
	hold := func(delta time.Duration) { origin = origin.Add(delta); rtpShift += delta }
	live()
	for {
		var due <-chan time.Time
		if !paused {
			if err = video.poll(); err != nil {
				return fmt.Errorf("video: %w", err)
			}
			if err = audio.poll(); err != nil {
				return fmt.Errorf("audio: %w", err)
			}
			if video.eof && video.next == nil && inflight == 0 && position() >= video.end {
				emit("ended", nil)
				return nil
			}
			next := video.end
			deadline := video.eof && inflight == 0
			if video.next != nil && inflight < 3 {
				next = video.pts
				deadline = true
			}
			if audio.next != nil && (!deadline || audio.pts < next) {
				next = audio.pts
				deadline = true
			}
			delay := time.Until(origin.Add(next))
			if delay < 0 {
				delay = 0
			}
			if deadline {
				timer.Reset(delay)
				due = timer.C
			}
		}
		select {
		case <-signals:
			return nil
		case <-inputEnd:
			return nil
		case e := <-videoAck:
			inflight--
			if e != nil {
				return e
			}
		case packet := <-audio.available():
			if err = audio.accept(packet); err != nil {
				return err
			}
		case packet := <-video.available():
			if err = video.accept(packet); err != nil {
				return err
			}
		case now := <-ticker.C:
			if err = microphone.AudioTrack().SendClockReport(now); err != nil {
				return err
			}
			live()
		case cmd := <-commands:
			if !timer.Stop() {
				select {
				case <-timer.C:
				default:
				}
			}
			began := time.Now()
			switch cmd.Type {
			case "stop":
				return nil
			case "pause":
				if cmd.Paused != paused {
					if cmd.Paused {
						pausedAt = time.Now()
					} else {
						hold(time.Since(pausedAt))
					}
					paused = cmd.Paused
				}
				emit("control_ack", map[string]any{"id": cmd.ID, "paused": paused, "position": position().Seconds()})
			case "seek":
				ar, e := openAudio(cmd)
				if e != nil {
					emit("control_error", map[string]any{"id": cmd.ID})
					continue
				}
				vr, e := openVideo(cmd)
				if e == nil {
					e = ar.skipBefore(seconds(cmd.Offset))
				}
				if e == nil {
					e = vr.load()
				}
				if e != nil {
					ar.close()
					if vr != nil {
						vr.close()
					}
					hold(time.Since(began))
					if paused {
						pausedAt = pausedAt.Add(time.Since(began))
					}
					emit("control_error", map[string]any{"id": cmd.ID})
					continue
				}
				audio.close()
				video.close()
				generation.Add(1)
				audio, video = ar, vr
				floor = seconds(cmd.Offset)
				now := time.Now()
				origin = now.Add(-floor)
				// Keep RTP timestamps monotonic when the source seeks backwards.
				rtpShift = now.Sub(clockOrigin) - floor
				if paused {
					pausedAt = now
				}
				track = cmd.Track
				emit("control_ack", map[string]any{"id": cmd.ID, "paused": paused, "position": floor.Seconds(), "track": track})
			case "audio":
				target := position()
				// Never replay a packet already heard from the previous language.
				if audio.end > target {
					target = audio.end
				}
				next, e := openAudio(cmd)
				if e == nil {
					e = next.skipStartingBefore(target)
				}
				if e != nil {
					if next != nil {
						next.close()
					}
					hold(time.Since(began))
					if paused {
						pausedAt = pausedAt.Add(time.Since(began))
					}
					emit("audio_error", map[string]any{"id": cmd.ID, "track": cmd.Track})
					continue
				}
				audio.close()
				audio = next
				track = cmd.Track
				delta := time.Since(began)
				hold(delta)
				if paused {
					pausedAt = pausedAt.Add(delta)
				}
				emit("audio_changed", map[string]any{"id": cmd.ID, "track": track, "position": position().Seconds()})
			}
			live()
		case <-due:
			// At video EOF the timer may represent its final frame duration,
			// rather than another packet. Never send later audio ahead of time.
			if video.eof && video.next == nil && (audio.next == nil || audio.pts >= video.end) {
				continue
			}
			sound := audio.next != nil && (video.next == nil || inflight >= 3 || audio.pts <= video.pts)
			s, writer := video, screen.VideoTrack()
			if sound {
				s, writer = audio, microphone.AudioTrack()
			}
			if s.next == nil {
				continue
			}
			if sound {
				if err = writer.WriteSampleAt(*s.next, s.pts+rtpShift); err != nil {
					return err
				}
			} else {
				videoQueue <- videoPacket{*s.next, s.pts + rtpShift, generation.Load()}
				inflight++
			}
			s.end = s.pts + s.next.Duration
			s.next = nil
		}
	}
}
