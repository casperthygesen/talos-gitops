package main

import (
	"crypto/sha256"
	"encoding/base64"
	"errors"
	"fmt"
	"regexp"
	"strconv"
)

var (
	nonceRe = regexp.MustCompile(`^[0-9a-f]{32}$`)
	nsRe    = regexp.MustCompile(`^[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?$`)
)

// Request is the data of a request ConfigMap.
type Request struct {
	Action    string
	Tier      string
	Namespace string
	Minutes   int
	Nonce     string
	Issued    int64
	Assertion Assertion
}

// Challenge is what the user's key signs: every field of the grant, so a changed field voids the signature.
func (r Request) Challenge() string {
	p := fmt.Sprintf("claude-elevate/v1|grant|%s|%s|%d|%s|%d", r.Tier, r.Namespace, r.Minutes, r.Nonce, r.Issued)
	h := sha256.Sum256([]byte(p))
	return base64.RawURLEncoding.EncodeToString(h[:])
}

// ParseRequest validates the shape of the fields; the tier and the minutes are checked against the limits later.
func ParseRequest(name string, d map[string]string) (Request, error) {
	r := Request{Action: d["action"], Tier: d["tier"], Namespace: d["namespace"], Nonce: d["nonce"]}
	if r.Action != "grant" && r.Action != "revoke" {
		return r, errors.New("unknown action")
	}
	if !nonceRe.MatchString(r.Nonce) || name != "elevate-req-"+r.Nonce {
		return r, errors.New("bad nonce")
	}
	if !nsRe.MatchString(r.Namespace) || !nsRe.MatchString(r.Tier) {
		return r, errors.New("bad tier or namespace")
	}
	var err error
	if r.Issued, err = strconv.ParseInt(d["issued"], 10, 64); err != nil {
		return r, errors.New("bad issued time")
	}
	if r.Action == "revoke" {
		return r, nil
	}
	// the API server refuses a token shorter than 10 minutes, after the old grant is already removed
	if r.Minutes, err = strconv.Atoi(d["minutes"]); err != nil || r.Minutes < 10 {
		return r, errors.New("bad minutes")
	}
	for k, dst := range map[string]*[]byte{"authenticatorData": &r.Assertion.AuthenticatorData, "clientDataJSON": &r.Assertion.ClientDataJSON, "signature": &r.Assertion.Signature} {
		if *dst, err = decodeB64(d[k]); err != nil || len(*dst) == 0 {
			return r, fmt.Errorf("bad %s", k)
		}
	}
	return r, nil
}
