package main

import (
	"bytes"
	"testing"

	tuyalan "github.com/luukvisser/tuya-lan"
)

func TestAnnexB(t *testing.T) {
	var b bytes.Buffer
	out := annexB{out: &b}
	for _, packet := range [][]byte{
		nil, {0x7c, 0x45, 99}, {24, 0, 64, 42},
		{24, 0, 2, 0x67, 1, 0, 2, 0x68, 2},
		{0x7c, 0x85, 3}, {0x7c, 0x05, 4}, {0x7c, 0x45, 5},
		{0x41, 6},
	} {
		if err := out.push(packet); err != nil {
			t.Fatal(err)
		}
	}
	want := []byte{0, 0, 0, 1, 0x67, 1, 0, 0, 0, 1, 0x68, 2, 0, 0, 0, 1, 0x65, 3, 4, 5, 0, 0, 0, 1, 0x41, 6}
	if !bytes.Equal(b.Bytes(), want) {
		t.Fatalf("got %x", b.Bytes())
	}
}

func TestLocalOnly(t *testing.T) {
	cfg := config{Host: "192.168.1.10", DeviceID: "device", LocalKey: "0123456789abcdef",
		UID: "uid", Password: "password", Version: "3.5"}
	v, err := cfg.versions()
	if err != nil || len(v) != 1 || v[0] != tuyalan.V35 {
		t.Fatal(v, err)
	}
	for _, host := range []string{"127.0.0.1", "example.org", "1.1.1.1", "169.254.1.1"} {
		cfg.Host = host
		if _, err := cfg.versions(); err == nil {
			t.Fatal(host)
		}
	}
}

func TestAudioPacket(t *testing.T) {
	var out bytes.Buffer
	if err := writeAudio(&out, &tuyalan.AudioFrame{SampleRate: 8000, Channels: 1, Samples: []byte{1, 128}}); err != nil {
		t.Fatal(err)
	}
	if err := writeAudio(&out, &tuyalan.AudioFrame{SampleRate: 8000, Channels: 1, Samples: []byte{1}}); err != nil {
		t.Fatal(err)
	}
	want := []byte{0, 0, 31, 64, 0, 0, 0, 1, 0, 0, 0, 2, 1, 128}
	if !bytes.Equal(out.Bytes(), want) {
		t.Fatalf("got %x", out.Bytes())
	}
}
