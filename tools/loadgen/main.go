package main

import (
	"bufio"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"math"
	"net"
	"os"
	"sort"
	"strconv"
	"strings"
	"sync"
	"time"
)

const spin = 200 * time.Microsecond

const (
	histVersion = 1
	histBase    = 1.0
	histGrowth  = 1.01
	histMaxUS   = 60e6
)

var (
	histLogGrowth = math.Log(histGrowth)
	histBuckets   = int(math.Ceil(math.Log(histMaxUS/histBase) / histLogGrowth))
)

type histJSON struct {
	V      int           `json:"v"`
	BaseUS float64       `json:"base_us"`
	Growth float64       `json:"growth"`
	Counts map[int]int64 `json:"counts"`
}

func bucketIndex(us float64) int {
	if !(us > histBase) {
		return 0
	}
	if us >= histMaxUS {
		return histBuckets - 1
	}
	i := int(math.Log(us/histBase) / histLogGrowth)
	if i >= histBuckets {
		i = histBuckets - 1
	}
	return i
}

func buildHist(lat []float64) *histJSON {
	counts := make(map[int]int64)
	for _, us := range lat {
		counts[bucketIndex(us)]++
	}
	return &histJSON{V: histVersion, BaseUS: histBase, Growth: histGrowth, Counts: counts}
}

type window struct {
	End     int64     `json:"window_end"`
	P50     float64   `json:"p50_us"`
	P99     float64   `json:"p99_us"`
	P999    float64   `json:"p999_us"`
	Rps     float64   `json:"rps"`
	Sent    int64     `json:"sent"`
	Done    int64     `json:"done"`
	Errors  int64     `json:"errors"`
	Dropped int64     `json:"dropped"`
	Misses  int64     `json:"misses"`
	Hist    *histJSON `json:"hist"`
}

type stats struct {
	mu      sync.Mutex
	lat     []float64
	sent    int64
	errs    int64
	dropped int64
	misses  int64
}

func (s *stats) add(us float64) {
	s.mu.Lock()
	if math.IsNaN(us) || math.IsInf(us, 0) {
		s.errs++
	} else {
		s.lat = append(s.lat, us)
	}
	s.mu.Unlock()
}

func (s *stats) count(sent, errs, dropped int64) {
	s.mu.Lock()
	s.sent += sent
	s.errs += errs
	s.dropped += dropped
	s.mu.Unlock()
}

func (s *stats) miss() {
	s.mu.Lock()
	s.misses++
	s.mu.Unlock()
}

func (s *stats) take() ([]float64, int64, int64, int64, int64) {
	s.mu.Lock()
	defer s.mu.Unlock()
	lat, sent, errs, dropped, misses := s.lat, s.sent, s.errs, s.dropped, s.misses
	s.lat, s.sent, s.errs, s.dropped, s.misses = nil, 0, 0, 0, 0
	return lat, sent, errs, dropped, misses
}

func percentile(sorted []float64, q float64) float64 {
	if len(sorted) == 0 {
		return 0
	}
	i := int(math.Ceil(q*float64(len(sorted)))) - 1
	if i < 0 {
		i = 0
	}
	if i >= len(sorted) {
		i = len(sorted) - 1
	}
	return sorted[i]
}

func summarize(lat []float64, sent, errs, dropped, misses int64, span time.Duration, end time.Time) window {
	sort.Float64s(lat)
	return window{
		End:     end.Unix(),
		P50:     math.Round(percentile(lat, 0.50)*10) / 10,
		P99:     math.Round(percentile(lat, 0.99)*10) / 10,
		P999:    math.Round(percentile(lat, 0.999)*10) / 10,
		Rps:     math.Round(float64(len(lat))/span.Seconds()*10) / 10,
		Sent:    sent,
		Done:    int64(len(lat)),
		Errors:  errs,
		Dropped: dropped,
		Misses:  misses,
		Hist:    buildHist(lat),
	}
}

func readResponse(r *bufio.Reader) (bool, error) {
	line, err := r.ReadString('\n')
	if err != nil {
		return false, err
	}
	if strings.HasPrefix(line, "END") {
		return false, nil
	}
	if !strings.HasPrefix(line, "VALUE ") {
		return false, fmt.Errorf("unexpected reply %q", strings.TrimSpace(line))
	}
	fields := strings.Fields(line)
	if len(fields) < 4 {
		return false, fmt.Errorf("bad VALUE line %q", strings.TrimSpace(line))
	}
	n, err := strconv.Atoi(fields[3])
	if err != nil || n < 0 || n > 1<<20 {
		return false, errors.New("bad value length")
	}
	if _, err := io.CopyN(io.Discard, r, int64(n)+2); err != nil {
		return false, err
	}
	end, err := r.ReadString('\n')
	if err != nil {
		return false, err
	}
	if !strings.HasPrefix(end, "END") {
		return false, fmt.Errorf("missing END, got %q", strings.TrimSpace(end))
	}
	return true, nil
}

const populateDialWait = 30 * time.Second

func dialUntil(addr string, wait time.Duration) (net.Conn, error) {
	deadline := time.Now().Add(wait)
	for {
		conn, err := net.DialTimeout("tcp", addr, 5*time.Second)
		if err == nil || time.Now().After(deadline) {
			return conn, err
		}
		time.Sleep(500 * time.Millisecond)
	}
}

