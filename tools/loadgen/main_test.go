package main

import (
	"bufio"
	"encoding/json"
	"math"
	"math/rand"
	"strings"
	"testing"
	"time"
)

func TestPercentile(t *testing.T) {
	v := []float64{1, 2, 3, 4, 5, 6, 7, 8, 9, 10}
	if percentile(v, 0.5) != 5 || percentile(v, 0.99) != 10 || percentile(nil, 0.5) != 0 {
		t.Fatal("percentile")
	}
}

func TestReadResponse(t *testing.T) {
	r := bufio.NewReader(strings.NewReader("VALUE key1 0 3\r\nabc\r\nEND\r\nEND\r\nSERVER_ERROR x\r\n"))
	if err := readResponse(r); err != nil {
		t.Fatal(err)
	}
	if err := readResponse(r); err != nil {
		t.Fatal(err)
	}
	if err := readResponse(r); err == nil {
		t.Fatal("expected error")
	}
}

func TestSummarize(t *testing.T) {
	w := summarize([]float64{300, 100, 200, 400}, 4, 0, 0, 2*time.Second, time.Unix(10, 0))
	if w.P50 != 200 || w.Rps != 2 || w.Done != 4 || w.End != 10 {
		t.Fatalf("%+v", w)
	}
}

func TestBucketEdges(t *testing.T) {
	if histBuckets < 1700 || histBuckets > 1900 {
		t.Fatalf("expected about 1800 buckets from 1 us to 60 s, got %d", histBuckets)
	}
	for _, i := range []int{1, 7, 100, 500, 1234, histBuckets - 2} {
		edge := histBase * math.Pow(histGrowth, float64(i))
		if got := bucketIndex(edge * 1.0001); got != i {
			t.Fatalf("just above edge %d: got bucket %d", i, got)
		}
		if got := bucketIndex(edge * 0.9999); got != i-1 {
			t.Fatalf("just below edge %d: got bucket %d", i, got)
		}
	}
	if bucketIndex(0) != 0 || bucketIndex(-5) != 0 || bucketIndex(0.5) != 0 || bucketIndex(1.0) != 0 || bucketIndex(math.NaN()) != 0 {
		t.Fatal("values at or below the base belong in bucket 0")
	}
	if bucketIndex(histMaxUS) != histBuckets-1 || bucketIndex(1e12) != histBuckets-1 {
		t.Fatal("values at or above 60 s belong in the last bucket")
	}
}

func TestHistCountsSumToRequests(t *testing.T) {
	r := rand.New(rand.NewSource(1))
	lat := make([]float64, 12500)
	for i := range lat {
		lat[i] = math.Exp(math.Log(600) + 0.4*r.NormFloat64())
	}
	w := summarize(lat, 12500, 0, 0, 5*time.Second, time.Unix(10, 0))
	var total int64
	for _, c := range w.Hist.Counts {
		total += c
	}
	if total != w.Done || total != 12500 {
		t.Fatalf("counts sum %d, done %d", total, w.Done)
	}
	if len(w.Hist.Counts) >= len(lat) {
		t.Fatal("histogram should be sparse")
	}
}

func TestHistEmptyWindow(t *testing.T) {
	w := summarize(nil, 0, 0, 0, 5*time.Second, time.Unix(10, 0))
	if w.Hist == nil || len(w.Hist.Counts) != 0 || w.Done != 0 {
		t.Fatalf("%+v", w)
	}
}

func TestWindowJSONKeepsExistingFieldsAndAddsHist(t *testing.T) {
	w := summarize([]float64{300, 100, 200, 400}, 4, 0, 0, 2*time.Second, time.Unix(10, 0))
	raw, err := json.Marshal(w)
	if err != nil {
		t.Fatal(err)
	}
	var out map[string]json.RawMessage
	if err := json.Unmarshal(raw, &out); err != nil {
		t.Fatal(err)
	}
	for _, k := range []string{"window_end", "p50_us", "p99_us", "p999_us", "rps", "sent", "done", "errors", "dropped", "hist"} {
		if _, ok := out[k]; !ok {
			t.Fatalf("missing %s in %s", k, raw)
		}
	}
	var h struct {
		V      int              `json:"v"`
		BaseUS float64          `json:"base_us"`
		Growth float64          `json:"growth"`
		Counts map[string]int64 `json:"counts"`
	}
	if err := json.Unmarshal(out["hist"], &h); err != nil {
		t.Fatal(err)
	}
	if h.V != 1 || h.BaseUS != 1 || h.Growth != 1.01 || len(h.Counts) == 0 {
		t.Fatalf("%+v", h)
	}
}

func BenchmarkBuildHist(b *testing.B) {
	r := rand.New(rand.NewSource(1))
	lat := make([]float64, 12500)
	for i := range lat {
		lat[i] = math.Exp(math.Log(600) + 0.4*r.NormFloat64())
	}
	b.ResetTimer()
	for i := 0; i < b.N; i++ {
		buildHist(lat)
	}
}

func TestNonFiniteLatenciesAreCountedAsErrorsNotAsRequests(t *testing.T) {
	var s stats
	s.add(250)
	s.add(math.NaN())
	s.add(math.Inf(1))
	s.add(math.Inf(-1))
	lat, _, errs, _ := s.take()
	if len(lat) != 1 || errs != 3 {
		t.Fatalf("latencies %v, errors %d", lat, errs)
	}
	if bucketIndex(math.Inf(1)) != histBuckets-1 || bucketIndex(math.Inf(-1)) != 0 || bucketIndex(math.NaN()) != 0 {
		t.Fatal("the bucket function must not overflow on non-finite input")
	}
}
