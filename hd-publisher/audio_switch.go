// SPDX-License-Identifier: GPL-3.0-only
package main

import (
	"context"
	"errors"
	"fmt"
	"github.com/annihilatorrrr/gotgcall/media"
	"io"
	"os"
	"sync/atomic"
	"time"
)

type audioRequest struct {
	path  string
	track int
}

// Keep the same RTP track, timestamp sequence and video clock across changes.
func switchingAudio(ctx context.Context, initial media.FrameReader, writer media.Writer, start time.Time,
	position *atomic.Int64, requests <-chan audioRequest) error {
	reader := initial
	defer func() { _ = reader.Close() }()
	elapsed := time.Duration(0)
	timer := time.NewTimer(time.Hour)
	timer.Stop()
	defer timer.Stop()
	change := func(req audioRequest) bool {
		f, err := os.Open(req.path)
		if err != nil {
			emit("audio_error", map[string]any{"track": req.track})
			return false
		}
		next, err := media.NewOpusFrameReader(f)
		if err != nil {
			_ = f.Close()
			emit("audio_error", map[string]any{"track": req.track})
			return false
		}
		skipped := time.Duration(0)
		for skipped < elapsed {
			sample, e := next.Next(ctx)
			if e != nil {
				_ = next.Close()
				emit("audio_error", map[string]any{"track": req.track})
				return false
			}
			skipped += sample.Duration
		}
		_ = reader.Close()
		reader = next
		emit("audio_changed", map[string]any{"track": req.track, "position": elapsed.Seconds()})
		return true
	}
	for {
		select {
		case <-ctx.Done():
			return ctx.Err()
		case req := <-requests:
			change(req)
		default:
		}
		sample, err := reader.Next(ctx)
		if errors.Is(err, io.EOF) {
			return nil
		}
		if err != nil {
			return fmt.Errorf("audio reader: %w", err)
		}
		delay := time.Until(start.Add(elapsed))
		if delay < 0 {
			delay = 0
		}
		timer.Reset(delay)
		select {
		case <-ctx.Done():
			return ctx.Err()
		case req := <-requests:
			if !timer.Stop() {
				select {
				case <-timer.C:
				default:
				}
			}
			// Re-seek the new stream at elapsed, dropping only the pending old sample.
			if !change(req) {
				delay = time.Until(start.Add(elapsed))
				if delay < 0 {
					delay = 0
				}
				timer.Reset(delay)
				select {
				case <-ctx.Done():
					return ctx.Err()
				case <-timer.C:
				}
				if err = writer.WriteSample(sample); err != nil {
					return err
				}
				elapsed += sample.Duration
				position.Store(int64(elapsed))
			}
		case <-timer.C:
			if err = writer.WriteSample(sample); err != nil {
				return err
			}
			elapsed += sample.Duration
			position.Store(int64(elapsed))
		}
	}
}
