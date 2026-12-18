package main

import (
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/rand"
	"crypto/sha256"
	"crypto/x509"
	"encoding/base64"
	"encoding/json"
	"encoding/pem"
	"strings"
	"testing"
)

const (
	testOrigin = "https://elevate.example.test"
	testRPID   = "elevate.example.test"
)

func b64(b []byte) string { return base64.RawURLEncoding.EncodeToString(b) }

type fixture struct {
	key *ecdsa.PrivateKey
	v   *Verifier
}

func newFixture(t *testing.T) fixture {
	t.Helper()
	k, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	if err != nil {
		t.Fatal(err)
	}
	return fixture{key: k, v: &Verifier{Keys: []*ecdsa.PublicKey{&k.PublicKey}, RPID: testRPID, Origin: testOrigin}}
}

// sign builds what a browser returns: authData, clientDataJSON and the signature over authData || sha256(clientDataJSON).
func (f fixture) sign(t *testing.T, challenge, origin, rpid string, flags byte) Assertion {
	t.Helper()
	rp := sha256.Sum256([]byte(rpid))
	ad := append(append([]byte{}, rp[:]...), flags, 0, 0, 0, 0)
	cd, _ := json.Marshal(map[string]any{"type": "webauthn.get", "challenge": challenge, "origin": origin})
	h := sha256.Sum256(cd)
	d := sha256.Sum256(append(append([]byte{}, ad...), h[:]...))
	sig, err := ecdsa.SignASN1(rand.Reader, f.key, d[:])
	if err != nil {
		t.Fatal(err)
	}
	return Assertion{AuthenticatorData: ad, ClientDataJSON: cd, Signature: sig}
}

func TestVerify(t *testing.T) {
	f := newFixture(t)
	const up, uv = 0x01, 0x04
	cases := []struct {
		name    string
		a       Assertion
		want    string
		wantErr string
	}{
		{"valid", f.sign(t, "abc", testOrigin, testRPID, up|uv), "abc", ""},
		{"wrong challenge", f.sign(t, "abc", testOrigin, testRPID, up|uv), "abd", "challenge"},
		{"wrong origin", f.sign(t, "abc", "https://evil.test", testRPID, up|uv), "abc", "origin"},
		{"wrong rp", f.sign(t, "abc", testOrigin, "evil.test", up|uv), "abc", "relying party"},
		{"no user verification", f.sign(t, "abc", testOrigin, testRPID, up), "abc", "verification"},
		{"no user presence", f.sign(t, "abc", testOrigin, testRPID, uv), "abc", "presence"},
	}
	for _, c := range cases {
		err := f.v.Verify(c.a, c.want)
		if c.wantErr == "" && err != nil {
			t.Errorf("%s: %v", c.name, err)
		}
		if c.wantErr != "" && (err == nil || !strings.Contains(err.Error(), c.wantErr)) {
			t.Errorf("%s: got %v, want an error with %q", c.name, err, c.wantErr)
		}
	}
	other := newFixture(t)
	if err := other.v.Verify(f.sign(t, "abc", testOrigin, testRPID, up|uv), "abc"); err == nil {
		t.Error("a signature of an untrusted key was accepted")
	}
	bad := f.sign(t, "abc", testOrigin, testRPID, up|uv)
	bad.ClientDataJSON = []byte(string(bad.ClientDataJSON) + " ")
	if err := f.v.Verify(bad, "abc"); err == nil {
		t.Error("a changed clientDataJSON was accepted")
	}
}

func TestParseKeys(t *testing.T) {
	f := newFixture(t)
	der, _ := x509.MarshalPKIXPublicKey(&f.key.PublicKey)
	keys, err := ParseKeys(pem.EncodeToMemory(&pem.Block{Type: "PUBLIC KEY", Bytes: der}))
	if err != nil || len(keys) != 1 || !keys[0].Equal(&f.key.PublicKey) {
		t.Fatalf("got %v, %v", keys, err)
	}
	k384, _ := ecdsa.GenerateKey(elliptic.P384(), rand.Reader)
	der, _ = x509.MarshalPKIXPublicKey(&k384.PublicKey)
	if _, err := ParseKeys(pem.EncodeToMemory(&pem.Block{Type: "PUBLIC KEY", Bytes: der})); err == nil {
		t.Error("a P-384 key was accepted")
	}
	if _, err := ParseKeys([]byte("nothing")); err == nil {
		t.Error("an empty key file was accepted")
	}
}
