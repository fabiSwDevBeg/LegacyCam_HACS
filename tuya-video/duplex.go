package main

import (
	"context"
	"encoding/binary"
	"errors"
	"fmt"
	"io"
	"net"
	"os"
	"time"

	lan "github.com/fabiSwDevBeg/LegacyCam_HACS/tuya-video/internal/aventlan"
	tuyalan "github.com/luukvisser/tuya-lan"
)

const (
	talkStart = 1
	talkStop  = 2
	talkOK    = 1
	talkError = 2
)

// The private socket carries talk commands and PCM from HA.
// Replies use an audio header with rate and size zero.
type cameraTalk interface {
	Write([]byte)
	Close() error
}

func relayTalk(ctx context.Context, pipe io.ReadWriter, start func(context.Context) (cameraTalk, error)) {
	var talk cameraTalk
	defer func() {
		if talk != nil {
			_ = talk.Close()
		}
	}()
	var header [2]byte
	var frame [4096]byte
	for {
		if _, err := io.ReadFull(pipe, header[:]); err != nil {
			return
		}
		switch size := int(binary.BigEndian.Uint16(header[:])); size {
		case talkStart:
			var reply [12]byte
			if talk == nil {
				opened, err := start(ctx)
				if err != nil {
					binary.BigEndian.PutUint32(reply[4:], talkError)
				} else {
					talk = opened
				}
			}
			if talk != nil {
				binary.BigEndian.PutUint32(reply[4:], talkOK)
			}
			if _, err := pipe.Write(reply[:]); err != nil {
				return
			}
		case talkStop:
			if talk != nil {
				_ = talk.Close()
				talk = nil
			}
		default:
			if size < 4 || size > len(frame) || size%2 != 0 {
				return
			}
			if _, err := io.ReadFull(pipe, frame[:size]); err != nil {
				return
			}
			if talk != nil {
				talk.Write(frame[:size])
			}
		}
	}
}

func runDuplex(ctx context.Context, stop context.CancelFunc, cfg config, versions []tuyalan.Version) int {
	file := os.NewFile(uintptr(cfg.AudioFD), "camera-audio")
	conn, err := net.FileConn(file)
	_ = file.Close()
	if err != nil {
		return 4
	}
	defer conn.Close()
	for _, version := range versions {
		client := lan.NewClient(lan.ClientConfig{
			IP: cfg.Host, Version: lan.Version(version), DeviceID: cfg.DeviceID,
			LocalKey: cfg.LocalKey, UID: cfg.UID, Password: cfg.Password,
			OnClosed: func(error) { stop() },
		})
		if err = client.Start(ctx); err != nil {
			fmt.Fprintln(os.Stderr, "LegacyCam talkback: LAN session", sessionFailure(err))
			_ = client.Close()
			continue
		}
		defer client.Close()
		go func() {
			defer stop()
			relayTalk(ctx, conn, func(ctx context.Context) (cameraTalk, error) {
				if err := waitTalkReady(ctx, client.TalkReady); err != nil {
					fmt.Fprintln(os.Stderr, "LegacyCam talkback: speaker readiness", speakerFailure(err))
					return nil, err
				}
				talk, err := client.StartTalk(ctx)
				if err != nil {
					fmt.Fprintln(os.Stderr, "LegacyCam talkback: speaker open", speakerFailure(err))
				}
				return talk, err
			})
		}()
		<-ctx.Done()
		return 0
	}
	if errors.Is(err, lan.ErrWrongKey) {
		return 3
	}
	return 4
}

func waitTalkReady(ctx context.Context, check func() error) error {
	ctx, cancel := context.WithTimeout(ctx, 3*time.Second)
	defer cancel()
	ticker := time.NewTicker(75 * time.Millisecond)
	defer ticker.Stop()
	for {
		err := check()
		if !errors.Is(err, lan.ErrTalkNotReady) || errors.Is(err, net.ErrClosed) {
			return err
		}
		select {
		case <-ctx.Done():
			return err
		case <-ticker.C:
		}
	}
}

func sessionFailure(err error) string {
	for _, stage := range []error{lan.ErrWrongKey, lan.ErrNegotiation, lan.ErrRefused, lan.ErrNoAnswer,
		lan.ErrBadAnswer, lan.ErrNoCandidate, lan.ErrICE, lan.ErrLogin, context.DeadlineExceeded} {
		if errors.Is(err, stage) {
			return stage.Error()
		}
	}
	return "connection failed"
}

func speakerFailure(err error) string {
	var refused *lan.TalkRefusedError
	if errors.As(err, &refused) {
		return fmt.Sprintf("camera refused (result %d)", refused.Result)
	}
	for _, stage := range []error{lan.ErrTalkNotReady, lan.ErrTalkNoReply, lan.ErrTalkUnsupported,
		lan.ErrTalkBusy, net.ErrClosed} {
		if errors.Is(err, stage) {
			return stage.Error()
		}
	}
	return "unsupported audio format or transport error"
}
