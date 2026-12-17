// Command clip-telemetry prints a recording's viewer telemetry as JSON.
// It uses the same extraction and route sampling as the onboard API.
package main

import (
	"context"
	"encoding/json"
	"flag"
	"fmt"
	"io"
	"os"

	"github.com/lubaxe/glovebox/internal/telemetry"
)

func extract(path string, route bool, out io.Writer) error {
	f, err := os.Open(path)
	if err != nil {
		return err
	}
	defer f.Close()
	info, err := f.Stat()
	if err != nil {
		return err
	}
	if !info.Mode().IsRegular() {
		return fmt.Errorf("expected a regular MP4 file")
	}
	result, err := telemetry.Extract(context.Background(), f, info.Size())
	if err != nil {
		return err
	}
	if route {
		return json.NewEncoder(out).Encode(telemetry.RouteSamples(result.Samples))
	}
	return json.NewEncoder(out).Encode(result)
}

func main() {
	route := flag.Bool("route", false, "return only [seconds, latitude, longitude] points")
	flag.Parse()
	if flag.NArg() != 1 {
		fmt.Fprintln(os.Stderr, "usage: clip-telemetry [--route] FILE.mp4")
		os.Exit(2)
	}
	if err := extract(flag.Arg(0), *route, os.Stdout); err != nil {
		fmt.Fprintln(os.Stderr, "clip-telemetry:", err)
		os.Exit(1)
	}
}
