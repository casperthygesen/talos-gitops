package main

import (
	"context"
	"errors"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

type fakeKube struct {
	restarted []string
	failWith  error
	statusErr error
}

func (f *fakeKube) Status(_ context.Context, v vmRef) (vmStatus, error) {
	if f.statusErr != nil {
		return vmStatus{Alias: v.Alias}, f.statusErr
	}
	return vmStatus{Alias: v.Alias, State: "Running", RestartRequired: v.Name == "b"}, nil
}

func (f *fakeKube) Restart(_ context.Context, v vmRef) error {
	if f.failWith != nil {
		return f.failWith
	}
	f.restarted = append(f.restarted, v.String())
	return nil
}

var testVMs = []vmRef{{"vm-a", "ns", "a"}, {"vm-b", "ns", "b"}}

func post(h http.Handler, path string, sign func(*http.Request), header bool) *httptest.ResponseRecorder {
	req := httptest.NewRequest("POST", path, nil)
	if header {
		req.Header.Set("X-Requested-With", "vm-restart")
	}
	if sign != nil {
		sign(req)
	}
	rec := httptest.NewRecorder()
	h.ServeHTTP(rec, req)
	return rec
}

func TestRestartNeedsAPasskeyAndAKnownVM(t *testing.T) {
	p, sign := newPasskeyFixture(t)
	fk := &fakeKube{}
	h := handler(config{VMs: testVMs, Passkey: p, Kube: fk})

	if rec := post(h, "/api/v1/vms/vm-a/restart", nil, true); rec.Code != 403 {
		t.Fatalf("no passkey: want 403, got %d", rec.Code)
	}
	if rec := post(h, "/api/v1/vms/vm-a/restart", func(r *http.Request) { sign(r, "vm-a") }, false); rec.Code != 403 {
		t.Fatalf("no X-Requested-With: want 403, got %d", rec.Code)
	}
	// signed for another VM
	if rec := post(h, "/api/v1/vms/vm-a/restart", func(r *http.Request) { sign(r, "vm-b") }, true); rec.Code != 403 {
		t.Fatalf("signed for another VM: want 403, got %d", rec.Code)
	}
	// not on the allowlist, even with a valid signature
	if rec := post(h, "/api/v1/vms/vm-c/restart", func(r *http.Request) { sign(r, "vm-c") }, true); rec.Code != 404 {
		t.Fatalf("unknown VM: want 404, got %d", rec.Code)
	}
	if len(fk.restarted) != 0 {
		t.Fatalf("restarted without a valid request: %v", fk.restarted)
	}
	if rec := post(h, "/api/v1/vms/vm-a/restart", func(r *http.Request) { sign(r, "vm-a") }, true); rec.Code != 200 {
		t.Fatalf("valid request: want 200, got %d %q", rec.Code, rec.Body)
	}
	if len(fk.restarted) != 1 || fk.restarted[0] != "ns/a" {
		t.Fatalf("restarted %v, want ns/a", fk.restarted)
	}
}

func TestRestartWithoutAnEnrolledPasskeyIsRefused(t *testing.T) {
	fk := &fakeKube{}
	h := handler(config{VMs: testVMs, Passkey: mustPasskey(t, filepath.Join(t.TempDir(), "missing.pem"), testOrigin), Kube: fk})
	rec := post(h, "/api/v1/vms/vm-a/restart", nil, true)
	if rec.Code != 403 || !strings.Contains(rec.Body.String(), "no passkey is enrolled") || len(fk.restarted) != 0 {
		t.Fatalf("want 403 no passkey enrolled, got %d %q", rec.Code, rec.Body)
	}
}

func TestListAndPages(t *testing.T) {
	h := handler(config{VMs: testVMs, Passkey: mustPasskey(t, filepath.Join(t.TempDir(), "missing.pem"), testOrigin), Kube: &fakeKube{}})
	rec := httptest.NewRecorder()
	h.ServeHTTP(rec, httptest.NewRequest("GET", "/api/v1/restart/vms", nil))
	if rec.Code != 200 || !strings.Contains(rec.Body.String(), `"restartRequired":true`) || !strings.Contains(rec.Body.String(), `"passkey":false`) {
		t.Fatalf("list: %d %q", rec.Code, rec.Body)
	}
	for path, want := range map[string]string{"/enroll": "Create passkey"} {
		rec := httptest.NewRecorder()
		h.ServeHTTP(rec, httptest.NewRequest("GET", path, nil))
		if rec.Code != 200 || !strings.Contains(rec.Body.String(), want) {
			t.Fatalf("%s: %d", path, rec.Code)
		}
		if rec.Header().Get("Content-Security-Policy") == "" {
			t.Fatalf("%s: no CSP", path)
		}
	}
}

func TestParseVMs(t *testing.T) {
	got, err := parseVMs("x=a/b, y=c/d,")
	if err != nil || len(got) != 2 || got[1] != (vmRef{"y", "c", "d"}) {
		t.Fatalf("got %v, %v", got, err)
	}
	for _, bad := range []string{"", "a/b", "x=a", "x=a/b/c", "x=A/b", "x=a/../b", "x=a/b c", "x=a/b,x=c/d", "=a/b"} {
		if _, err := parseVMs(bad); err == nil {
			t.Fatalf("%q was accepted", bad)
		}
	}
}

func TestKubeCallsTheRestartSubresource(t *testing.T) {
	var method, path, auth string
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		method, path, auth = r.Method, r.URL.Path, r.Header.Get("Authorization")
		if r.Method == "GET" {
			_, _ = w.Write([]byte(`{"status":{"printableStatus":"Running","conditions":[{"type":"Ready","status":"True"},{"type":"RestartRequired","status":"True"}]}}`))
		}
	}))
	defer srv.Close()
	tok := filepath.Join(t.TempDir(), "token")
	if err := os.WriteFile(tok, []byte("secret\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	k := &kube{base: srv.URL, client: srv.Client(), tokenFile: tok}
	if err := k.Restart(context.Background(), vmRef{"vm-a", "ns", "a"}); err != nil {
		t.Fatal(err)
	}
	if method != "PUT" || path != "/apis/subresources.kubevirt.io/v1/namespaces/ns/virtualmachines/a/restart" || auth != "Bearer secret" {
		t.Fatalf("got %s %s %q", method, path, auth)
	}
	st, err := k.Status(context.Background(), vmRef{"vm-a", "ns", "a"})
	if err != nil || st.State != "Running" || !st.RestartRequired {
		t.Fatalf("status %+v, %v", st, err)
	}
	if method != "GET" || path != "/apis/kubevirt.io/v1/namespaces/ns/virtualmachines/a" {
		t.Fatalf("got %s %s", method, path)
	}
}

func TestAPIErrorsKeepTheKubernetesTextOffThePage(t *testing.T) {
	p, sign := newPasskeyFixture(t)
	secret := errors.New("the API server answered 403 for system:serviceaccount:x")
	h := handler(config{VMs: testVMs, Passkey: p, Kube: &fakeKube{failWith: secret, statusErr: secret}})

	rec := post(h, "/api/v1/vms/vm-a/restart", func(r *http.Request) { sign(r, "vm-a") }, true)
	if rec.Code != 502 || strings.Contains(rec.Body.String(), "403") {
		t.Fatalf("failed restart: want 502 without the API text, got %d %q", rec.Code, rec.Body)
	}

	list := httptest.NewRecorder()
	h.ServeHTTP(list, httptest.NewRequest("GET", "/api/v1/restart/vms", nil))
	if list.Code != 200 || strings.Contains(list.Body.String(), "403") || !strings.Contains(list.Body.String(), "could not be read") {
		t.Fatalf("failed status: want a fixed message, got %d %q", list.Code, list.Body)
	}
}
