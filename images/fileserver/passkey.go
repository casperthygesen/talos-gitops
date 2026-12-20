package main

import (
	"bytes"
	"crypto/ecdsa"
	"crypto/sha256"
	"crypto/subtle"
	"crypto/x509"
	"encoding/base64"
	"encoding/json"
	"encoding/pem"
	"errors"
	"fmt"
	"net/http"
	"os"
	"regexp"
	"strconv"
	"strings"
	"sync"
	"time"
)

// Deleting a file and making it public need a passkey: the admin page signs the request with a WebAuthn key from keys.pem, and this checks the
// signature itself, so whatever sits in front of it (the Omni login, the edge proxy) cannot do either without the person's authenticator.
// The check is the one of images/elevate-granter, over this request's fields.

const (
	flagUserPresent  = 0x01
	flagUserVerified = 0x04

	passkeyTTL  = 120 * time.Second
	passkeySkew = 30 * time.Second
)

var (
	nonceRe      = regexp.MustCompile(`^[0-9a-f]{32}$`)
	errNoPasskey = errors.New("no passkey is enrolled (keys.pem is empty or ORIGIN is not set)")
)

// Assertion is the response of navigator.credentials.get().
type Assertion struct {
	AuthenticatorData []byte
	ClientDataJSON    []byte
	Signature         []byte
}

// Verifier accepts a WebAuthn assertion made by one of the trusted keys for one relying party.
type Verifier struct {
	Keys   []*ecdsa.PublicKey
	RPID   string
	Origin string
}

// ParseKeys reads PEM "PUBLIC KEY" blocks (SPKI, what AuthenticatorAttestationResponse.getPublicKey() returns). Only ECDSA P-256 (ES256) is accepted.
func ParseKeys(data []byte) ([]*ecdsa.PublicKey, error) {
	var keys []*ecdsa.PublicKey
	for {
		var b *pem.Block
		b, data = pem.Decode(data)
		if b == nil {
			break
		}
		pub, err := x509.ParsePKIXPublicKey(b.Bytes)
		if err != nil {
			return nil, fmt.Errorf("parse public key: %w", err)
		}
		ec, ok := pub.(*ecdsa.PublicKey)
		if !ok || ec.Curve.Params().Name != "P-256" {
			return nil, errors.New("only ECDSA P-256 keys are accepted")
		}
		keys = append(keys, ec)
	}
	if len(keys) == 0 {
		return nil, errors.New("no public key found")
	}
	return keys, nil
}

// Verify checks the assertion against the challenge computed from the request.
func (v *Verifier) Verify(a Assertion, challenge string) error {
	var cd struct {
		Type        string `json:"type"`
		Challenge   string `json:"challenge"`
		Origin      string `json:"origin"`
		CrossOrigin bool   `json:"crossOrigin"`
	}
	if err := json.Unmarshal(a.ClientDataJSON, &cd); err != nil {
		return fmt.Errorf("clientDataJSON: %w", err)
	}
	if cd.Type != "webauthn.get" {
		return errors.New("clientDataJSON type is not webauthn.get")
	}
	if subtle.ConstantTimeCompare([]byte(cd.Challenge), []byte(challenge)) != 1 {
		return errors.New("the challenge does not match the request")
	}
	if cd.Origin != v.Origin || cd.CrossOrigin {
		return errors.New("wrong origin")
	}
	ad := a.AuthenticatorData
	if len(ad) < 37 {
		return errors.New("authenticatorData is too short")
	}
	rp := sha256.Sum256([]byte(v.RPID))
	if !bytes.Equal(ad[:32], rp[:]) {
		return errors.New("wrong relying party")
	}
	if ad[32]&flagUserPresent == 0 || ad[32]&flagUserVerified == 0 {
		return errors.New("user presence and user verification are both required")
	}
	cdHash := sha256.Sum256(a.ClientDataJSON)
	digest := sha256.Sum256(append(append([]byte{}, ad...), cdHash[:]...))
	for _, k := range v.Keys {
		if ecdsa.VerifyASN1(k, digest[:], a.Signature) {
			return nil
		}
	}
	return errors.New("no trusted key made this signature")
}

