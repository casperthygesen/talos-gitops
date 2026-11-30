package main

import (
	"bytes"
	"context"
	"crypto/hmac"
	"crypto/sha256"
	"encoding/hex"
	"encoding/xml"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"sort"
	"strings"
	"time"
)

// A minimal S3 client: path-style addressing and SigV4 header signing, stdlib only. It speaks just what the store needs
// (object HEAD/GET/PUT/DELETE, copy, multipart upload and ListObjectsV2) and works against Garage and AWS S3.

type s3Config struct {
	Endpoint  string // http://host:3900, no path
	Region    string
	Bucket    string
	AccessKey string
	SecretKey string
}

func (c s3Config) validate() error {
	var missing []string
	for _, f := range []struct{ name, val string }{
		{"S3_ENDPOINT", c.Endpoint}, {"S3_BUCKET", c.Bucket}, {"S3_ACCESS_KEY_ID", c.AccessKey}, {"S3_SECRET_ACCESS_KEY", c.SecretKey},
	} {
		if f.val == "" {
			missing = append(missing, f.name)
		}
	}
	if len(missing) > 0 {
		return fmt.Errorf("missing S3 configuration: %s", strings.Join(missing, ", "))
	}
	u, err := url.Parse(c.Endpoint)
	if err != nil || (u.Scheme != "http" && u.Scheme != "https") || u.Host == "" {
		return fmt.Errorf("S3_ENDPOINT must be an http(s) URL like http://host:3900, got %q", c.Endpoint)
	}
	return nil
}

// Timeouts per request kind. There is no client-wide timeout: a part upload or a download of several GiB may run long.
const (
	s3ShortTimeout = 2 * time.Minute  // head, delete, list, create, abort
	s3PartTimeout  = 10 * time.Minute // one part upload (16 MiB)
	s3LongTimeout  = 30 * time.Minute // complete, copy
)

type s3Client struct {
	cfg  s3Config
	base *url.URL
	hc   *http.Client
	now  func() time.Time
}

func newS3Client(cfg s3Config) (*s3Client, error) {
	if cfg.Region == "" {
		cfg.Region = "garage"
	}
	if err := cfg.validate(); err != nil {
		return nil, err
	}
	u, _ := url.Parse(cfg.Endpoint)
	u.Path, u.RawPath = "", ""
	return &s3Client{cfg: cfg, base: u, hc: &http.Client{}, now: time.Now}, nil
}

// s3Error is a non-2xx answer from the server.
type s3Error struct {
	Status  int
	Code    string
	Message string
}

func (e *s3Error) Error() string {
	return fmt.Sprintf("s3: status %d %s %s", e.Status, e.Code, e.Message)
}

func isS3NotFound(err error) bool {
	var e *s3Error
	return errors.As(err, &e) && e.Status == http.StatusNotFound
}

// awsEscape is the URI encoding SigV4 wants: everything except A-Z a-z 0-9 - _ . ~ is %XX; '/' stays when keepSlash.
func awsEscape(s string, keepSlash bool) string {
	var b strings.Builder
	for i := 0; i < len(s); i++ {
		c := s[i]
		switch {
		case c >= 'A' && c <= 'Z', c >= 'a' && c <= 'z', c >= '0' && c <= '9', c == '-', c == '_', c == '.', c == '~', c == '/' && keepSlash:
			b.WriteByte(c)
		default:
			fmt.Fprintf(&b, "%%%02X", c)
		}
	}
	return b.String()
}

func hmacSHA256(key []byte, data string) []byte {
	h := hmac.New(sha256.New, key)
	h.Write([]byte(data))
	return h.Sum(nil)
}

func sha256Hex(b []byte) string {
	s := sha256.Sum256(b)
	return hex.EncodeToString(s[:])
}

const unsignedPayload = "UNSIGNED-PAYLOAD"

func canonicalQuery(q url.Values) string {
	keys := make([]string, 0, len(q))
	for k := range q {
		keys = append(keys, k)
	}
	sort.Strings(keys)
	var parts []string
	for _, k := range keys {
		vs := append([]string(nil), q[k]...)
		sort.Strings(vs)
		for _, v := range vs {
			parts = append(parts, awsEscape(k, false)+"="+awsEscape(v, false))
		}
	}
	return strings.Join(parts, "&")
}

// objectPath is the escaped path of a key ("" is the bucket itself).
func (c *s3Client) objectPath(key string) string {
	p := "/" + awsEscape(c.cfg.Bucket, false)
	if key != "" {
		p += "/" + awsEscape(key, true)
	}
	return p
}

