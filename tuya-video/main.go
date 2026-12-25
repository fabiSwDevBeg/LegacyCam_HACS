// Local Tuya video reader. Read one private configuration from stdin and write
// only H.264 Annex B to stdout. Never accept credentials on the command line.
package main

import (
	"context"
	"encoding/binary"
	"encoding/json"
	"errors"
	"io"
	"net/netip"
	"os"
	"os/signal"
	"syscall"
	"time"

	tuyalan "github.com/luukvisser/tuya-lan"
)

type config struct {
	Host, DeviceID, LocalKey, UID, Password, Version string
	AudioFD                                          int
}

// Audio travels on a separate local pipe so it never changes the video format.
func writeAudio(out io.Writer, frame *tuyalan.AudioFrame) error {
	if frame.SampleRate < 8000 || frame.SampleRate > 48000 || frame.Channels < 1 ||
		frame.Channels > 2 || len(frame.Samples) == 0 || len(frame.Samples) > 65536 ||
		len(frame.Samples)%(2*frame.Channels) != 0 {
		return nil
	}
	packet := make([]byte, 12+len(frame.Samples))
	binary.BigEndian.PutUint32(packet[0:], uint32(frame.SampleRate))
	binary.BigEndian.PutUint32(packet[4:], uint32(frame.Channels))
	binary.BigEndian.PutUint32(packet[8:], uint32(len(frame.Samples)))
	copy(packet[12:], frame.Samples)
	_, err := out.Write(packet)
	return err
}

func (cfg config) versions() ([]tuyalan.Version, error) {
	ip, err := netip.ParseAddr(cfg.Host)
	if err != nil || !ip.Is4() || !ip.IsPrivate() || cfg.DeviceID == "" || len(cfg.LocalKey) != 16 || cfg.UID == "" || cfg.Password == "" {
		return nil, errors.New("invalid LAN configuration")
	}
	v, err := tuyalan.ParseVersion(cfg.Version)
	if err != nil {
		return nil, err
	}
	if v == 0 {
		return tuyalan.DefaultVersions, nil
	}
	return []tuyalan.Version{v}, nil
}

// RFC 6184 single NAL, STAP-A and FU-A payloads. Ignore incomplete fragments
// when joining a camera mid-stream, and bound the size of a fragmented NAL.
type annexB struct {
	out      io.Writer
	fragment []byte
}

func (a *annexB) write(nal []byte) error {
	if _, err := a.out.Write([]byte{0, 0, 0, 1}); err != nil {
		return err
	}
	_, err := a.out.Write(nal)
	return err
}

func (a *annexB) push(data []byte) error {
	if len(data) == 0 {
		return nil
	}
	kind := data[0] & 31
	if kind != 28 {
		a.fragment = nil
	}
	switch {
	case kind > 0 && kind < 24:
		return a.write(data)
	case kind == 24:
		for rest := data[1:]; len(rest) >= 2; {
			n := int(binary.BigEndian.Uint16(rest))
			rest = rest[2:]
			if n == 0 || n > len(rest) {
				break
			}
			if err := a.write(rest[:n]); err != nil {
				return err
			}
			rest = rest[n:]
		}
	case kind == 28 && len(data) > 2:
		if data[1]&0x80 != 0 {
			a.fragment = []byte{data[0]&0xe0 | data[1]&31}
		}
		if len(a.fragment) == 0 || len(a.fragment)+len(data)-2 > 8<<20 {
			a.fragment = nil
			return nil
		}
		a.fragment = append(a.fragment, data[2:]...)
		if data[1]&0x40 != 0 {
			nal := a.fragment
			a.fragment = nil
			return a.write(nal)
		}
	}
	return nil
}

func run() int {
	var cfg config
	if json.NewDecoder(io.LimitReader(os.Stdin, 16384)).Decode(&cfg) != nil {
		return 2
	}
	versions, err := cfg.versions()
	if err != nil {
		return 2
	}
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	output := annexB{out: os.Stdout}
	var onAudio func(*tuyalan.AudioFrame)
	if cfg.AudioFD >= 3 {
		audio := os.NewFile(uintptr(cfg.AudioFD), "camera-audio")
		defer audio.Close()
		onAudio = func(frame *tuyalan.AudioFrame) {
			// A closed audio pipe should never interrupt the video.
			_ = writeAudio(audio, frame)
		}
	}
	client := tuyalan.NewClient(cfg.DeviceID, cfg.LocalKey, cfg.Password, cfg.UID,
		[]string{cfg.Host}, versions, func(f *tuyalan.VideoFrame) {
			if output.push(f.NAL) != nil {
				stop()
			}
		}, onAudio)
	client.MediaIdleTimeout = 12 * time.Second
	client.OnError = func(error) { stop() }
	start, cancel := context.WithTimeout(ctx, 25*time.Second)
	defer cancel()
	if err := client.Start(start); err != nil {
		if errors.Is(err, tuyalan.ErrWrongKey) {
			return 3
		}
		return 4
	}
	defer client.Close()
	<-ctx.Done()
	return 0
}

func main() { os.Exit(run()) }
