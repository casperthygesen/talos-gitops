package main

import (
	"context"
	"encoding/json"
	"fmt"
	"strings"
	"testing"
	"time"
)

// fakeAPI keeps ConfigMaps in memory and records every other call.
type fakeAPI struct {
	cms   map[string]*configMap
	calls []string
	fail  string // a path fragment that answers 403
}

func newFakeAPI(now time.Time) *fakeAPI {
	f := &fakeAPI{cms: map[string]*configMap{}}
	f.put("claude-elevate-limits", map[string]string{"ops": "60", "storage": "15"}, now, false)
	return f
}

func (f *fakeAPI) put(name string, data map[string]string, created time.Time, req bool) {
	cm := &configMap{Data: data}
	cm.Metadata.Name = name
	cm.Metadata.CreationTimestamp = created
	f.cms[name] = cm
}

func (f *fakeAPI) Do(_ context.Context, method, path, _ string, body []byte) (int, []byte, error) {
	const p = "/api/v1/namespaces/cockpit-system/configmaps"
	switch {
	case method == "GET" && strings.HasPrefix(path, p+"?"):
		var items []*configMap
		for n, cm := range f.cms {
			if n != "claude-elevate-limits" {
				items = append(items, cm)
			}
		}
		b, _ := json.Marshal(map[string]any{"items": items})
		return 200, b, nil
	case method == "GET" && strings.HasPrefix(path, p+"/"):
		cm, ok := f.cms[strings.TrimPrefix(path, p+"/")]
		if !ok {
			return 404, nil, nil
		}
		b, _ := json.Marshal(cm)
		return 200, b, nil
	case method == "PATCH" && strings.HasPrefix(path, p+"/"):
		cm := f.cms[strings.TrimPrefix(path, p+"/")]
		var patch struct{ Data map[string]string }
		_ = json.Unmarshal(body, &patch)
		for k, v := range patch.Data {
			cm.Data[k] = v
		}
		return 200, []byte("{}"), nil
	case method == "DELETE" && strings.HasPrefix(path, p+"/"):
		delete(f.cms, strings.TrimPrefix(path, p+"/"))
		return 200, []byte("{}"), nil
	}
	f.calls = append(f.calls, method+" "+path)
	if f.fail != "" && strings.Contains(path, f.fail) {
		return 403, []byte(`{"message":"denied by policy"}`), nil
	}
	if strings.HasSuffix(path, "/token") {
		return 201, []byte(`{"status":{"token":"tok","expirationTimestamp":"2030-01-01T00:00:00Z"}}`), nil
	}
	if method == "DELETE" {
		return 404, nil, nil
	}
	return 200, []byte("{}"), nil
}

func requestData(f fixture, t *testing.T, now time.Time, tier, ns string, minutes int, nonce string) map[string]string {
	r := Request{Tier: tier, Namespace: ns, Minutes: minutes, Nonce: nonce, Issued: now.Unix()}
	a := f.sign(t, r.Challenge(), testOrigin, testRPID, 0x05)
	return map[string]string{
		"action": "grant", "tier": tier, "namespace": ns, "minutes": fmt.Sprint(minutes), "nonce": nonce, "issued": fmt.Sprint(r.Issued),
		"authenticatorData": b64(a.AuthenticatorData), "clientDataJSON": b64(a.ClientDataJSON), "signature": b64(a.Signature),
	}
}

func setup(t *testing.T) (fixture, *fakeAPI, *Granter, time.Time) {
	now := time.Date(2030, 1, 1, 0, 0, 0, 0, time.UTC)
	f := newFixture(t)
	api := newFakeAPI(now)
	return f, api, &Granter{API: api, Verifier: f.v, Namespace: "cockpit-system", Now: func() time.Time { return now }, Metrics: &Metrics{n: map[string]int{}}}, now
}

const nonce1, nonce2 = "0123456789abcdef0123456789abcdef", "fedcba9876543210fedcba9876543210"

