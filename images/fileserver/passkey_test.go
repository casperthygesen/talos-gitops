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
	testOrigin = "https://files.example.test"
	testRPID   = "files.example.test"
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

// signWith adds the headers the admin page sends, signed by key for the fields given.
func signWith(t *testing.T, key *ecdsa.PrivateKey, req *http.Request, op, name, to string, issued int64, flags byte) {
	t.Helper()
	nb := make([]byte, 16)
	_, _ = rand.Read(nb)
	nonce := hex.EncodeToString(nb)
	a := assertion(t, key, testOrigin, testRPID, passkeyChallenge(op, name, to, nonce, issued), flags)
	req.Header.Set("X-Passkey-Nonce", nonce)
	req.Header.Set("X-Passkey-Issued", strconv.FormatInt(issued, 10))
	req.Header.Set("X-Passkey-Authenticator-Data", b64(a.AuthenticatorData))
	req.Header.Set("X-Passkey-Client-Data", b64(a.ClientDataJSON))
	req.Header.Set("X-Passkey-Signature", b64(a.Signature))
}

// newPasskeyFixture returns a Passkey that trusts a fresh key and a function that signs requests with it.
func newPasskeyFixture(t *testing.T) (*Passkey, func(req *http.Request, op, name, to string)) {
	t.Helper()
	key := newKey(t)
	p, err := NewPasskey(keyFile(t, key), testOrigin)
	if err != nil {
		t.Fatal(err)
	}
	return p, func(req *http.Request, op, name, to string) {
		signWith(t, key, req, op, name, to, p.Now().Unix(), flagUserPresent|flagUserVerified)
	}
}

func TestPasskeyAcceptsASignedRequestOnce(t *testing.T) {
	p, sign := newPasskeyFixture(t)
	req := httptest.NewRequest("DELETE", "/api/files/a.txt", nil)
	sign(req, "delete", "a.txt", "")
	if err := p.Check(req, "delete", "a.txt", ""); err != nil {
		t.Fatalf("valid request: %v", err)
	}
	if err := p.Check(req, "delete", "a.txt", ""); err == nil || !strings.Contains(err.Error(), "already used") {
		t.Fatalf("replay: want already used, got %v", err)
	}
}

func TestPasskeyBindsEveryField(t *testing.T) {
	p, sign := newPasskeyFixture(t)
	for _, tc := range []struct {
		name         string
		op, nm, to   string
		checkOp      string
		checkName    string
		checkTo      string
		wantMismatch bool
	}{
		{"other name", "delete", "a.txt", "", "delete", "b.txt", "", true},
		{"other operation", "delete", "a.txt", "", "visibility", "a.txt", "", true},
		{"other target", "visibility", "a.txt", "public", "visibility", "a.txt", "private", true},
		// "a|b" must not hash like name "a" with another field
		{"name with a separator", "delete", "a|b", "", "delete", "a", "", true},
	} {
		req := httptest.NewRequest("DELETE", "/x", nil)
		sign(req, tc.op, tc.nm, tc.to)
		if err := p.Check(req, tc.checkOp, tc.checkName, tc.checkTo); err == nil || !strings.Contains(err.Error(), "challenge does not match") {
			t.Fatalf("%s: want a challenge mismatch, got %v", tc.name, err)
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
		req := httptest.NewRequest("DELETE", "/x", nil)
		signWith(t, tc.signer, req, "delete", "a.txt", "", tc.issued, tc.flags)
		if err := p.Check(req, "delete", "a.txt", ""); err == nil || !strings.Contains(err.Error(), tc.want) {
			t.Fatalf("%s: want %q, got %v", tc.name, tc.want, err)
		}
	}
	// no headers at all
	if err := p.Check(httptest.NewRequest("DELETE", "/x", nil), "delete", "a.txt", ""); err == nil {
		t.Fatal("a request without a passkey was accepted")
	}
	// another site's assertion
	req := httptest.NewRequest("DELETE", "/x", nil)
	nb := make([]byte, 16)
	nonce := hex.EncodeToString(nb)
	a := assertion(t, key, "https://evil.example", "evil.example", passkeyChallenge("delete", "a.txt", "", nonce, now), flagUserPresent|flagUserVerified)
	req.Header.Set("X-Passkey-Nonce", nonce)
	req.Header.Set("X-Passkey-Issued", strconv.FormatInt(now, 10))
	req.Header.Set("X-Passkey-Authenticator-Data", b64(a.AuthenticatorData))
	req.Header.Set("X-Passkey-Client-Data", b64(a.ClientDataJSON))
	req.Header.Set("X-Passkey-Signature", b64(a.Signature))
	if err := p.Check(req, "delete", "a.txt", ""); err == nil || !strings.Contains(err.Error(), "wrong origin") {
		t.Fatalf("other origin: want wrong origin, got %v", err)
	}
}

func TestPasskeyExpiresWithTheClock(t *testing.T) {
	p, sign := newPasskeyFixture(t)
	req := httptest.NewRequest("DELETE", "/x", nil)
	sign(req, "delete", "a.txt", "")
	start := p.Now()
	p.Now = func() time.Time { return start.Add(passkeyTTL + time.Second) }
	if err := p.Check(req, "delete", "a.txt", ""); err == nil || !strings.Contains(err.Error(), "expired") {
		t.Fatalf("late request: want expired, got %v", err)
	}
}

func TestPasskeyDisabledRefusesEverything(t *testing.T) {
	// no origin, no file, an empty file and a nil Passkey all refuse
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
		if err := p.Check(httptest.NewRequest("DELETE", "/x", nil), "delete", "a.txt", ""); err != errNoPasskey {
			t.Fatalf("%s: want errNoPasskey, got %v", name, err)
		}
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

func TestPasskeyBadConfigFails(t *testing.T) {
	bad := filepath.Join(t.TempDir(), "keys.pem")
	if err := os.WriteFile(bad, []byte("not a key"), 0o600); err != nil {
		t.Fatal(err)
	}
	if _, err := NewPasskey(bad, testOrigin); err == nil {
		t.Fatal("an unparsable key file was accepted")
	}
	if _, err := NewPasskey(keyFile(t, newKey(t)), "http://files.example.test"); err == nil {
		t.Fatal("a plain http origin was accepted")
	}
}

func TestAdminWithoutPasskeyRefusesDestructiveCalls(t *testing.T) {
	s := newStore(t)
	if _, err := s.Put("a.txt", Private, strings.NewReader("x"), 1<<20, 0, ""); err != nil {
		t.Fatal(err)
	}
	h := adminHandler(s, NewTokenAuth(t.TempDir()), 1<<20, adminConfig{})
	for _, tc := range [][2]string{{"DELETE", "/api/files/a.txt"}, {"POST", "/api/files/a.txt/visibility?to=public"}} {
		req := httptest.NewRequest(tc[0], tc[1], nil)
		req.Header.Set("X-Requested-With", "fileserver")
		rec := httptest.NewRecorder()
		h.ServeHTTP(rec, req)
		if rec.Code != 403 || !strings.Contains(rec.Body.String(), "no passkey is enrolled") {
			t.Fatalf("%s %s: want 403 no passkey enrolled, got %d %q", tc[0], tc[1], rec.Code, rec.Body)
		}
	}
	// making a file private and listing need none
	req := httptest.NewRequest("GET", "/enroll", nil)
	rec := httptest.NewRecorder()
	h.ServeHTTP(rec, req)
	if rec.Code != 200 || !strings.Contains(rec.Body.String(), "Create passkey") {
		t.Fatalf("enroll page: %d", rec.Code)
	}
}
