package web

import (
	"context"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/lubaxe/glovebox/internal/wifi"
)

type phoneManager struct {
	fakeWiFi
	enabled bool
	last    wifi.Change
}

func (p *phoneManager) PhoneEnabled() bool             { return p.enabled }
func (p *phoneManager) Saved() ([]wifi.Profile, error) { return []wifi.Profile{{SSID: "Test"}}, nil }
func (p *phoneManager) Change(ctx context.Context, c wifi.Change) wifi.JoinResult {
	p.last = c
	return wifi.JoinResult{OK: true, SSID: c.SSID}
}
func TestPhonePortal(t *testing.T) {
	f := &phoneManager{}
	s := (&Server{WiFi: f, Status: fakeStatus{}}).Handler()
	for _, tc := range []struct {
		method, path, body string
		code               int
		contains           string
	}{
		{"GET", "/api/wifi/saved", "", 403, "glovebox-phone.txt"},
		{"GET", "/wifi/", "", 200, "Saved networks"},
		{"GET", "/wifi/wifi.js", "", 200, "/api/wifi"},
		{"GET", "/api/wifi/saved", "", 200, "Test"},
		{"POST", "/api/wifi/saved", "{", 400, "Invalid"},
		{"POST", "/api/wifi/saved", strings.Repeat(" ", 5000) + "{}", 400, "Invalid"},
		{"POST", "/api/wifi/saved", "{\"ssid\":\"Test\",\"action\":\"connect\"}", 200, "Test"},
	} {
		req := httptest.NewRequest(tc.method, tc.path, strings.NewReader(tc.body))
		req.Header.Set("Content-Type", "application/json")
		w := httptest.NewRecorder()
		s.ServeHTTP(w, req)
		if w.Code != tc.code || !strings.Contains(w.Body.String(), tc.contains) {
			t.Errorf("%s %s: %d %.100s", tc.method, tc.path, w.Code, w.Body.String())
		}
		f.enabled = true
	}
	if f.last.SSID != "Test" || f.last.Action != "connect" {
		t.Fatal(f.last)
	}
}
