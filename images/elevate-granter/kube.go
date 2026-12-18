package main

import (
	"bytes"
	"context"
	"crypto/tls"
	"crypto/x509"
	"fmt"
	"io"
	"net/http"
	"os"
	"strings"
	"time"
)

const (
	saDir   = "/var/run/secrets/kubernetes.io/serviceaccount"
	maxBody = 4 << 20
)

// API is the one call the granter makes to the Kubernetes API.
type API interface {
	Do(ctx context.Context, method, path, contentType string, body []byte) (status int, resp []byte, err error)
}

type kube struct {
	base   string
	client *http.Client
}

func newKube() (*kube, error) {
	ca, err := os.ReadFile(saDir + "/ca.crt")
	if err != nil {
		return nil, err
	}
	pool := x509.NewCertPool()
	pool.AppendCertsFromPEM(ca)
	return &kube{
		base:   "https://kubernetes.default.svc",
		client: &http.Client{Timeout: 20 * time.Second, Transport: &http.Transport{TLSClientConfig: &tls.Config{RootCAs: pool, MinVersion: tls.VersionTLS12}}},
	}, nil
}

// Do reads the projected token on every call because it rotates.
func (k *kube) Do(ctx context.Context, method, path, contentType string, body []byte) (int, []byte, error) {
	tok, err := os.ReadFile(saDir + "/token")
	if err != nil {
		return 0, nil, err
	}
	req, err := http.NewRequestWithContext(ctx, method, k.base+path, bytes.NewReader(body))
	if err != nil {
		return 0, nil, err
	}
	req.Header.Set("Authorization", "Bearer "+strings.TrimSpace(string(tok)))
	if contentType != "" {
		req.Header.Set("Content-Type", contentType)
	}
	resp, err := k.client.Do(req)
	if err != nil {
		return 0, nil, err
	}
	defer resp.Body.Close()
	b, err := io.ReadAll(io.LimitReader(resp.Body, maxBody+1))
	if err == nil && len(b) > maxBody {
		err = fmt.Errorf("%s %s: the response is larger than %d bytes", method, path, maxBody)
	}
	return resp.StatusCode, b, err
}

func call(ctx context.Context, a API, method, path, contentType string, body []byte, okStatus ...int) ([]byte, error) {
	st, b, err := a.Do(ctx, method, path, contentType, body)
	if err != nil {
		return nil, err
	}
	if st >= 200 && st < 300 {
		return b, nil
	}
	for _, s := range okStatus {
		if st == s {
			return b, nil
		}
	}
	return nil, fmt.Errorf("%s %s: %d %s", method, path, st, truncate(string(b), 300))
}

func truncate(s string, n int) string {
	if len(s) > n {
		return s[:n]
	}
	return s
}
