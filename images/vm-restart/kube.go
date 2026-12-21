package main

import (
	"bytes"
	"context"
	"crypto/tls"
	"crypto/x509"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"regexp"
	"strings"
	"time"
)

const saDir = "/var/run/secrets/kubernetes.io/serviceaccount"

var dnsLabel = regexp.MustCompile(`^[a-z0-9]([-a-z0-9]*[a-z0-9])?$`)

// vmRef names one VirtualMachine and the name the Update VMs page calls it.
type vmRef struct{ Alias, NS, Name string }

func (v vmRef) String() string { return v.NS + "/" + v.Name }

// parseVMs reads "alias=namespace/name,alias=namespace/name".
func parseVMs(s string) ([]vmRef, error) {
	var out []vmRef
	seen := map[string]bool{}
	for _, f := range strings.Split(s, ",") {
		f = strings.TrimSpace(f)
		if f == "" {
			continue
		}
		alias, ref, ok := strings.Cut(f, "=")
		ns, name, ok2 := strings.Cut(ref, "/")
		if !ok || !ok2 || !dnsLabel.MatchString(alias) || !dnsLabel.MatchString(ns) || !dnsLabel.MatchString(name) || seen[alias] {
			return nil, fmt.Errorf("bad VM %q: want alias=namespace/name, each alias once", f)
		}
		seen[alias] = true
		out = append(out, vmRef{alias, ns, name})
	}
	if len(out) == 0 {
		return nil, errors.New("VMS lists no VM")
	}
	return out, nil
}

// vmStatus is what the page shows of a VM.
type vmStatus struct {
	Alias           string `json:"vm"`
	State           string `json:"state"`
	RestartRequired bool   `json:"restartRequired"`
	Error           string `json:"error,omitempty"`
}

// vmAPI is the part of the Kubernetes API this service uses.
type vmAPI interface {
	Status(ctx context.Context, v vmRef) (vmStatus, error)
	Restart(ctx context.Context, v vmRef) error
}

// kube talks to the API server with the token of the pod's ServiceAccount, which is read again on every call (it rotates).
type kube struct {
	base      string
	client    *http.Client
	tokenFile string
}

func newKube() (*kube, error) {
	host, port := os.Getenv("KUBERNETES_SERVICE_HOST"), os.Getenv("KUBERNETES_SERVICE_PORT")
	if host == "" || port == "" {
		return nil, errors.New("not running in a cluster")
	}
	ca, err := os.ReadFile(saDir + "/ca.crt")
	if err != nil {
		return nil, err
	}
	pool := x509.NewCertPool()
	if !pool.AppendCertsFromPEM(ca) {
		return nil, errors.New("no certificate in ca.crt")
	}
	tr := &http.Transport{TLSClientConfig: &tls.Config{RootCAs: pool, MinVersion: tls.VersionTLS12}}
	return &kube{base: "https://" + host + ":" + port, client: &http.Client{Transport: tr, Timeout: 15 * time.Second}, tokenFile: saDir + "/token"}, nil
}

func (k *kube) do(ctx context.Context, method, path string, body []byte) ([]byte, error) {
	tok, err := os.ReadFile(k.tokenFile)
	if err != nil {
		return nil, err
	}
	req, err := http.NewRequestWithContext(ctx, method, k.base+path, bytes.NewReader(body))
	if err != nil {
		return nil, err
	}
	req.Header.Set("Authorization", "Bearer "+strings.TrimSpace(string(tok)))
	if body != nil {
		req.Header.Set("Content-Type", "application/json")
	}
	resp, err := k.client.Do(req)
	if err != nil {
		return nil, err
	}
	defer resp.Body.Close()
	data, _ := io.ReadAll(io.LimitReader(resp.Body, 1<<20))
	if resp.StatusCode/100 != 2 {
		return nil, fmt.Errorf("the API server answered %d", resp.StatusCode)
	}
	return data, nil
}

func (k *kube) Status(ctx context.Context, v vmRef) (vmStatus, error) {
	st := vmStatus{Alias: v.Alias}
	data, err := k.do(ctx, "GET", fmt.Sprintf("/apis/kubevirt.io/v1/namespaces/%s/virtualmachines/%s", url.PathEscape(v.NS), url.PathEscape(v.Name)), nil)
	if err != nil {
		return st, err
	}
	var vm struct {
		Status struct {
			PrintableStatus string `json:"printableStatus"`
			Conditions      []struct {
				Type   string `json:"type"`
				Status string `json:"status"`
			} `json:"conditions"`
		} `json:"status"`
	}
	if err := json.Unmarshal(data, &vm); err != nil {
		return st, err
	}
	st.State = vm.Status.PrintableStatus
	for _, c := range vm.Status.Conditions {
		if c.Type == "RestartRequired" && c.Status == "True" {
			st.RestartRequired = true
		}
	}
	return st, nil
}

// Restart asks KubeVirt to stop and start the VM, which creates a new instance from the current spec.
func (k *kube) Restart(ctx context.Context, v vmRef) error {
	_, err := k.do(ctx, "PUT", fmt.Sprintf("/apis/subresources.kubevirt.io/v1/namespaces/%s/virtualmachines/%s/restart", url.PathEscape(v.NS), url.PathEscape(v.Name)), []byte("{}"))
	return err
}
