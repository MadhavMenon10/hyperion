package main

import (
	"bufio"
	"encoding/json"
	"math"
	"math/rand"
	"net"
	"strings"
	"sync"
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
	if hit, err := readResponse(r); err != nil || !hit {
		t.Fatalf("a VALUE reply is a hit: hit %v err %v", hit, err)
	}
	if hit, err := readResponse(r); err != nil || hit {
		t.Fatalf("a bare END is a miss, not an error: hit %v err %v", hit, err)
	}
	if _, err := readResponse(r); err == nil {
		t.Fatal("expected error")
	}
}

func TestSummarize(t *testing.T) {
	w := summarize([]float64{300, 100, 200, 400}, 4, 0, 0, 0, 2*time.Second, time.Unix(10, 0))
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
	w := summarize(lat, 12500, 0, 0, 0, 5*time.Second, time.Unix(10, 0))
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
	w := summarize(nil, 0, 0, 0, 0, 5*time.Second, time.Unix(10, 0))
	if w.Hist == nil || len(w.Hist.Counts) != 0 || w.Done != 0 {
		t.Fatalf("%+v", w)
	}
}

func TestWindowJSONKeepsExistingFieldsAndAddsHist(t *testing.T) {
	w := summarize([]float64{300, 100, 200, 400}, 4, 0, 0, 0, 2*time.Second, time.Unix(10, 0))
	raw, err := json.Marshal(w)
	if err != nil {
		t.Fatal(err)
	}
	var out map[string]json.RawMessage
	if err := json.Unmarshal(raw, &out); err != nil {
		t.Fatal(err)
	}
	for _, k := range []string{"window_end", "p50_us", "p99_us", "p999_us", "rps", "sent", "done", "errors", "dropped", "misses", "hist"} {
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
	lat, _, errs, _, _ := s.take()
	if len(lat) != 1 || errs != 3 {
		t.Fatalf("latencies %v, errors %d", lat, errs)
	}
	if bucketIndex(math.Inf(1)) != histBuckets-1 || bucketIndex(math.Inf(-1)) != 0 || bucketIndex(math.NaN()) != 0 {
		t.Fatal("the bucket function must not overflow on non-finite input")
	}
}

func fakeMemcached(t *testing.T, dropFirstAfter int) (string, func() int) {
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	var mu sync.Mutex
	accepted := 0
	go func() {
		for {
			c, err := ln.Accept()
			if err != nil {
				return
			}
			mu.Lock()
			accepted++
			first := accepted == 1
			mu.Unlock()
			go func(c net.Conn, first bool) {
				defer c.Close()
				r := bufio.NewReader(c)
				served := 0
				for {
					if _, err := r.ReadString('\n'); err != nil {
						return
					}
					if first && served == dropFirstAfter {
						return
					}
					if _, err := c.Write([]byte("END\r\n")); err != nil {
						return
					}
					served++
				}
			}(c, first)
		}
	}()
	t.Cleanup(func() { ln.Close() })
	return ln.Addr().String(), func() int { mu.Lock(); defer mu.Unlock(); return accepted }
}

func TestRunConnReconnectsWhenTheServerDropsTheConnection(t *testing.T) {
	addr, accepted := fakeMemcached(t, 5)
	st := &stats{}
	stop := make(chan struct{})
	var wg sync.WaitGroup
	wg.Add(1)
	go runConn(addr, 2*time.Millisecond, 100, 1000, st, stop, &wg, 0)
	time.Sleep(600 * time.Millisecond)
	close(stop)
	wg.Wait()
	lat, sent, errs, dropped, misses := st.take()
	if accepted() < 2 {
		t.Fatalf("expected a reconnect, got %d connection(s)", accepted())
	}
	if len(lat) < 50 {
		t.Fatalf("expected responses after the reconnect, got %d (sent %d, errors %d)", len(lat), sent, errs)
	}
	if errs < 1 || dropped < 10 {
		t.Fatalf("the outage should show as errors and dropped sends: errors %d dropped %d", errs, dropped)
	}
	if misses != int64(len(lat)) {
		t.Fatalf("every reply from the empty fake server is a miss: misses %d, responses %d", misses, len(lat))
	}
}

func TestRunConnStopsWhileTheServerIsDown(t *testing.T) {
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	addr := ln.Addr().String()
	ln.Close()
	st := &stats{}
	stop := make(chan struct{})
	var wg sync.WaitGroup
	wg.Add(1)
	go runConn(addr, 2*time.Millisecond, 100, 1000, st, stop, &wg, 0)
	time.Sleep(250 * time.Millisecond)
	close(stop)
	finished := make(chan struct{})
	go func() { wg.Wait(); close(finished) }()
	select {
	case <-finished:
	case <-time.After(2 * time.Second):
		t.Fatal("runConn did not stop while the server was down")
	}
	_, _, errs, _, _ := st.take()
	if errs < 2 {
		t.Fatalf("each failed dial should count as an error, got %d", errs)
	}
}

func TestDialUntilWaitsForAServerThatStartsLate(t *testing.T) {
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	addr := ln.Addr().String()
	ln.Close()
	go func() {
		time.Sleep(1500 * time.Millisecond)
		late, err := net.Listen("tcp", addr)
		if err != nil {
			return
		}
		t.Cleanup(func() { late.Close() })
		c, err := late.Accept()
		if err == nil {
			c.Close()
		}
	}()
	conn, err := dialUntil(addr, 10*time.Second)
	if err != nil {
		t.Fatalf("expected a connection once the server started, got %v", err)
	}
	conn.Close()
}

func TestDialUntilGivesUpAfterItsWait(t *testing.T) {
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	addr := ln.Addr().String()
	ln.Close()
	start := time.Now()
	if _, err := dialUntil(addr, time.Second); err == nil {
		t.Fatal("expected an error with no server")
	}
	if time.Since(start) > 4*time.Second {
		t.Fatal("dialUntil waited far past its limit")
	}
}
