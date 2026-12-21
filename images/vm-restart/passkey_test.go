package main

import (
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/rand"
	"crypto/sha256"
	"crypto/x509"
	"encoding/base64"
	"encoding/hex"
	"encoding/pem"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"testing"
	"time"
)

const (
	testOrigin = "https://restart.example.test"
	testRPID   = "restart.example.test"
)

func b64(b []byte) string { return base64.RawURLEncoding.EncodeToString(b) }

// assertion is what an authenticator returns for the challenge: the rp id hash, the flags and a counter, the client data and an ES256 signature over both.
func assertion(t *testing.T, key *ecdsa.PrivateKey, origin, rpID, challenge string, flags byte) Assertion {
	t.Helper()
	rp := sha256.Sum256([]byte(rpID))
	ad := append(append([]byte{}, rp[:]...), flags, 0, 0, 0, 1)
	cd := []byte(`{"type":"webauthn.get","challenge":"` + challenge + `","origin":"` + origin + `","crossOrigin":false}`)
	cdHash := sha256.Sum256(cd)
	digest := sha256.Sum256(append(append([]byte{}, ad...), cdHash[:]...))
	sig, err := ecdsa.SignASN1(rand.Reader, key, digest[:])
	if err != nil {
		t.Fatal(err)
	}
	return Assertion{AuthenticatorData: ad, ClientDataJSON: cd, Signature: sig}
}

func newKey(t *testing.T) *ecdsa.PrivateKey {
	t.Helper()
	k, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	if err != nil {
		t.Fatal(err)
	}
	return k
}

func keyFile(t *testing.T, keys ...*ecdsa.PrivateKey) string {
	t.Helper()
	var b []byte
	for _, k := range keys {
		der, err := x509.MarshalPKIXPublicKey(&k.PublicKey)
		if err != nil {
			t.Fatal(err)
		}
		b = append(b, pem.EncodeToMemory(&pem.Block{Type: "PUBLIC KEY", Bytes: der})...)
	}
	f := filepath.Join(t.TempDir(), "keys.pem")
	if err := os.WriteFile(f, b, 0o600); err != nil {
		t.Fatal(err)
	}
	return f
}

// signWith adds the headers the page sends, signed by key for the VM given.
func signWith(t *testing.T, key *ecdsa.PrivateKey, req *http.Request, name string, issued int64, flags byte) {
	t.Helper()
	nb := make([]byte, 16)
	_, _ = rand.Read(nb)
	nonce := hex.EncodeToString(nb)
	a := assertion(t, key, testOrigin, testRPID, passkeyChallenge(name, nonce, issued), flags)
	req.Header.Set("X-Passkey-Nonce", nonce)
	req.Header.Set("X-Passkey-Issued", strconv.FormatInt(issued, 10))
	req.Header.Set("X-Passkey-Authenticator-Data", b64(a.AuthenticatorData))
	req.Header.Set("X-Passkey-Client-Data", b64(a.ClientDataJSON))
	req.Header.Set("X-Passkey-Signature", b64(a.Signature))
}

// newPasskeyFixture returns a Passkey that trusts a fresh key and a function that signs requests with it.
func newPasskeyFixture(t *testing.T) (*Passkey, func(req *http.Request, name string)) {
	t.Helper()
	key := newKey(t)
	p, err := NewPasskey(keyFile(t, key), testOrigin)
	if err != nil {
		t.Fatal(err)
	}
	return p, func(req *http.Request, name string) {
		signWith(t, key, req, name, p.Now().Unix(), flagUserPresent|flagUserVerified)
	}
}

func TestPasskeyAcceptsASignedRequestOnce(t *testing.T) {
	p, sign := newPasskeyFixture(t)
	req := httptest.NewRequest("POST", "/x", nil)
	sign(req, "arc-runners-system/bootc-iso-runner-vm")
	if err := p.Check(req, "arc-runners-system/bootc-iso-runner-vm"); err != nil {
		t.Fatalf("valid request: %v", err)
	}
	if err := p.Check(req, "arc-runners-system/bootc-iso-runner-vm"); err == nil || !strings.Contains(err.Error(), "already used") {
		t.Fatalf("replay: want already used, got %v", err)
	}
}

func TestPasskeyBindsTheVM(t *testing.T) {
	p, sign := newPasskeyFixture(t)
	for _, tc := range [][2]string{{"ns/a", "ns/b"}, {"ns/a", "other/a"}, {"a|b", "a"}} {
		req := httptest.NewRequest("POST", "/x", nil)
		sign(req, tc[0])
		if err := p.Check(req, tc[1]); err == nil || !strings.Contains(err.Error(), "challenge does not match") {
			t.Fatalf("%q checked as %q: want a challenge mismatch, got %v", tc[0], tc[1], err)
		}
	}
}

