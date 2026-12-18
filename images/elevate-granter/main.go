// elevate-granter creates the short-lived ServiceAccount, RoleBinding and token behind the "Elevate Claude" page. It has no listener for requests:
// it reads request ConfigMaps and grants only when the request carries a WebAuthn assertion from a trusted key over its exact fields.
package main

import (
	"context"
	"crypto/ecdsa"
	"fmt"
	"log/slog"
	"net/http"
	"os"
	"os/signal"
	"sort"
	"strings"
	"sync"
	"syscall"
	"time"
)

type Metrics struct {
	mu sync.Mutex
	n  map[string]int
}

func (m *Metrics) Inc(result string) {
	m.mu.Lock()
	defer m.mu.Unlock()
	m.n[result]++
}

func (m *Metrics) write(w http.ResponseWriter) {
	m.mu.Lock()
	defer m.mu.Unlock()
	keys := make([]string, 0, len(m.n))
	for k := range m.n {
		keys = append(keys, k)
	}
	sort.Strings(keys)
	fmt.Fprintln(w, "# TYPE elevate_granter_requests_total counter")
	for _, k := range keys {
		fmt.Fprintf(w, "elevate_granter_requests_total{result=%q} %d\n", k, m.n[k])
	}
}

func env(k, def string) string {
	if v := os.Getenv(k); v != "" {
		return v
	}
	return def
}

func main() {
	keysPEM, err := os.ReadFile(env("KEYS_FILE", "/etc/elevate/keys.pem"))
	if err != nil {
		slog.Error("keys", "error", err)
		os.Exit(1)
	}
	// an empty file means nothing is enrolled yet: every grant is refused, a revoke still works
	var keys []*ecdsa.PublicKey
	if len(strings.TrimSpace(string(keysPEM))) > 0 {
		if keys, err = ParseKeys(keysPEM); err != nil {
			slog.Error("keys", "error", err)
			os.Exit(1)
		}
	}
	// the page's address: the Omni exposer URL (OMNI_URL, "%s" is the service prefix) unless ORIGIN is set
	origin := os.Getenv("ORIGIN")
	if origin == "" && os.Getenv("OMNI_URL") != "" && os.Getenv("PAGE_PREFIX") != "" {
		origin = strings.TrimSuffix(strings.ReplaceAll(os.Getenv("OMNI_URL"), "%s", os.Getenv("PAGE_PREFIX")), "/")
	}
	if !strings.HasPrefix(origin, "https://") {
		slog.Error("ORIGIN, or OMNI_URL with PAGE_PREFIX, must give the https origin of the page")
		os.Exit(1)
	}
	rpID := strings.TrimPrefix(origin, "https://")
	if i := strings.IndexAny(rpID, ":/"); i >= 0 {
		rpID = rpID[:i]
	}
	k, err := newKube()
	if err != nil {
		slog.Error("kube", "error", err)
		os.Exit(1)
	}
	m := &Metrics{n: map[string]int{}}
	g := &Granter{API: k, Verifier: &Verifier{Keys: keys, RPID: rpID, Origin: origin}, Namespace: env("REQUEST_NAMESPACE", "cockpit-system"), Now: time.Now, Metrics: m}

	mux := http.NewServeMux()
	mux.HandleFunc("/healthz", func(w http.ResponseWriter, _ *http.Request) { fmt.Fprintln(w, "ok") })
	mux.HandleFunc("/metrics", func(w http.ResponseWriter, _ *http.Request) { m.write(w) })
	go func() { _ = http.ListenAndServe(":4195", mux) }()

	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	slog.Info("started", "origin", origin, "keys", len(keys))
	for t := time.NewTicker(2 * time.Second); ; {
		select {
		case <-ctx.Done():
			return
		case <-t.C:
			if err := g.Sweep(ctx); err != nil {
				slog.Error("sweep", "error", err)
			}
		}
	}
}
