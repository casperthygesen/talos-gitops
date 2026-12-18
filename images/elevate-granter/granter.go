package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"net/url"
	"strconv"
	"sync"
	"time"
)

const (
	window       = 120 * time.Second // how old or new the signed time may be
	requestTTL   = 10 * time.Minute  // a request ConfigMap is deleted after this
	appliedAs    = "?fieldManager=claude-elevate&force=true"
	jsonPatch    = "application/json"
	mergePatch   = "application/merge-patch+json"
	applyPatch   = "application/apply-patch+yaml"
	kubeconfigNs = "claude-system"
	kubeconfigSe = "claude-elevated-kubeconfigs"
)

type Granter struct {
	API       API
	Verifier  *Verifier
	Namespace string // where the request ConfigMaps and the limits live
	Now       func() time.Time
	Metrics   *Metrics

	mu   sync.Mutex
	seen map[string]time.Time
}

type configMap struct {
	Metadata struct {
		Name              string    `json:"name"`
		CreationTimestamp time.Time `json:"creationTimestamp"`
		ResourceVersion   string    `json:"resourceVersion"`
	} `json:"metadata"`
	Data map[string]string `json:"data"`
}

func (g *Granter) base() string { return "/api/v1/namespaces/" + g.Namespace + "/configmaps" }

// pageSize keeps one list response well under the 4 MiB the client reads, whatever ConfigMaps the page creates (up to 1 MiB each).
const pageSize = 3

// Sweep handles every request that has no status yet and deletes the old ones, a page of the list at a time.
func (g *Granter) Sweep(ctx context.Context) error {
	cont := ""
	for {
		path := g.base() + "?labelSelector=claude-elevate%2Frequest%3Dtrue&limit=" + strconv.Itoa(pageSize)
		if cont != "" {
			path += "&continue=" + url.QueryEscape(cont)
		}
		b, err := call(ctx, g.API, "GET", path, "", nil)
		if err != nil {
			return err
		}
		var l struct {
			Metadata struct {
				Continue string `json:"continue"`
			} `json:"metadata"`
			Items []configMap
		}
		if err := json.Unmarshal(b, &l); err != nil {
			return err
		}
		for _, cm := range l.Items {
			g.handle(ctx, cm)
		}
		if cont = l.Metadata.Continue; cont == "" {
			return nil
		}
	}
}

func (g *Granter) handle(ctx context.Context, cm configMap) {
	name := cm.Metadata.Name
	if g.Now().Sub(cm.Metadata.CreationTimestamp) > requestTTL {
		_, _ = call(ctx, g.API, "DELETE", g.base()+"/"+name, "", nil, 404)
		return
	}
	switch cm.Data["status"] {
	case "":
	case "working":
		// claimed by an earlier run that stopped before it answered: the grant may be half done, and the signature is never used twice
		g.answer(ctx, name, "failed", "interrupted", "")
		return
	default:
		return
	}
	// the claim is conditional on the version that was listed, so a second instance or a restart cannot process the same request
	claim, _ := json.Marshal(map[string]any{"metadata": map[string]string{"resourceVersion": cm.Metadata.ResourceVersion}, "data": map[string]string{"status": "working"}})
	if _, err := call(ctx, g.API, "PATCH", g.base()+"/"+name, mergePatch, claim); err != nil {
		slog.Warn("could not claim the request", "request", name, "error", err)
		return
	}
	status, msg, until := g.process(ctx, cm)
	g.Metrics.Inc(status)
	if status != "granted" && status != "revoked" {
		slog.Warn("request not granted", "request", name, "status", status, "message", msg)
	} else {
		slog.Info(status, "request", name, "until", until)
	}
	g.answer(ctx, name, status, msg, until)
}

func (g *Granter) answer(ctx context.Context, name, status, msg, until string) {
	patch, _ := json.Marshal(map[string]any{"data": map[string]string{"status": status, "message": msg, "until": until}})
	if _, err := call(ctx, g.API, "PATCH", g.base()+"/"+name, mergePatch, patch); err != nil {
		slog.Error("could not write the status", "request", name, "error", err)
	}
}

func (g *Granter) process(ctx context.Context, cm configMap) (status, msg, until string) {
	r, err := ParseRequest(cm.Metadata.Name, cm.Data)
	if err != nil {
		return "denied", err.Error(), ""
	}
	if d := g.Now().Sub(time.Unix(r.Issued, 0)); d > window || d < -window {
		return "denied", "the request is not current", ""
	}
	if !g.firstUse(r.Nonce) {
		return "denied", "the nonce was used", ""
	}
	// the limits restrict new grants, never the removal of an existing one
	if r.Action == "revoke" {
		if err := g.remove(ctx, r); err != nil {
			return "failed", err.Error(), ""
		}
		return "revoked", "", ""
	}
	limits, err := g.limits(ctx)
	if err != nil {
		return "failed", err.Error(), ""
	}
	maxMin, ok := limits[r.Tier]
	if !ok {
		return "denied", "unknown tier", ""
	}
	if r.Minutes > maxMin {
		return "denied", "longer than the tier's limit", ""
	}
	if err := g.Verifier.Verify(r.Assertion, r.Challenge()); err != nil {
		return "denied", err.Error(), ""
	}
	until, err = g.grant(ctx, r)
	if err != nil {
		return "failed", err.Error(), ""
	}
	return "granted", "", until
}