func decodeB64(s string) ([]byte, error) {
	return base64.RawURLEncoding.DecodeString(s)
}

// Passkey checks the signed requests of the admin page. The zero state (no origin or no keys) refuses everything.
type Passkey struct {
	ver  *Verifier
	Now  func() time.Time
	mu   sync.Mutex
	seen map[string]time.Time
}

// NewPasskey reads the trusted keys. An empty or missing file, or an empty origin, leaves the check refusing every request; a file that does
// not parse is an error.
func NewPasskey(keysFile, origin string) (*Passkey, error) {
	p := &Passkey{Now: time.Now}
	origin = strings.TrimRight(origin, "/")
	if origin == "" {
		return p, nil
	}
	if !strings.HasPrefix(origin, "https://") {
		return nil, errors.New("ORIGIN must be the https origin of the admin page")
	}
	data, err := os.ReadFile(keysFile)
	if errors.Is(err, os.ErrNotExist) || (err == nil && len(strings.TrimSpace(string(data))) == 0) {
		return p, nil
	}
	if err != nil {
		return nil, err
	}
	keys, err := ParseKeys(data)
	if err != nil {
		return nil, err
	}
	rpID := strings.TrimPrefix(origin, "https://")
	if i := strings.IndexAny(rpID, ":/"); i >= 0 {
		rpID = rpID[:i]
	}
	p.ver = &Verifier{Keys: keys, RPID: rpID, Origin: origin}
	return p, nil
}

// Enabled reports whether a key is enrolled, so the page can say why a delete is refused.
func (p *Passkey) Enabled() bool { return p != nil && p.ver != nil }

// passkeyChallenge is what the key signs: every field of the request. The name is length-prefixed, so no other name and operation hash to the same text.
func passkeyChallenge(op, name, to, nonce string, issued int64) string {
	p := fmt.Sprintf("fileserver/v1|%s|%d:%s|%s|%s|%d", op, len(name), name, to, nonce, issued)
	h := sha256.Sum256([]byte(p))
	return base64.RawURLEncoding.EncodeToString(h[:])
}

// Check accepts the request only when it carries a fresh assertion from a trusted key over op, name and to, and the nonce was not used before.
func (p *Passkey) Check(r *http.Request, op, name, to string) error {
	if !p.Enabled() {
		return errNoPasskey
	}
	h := r.Header
	nonce := h.Get("X-Passkey-Nonce")
	if !nonceRe.MatchString(nonce) {
		return errors.New("missing or bad passkey nonce")
	}
	issued, err := strconv.ParseInt(h.Get("X-Passkey-Issued"), 10, 64)
	if err != nil {
		return errors.New("missing or bad passkey issue time")
	}
	age := p.Now().Sub(time.Unix(issued, 0))
	if age > passkeyTTL || age < -passkeySkew {
		return errors.New("the passkey request expired")
	}
	var a Assertion
	for hdr, dst := range map[string]*[]byte{"X-Passkey-Authenticator-Data": &a.AuthenticatorData, "X-Passkey-Client-Data": &a.ClientDataJSON, "X-Passkey-Signature": &a.Signature} {
		if *dst, err = decodeB64(h.Get(hdr)); err != nil || len(*dst) == 0 {
			return fmt.Errorf("missing or bad %s", hdr)
		}
	}
	if err := p.ver.Verify(a, passkeyChallenge(op, name, to, nonce, issued)); err != nil {
		return err
	}
	if !p.firstUse(nonce) {
		return errors.New("the passkey request was already used")
	}
	return nil
}

func (p *Passkey) firstUse(nonce string) bool {
	p.mu.Lock()
	defer p.mu.Unlock()
	if p.seen == nil {
		p.seen = map[string]time.Time{}
	}
	now := p.Now()
	for n, t := range p.seen {
		if now.Sub(t) > 2*passkeyTTL {
			delete(p.seen, n)
		}
	}
	if _, used := p.seen[nonce]; used {
		return false
	}
	p.seen[nonce] = now
	return true
}