func TestPasskeyRefusals(t *testing.T) {
	key := newKey(t)
	other := newKey(t)
	p, err := NewPasskey(keyFile(t, key), testOrigin)
	if err != nil {
		t.Fatal(err)
	}
	now := p.Now().Unix()
	for _, tc := range []struct {
		name   string
		signer *ecdsa.PrivateKey
		issued int64
		flags  byte
		want   string
	}{
		{"untrusted key", other, now, flagUserPresent | flagUserVerified, "no trusted key"},
		{"too old", key, now - 200, flagUserPresent | flagUserVerified, "expired"},
		{"from the future", key, now + 120, flagUserPresent | flagUserVerified, "expired"},
		{"no user verification", key, now, flagUserPresent, "user presence and user verification"},
	} {
		req := httptest.NewRequest("POST", "/x", nil)
		signWith(t, tc.signer, req, "ns/a", tc.issued, tc.flags)
		if err := p.Check(req, "ns/a"); err == nil || !strings.Contains(err.Error(), tc.want) {
			t.Fatalf("%s: want %q, got %v", tc.name, tc.want, err)
		}
	}
	if err := p.Check(httptest.NewRequest("POST", "/x", nil), "ns/a"); err == nil {
		t.Fatal("a request without a passkey was accepted")
	}
	// another site's assertion
	req := httptest.NewRequest("POST", "/x", nil)
	nonce := hex.EncodeToString(make([]byte, 16))
	a := assertion(t, key, "https://evil.example", "evil.example", passkeyChallenge("ns/a", nonce, now), flagUserPresent|flagUserVerified)
	req.Header.Set("X-Passkey-Nonce", nonce)
	req.Header.Set("X-Passkey-Issued", strconv.FormatInt(now, 10))
	req.Header.Set("X-Passkey-Authenticator-Data", b64(a.AuthenticatorData))
	req.Header.Set("X-Passkey-Client-Data", b64(a.ClientDataJSON))
	req.Header.Set("X-Passkey-Signature", b64(a.Signature))
	if err := p.Check(req, "ns/a"); err == nil || !strings.Contains(err.Error(), "wrong origin") {
		t.Fatalf("other origin: want wrong origin, got %v", err)
	}
}

func TestPasskeyExpiresWithTheClock(t *testing.T) {
	p, sign := newPasskeyFixture(t)
	req := httptest.NewRequest("POST", "/x", nil)
	sign(req, "ns/a")
	start := p.Now()
	p.Now = func() time.Time { return start.Add(passkeyTTL + time.Second) }
	if err := p.Check(req, "ns/a"); err == nil || !strings.Contains(err.Error(), "expired") {
		t.Fatalf("late request: want expired, got %v", err)
	}
}

func mustPasskey(t *testing.T, file, origin string) *Passkey {
	t.Helper()
	p, err := NewPasskey(file, origin)
	if err != nil {
		t.Fatal(err)
	}
	return p
}

func TestPasskeyDisabledRefusesEverything(t *testing.T) {
	empty := filepath.Join(t.TempDir(), "keys.pem")
	if err := os.WriteFile(empty, []byte("\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	var none *Passkey
	for name, p := range map[string]*Passkey{
		"no origin":   mustPasskey(t, empty, ""),
		"no file":     mustPasskey(t, filepath.Join(t.TempDir(), "missing.pem"), testOrigin),
		"empty file":  mustPasskey(t, empty, testOrigin),
		"nil passkey": none,
	} {
		if p.Enabled() {
			t.Fatalf("%s: enabled", name)
		}
		if err := p.Check(httptest.NewRequest("POST", "/x", nil), "ns/a"); err != errNoPasskey {
			t.Fatalf("%s: want errNoPasskey, got %v", name, err)
		}
	}
}

func TestPasskeyBadConfigFails(t *testing.T) {
	bad := filepath.Join(t.TempDir(), "keys.pem")
	if err := os.WriteFile(bad, []byte("not a key"), 0o600); err != nil {
		t.Fatal(err)
	}
	if _, err := NewPasskey(bad, testOrigin); err == nil {
		t.Fatal("an unparsable key file was accepted")
	}
	if _, err := NewPasskey(keyFile(t, newKey(t)), "http://restart.example.test"); err == nil {
		t.Fatal("a plain http origin was accepted")
	}
}