func populate(addr string, keys, size int) error {
	conn, err := dialUntil(addr, populateDialWait)
	if err != nil {
		return err
	}
	defer conn.Close()
	w := bufio.NewWriter(conn)
	r := bufio.NewReader(conn)
	value := strings.Repeat("x", size)
	for i := 0; i < keys; i++ {
		fmt.Fprintf(w, "set key%d 0 0 %d\r\n%s\r\n", i, size, value)
		if i%100 == 99 || i == keys-1 {
			if err := w.Flush(); err != nil {
				return err
			}
			n := i%100 + 1
			for j := 0; j < n; j++ {
				line, err := r.ReadString('\n')
				if err != nil {
					return err
				}
				if !strings.HasPrefix(line, "STORED") {
					return fmt.Errorf("set failed: %q", strings.TrimSpace(line))
				}
			}
		}
	}
	return nil
}

const reconnectWait = 100 * time.Millisecond

func pause(stop <-chan struct{}, d time.Duration) bool {
	select {
	case <-stop:
		return false
	case <-time.After(d):
		return true
	}
}

func runConn(addr string, interval time.Duration, keys, maxOutstanding int, st *stats, stop <-chan struct{}, wg *sync.WaitGroup, offset int) {
	defer wg.Done()
	next := time.Now().Add(time.Duration(offset) * interval / 64)
	k := offset
	for {
		conn, err := net.DialTimeout("tcp", addr, 5*time.Second)
		if err == nil {
			stopped := serveConn(conn, interval, keys, maxOutstanding, st, stop, &next, &k)
			conn.Close()
			if stopped {
				return
			}
		} else {
			st.count(0, 1, 0)
		}
		if !pause(stop, reconnectWait) {
			return
		}
		if now := time.Now(); now.After(next) {
			missed := int64(now.Sub(next) / interval)
			st.count(0, 0, missed)
			next = next.Add(time.Duration(missed) * interval)
		}
	}
}

func serveConn(conn net.Conn, interval time.Duration, keys, maxOutstanding int, st *stats, stop <-chan struct{}, next *time.Time, k *int) bool {
	pending := make(chan time.Time, maxOutstanding)
	done := make(chan struct{})
	go func() {
		defer close(done)
		r := bufio.NewReaderSize(conn, 64*1024)
		for t := range pending {
			hit, err := readResponse(r)
			if err != nil {
				st.count(0, 1, 0)
				conn.Close()
				for range pending {
				}
				return
			}
			st.add(float64(time.Since(t).Nanoseconds()) / 1000.0)
			if !hit {
				st.miss()
			}
		}
	}()
	w := bufio.NewWriter(conn)
	for {
		select {
		case <-stop:
			close(pending)
			<-done
			return true
		case <-done:
			close(pending)
			return false
		default:
		}
		if d := time.Until(*next); d > spin {
			time.Sleep(d - spin)
		}
		for time.Now().Before(*next) {
		}
		select {
		case pending <- *next:
		default:
			st.count(0, 0, 1)
			*next = next.Add(interval)
			continue
		}
		fmt.Fprintf(w, "get key%d\r\n", *k%keys)
		if err := w.Flush(); err != nil {
			st.count(1, 1, 0)
			close(pending)
			<-done
			return false
		}
		st.count(1, 0, 0)
		*k++
		*next = next.Add(interval)
	}
}

func main() {
	addr := flag.String("addr", "127.0.0.1:11211", "memcached address")
	rate := flag.Float64("rate", 20000, "target requests per second, open loop")
	conns := flag.Int("conns", 8, "connections")
	keys := flag.Int("keys", 10000, "distinct keys")
	size := flag.Int("value-size", 100, "value size in bytes")
	span := flag.Duration("window", 5*time.Second, "window length")
	duration := flag.Duration("duration", 0, "total run time, 0 runs until stopped")
	out := flag.String("out", "", "append one JSON line per window to this file, default stdout")
	skipPopulate := flag.Bool("skip-populate", false, "do not preload keys")
	flag.Parse()
	if *rate <= 0 || *conns <= 0 || *keys <= 0 {
		fmt.Fprintln(os.Stderr, "rate, conns and keys must be positive")
		os.Exit(2)
	}
	if !*skipPopulate {
		if err := populate(*addr, *keys, *size); err != nil {
			fmt.Fprintln(os.Stderr, "populate:", err)
			os.Exit(1)
		}
	}
	sink := os.Stdout
	if *out != "" {
		f, err := os.OpenFile(*out, os.O_APPEND|os.O_CREATE|os.O_WRONLY, 0o644)
		if err != nil {
			fmt.Fprintln(os.Stderr, "open output:", err)
			os.Exit(1)
		}
		defer f.Close()
		sink = f
	}
	enc := json.NewEncoder(sink)
	interval := time.Duration(float64(time.Second) * float64(*conns) / *rate)
	st := &stats{}
	stop := make(chan struct{})
	var wg sync.WaitGroup
	for i := 0; i < *conns; i++ {
		wg.Add(1)
		go runConn(*addr, interval, *keys, 200000, st, stop, &wg, i)
	}
	start := time.Now()
	ticker := time.NewTicker(*span)
	defer ticker.Stop()
	last := start
	for now := range ticker.C {
		lat, sent, errs, dropped, misses := st.take()
		if err := enc.Encode(summarize(lat, sent, errs, dropped, misses, now.Sub(last), now)); err != nil {
			fmt.Fprintln(os.Stderr, "write:", err)
		}
		last = now
		if *duration > 0 && now.Sub(start) >= *duration {
			break
		}
	}
	close(stop)
	wg.Wait()
}