// sign adds x-amz-date, x-amz-content-sha256 and Authorization. Signed headers: host and every x-amz-* header. Range and If-* are not signed.
func (c *s3Client) sign(req *http.Request, escPath, rawQuery, payloadHash string) {
	t := c.now().UTC()
	amzDate := t.Format("20060102T150405Z")
	date := amzDate[:8]
	req.Header.Set("x-amz-date", amzDate)
	req.Header.Set("x-amz-content-sha256", payloadHash)

	names := []string{"host"}
	vals := map[string]string{"host": req.URL.Host}
	for k, v := range req.Header {
		lk := strings.ToLower(k)
		if strings.HasPrefix(lk, "x-amz-") {
			names = append(names, lk)
			vals[lk] = strings.TrimSpace(v[0])
		}
	}
	sort.Strings(names)
	var ch strings.Builder
	for _, n := range names {
		ch.WriteString(n + ":" + vals[n] + "\n")
	}
	signed := strings.Join(names, ";")
	canonical := strings.Join([]string{req.Method, escPath, rawQuery, ch.String(), signed, payloadHash}, "\n")
	scope := date + "/" + c.cfg.Region + "/s3/aws4_request"
	toSign := "AWS4-HMAC-SHA256\n" + amzDate + "\n" + scope + "\n" + sha256Hex([]byte(canonical))
	k := hmacSHA256([]byte("AWS4"+c.cfg.SecretKey), date)
	k = hmacSHA256(k, c.cfg.Region)
	k = hmacSHA256(k, "s3")
	k = hmacSHA256(k, "aws4_request")
	sig := hex.EncodeToString(hmacSHA256(k, toSign))
	req.Header.Set("Authorization", "AWS4-HMAC-SHA256 Credential="+c.cfg.AccessKey+"/"+scope+", SignedHeaders="+signed+", Signature="+sig)
}

// do sends one signed request and returns the response whatever its status; the caller checks it.
func (c *s3Client) do(ctx context.Context, method, key string, q url.Values, hdr http.Header, body []byte, payloadHash string) (*http.Response, error) {
	escPath := c.objectPath(key)
	rawQuery := canonicalQuery(q)
	u := *c.base
	u.Path, _ = url.PathUnescape(escPath)
	u.RawPath = escPath
	u.RawQuery = rawQuery
	var rd io.Reader
	if body != nil {
		rd = bytes.NewReader(body)
	}
	req, err := http.NewRequestWithContext(ctx, method, u.String(), rd)
	if err != nil {
		return nil, err
	}
	for k, v := range hdr {
		req.Header[k] = v
	}
	if payloadHash == "" {
		payloadHash = sha256Hex(nil)
	}
	c.sign(req, escPath, rawQuery, payloadHash)
	return c.hc.Do(req)
}

// check turns a non-2xx response into an *s3Error and closes the body; on success the caller still owns the body.
func check(resp *http.Response) error {
	if resp.StatusCode/100 == 2 {
		return nil
	}
	defer resp.Body.Close()
	e := &s3Error{Status: resp.StatusCode}
	b, _ := io.ReadAll(io.LimitReader(resp.Body, 64<<10))
	var x struct{ Code, Message string }
	if xml.Unmarshal(b, &x) == nil {
		e.Code, e.Message = x.Code, x.Message
	}
	return e
}

// simple runs a request that ends with its body read (or ignored), under a timeout.
func (c *s3Client) simple(timeout time.Duration, method, key string, q url.Values, hdr http.Header, body []byte, payloadHash string, out any) error {
	ctx, cancel := context.WithTimeout(context.Background(), timeout)
	defer cancel()
	resp, err := c.do(ctx, method, key, q, hdr, body, payloadHash)
	if err != nil {
		return err
	}
	if err := check(resp); err != nil {
		return err
	}
	defer resp.Body.Close()
	b, err := io.ReadAll(io.LimitReader(resp.Body, 8<<20))
	if err != nil {
		return err
	}
	if out == nil {
		// copy and complete answer 200 with an <Error> document when they fail late
		return xmlError(b)
	}
	if err := xmlError(b); err != nil {
		return err
	}
	return xml.Unmarshal(b, out)
}

func xmlError(b []byte) error {
	var x struct {
		XMLName xml.Name
		Code    string
		Message string
	}
	if len(bytes.TrimSpace(b)) > 0 && xml.Unmarshal(b, &x) == nil && x.XMLName.Local == "Error" {
		return &s3Error{Status: http.StatusInternalServerError, Code: x.Code, Message: x.Message}
	}
	return nil
}

// head returns the size of the object, or ok=false when it does not exist.
func (c *s3Client) head(key string) (size int64, ok bool, err error) {
	ctx, cancel := context.WithTimeout(context.Background(), s3ShortTimeout)
	defer cancel()
	resp, err := c.do(ctx, http.MethodHead, key, nil, nil, nil, "")
	if err != nil {
		return 0, false, err
	}
	defer resp.Body.Close()
	if resp.StatusCode == http.StatusNotFound {
		return 0, false, nil
	}
	if err := check(resp); err != nil {
		return 0, false, err
	}
	return resp.ContentLength, true, nil
}

// get returns the response for 200, 206, 304 and 416; the caller closes the body and owns ctx.
// A missing object is an *s3Error with status 404.
func (c *s3Client) get(ctx context.Context, method, key string, hdr http.Header) (*http.Response, error) {
	resp, err := c.do(ctx, method, key, nil, hdr, nil, "")
	if err != nil {
		return nil, err
	}
	switch resp.StatusCode {
	case http.StatusNotModified, http.StatusRequestedRangeNotSatisfiable:
		return resp, nil
	}
	if err := check(resp); err != nil {
		return nil, err
	}
	return resp, nil
}

