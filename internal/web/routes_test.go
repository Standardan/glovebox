package web

import (
	"encoding/json"
	"math"
	"net/http"
	"reflect"
	"testing"

	"github.com/lubaxe/glovebox/internal/telemetry"
)

func TestRouteHTTP(t *testing.T) {
	ts := clipServer(t)
	base := ts.URL + "/api/telemetry/snap-000001/"
	path := sentryDir + "/2026-10-15_00-39-00-front.mp4"
	resp := do(t, "GET", base+path+"?route=1")
	if resp.StatusCode != http.StatusOK || resp.Header.Get("Cache-Control") != "private, no-store" {
		t.Fatalf("unexpected route response: %d %v", resp.StatusCode, resp.Header)
	}
	var points [][3]float64
	if err := json.NewDecoder(resp.Body).Decode(&points); err != nil || points == nil || len(points) != 0 {
		t.Fatalf("route without GPS: %#v, %v", points, err)
	}
	if got := do(t, "GET", base+"TeslaCam/EncryptedClips/secret.mp4?route=1").StatusCode; got != http.StatusBadRequest {
		t.Fatalf("encrypted clip route: %d", got)
	}
}

func TestRouteSamples(t *testing.T) {
	samples := []telemetry.Sample{
		{},
		{Time: 0.05, Latitude: math.NaN()},
		{Time: 0.1, Latitude: 91},
		{Time: 0.2, Longitude: 181},
		{Time: 0.25, Longitude: 12},
		{Time: 0.3, Longitude: 12},
		{Time: 0.75, Latitude: -54},
		{Time: 12.5, Latitude: 34, Longitude: -15},
	}
	want := [][3]float64{{0.25, 0, 12}, {0.75, -54, 0}, {12.5, 34, -15}}
	if got := telemetry.RouteSamples(samples); !reflect.DeepEqual(got, want) {
		t.Fatalf("got %v, want %v", got, want)
	}
	if got := telemetry.RouteSamples(nil); got == nil || len(got) != 0 {
		t.Fatalf("expected empty JSON array for a clip with no route, got %#v", got)
	}
}
