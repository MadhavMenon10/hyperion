package main

import (
	"bufio"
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