func TestGrant(t *testing.T) {
	f, api, g, now := setup(t)
	api.put("elevate-req-"+nonce1, requestData(f, t, now, "ops", "adguard-system", 30, nonce1), now, true)
	if err := g.Sweep(context.Background()); err != nil {
		t.Fatal(err)
	}
	d := api.cms["elevate-req-"+nonce1].Data
	if d["status"] != "granted" || d["until"] != "2030-01-01T00:00:00Z" {
		t.Fatalf("got %v", d)
	}
	joined := strings.Join(api.calls, "\n")
	for _, want := range []string{"/serviceaccounts/claude-elevate-ops", "/rolebindings/claude-elevate-ops", "/token", "/namespaces/claude-system/secrets/claude-elevated-kubeconfigs"} {
		if !strings.Contains(joined, want) {
			t.Errorf("no call to %s in\n%s", want, joined)
		}
	}
}

func TestDenied(t *testing.T) {
	f, api, g, now := setup(t)
	signed := requestData(f, t, now, "ops", "adguard-system", 30, nonce1)

	tampered := map[string]string{}
	for k, v := range signed {
		tampered[k] = v
	}
	tampered["namespace"] = "flux-system"
	tampered["nonce"] = nonce2
	over := requestData(f, t, now, "storage", "adguard-system", 60, "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa")
	old := requestData(f, t, now.Add(-time.Hour), "ops", "adguard-system", 30, "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb")
	unsigned := map[string]string{"action": "grant", "tier": "ops", "namespace": "adguard-system", "minutes": "30", "nonce": "cccccccccccccccccccccccccccccccc", "issued": fmt.Sprint(now.Unix()), "authenticatorData": "AA", "clientDataJSON": "AA", "signature": "AA"}

	api.put("elevate-req-"+nonce2, tampered, now, true)
	api.put("elevate-req-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", over, now, true)
	api.put("elevate-req-bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb", old, now, true)
	api.put("elevate-req-cccccccccccccccccccccccccccccccc", unsigned, now, true)
	if err := g.Sweep(context.Background()); err != nil {
		t.Fatal(err)
	}
	for n, cm := range api.cms {
		if n != "claude-elevate-limits" && cm.Data["status"] != "denied" {
			t.Errorf("%s: status %q, message %q", n, cm.Data["status"], cm.Data["message"])
		}
	}
	if len(api.calls) != 0 {
		t.Errorf("a denied request reached the API: %v", api.calls)
	}
}

func TestReplayAndRevoke(t *testing.T) {
	f, api, g, now := setup(t)
	api.put("elevate-req-"+nonce1, requestData(f, t, now, "ops", "adguard-system", 30, nonce1), now, true)
	if err := g.Sweep(context.Background()); err != nil {
		t.Fatal(err)
	}
	// the same nonce again, as if the ConfigMap had been deleted and created anew
	api.put("elevate-req-"+nonce1, requestData(f, t, now, "ops", "adguard-system", 30, nonce1), now, true)
	api.calls = nil
	if err := g.Sweep(context.Background()); err != nil {
		t.Fatal(err)
	}
	if s := api.cms["elevate-req-"+nonce1].Data["status"]; s != "denied" || len(api.calls) != 0 {
		t.Errorf("replay: status %q, calls %v", s, api.calls)
	}

	api.put("elevate-req-"+nonce2, map[string]string{"action": "revoke", "tier": "ops", "namespace": "adguard-system", "nonce": nonce2, "issued": fmt.Sprint(now.Unix())}, now, true)
	if err := g.Sweep(context.Background()); err != nil {
		t.Fatal(err)
	}
	if s := api.cms["elevate-req-"+nonce2].Data["status"]; s != "revoked" {
		t.Errorf("revoke: status %q", s)
	}
}

func TestAPIFailureAndCleanup(t *testing.T) {
	f, api, g, now := setup(t)
	api.fail = "/rolebindings/"
	api.put("elevate-req-"+nonce1, requestData(f, t, now, "ops", "adguard-system", 30, nonce1), now, true)
	api.put("elevate-req-"+nonce2, map[string]string{"status": "granted"}, now.Add(-time.Hour), true)
	if err := g.Sweep(context.Background()); err != nil {
		t.Fatal(err)
	}
	d := api.cms["elevate-req-"+nonce1].Data
	if d["status"] != "failed" || !strings.Contains(d["message"], "denied by policy") {
		t.Errorf("got %v", d)
	}
	if _, ok := api.cms["elevate-req-"+nonce2]; ok {
		t.Error("an old request was not deleted")
	}
	for _, c := range api.calls {
		if strings.Contains(c, "/token") {
			t.Error("a token was requested after the RoleBinding failed")
		}
	}
}
