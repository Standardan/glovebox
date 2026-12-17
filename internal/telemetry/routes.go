package telemetry

import "math"

// RouteSamples keeps original media timestamps, at most two points per second. A
// whole drive's frame-by-frame telemetry would be expensive on Pi Wi-Fi.
func RouteSamples(samples []Sample) [][3]float64 {
	points := make([][3]float64, 0)
	for _, s := range samples {
		if !(s.Time >= 0 && !math.IsInf(s.Time, 1) && math.Abs(s.Latitude) <= 90 && math.Abs(s.Longitude) <= 180) ||
			(s.Latitude == 0 && s.Longitude == 0) {
			continue
		}
		if len(points) > 0 && s.Time-points[len(points)-1][0] < 0.5 {
			continue
		}
		points = append(points, [3]float64{s.Time, s.Latitude, s.Longitude})
	}
	return points
}
