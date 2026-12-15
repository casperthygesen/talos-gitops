package main

import (
	"crypto/hmac"
	"crypto/sha256"
	"encoding/hex"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

const testSecret = "s3cret"

func sign(body string) string {
	m := hmac.New(sha256.New, []byte(testSecret))
	m.Write([]byte(body))
	return "sha256=" + hex.EncodeToString(m.Sum(nil))
}

type captured struct {
	path   string
	body   string
	header http.Header
	calls  int
}

func newRelay(t *testing.T, status int) (*relay, *captured) {
	t.Helper()
	c := &captured{}
	up := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		b, _ := io.ReadAll(r.Body)
		c.path, c.body, c.header = r.URL.Path, string(b), r.Header.Clone()
		c.calls++
		w.WriteHeader(status)
	}))
	t.Cleanup(up.Close)
	return &relay{
		secret:     []byte(testSecret),
		upstream:   up.URL,
		maxBody:    1024,
		events:     map[string]bool{"ping": true, "package": true},
		inflight:   make(chan struct{}, 2),
		client:     up.Client(),
		pathPrefix: "/hook/",
	}, c
}

func do(r *relay, method, path, body string, h map[string]string) *httptest.ResponseRecorder {
	req := httptest.NewRequest(method, path, strings.NewReader(body))
	for k, v := range h {
		req.Header.Set(k, v)
	}
	w := httptest.NewRecorder()
	r.ServeHTTP(w, req)
	return w
}

func TestForwardsSignedEventUnchanged(t *testing.T) {
	r, c := newRelay(t, 200)
	body := `{"zen":"x"}`
	w := do(r, "POST", "/hook/abc", body, map[string]string{
		"X-Hub-Signature-256": sign(body), "X-GitHub-Event": "ping", "X-GitHub-Delivery": "d1",
		"Content-Type": "application/json", "X-Forwarded-For": "1.2.3.4", "Cookie": "a=b",
	})
	if w.Code != 200 || c.calls != 1 {
		t.Fatalf("code=%d calls=%d", w.Code, c.calls)
	}
	if c.path != "/hook/abc" || c.body != body {
		t.Fatalf("path=%q body=%q", c.path, c.body)
	}
	if c.header.Get("X-Forwarded-For") != "" || c.header.Get("Cookie") != "" {
		t.Fatalf("headers leaked: %v", c.header)
	}
	if c.header.Get("X-Hub-Signature-256") != sign(body) || c.header.Get("X-GitHub-Event") != "ping" {
		t.Fatalf("missing forwarded headers: %v", c.header)
	}
}

func TestRejects(t *testing.T) {
	body := `{}`
	good := map[string]string{"X-Hub-Signature-256": sign(body), "X-GitHub-Event": "package"}
	cases := []struct {
		name   string
		method string
		path   string
		body   string
		h      map[string]string
		want   int
	}{
		{"wrong path", "POST", "/other", body, good, 404},
		{"get", "GET", "/hook/x", "", good, 405},
		{"no signature", "POST", "/hook/x", body, map[string]string{"X-GitHub-Event": "ping"}, 401},
		{"bad signature", "POST", "/hook/x", body, map[string]string{"X-Hub-Signature-256": sign("other"), "X-GitHub-Event": "ping"}, 401},
		{"not hex", "POST", "/hook/x", body, map[string]string{"X-Hub-Signature-256": "sha256=zz", "X-GitHub-Event": "ping"}, 401},
		{"sha1 only", "POST", "/hook/x", body, map[string]string{"X-Hub-Signature": "sha1=00", "X-GitHub-Event": "ping"}, 401},
		{"event not accepted", "POST", "/hook/x", body, map[string]string{"X-Hub-Signature-256": sign(body), "X-GitHub-Event": "push"}, 400},
		{"too large", "POST", "/hook/x", strings.Repeat("a", 2000), map[string]string{"X-Hub-Signature-256": sign(strings.Repeat("a", 2000)), "X-GitHub-Event": "ping"}, 413},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			r, c := newRelay(t, 200)
			if w := do(r, tc.method, tc.path, tc.body, tc.h); w.Code != tc.want {
				t.Fatalf("code=%d want %d", w.Code, tc.want)
			}
			if c.calls != 0 {
				t.Fatal("reached the upstream")
			}
		})
	}
}

func TestUpstreamFailureIsBadGateway(t *testing.T) {
	r, _ := newRelay(t, 500)
	body := `{}`
	w := do(r, "POST", "/hook/x", body, map[string]string{"X-Hub-Signature-256": sign(body), "X-GitHub-Event": "ping"})
	if w.Code != 502 {
		t.Fatalf("code=%d", w.Code)
	}
}

func TestBusyWhenAtConcurrencyLimit(t *testing.T) {
	r, _ := newRelay(t, 200)
	r.inflight <- struct{}{}
	r.inflight <- struct{}{}
	if w := do(r, "POST", "/hook/x", `{}`, nil); w.Code != 503 {
		t.Fatalf("code=%d", w.Code)
	}
}
