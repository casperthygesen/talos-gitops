// flux-hook-relay stands in front of the Flux notification-controller Receiver. It runs in the edge zone: it verifies the GitHub
// signature itself and forwards only a signed ping or package event, unchanged, to the Receiver in core. Standard library only.
package main

import (
	"bytes"
	"context"
	"crypto/hmac"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"io"
	"log"
	"net/http"
	"os"
	"strconv"
	"strings"
	"time"
)

type relay struct {
	secret     []byte
	upstream   string // base URL of the Receiver Service, no trailing slash
	maxBody    int64
	events     map[string]bool
	inflight   chan struct{}
	client     *http.Client
	pathPrefix string
}

// forwarded is every header that reaches the Receiver. Nothing else the caller sent does.
var forwarded = []string{"Content-Type", "X-GitHub-Event", "X-GitHub-Delivery", "X-Hub-Signature-256"}

func (r *relay) ServeHTTP(w http.ResponseWriter, req *http.Request) {
	// The path of the Receiver is derived from its token and acts as a secret: it is never logged.
	if !strings.HasPrefix(req.URL.Path, r.pathPrefix) {
		http.NotFound(w, req)
		return
	}
	if req.Method != http.MethodPost {
		w.Header().Set("Allow", http.MethodPost)
		http.Error(w, "method not allowed", http.StatusMethodNotAllowed)
		return
	}
	select {
	case r.inflight <- struct{}{}:
		defer func() { <-r.inflight }()
	default:
		http.Error(w, "busy", http.StatusServiceUnavailable)
		return
	}

	body, err := io.ReadAll(http.MaxBytesReader(w, req.Body, r.maxBody))
	if err != nil {
		var tooLarge *http.MaxBytesError
		if errors.As(err, &tooLarge) {
			http.Error(w, "payload too large", http.StatusRequestEntityTooLarge)
			return
		}
		http.Error(w, "bad request", http.StatusBadRequest)
		return
	}
	if !r.validSignature(body, req.Header.Get("X-Hub-Signature-256")) {
		log.Printf("rejected: bad signature, delivery=%q", sanitize(req.Header.Get("X-GitHub-Delivery")))
		http.Error(w, "unauthorized", http.StatusUnauthorized)
		return
	}
	event := req.Header.Get("X-GitHub-Event")
	if !r.events[event] {
		http.Error(w, "event not accepted", http.StatusBadRequest)
		return
	}

	ctx, cancel := context.WithTimeout(req.Context(), 10*time.Second)
	defer cancel()
	out, err := http.NewRequestWithContext(ctx, http.MethodPost, r.upstream+req.URL.Path, bytes.NewReader(body))
	if err != nil {
		http.Error(w, "bad gateway", http.StatusBadGateway)
		return
	}
	for _, h := range forwarded {
		if v := req.Header.Get(h); v != "" {
			out.Header.Set(h, v)
		}
	}
	resp, err := r.client.Do(out)
	if err != nil {
		log.Printf("upstream error: event=%s delivery=%q", event, sanitize(req.Header.Get("X-GitHub-Delivery")))
		http.Error(w, "bad gateway", http.StatusBadGateway)
		return
	}
	defer resp.Body.Close()
	_, _ = io.Copy(io.Discard, io.LimitReader(resp.Body, 1<<16))
	if resp.StatusCode < 200 || resp.StatusCode > 299 {
		log.Printf("upstream status %d: event=%s delivery=%q", resp.StatusCode, event, sanitize(req.Header.Get("X-GitHub-Delivery")))
		http.Error(w, "bad gateway", http.StatusBadGateway)
		return
	}
	log.Printf("forwarded: event=%s delivery=%q", event, sanitize(req.Header.Get("X-GitHub-Delivery")))
	w.WriteHeader(http.StatusOK)
}

func (r *relay) validSignature(body []byte, header string) bool {
	hexSum, ok := strings.CutPrefix(header, "sha256=")
	if !ok {
		return false
	}
	got, err := hex.DecodeString(hexSum)
	if err != nil {
		return false
	}
	mac := hmac.New(sha256.New, r.secret)
	mac.Write(body)
	return hmac.Equal(got, mac.Sum(nil))
}

// sanitize keeps a header value that goes into a log line to a short, printable string.
func sanitize(s string) string {
	if len(s) > 64 {
		s = s[:64]
	}
	return strings.Map(func(r rune) rune {
		if r < 0x20 || r > 0x7e {
			return '_'
		}
		return r
	}, s)
}

func env(key, def string) string {
	if v := os.Getenv(key); v != "" {
		return v
	}
	return def
}

func envInt(key string, def int64) int64 {
	if v := os.Getenv(key); v != "" {
		if n, err := strconv.ParseInt(v, 10, 64); err == nil && n > 0 {
			return n
		}
		log.Fatalf("%s must be a positive integer", key)
	}
	return def
}

func main() {
	secret, err := os.ReadFile(env("WEBHOOK_SECRET_FILE", "/secrets/token"))
	if err != nil || len(secret) == 0 {
		log.Fatal("the webhook secret file is missing or empty")
	}
	upstream := strings.TrimRight(env("UPSTREAM_URL", ""), "/")
	if upstream == "" {
		log.Fatal("UPSTREAM_URL is required")
	}
	events := map[string]bool{}
	for _, e := range strings.Split(env("ALLOWED_EVENTS", "ping,package"), ",") {
		events[strings.TrimSpace(e)] = true
	}
	r := &relay{
		secret:   secret,
		upstream: upstream,
		maxBody:  envInt("MAX_BODY_BYTES", 1<<20),
		events:   events,
		inflight: make(chan struct{}, envInt("MAX_INFLIGHT", 4)),
		client: &http.Client{
			Timeout:       10 * time.Second,
			CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse },
		},
		pathPrefix: env("PATH_PREFIX", "/hook/"),
	}

	// Probes and the public port are separate listeners, so the probe path is never reachable through Traefik.
	health := http.NewServeMux()
	health.HandleFunc("/healthz", func(w http.ResponseWriter, _ *http.Request) { w.WriteHeader(http.StatusOK) })
	go func() {
		srv := &http.Server{Addr: env("HEALTH_ADDR", ":8081"), Handler: health, ReadHeaderTimeout: 5 * time.Second}
		log.Fatal(srv.ListenAndServe())
	}()

	srv := &http.Server{
		Addr:              env("LISTEN_ADDR", ":8080"),
		Handler:           r,
		ReadHeaderTimeout: 5 * time.Second,
		ReadTimeout:       15 * time.Second,
		WriteTimeout:      15 * time.Second,
		IdleTimeout:       30 * time.Second,
		MaxHeaderBytes:    16 << 10,
	}
	log.Fatal(srv.ListenAndServe())
}
