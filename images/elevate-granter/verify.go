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
)

const (
	flagUserPresent  = 0x01
	flagUserVerified = 0x04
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

// Verify checks the assertion against the challenge the granter computed itself from the request.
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
