// fileserver: a small file server on an S3 bucket in three modes, one container each in the same pod (see README.md).
//
//	--mode=public  GET /<name> from the public/ prefix of the bucket, read-only
//	--mode=admin   admin page and JSON API, reached through the Omni service exposer
//	--mode=upload  PUT /v1/files/<name> for CI, authenticated with a bearer token from a mounted Secret
//
// The token Secret is written by a CronJob (k8s/apps/fileserver); the app only reads it.
package main

import (
	"context"
	"flag"
	"fmt"
	"log/slog"
	"net"
	"net/http"
	"os"
	"os/signal"
	"strconv"
	"strings"
	"syscall"
	"time"
)

func env(key, def string) string {
	if v := os.Getenv(key); v != "" {
		return v
	}
	return def
}

func envInt(key string, def int64) int64 {
	v := os.Getenv(key)
	if v == "" {
		return def
	}
	n, err := strconv.ParseInt(v, 10, 64)
	if err != nil || n < 0 {
		slog.Error("invalid number", "env", key, "value", v)
		os.Exit(2)
	}
	return n
}

// The token directory may not exist before the first rotation: uploads are refused until it does.
func tokenAuth() *TokenAuth { return NewTokenAuth(env("TOKEN_DIR", "/var/run/fileserver-token")) }

func main() {
	mode := flag.String("mode", "", "public, admin or upload")
	flag.Parse()

	maxBytes := envInt("MAX_FILE_BYTES", 8<<30)
	cfg := s3Config{
		Endpoint:  os.Getenv("S3_ENDPOINT"),
		Region:    env("S3_REGION", "garage"),
		Bucket:    os.Getenv("S3_BUCKET"),
		AccessKey: os.Getenv("S3_ACCESS_KEY_ID"),
		SecretKey: os.Getenv("S3_SECRET_ACCESS_KEY"),
	}
	healthAddr := env("HEALTH_ADDR", ":9102")

	var handler http.Handler
	var addr string
	var store *Store
	switch *mode {
	case "public":
		s, err := NewStore(cfg)
		fatal(err)
		handler, addr = publicHandler(s), env("LISTEN_ADDR", ":8080")
	case "admin":
		s, err := NewStore(cfg)
		fatal(err)
		a := tokenAuth()
		m.addCollector(storeCollector(s))
		m.addCollector(tokenCollector(a))
		pk, err := NewPasskey(env("KEYS_FILE", "/etc/fileserver/keys.pem"), os.Getenv("ORIGIN"))
		fatal(err)
		acfg := adminConfig{Passkey: pk, PublicURL: strings.TrimRight(os.Getenv("PUBLIC_URL"), "/"), UploadURL: strings.TrimRight(os.Getenv("UPLOAD_URL"), "/"), QuotaBytes: envInt("QUOTA_BYTES", 0)}
		handler, addr = adminHandler(s, a, maxBytes, acfg), env("LISTEN_ADDR", ":8081")
	case "upload":
		s, err := NewStore(cfg)
		fatal(err)
		store = s
		a := tokenAuth()
		m.addCollector(storeCollector(s))
		m.addCollector(tokenCollector(a))
		handler, addr = uploadHandler(s, a, maxBytes), env("LISTEN_ADDR", ":8082")
	default:
		fatal(fmt.Errorf("--mode must be public, admin or upload"))
	}
	// no read/write timeout: files are several GiB; header and idle timeouts still bound slow clients
	// No overall read/write timeout: images are several GiB. Header and idle timeouts still bound slow clients.
	srv := &http.Server{Addr: addr, Handler: m.instrument(*mode, handler), ReadHeaderTimeout: 10 * time.Second, IdleTimeout: 2 * time.Minute}
	health := &http.Server{Addr: healthAddr, ReadHeaderTimeout: 5 * time.Second, Handler: http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/healthz":
			_, _ = w.Write([]byte("ok\n"))
		case "/metrics":
			m.ServeHTTP(w, r)
		default:
			http.NotFound(w, r)
		}
	})}

	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGTERM, os.Interrupt)
	defer stop()
	errc := make(chan error, 3)
	go func() { errc <- srv.ListenAndServe() }()
	// upload mode only: a second listener without the token check, for the mTLS sidecar that authenticates the caller; it must stay on the loopback
	var trusted *http.Server
	if ta := os.Getenv("TRUSTED_LISTEN_ADDR"); *mode == "upload" && ta != "" {
		fatal(checkLoopback(ta))
		trusted = &http.Server{Addr: ta, Handler: m.instrument(*mode, uploadHandler(store, nil, maxBytes)), ReadHeaderTimeout: 10 * time.Second, IdleTimeout: 2 * time.Minute}
		go func() { errc <- trusted.ListenAndServe() }()
	}
	go func() { errc <- health.ListenAndServe() }()
	slog.Info("listening", "mode", *mode, "addr", addr)

	select {
	case err := <-errc:
		fatal(err)
	case <-ctx.Done():
	}
	shutdown, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()
	_ = srv.Shutdown(shutdown)
	if trusted != nil {
		_ = trusted.Shutdown(shutdown)
	}
	_ = health.Shutdown(shutdown)
}

// checkLoopback accepts only host:port with a loopback IP, so the listener without the token check cannot bind to the pod network.
func checkLoopback(addr string) error {
	host, _, err := net.SplitHostPort(addr)
	if err != nil {
		return fmt.Errorf("TRUSTED_LISTEN_ADDR: %w", err)
	}
	if ip := net.ParseIP(host); ip == nil || !ip.IsLoopback() {
		return fmt.Errorf("TRUSTED_LISTEN_ADDR must be a loopback address such as 127.0.0.1:8083, got %q", addr)
	}
	return nil
}

func fatal(err error) {
	if err != nil {
		slog.Error("fatal", "err", err)
		os.Exit(1)
	}
}
