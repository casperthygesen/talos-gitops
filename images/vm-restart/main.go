// vm-restart restarts the KubeVirt VMs of an allowlist when a person signs the request with a passkey. It listens on the loopback behind an
// Envoy sidecar that accepts only the SPIRE identity of the edge page; the Kubernetes rights of its ServiceAccount are the restart of those VMs.
package main

import (
	"context"
	"embed"
	"encoding/json"
	"log"
	"net/http"
	"os"
	"strings"
	"sync"
	"time"
)

//go:embed web/enroll.html
var web embed.FS

type config struct {
	VMs     []vmRef
	Passkey *Passkey
	Kube    vmAPI
}

func page(name string) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		b, _ := web.ReadFile(name)
		w.Header().Set("Content-Type", "text/html; charset=utf-8")
		_, _ = w.Write(b)
	}
}

func writeJSON(w http.ResponseWriter, code int, v any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(code)
	_ = json.NewEncoder(w).Encode(v)
}

func handler(cfg config) http.Handler {
	mux := http.NewServeMux()
	// creates a passkey and shows its public key, which goes into keys.pem; nothing is stored. The Update VMs page forwards it, so the passkey
	// belongs to the origin of that page
	mux.HandleFunc("GET /enroll", page("web/enroll.html"))
	mux.HandleFunc("GET /api/v1/restart/vms", func(w http.ResponseWriter, r *http.Request) {
		// one deadline for all VMs, asked at the same time, so a slow API server does not stack the page's polls
		ctx, cancel := context.WithTimeout(r.Context(), 8*time.Second)
		defer cancel()
		out := make([]vmStatus, len(cfg.VMs))
		var wg sync.WaitGroup
		for i, v := range cfg.VMs {
			wg.Add(1)
			go func() {
				defer wg.Done()
				st, err := cfg.Kube.Status(ctx, v)
				if err != nil {
					log.Printf("status of %s: %v", v, err)
					st.Error = "the state could not be read"
				}
				out[i] = st
			}()
		}
		wg.Wait()
		writeJSON(w, 200, map[string]any{"vms": out, "passkey": cfg.Passkey.Enabled()})
	})
	mux.HandleFunc("POST /api/v1/vms/{vm}/restart", func(w http.ResponseWriter, r *http.Request) {
		// a cross-site form cannot set this header
		if r.Header.Get("X-Requested-With") != "vm-restart" {
			http.Error(w, "missing X-Requested-With", http.StatusForbidden)
			return
		}
		var v vmRef
		for _, a := range cfg.VMs {
			if a.Alias == r.PathValue("vm") {
				v = a
			}
		}
		if v.Alias == "" {
			http.Error(w, "unknown VM", http.StatusNotFound)
			return
		}
		if err := cfg.Passkey.Check(r, v.Alias); err != nil {
			log.Printf("restart %s refused: %v", v, err)
			http.Error(w, "passkey: "+err.Error(), http.StatusForbidden)
			return
		}
		if err := cfg.Kube.Restart(r.Context(), v); err != nil {
			log.Printf("restart %s failed: %v", v, err)
			http.Error(w, "restart failed (see the log of the service)", http.StatusBadGateway)
			return
		}
		log.Printf("restart %s requested", v)
		writeJSON(w, 200, map[string]string{"restarted": v.Alias})
	})
	return secure(mux)
}

// secure sets the headers of a page that holds nothing but its own script.
func secure(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		h := w.Header()
		h.Set("Cache-Control", "no-store")
		h.Set("X-Content-Type-Options", "nosniff")
		// the pages of this service are the enroll page only
		h.Set("Content-Security-Policy", "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
		next.ServeHTTP(w, r)
	})
}

func env(k, d string) string {
	if v := os.Getenv(k); v != "" {
		return v
	}
	return d
}

func main() {
	vms, err := parseVMs(os.Getenv("VMS"))
	if err != nil {
		log.Fatal(err)
	}
	pk, err := NewPasskey(env("KEYS_FILE", "/etc/vm-restart/keys.pem"), os.Getenv("ORIGIN"))
	if err != nil {
		log.Fatal(err)
	}
	k, err := newKube()
	if err != nil {
		log.Fatal(err)
	}
	if !pk.Enabled() {
		log.Print("no passkey is enrolled: every restart is refused")
	}
	health := http.NewServeMux()
	health.HandleFunc("GET /healthz", func(w http.ResponseWriter, r *http.Request) { _, _ = w.Write([]byte("ok")) })
	go func() { log.Fatal(http.ListenAndServe(env("HEALTH_ADDR", ":9105"), health)) }()

	addr := env("LISTEN_ADDR", "127.0.0.1:8081")
	if !strings.HasPrefix(addr, "127.0.0.1:") {
		log.Fatal("LISTEN_ADDR must be on 127.0.0.1: only the Envoy sidecar may reach it")
	}
	srv := &http.Server{Addr: addr, Handler: handler(config{VMs: vms, Passkey: pk, Kube: k}), ReadHeaderTimeout: 10 * time.Second}
	log.Printf("listening on %s for %d VMs", addr, len(vms))
	log.Fatal(srv.ListenAndServe())
}