// put stores a whole object. sum is the hex SHA-256 of body.
func (c *s3Client) put(key string, body []byte, sum string) error {
	if body == nil {
		body = []byte{}
	}
	return c.simple(s3PartTimeout, http.MethodPut, key, nil, nil, body, sum, nil)
}

type s3Part struct {
	PartNumber int    `xml:"PartNumber"`
	ETag       string `xml:"ETag"`
}

func (c *s3Client) createMultipart(key string) (string, error) {
	var out struct {
		UploadID string `xml:"UploadId"`
	}
	if err := c.simple(s3ShortTimeout, http.MethodPost, key, url.Values{"uploads": {""}}, nil, nil, "", &out); err != nil {
		return "", err
	}
	if out.UploadID == "" {
		return "", errors.New("s3: no upload id in answer")
	}
	return out.UploadID, nil
}

func partQuery(id string, n int) url.Values {
	return url.Values{"uploadId": {id}, "partNumber": {fmt.Sprint(n)}}
}

func (c *s3Client) uploadPart(key, id string, n int, data []byte) (string, error) {
	ctx, cancel := context.WithTimeout(context.Background(), s3PartTimeout)
	defer cancel()
	resp, err := c.do(ctx, http.MethodPut, key, partQuery(id, n), nil, data, unsignedPayload)
	if err != nil {
		return "", err
	}
	if err := check(resp); err != nil {
		return "", err
	}
	defer resp.Body.Close()
	_, _ = io.Copy(io.Discard, resp.Body)
	return resp.Header.Get("ETag"), nil
}

// copySource is the x-amz-copy-source value: /bucket/key, escaped.
func (c *s3Client) copySource(key string) string { return c.objectPath(key) }

func (c *s3Client) uploadPartCopy(key, id string, n int, srcKey string, first, last int64) (string, error) {
	var out struct {
		ETag string `xml:"ETag"`
	}
	h := http.Header{}
	h.Set("x-amz-copy-source", c.copySource(srcKey))
	h.Set("x-amz-copy-source-range", fmt.Sprintf("bytes=%d-%d", first, last))
	if err := c.simple(s3LongTimeout, http.MethodPut, key, partQuery(id, n), h, nil, "", &out); err != nil {
		return "", err
	}
	return out.ETag, nil
}

func (c *s3Client) complete(key, id string, parts []s3Part) error {
	var b bytes.Buffer
	b.WriteString("<CompleteMultipartUpload>")
	for _, p := range parts {
		fmt.Fprintf(&b, "<Part><PartNumber>%d</PartNumber><ETag>", p.PartNumber)
		_ = xml.EscapeText(&b, []byte(p.ETag))
		b.WriteString("</ETag></Part>")
	}
	b.WriteString("</CompleteMultipartUpload>")
	body := b.Bytes()
	return c.simple(s3LongTimeout, http.MethodPost, key, url.Values{"uploadId": {id}}, nil, body, sha256Hex(body), nil)
}

func (c *s3Client) abort(key, id string) error {
	return c.simple(s3ShortTimeout, http.MethodDelete, key, url.Values{"uploadId": {id}}, nil, nil, "", nil)
}

// copy is a server-side CopyObject (up to 5 GiB).
func (c *s3Client) copy(src, dst string) error {
	h := http.Header{}
	h.Set("x-amz-copy-source", c.copySource(src))
	return c.simple(s3LongTimeout, http.MethodPut, dst, nil, h, nil, "", nil)
}

func (c *s3Client) delete(key string) error {
	return c.simple(s3ShortTimeout, http.MethodDelete, key, nil, nil, nil, "", nil)
}

type s3Object struct {
	Key          string    `xml:"Key"`
	Size         int64     `xml:"Size"`
	LastModified time.Time `xml:"LastModified"`
}

// list returns every object under prefix, following continuation tokens.
func (c *s3Client) list(prefix string) ([]s3Object, error) {
	var all []s3Object
	token := ""
	for {
		q := url.Values{"list-type": {"2"}, "prefix": {prefix}}
		if token != "" {
			q.Set("continuation-token", token)
		}
		var out struct {
			IsTruncated           bool       `xml:"IsTruncated"`
			NextContinuationToken string     `xml:"NextContinuationToken"`
			Contents              []s3Object `xml:"Contents"`
		}
		if err := c.simple(s3ShortTimeout, http.MethodGet, "", q, nil, nil, "", &out); err != nil {
			return nil, err
		}
		all = append(all, out.Contents...)
		if !out.IsTruncated {
			return all, nil
		}
		if out.NextContinuationToken == "" || out.NextContinuationToken == token {
			return nil, errors.New("s3: truncated listing without a continuation token")
		}
		token = out.NextContinuationToken
	}
}