func (g *Granter) firstUse(nonce string) bool {
	g.mu.Lock()
	defer g.mu.Unlock()
	if g.seen == nil {
		g.seen = map[string]time.Time{}
	}
	for n, t := range g.seen {
		if g.Now().Sub(t) > 2*requestTTL {
			delete(g.seen, n)
		}
	}
	if _, used := g.seen[nonce]; used {
		return false
	}
	g.seen[nonce] = g.Now()
	return true
}

func (g *Granter) limits(ctx context.Context) (map[string]int, error) {
	b, err := call(ctx, g.API, "GET", g.base()+"/claude-elevate-limits", "", nil)
	if err != nil {
		return nil, err
	}
	var cm configMap
	if err := json.Unmarshal(b, &cm); err != nil {
		return nil, err
	}
	out := map[string]int{}
	for k, v := range cm.Data {
		n, err := strconv.Atoi(v)
		if err != nil {
			return nil, errors.New("bad limit for " + k)
		}
		out[k] = n
	}
	return out, nil
}

// remove deletes the ServiceAccount first: that invalidates its tokens at once.
func (g *Granter) remove(ctx context.Context, r Request) error {
	n := "claude-elevate-" + r.Tier
	if _, err := call(ctx, g.API, "DELETE", "/api/v1/namespaces/"+r.Namespace+"/serviceaccounts/"+n, jsonPatch, nil, 404); err != nil {
		return err
	}
	_, err := call(ctx, g.API, "DELETE", "/apis/rbac.authorization.k8s.io/v1/namespaces/"+r.Namespace+"/rolebindings/"+n, jsonPatch, nil, 404)
	return err
}

func (g *Granter) grant(ctx context.Context, r Request) (until string, err error) {
	n := "claude-elevate-" + r.Tier
	// a new ServiceAccount invalidates the tokens of an earlier grant
	if err := g.remove(ctx, r); err != nil {
		return "", err
	}
	// a failed grant leaves nothing that holds a valid token
	defer func() {
		if err != nil {
			_ = g.remove(ctx, r)
		}
	}()
	meta := map[string]any{"name": n, "namespace": r.Namespace, "labels": map[string]string{"app.kubernetes.io/managed-by": "claude-elevate"}}
	sa, _ := json.Marshal(map[string]any{"apiVersion": "v1", "kind": "ServiceAccount", "metadata": meta})
	if _, err = call(ctx, g.API, "PATCH", "/api/v1/namespaces/"+r.Namespace+"/serviceaccounts/"+n+appliedAs, applyPatch, sa); err != nil {
		return "", err
	}
	rb, _ := json.Marshal(map[string]any{
		"apiVersion": "rbac.authorization.k8s.io/v1", "kind": "RoleBinding", "metadata": meta,
		"roleRef":  map[string]string{"apiGroup": "rbac.authorization.k8s.io", "kind": "ClusterRole", "name": "claude-" + r.Tier},
		"subjects": []map[string]string{{"kind": "ServiceAccount", "name": n, "namespace": r.Namespace}},
	})
	if _, err = call(ctx, g.API, "PATCH", "/apis/rbac.authorization.k8s.io/v1/namespaces/"+r.Namespace+"/rolebindings/"+n+appliedAs, applyPatch, rb); err != nil {
		return "", err
	}
	tr, _ := json.Marshal(map[string]any{"apiVersion": "authentication.k8s.io/v1", "kind": "TokenRequest", "spec": map[string]int{"expirationSeconds": r.Minutes * 60}})
	b, err := call(ctx, g.API, "POST", "/api/v1/namespaces/"+r.Namespace+"/serviceaccounts/"+n+"/token", jsonPatch, tr)
	if err != nil {
		return "", err
	}
	var t struct {
		Status struct{ Token, ExpirationTimestamp string } `json:"status"`
	}
	if err = json.Unmarshal(b, &t); err != nil || t.Status.Token == "" {
		return "", errors.New("the token request returned no token")
	}
	// a ServiceAccount counts as a grant once it carries the expiry: it is written before the kubeconfig is published, so no token is out unlisted
	ann, _ := json.Marshal(map[string]any{"metadata": map[string]any{"annotations": map[string]string{"claude-elevate/expires-at": t.Status.ExpirationTimestamp}}})
	if _, err = call(ctx, g.API, "PATCH", "/api/v1/namespaces/"+r.Namespace+"/serviceaccounts/"+n, mergePatch, ann); err != nil {
		return "", fmt.Errorf("annotate: %w", err)
	}
	name := r.Tier + "-" + r.Namespace
	kc, _ := json.Marshal(map[string]any{
		"apiVersion": "v1", "kind": "Config", "current-context": name,
		"clusters": []any{map[string]any{"name": "cluster", "cluster": map[string]string{"server": "https://kubernetes.default.svc", "certificate-authority": saDir + "/ca.crt"}}},
		"users":    []any{map[string]any{"name": name, "user": map[string]string{"token": t.Status.Token}}},
		"contexts": []any{map[string]any{"name": name, "context": map[string]string{"cluster": "cluster", "user": name, "namespace": r.Namespace}}},
	})
	sec, _ := json.Marshal(map[string]any{"stringData": map[string]string{name + ".kubeconfig": string(kc)}})
	if _, err = call(ctx, g.API, "PATCH", "/api/v1/namespaces/"+kubeconfigNs+"/secrets/"+kubeconfigSe, mergePatch, sec); err != nil {
		return "", err
	}
	return t.Status.ExpirationTimestamp, nil
}
