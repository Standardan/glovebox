package main

import (
	"bytes"
	"os"
	"path/filepath"
	"testing"
)

func TestExtract(t *testing.T) {
	path := filepath.Join(t.TempDir(), "clip.mp4")
	var out bytes.Buffer
	if err := extract(path, false, &out); err == nil || out.Len() != 0 {
		t.Fatal("expected missing file error without output")
	}
	// A moov containing a free box and no video track.
	if err := os.WriteFile(path, []byte("\x00\x00\x00\x10moov\x00\x00\x00\x08free"), 0600); err != nil {
		t.Fatal(err)
	}
	if err := extract(path, true, &out); err != nil || out.String() != "[]\n" {
		t.Fatalf("unexpected route response %q, %v", out.String(), err)
	}
	out.Reset()
	if err := extract(path, false, &out); err != nil || !bytes.Contains(out.Bytes(), []byte(`"samples"`)) {
		t.Fatalf("unexpected telemetry response %q, %v", out.String(), err)
	}
}
