package main

import (
	"bytes"
	"crypto/md5"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"encoding/xml"
	"errors"
	"fmt"
	"io"
	"mime/multipart"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"sort"
	"strconv"
	"strings"
	"sync"
	"testing"
	"time"
)

const (
	testBucket = "files"
	testAK     = "AKTEST"
	testSK     = "secret/key+test"
	testRegion = "garage"
)

type fakeObj struct {
	data []byte
	mod  time.Time
}

type fakeUpload struct {
	key   string
	parts map[int][]byte
}

// fakeS3 is an in-memory, path-style S3 that verifies the SigV4 signature of every request.
type fakeS3 struct {
	t       *testing.T
	srv     *httptest.Server
	mu      sync.Mutex
	objs    map[string]*fakeObj
	uploads map[string]*fakeUpload
	nextID  int
	maxKeys int // page size of ListObjectsV2, small to exercise the continuation token
	// counters
	partCopies, parts, puts, copies, aborts, completes int
}

func newFakeS3(t *testing.T) *fakeS3 {
	f := &fakeS3{t: t, objs: map[string]*fakeObj{}, uploads: map[string]*fakeUpload{}, maxKeys: 2}
	f.srv = httptest.NewServer(http.HandlerFunc(f.serve))
	t.Cleanup(f.srv.Close)
	return f
}

func (f *fakeS3) cfg() s3Config {
	return s3Config{Endpoint: f.srv.URL, Region: testRegion, Bucket: testBucket, AccessKey: testAK, SecretKey: testSK}
}

func (f *fakeS3) pending() int {
	f.mu.Lock()
	defer f.mu.Unlock()
	return len(f.uploads)
}

func (f *fakeS3) keys() []string {
	f.mu.Lock()
	defer f.mu.Unlock()
	var ks []string
	for k := range f.objs {
		ks = append(ks, k)
	}
	sort.Strings(ks)
	return ks
}

func (f *fakeS3) data(key string) (string, bool) {
	f.mu.Lock()
	defer f.mu.Unlock()
	o, ok := f.objs[key]
	if !ok {
		return "", false
	}
	return string(o.data), true
}

// verify recomputes the SigV4 signature from the request as received.
func (f *fakeS3) verify(r *http.Request, body []byte) error {
	auth := r.Header.Get("Authorization")
	rest, ok := strings.CutPrefix(auth, "AWS4-HMAC-SHA256 ")
	if !ok {
		return errors.New("no SigV4 Authorization header")
	}
	fields := map[string]string{}
	for _, p := range strings.Split(rest, ", ") {
		k, v, _ := strings.Cut(p, "=")
		fields[k] = v
	}
	cred := strings.Split(fields["Credential"], "/")
	if len(cred) != 5 || cred[0] != testAK || cred[2] != testRegion || cred[3] != "s3" || cred[4] != "aws4_request" {
		return fmt.Errorf("bad credential %q", fields["Credential"])
	}
	amzDate := r.Header.Get("x-amz-date")
	if !strings.HasPrefix(amzDate, cred[1]) {
		return errors.New("date mismatch")
	}
	payload := r.Header.Get("x-amz-content-sha256")
	if payload != unsignedPayload {
		s := sha256.Sum256(body)
		if payload != hex.EncodeToString(s[:]) {
			return errors.New("x-amz-content-sha256 does not match the body")
		}
	}
	signed := strings.Split(fields["SignedHeaders"], ";")
	var ch strings.Builder
	for _, h := range signed {
		v := r.Header.Get(h)
		if h == "host" {
			v = r.Host
		}
		if v == "" {
			return fmt.Errorf("signed header %q missing", h)
		}
		ch.WriteString(h + ":" + strings.TrimSpace(v) + "\n")
	}
	for _, h := range []string{"host", "x-amz-date", "x-amz-content-sha256"} {
		found := false
		for _, s := range signed {
			found = found || s == h
		}
		if !found {
			return fmt.Errorf("%s is not signed", h)
		}
	}
	for k := range r.Header {
		if lk := strings.ToLower(k); strings.HasPrefix(lk, "x-amz-") {
			found := false
			for _, s := range signed {
				found = found || s == lk
			}
			if !found {
				return fmt.Errorf("%s is not signed", lk)
			}
		}
	}
	escPath, rawQ, _ := strings.Cut(r.RequestURI, "?")
	q, _ := parseQuery(rawQ)
	canonical := strings.Join([]string{r.Method, escPath, canonicalQuery(q), ch.String(), fields["SignedHeaders"], payload}, "\n")
	scope := strings.Join(cred[1:], "/")
	cs := sha256.Sum256([]byte(canonical))
	toSign := "AWS4-HMAC-SHA256\n" + amzDate + "\n" + scope + "\n" + hex.EncodeToString(cs[:])
	k := hmacSHA256([]byte("AWS4"+testSK), cred[1])
	k = hmacSHA256(k, cred[2])
	k = hmacSHA256(k, cred[3])
	k = hmacSHA256(k, cred[4])
	if want := hex.EncodeToString(hmacSHA256(k, toSign)); want != fields["Signature"] {
		return fmt.Errorf("signature mismatch\ncanonical request:\n%s", canonical)
	}
	return nil
}

func parseQuery(raw string) (map[string][]string, error) {
	u, err := http.NewRequest("GET", "http://x/?"+raw, nil)
	if err != nil {
		return nil, err
	}
	return u.URL.Query(), nil
}

func (f *fakeS3) fail(w http.ResponseWriter, status int, code, msg string) {
	w.Header().Set("Content-Type", "application/xml")
	w.WriteHeader(status)
	fmt.Fprintf(w, "<Error><Code>%s</Code><Message>%s</Message></Error>", code, msg)
}

func etag(b []byte) string { s := md5.Sum(b); return `"` + hex.EncodeToString(s[:]) + `"` }

func (f *fakeS3) serve(w http.ResponseWriter, r *http.Request) {
	body, _ := io.ReadAll(r.Body)
	if err := f.verify(r, body); err != nil {
		f.t.Errorf("fake S3: %v", err)
		f.fail(w, 403, "SignatureDoesNotMatch", err.Error())
		return
	}
	f.mu.Lock()
	defer f.mu.Unlock()
	p := strings.TrimPrefix(r.URL.Path, "/")
	bucket, key, _ := strings.Cut(p, "/")
	if bucket != testBucket {
		f.fail(w, 404, "NoSuchBucket", "no such bucket")
		return
	}
	q := r.URL.Query()
	_, isUploads := q["uploads"]
	uid := q.Get("uploadId")
	switch {
	case key == "" && r.Method == "GET":
		f.list(w, q)
	case r.Method == "POST" && isUploads:
		f.nextID++
		id := fmt.Sprintf("up%d", f.nextID)
		f.uploads[id] = &fakeUpload{key: key, parts: map[int][]byte{}}
		fmt.Fprintf(w, "<InitiateMultipartUploadResult><Bucket>%s</Bucket><Key>%s</Key><UploadId>%s</UploadId></InitiateMultipartUploadResult>", bucket, key, id)
	case r.Method == "PUT" && uid != "":
		u := f.uploads[uid]
		n, _ := strconv.Atoi(q.Get("partNumber"))
		if u == nil || u.key != key || n < 1 {
			f.fail(w, 404, "NoSuchUpload", "no such upload")
			return
		}
		if src := r.Header.Get("x-amz-copy-source"); src != "" {
			o := f.copySrc(w, src)
			if o == nil {
				return
			}
			rng := strings.TrimPrefix(r.Header.Get("x-amz-copy-source-range"), "bytes=")
			a, b, _ := strings.Cut(rng, "-")
			first, _ := strconv.Atoi(a)
			last, _ := strconv.Atoi(b)
			if last >= len(o.data) || first > last {
				f.fail(w, 416, "InvalidRange", "bad range")
				return
			}
			u.parts[n] = append([]byte(nil), o.data[first:last+1]...)
			f.partCopies++
			fmt.Fprintf(w, "<CopyPartResult><ETag>%s</ETag></CopyPartResult>", etag(u.parts[n]))
			return
		}
		u.parts[n] = body
		f.parts++
		w.Header().Set("ETag", etag(body))
	case r.Method == "POST" && uid != "":
		u := f.uploads[uid]
		if u == nil || u.key != key {
			f.fail(w, 404, "NoSuchUpload", "no such upload")
			return
		}
		var req struct {
			Parts []struct {
				PartNumber int
				ETag       string
			} `xml:"Part"`
		}
		if err := xml.Unmarshal(body, &req); err != nil || len(req.Parts) == 0 {
			f.fail(w, 400, "MalformedXML", "bad body")
			return
		}
		var all []byte
		for i, pt := range req.Parts {
			d, ok := u.parts[pt.PartNumber]
			if !ok || pt.PartNumber != i+1 || pt.ETag != etag(d) {
				f.fail(w, 400, "InvalidPart", "bad part")
				return
			}
			all = append(all, d...)
		}
		f.objs[key] = &fakeObj{data: all, mod: time.Now()}
		delete(f.uploads, uid)
		f.completes++
		fmt.Fprint(w, "<CompleteMultipartUploadResult><Key>"+key+"</Key></CompleteMultipartUploadResult>")
	case r.Method == "DELETE" && uid != "":
		if f.uploads[uid] == nil {
			f.fail(w, 404, "NoSuchUpload", "no such upload")
			return
		}
		delete(f.uploads, uid)
		f.aborts++
		w.WriteHeader(204)
	case r.Method == "PUT" && r.Header.Get("x-amz-copy-source") != "":
		o := f.copySrc(w, r.Header.Get("x-amz-copy-source"))
		if o == nil {
			return
		}
		f.objs[key] = &fakeObj{data: append([]byte(nil), o.data...), mod: time.Now()}
		f.copies++
		fmt.Fprintf(w, "<CopyObjectResult><ETag>%s</ETag></CopyObjectResult>", etag(o.data))
	case r.Method == "PUT":
		f.objs[key] = &fakeObj{data: body, mod: time.Now()}
		f.puts++
		w.Header().Set("ETag", etag(body))
	case r.Method == "DELETE":
		delete(f.objs, key)
		w.WriteHeader(204)
	case r.Method == "GET" || r.Method == "HEAD":
		o := f.objs[key]
		if o == nil {
			if r.Method == "HEAD" {
				w.WriteHeader(404)
				return
			}
			f.fail(w, 404, "NoSuchKey", "no such key")
			return
		}
		w.Header().Set("ETag", etag(o.data))
		http.ServeContent(w, r, "", o.mod, bytes.NewReader(o.data))
	default:
		f.fail(w, 405, "MethodNotAllowed", r.Method)
	}
}

// copySrc resolves an x-amz-copy-source header ("/bucket/key", escaped).
func (f *fakeS3) copySrc(w http.ResponseWriter, src string) *fakeObj {
	p, err := urlPathUnescape(src)
	k := strings.TrimPrefix(p, "/"+testBucket+"/")
	if err != nil || k == p || f.objs[k] == nil {
		f.fail(w, 404, "NoSuchKey", "no such source")
		return nil
	}
	return f.objs[k]
}

func (f *fakeS3) list(w http.ResponseWriter, q map[string][]string) {
	get := func(k string) string {
		if v := q[k]; len(v) > 0 {
			return v[0]
		}
		return ""
	}
	if get("list-type") != "2" {
		f.fail(w, 400, "InvalidArgument", "list-type 2 only")
		return
	}
	prefix, after := get("prefix"), get("continuation-token")
	var ks []string
	for k := range f.objs {
		if strings.HasPrefix(k, prefix) && k > after {
			ks = append(ks, k)
		}
	}
	sort.Strings(ks)
	trunc := len(ks) > f.maxKeys
	if trunc {
		ks = ks[:f.maxKeys]
	}
	var b strings.Builder
	fmt.Fprintf(&b, "<ListBucketResult><Name>%s</Name><IsTruncated>%v</IsTruncated>", testBucket, trunc)
	if trunc {
		b.WriteString("<NextContinuationToken>")
		_ = xml.EscapeText(&b, []byte(ks[len(ks)-1]))
		b.WriteString("</NextContinuationToken>")
	}
	for _, k := range ks {
		b.WriteString("<Contents><Key>")
		_ = xml.EscapeText(&b, []byte(k))
		fmt.Fprintf(&b, "</Key><Size>%d</Size><LastModified>%s</LastModified></Contents>", len(f.objs[k].data), f.objs[k].mod.UTC().Format("2006-01-02T15:04:05.000Z"))
	}
	b.WriteString("</ListBucketResult>")
	w.Header().Set("Content-Type", "application/xml")
	_, _ = io.WriteString(w, b.String())
}

func urlPathUnescape(s string) (string, error) {
	u, err := http.NewRequest("GET", "http://x"+s, nil)
	if err != nil {
		return "", err
	}
	return u.URL.Path, nil
}

func newStoreFake(t *testing.T) (*Store, *fakeS3) {
	t.Helper()
	f := newFakeS3(t)
	s, err := NewStore(f.cfg())
	if err != nil {
		t.Fatal(err)
	}
	return s, f
}

func newStore(t *testing.T) *Store {
	s, _ := newStoreFake(t)
	return s
}

// withSizes sets small part sizes for one test.
func withSizes(t *testing.T, part int, thr, cpart int64) {
	op, ot, oc := partSize, copyThreshold, copyPartSize
	partSize, copyThreshold, copyPartSize = part, thr, cpart
	t.Cleanup(func() { partSize, copyThreshold, copyPartSize = op, ot, oc })
}

func put(t *testing.T, s *Store, name string, v Visibility, body string) error {
	t.Helper()
	_, err := s.Put(name, v, strings.NewReader(body), 1<<20, 0, "")
	return err
}

// read downloads an object through Open.
func read(t *testing.T, s *Store, v Visibility, name string) (string, error) {
	t.Helper()
	resp, err := s.Open(t.Context(), "GET", v, name, http.Header{})
	if err != nil {
		return "", err
	}
	defer resp.Body.Close()
	b, _ := io.ReadAll(resp.Body)
	return string(b), nil
}

func TestNewStoreOnlyValidatesConfig(t *testing.T) {
	good := s3Config{Endpoint: "http://127.0.0.1:1", Bucket: "b", AccessKey: "a", SecretKey: "s"}
	if _, err := NewStore(good); err != nil { // unreachable endpoint is fine at start
		t.Fatal(err)
	}
	for _, c := range []s3Config{{}, {Endpoint: good.Endpoint}, {Endpoint: "nope", Bucket: "b", AccessKey: "a", SecretKey: "s"},
		{Endpoint: good.Endpoint, Bucket: "b", AccessKey: "a"}} {
		if _, err := NewStore(c); err == nil {
			t.Errorf("%+v should be refused", c)
		}
	}
}

func TestValidName(t *testing.T) {
	valid := []string{"a", "image-1.0.qcow2", "_x", "A_b-c.d", "My File (1).iso", "naïve café.txt", "日本語.bin", "-lead", "a.b.c", "a+b&c=d?e#f%g", strings.Repeat("a", 255)}
	for _, n := range valid {
		if !validName(n) {
			t.Errorf("%q should be valid", n)
		}
	}
	invalid := []string{"", ".", "..", ".hidden", ".tmp", "a/b", "/a", "a/", `a\b`, "../x", "a\x00b", "a\nb", "a\tb", "a\x7fb", "a\xffb", strings.Repeat("a", 256)}
	for _, n := range invalid {
		if validName(n) {
			t.Errorf("%q should be invalid", n)
		}
	}
}

func TestOddButValidNamesWork(t *testing.T) {
	s := newStore(t)
	names := []string{"My File (1).iso", "日本語.bin", "a+b&c=d?e#f%g"}
	for _, n := range names {
		if err := put(t, s, n, Public, "data"); err != nil {
			t.Fatalf("%q: %v", n, err)
		}
	}
	list, err := s.List()
	if err != nil || len(list) != len(names) {
		t.Fatalf("list %+v %v", list, err)
	}
	h := publicHandler(s)
	rec := httptest.NewRecorder()
	h.ServeHTTP(rec, httptest.NewRequest("GET", "/My%20File%20%281%29.iso", nil)) // the way a browser asks for it
	if rec.Code != 200 || rec.Body.String() != "data" {
		t.Fatalf("encoded name: %d %q", rec.Code, rec.Body.String())
	}
	if cd := rec.Header().Get("Content-Disposition"); !strings.Contains(cd, "My File (1).iso") {
		t.Fatalf("Content-Disposition lost the name: %q", cd)
	}
	for _, p := range []string{"/a%2Fb", "/%2e%2e", "/..%2Fprivate%2Fx", "/a%00b", "/%0a"} {
		rec = httptest.NewRecorder()
		h.ServeHTTP(rec, httptest.NewRequest("GET", p, nil))
		if rec.Code == 200 {
			t.Errorf("GET %s returned 200", p)
		}
	}
}

func TestPutOverwriteAndClash(t *testing.T) {
	s, f := newStoreFake(t)
	if err := put(t, s, "a.bin", Private, "one"); err != nil {
		t.Fatal(err)
	}
	if err := put(t, s, "a.bin", Private, "two"); err != nil { // same visibility: always overwrite
		t.Fatal(err)
	}
	if got, err := read(t, s, Private, "a.bin"); err != nil || got != "two" {
		t.Fatalf("got %q %v", got, err)
	}
	if err := put(t, s, "a.bin", Public, "x"); !errors.Is(err, ErrClash) { // other visibility: refused
		t.Fatalf("want ErrClash, got %v", err)
	}
	if _, err := read(t, s, Public, "a.bin"); !errors.Is(err, ErrNotFound) {
		t.Fatal("clash must not leave a public copy")
	}
	if ks := f.keys(); len(ks) != 1 || ks[0] != "private/a.bin" {
		t.Fatalf("keys %v", ks)
	}
}

func TestPutTooLargeLeavesNothing(t *testing.T) {
	withSizes(t, 4, 5<<30, 1<<20) // so the 10 byte body goes multipart
	s, f := newStoreFake(t)
	_ = put(t, s, "keep", Public, "good")
	_, err := s.Put("keep", Public, strings.NewReader("0123456789"), 5, 0, "")
	if !errors.Is(err, ErrTooLarge) {
		t.Fatalf("want ErrTooLarge, got %v", err)
	}
	if got, _ := read(t, s, Public, "keep"); got != "good" {
		t.Fatalf("existing file damaged: %q", got)
	}
	if _, err := s.Put("new", Public, strings.NewReader("0123456789"), 5, 10, ""); !errors.Is(err, ErrTooLarge) {
		t.Fatalf("size hint: want ErrTooLarge, got %v", err)
	}
	if f.pending() != 0 || len(f.keys()) != 1 {
		t.Fatalf("pending uploads %d, keys %v", f.pending(), f.keys())
	}
	if f.aborts == 0 {
		t.Fatal("the multipart upload was not aborted")
	}
}

func TestPutMultipart(t *testing.T) {
	withSizes(t, 4, 5<<30, 1<<20)
	s, f := newStoreFake(t)
	for _, body := range []string{"", "abc", "abcd", "abcdefgh", "abcdefghij", "0123456789abcdefghijklmnopqrstuvwxyz"} {
		n, err := s.Put("big", Private, strings.NewReader(body), 1<<20, 0, "")
		if err != nil || n != int64(len(body)) {
			t.Fatalf("%q: %d %v", body, n, err)
		}
		if got, _ := f.data("private/big"); got != body {
			t.Fatalf("stored %q, want %q", got, body)
		}
	}
	if f.parts == 0 || f.completes == 0 || f.pending() != 0 {
		t.Fatalf("parts %d completes %d pending %d", f.parts, f.completes, f.pending())
	}
	// an unfinished multipart upload is invisible
	f.mu.Lock()
	n := len(f.objs)
	f.mu.Unlock()
	if n != 1 {
		t.Fatalf("objects %d", n)
	}
}

type errReader struct {
	data string
	err  error
}

func (r *errReader) Read(p []byte) (int, error) {
	if r.data == "" {
		return 0, r.err
	}
	n := copy(p, r.data)
	r.data = r.data[n:]
	return n, nil
}

func TestPutReadErrorAborts(t *testing.T) {
	withSizes(t, 4, 5<<30, 1<<20)
	s, f := newStoreFake(t)
	boom := errors.New("client went away")
	if _, err := s.Put("x", Private, &errReader{data: "0123456789", err: boom}, 1<<20, 0, ""); !errors.Is(err, boom) {
		t.Fatalf("got %v", err)
	}
	if f.pending() != 0 || len(f.keys()) != 0 {
		t.Fatalf("pending %d keys %v", f.pending(), f.keys())
	}
}

func TestMoveListDelete(t *testing.T) {
	s, f := newStoreFake(t)
	_ = put(t, s, "p", Public, "1")
	_ = put(t, s, "q", Private, "22")
	for _, n := range []string{"r", "s", "t"} { // more than one listing page (2 keys per page)
		_ = put(t, s, n, Private, "333")
	}
	if err := s.Move("q", Public); err != nil {
		t.Fatal(err)
	}
	if err := s.Move("q", Public); err != nil { // already there: no-op
		t.Fatal(err)
	}
	list, err := s.List()
	if err != nil || len(list) != 5 || list[1].Name != "q" || list[1].Visibility != Public || list[1].Size != 2 || list[1].Modified.IsZero() {
		t.Fatalf("unexpected list %+v %v", list, err)
	}
	if got, _ := f.data("public/q"); got != "22" {
		t.Fatalf("moved data %q", got)
	}
	if _, ok := f.data("private/q"); ok {
		t.Fatal("source of the move still exists")
	}
	if f.copies != 1 {
		t.Fatalf("copies %d", f.copies)
	}
	if err := s.Move("missing", Public); !errors.Is(err, ErrNotFound) {
		t.Fatalf("got %v", err)
	}
	if err := s.Delete("p"); err != nil {
		t.Fatal(err)
	}
	if err := s.Delete("p"); !errors.Is(err, ErrNotFound) {
		t.Fatalf("got %v", err)
	}
	if err := s.Delete("../x"); !errors.Is(err, ErrBadName) {
		t.Fatalf("got %v", err)
	}
}

func TestListSkipsInvalidKeys(t *testing.T) {
	s, f := newStoreFake(t)
	_ = put(t, s, "ok", Public, "1")
	f.mu.Lock()
	for _, k := range []string{"public/.hidden", "public/sub/file", "private/", "other/x"} {
		f.objs[k] = &fakeObj{data: []byte("x"), mod: time.Now()}
	}
	f.mu.Unlock()
	list, err := s.List()
	if err != nil || len(list) != 1 || list[0].Name != "ok" {
		t.Fatalf("%+v %v", list, err)
	}
}

func TestMoveMultipartCopy(t *testing.T) {
	withSizes(t, 1<<20, 10, 4) // above 10 bytes: UploadPartCopy in 4 byte ranges
	s, f := newStoreFake(t)
	const body = "0123456789abcdefghij" // 20 bytes: 5 ranges
	_ = put(t, s, "big", Private, body)
	_ = put(t, s, "small", Private, "tiny")
	if err := s.Move("big", Public); err != nil {
		t.Fatal(err)
	}
	if got, _ := f.data("public/big"); got != body {
		t.Fatalf("got %q", got)
	}
	if _, ok := f.data("private/big"); ok {
		t.Fatal("source still exists")
	}
	if f.partCopies != 5 || f.copies != 0 || f.pending() != 0 {
		t.Fatalf("partCopies %d copies %d pending %d", f.partCopies, f.copies, f.pending())
	}
	if err := s.Move("small", Public); err != nil || f.copies != 1 {
		t.Fatalf("small objects use CopyObject: %v copies %d", err, f.copies)
	}
}

func TestRangeDownload(t *testing.T) {
	s := newStore(t)
	_ = put(t, s, "r.bin", Public, "0123456789")
	h := publicHandler(s)
	req := httptest.NewRequest("GET", "/r.bin", nil)
	req.Header.Set("Range", "bytes=2-5")
	rec := httptest.NewRecorder()
	h.ServeHTTP(rec, req)
	if rec.Code != 206 || rec.Body.String() != "2345" || rec.Header().Get("Content-Range") != "bytes 2-5/10" || rec.Header().Get("Content-Length") != "4" {
		t.Fatalf("range: %d %q %v", rec.Code, rec.Body, rec.Header())
	}
	if rec.Header().Get("Cache-Control") != "public, max-age=300" || rec.Header().Get("Content-Disposition") == "" {
		t.Fatalf("headers: %v", rec.Header())
	}
	req = httptest.NewRequest("GET", "/r.bin", nil)
	req.Header.Set("Range", "bytes=50-60")
	rec = httptest.NewRecorder()
	h.ServeHTTP(rec, req)
	if rec.Code != 416 || rec.Body.Len() != 0 {
		t.Fatalf("unsatisfiable: %d %q", rec.Code, rec.Body)
	}
	rec = httptest.NewRecorder()
	h.ServeHTTP(rec, httptest.NewRequest("GET", "/r.bin", nil))
	if rec.Code != 200 || rec.Body.String() != "0123456789" || rec.Header().Get("ETag") == "" || rec.Header().Get("Last-Modified") == "" || rec.Header().Get("Content-Length") != "10" {
		t.Fatalf("full: %d %v", rec.Code, rec.Header())
	}
	req = httptest.NewRequest("GET", "/r.bin", nil)
	req.Header.Set("If-None-Match", rec.Header().Get("ETag"))
	rec2 := httptest.NewRecorder()
	h.ServeHTTP(rec2, req)
	if rec2.Code != 304 || rec2.Body.Len() != 0 {
		t.Fatalf("conditional: %d %q", rec2.Code, rec2.Body)
	}
	rec = httptest.NewRecorder()
	h.ServeHTTP(rec, httptest.NewRequest("HEAD", "/r.bin", nil))
	if rec.Code != 200 || rec.Body.Len() != 0 || rec.Header().Get("Content-Length") != "10" {
		t.Fatalf("head: %d %v", rec.Code, rec.Header())
	}
}

func TestPublicNeverServesPrivate(t *testing.T) {
	s := newStore(t)
	_ = put(t, s, "open.txt", Public, "hello")
	_ = put(t, s, "secret.txt", Private, "nope")
	h := publicHandler(s)

	get := func(method, path string) *httptest.ResponseRecorder {
		rec := httptest.NewRecorder()
		h.ServeHTTP(rec, httptest.NewRequest(method, path, nil))
		return rec
	}
	if rec := get("GET", "/open.txt"); rec.Code != 200 || rec.Body.String() != "hello" {
		t.Fatalf("open: %d %q", rec.Code, rec.Body.String())
	} else if rec.Header().Get("Content-Disposition") == "" || rec.Header().Get("X-Content-Type-Options") != "nosniff" {
		t.Fatal("download headers missing")
	}
	for _, p := range []string{"/secret.txt", "/", "/private/secret.txt", "/../private/secret.txt", "/.tmp", "/%2e%2e/private/secret.txt"} {
		if rec := get("GET", p); rec.Code == 200 {
			t.Errorf("GET %s returned 200", p)
		}
	}
	if rec := get("POST", "/open.txt"); rec.Code == 200 {
		t.Error("POST must not be served")
	}
	if rec := get("DELETE", "/open.txt"); rec.Code == 200 {
		t.Error("DELETE must not be served")
	}
}

func TestAdminAPI(t *testing.T) {
	s := newStore(t)
	h := adminHandler(s, NewTokenAuth(t.TempDir()), 1<<20, adminConfig{})

	var buf bytes.Buffer
	mw := multipart.NewWriter(&buf)
	fw, _ := mw.CreateFormFile("file", "doc.txt")
	_, _ = fw.Write([]byte("content"))
	_ = mw.Close()

	do := func(method, url string, body io.Reader, ct string, hdr bool) *httptest.ResponseRecorder {
		req := httptest.NewRequest(method, url, body)
		if ct != "" {
			req.Header.Set("Content-Type", ct)
		}
		if hdr {
			req.Header.Set("X-Requested-With", "fileserver")
		}
		rec := httptest.NewRecorder()
		h.ServeHTTP(rec, req)
		return rec
	}

	if rec := do("POST", "/api/files?visibility=public", bytes.NewReader(buf.Bytes()), mw.FormDataContentType(), false); rec.Code != 403 {
		t.Fatalf("no CSRF header: want 403, got %d", rec.Code)
	}
	if rec := do("POST", "/api/files?visibility=public", bytes.NewReader(buf.Bytes()), mw.FormDataContentType(), true); rec.Code != 201 {
		t.Fatalf("upload: %d %s", rec.Code, rec.Body)
	}
	rec := do("GET", "/api/files", nil, "", false)
	var list []Entry
	_ = json.Unmarshal(rec.Body.Bytes(), &list)
	if len(list) != 1 || list[0].Name != "doc.txt" || list[0].Visibility != Public {
		t.Fatalf("list: %s", rec.Body)
	}
	if rec := do("POST", "/api/files/doc.txt/visibility?to=private", nil, "", true); rec.Code != 204 {
		t.Fatalf("move: %d", rec.Code)
	}
	if rec := do("GET", "/download/private/doc.txt", nil, "", false); rec.Code != 200 || rec.Body.String() != "content" {
		t.Fatalf("download: %d %q", rec.Code, rec.Body)
	}
	if rec := do("GET", "/download/public/doc.txt", nil, "", false); rec.Code != 404 {
		t.Fatalf("download of the old visibility: %d", rec.Code)
	}
	if rec := do("DELETE", "/api/files/doc.txt", nil, "", true); rec.Code != 204 {
		t.Fatalf("delete: %d", rec.Code)
	}
	if rec := do("DELETE", "/api/files/doc.txt", nil, "", true); rec.Code != 404 {
		t.Fatalf("second delete: %d", rec.Code)
	}
}

func TestS3FailureIs500(t *testing.T) {
	s, f := newStoreFake(t)
	f.srv.Close()
	h := adminHandler(s, NewTokenAuth(t.TempDir()), 1<<20, adminConfig{})
	rec := httptest.NewRecorder()
	h.ServeHTTP(rec, httptest.NewRequest("GET", "/api/files", nil))
	if rec.Code != 500 || strings.Contains(rec.Body.String(), "127.0.0.1") {
		t.Fatalf("got %d %q", rec.Code, rec.Body)
	}
}

func writeToken(t *testing.T, dir, cur string, at time.Time) {
	t.Helper()
	for k, v := range map[string]string{"current": cur, "rotated-at": at.UTC().Format(time.RFC3339)} {
		if err := os.WriteFile(filepath.Join(dir, k), []byte(v+"\n"), 0o600); err != nil {
			t.Fatal(err)
		}
	}
}

func TestTokenAuth(t *testing.T) {
	dir := t.TempDir()
	a := NewTokenAuth(dir)
	if err := a.Check("Bearer anything"); err == nil {
		t.Fatal("no Secret yet: every token must be refused")
	}
	writeToken(t, dir, "the-token", time.Now())
	cases := map[string]bool{
		"Bearer the-token": true,
		"Bearer wrong":     false, "Bearer ": false, "the-token": false, "Basic the-token": false, "": false,
	}
	for h, ok := range cases {
		if err := a.Check(h); (err == nil) != ok {
			t.Errorf("Check(%q): ok=%v, want %v", h, err == nil, ok)
		}
	}
	writeToken(t, dir, "rotated", time.Now()) // a rotation: the old token stops working at once
	if err := a.Check("Bearer the-token"); err == nil {
		t.Error("the old token must be refused after a rotation")
	}
	if err := a.Check("Bearer rotated"); err != nil {
		t.Error("the new token must work")
	}
}

func TestUploadWithToken(t *testing.T) {
	dir := t.TempDir()
	writeToken(t, dir, "tok", time.Now())
	s := newStore(t)
	h := uploadHandler(s, NewTokenAuth(dir), 1<<20)
	send := func(auth, path string) int {
		req := httptest.NewRequest("PUT", path, strings.NewReader("data"))
		if auth != "" {
			req.Header.Set("Authorization", auth)
		}
		rec := httptest.NewRecorder()
		h.ServeHTTP(rec, req)
		return rec.Code
	}
	if c := send("", "/v1/files/a"); c != 401 {
		t.Errorf("no token: %d", c)
	}
	if c := send("Bearer nope", "/v1/files/a"); c != 401 {
		t.Errorf("bad token: %d", c)
	}
	if c := send("Bearer tok", "/v1/files/a?visibility=private"); c != 201 {
		t.Errorf("good token: %d", c)
	}
	if c := send("Bearer tok", "/v1/files/a?visibility=private"); c != 201 { // CI always overwrites
		t.Errorf("overwrite: %d", c)
	}
	if c := send("Bearer tok", "/v1/files/a?visibility=public"); c != 409 {
		t.Errorf("clash: %d", c)
	}
	if c := send("Bearer tok", "/v1/files/x?visibility=nope"); c != 400 {
		t.Errorf("bad visibility: %d", c)
	}
	if c := send("Bearer tok", "/v1/files/.hidden"); c != 400 {
		t.Errorf("bad name: %d", c)
	}
}

func TestAdminShowsToken(t *testing.T) {
	dir := t.TempDir()
	writeToken(t, dir, "tok", time.Now())
	h := adminHandler(newStore(t), NewTokenAuth(dir), 1<<20, adminConfig{})
	req := httptest.NewRequest("GET", "/api/token", nil)
	rec := httptest.NewRecorder()
	h.ServeHTTP(rec, req)
	if rec.Code != 403 {
		t.Fatalf("without header: %d", rec.Code)
	}
	req.Header.Set("X-Requested-With", "fileserver")
	rec = httptest.NewRecorder()
	h.ServeHTTP(rec, req)
	var info TokenInfo
	_ = json.Unmarshal(rec.Body.Bytes(), &info)
	if rec.Code != 200 || info.Current != "tok" || info.RotatedAt == nil {
		t.Fatalf("got %d %s", rec.Code, rec.Body)
	}
	// the public handler must know nothing about tokens
	rec = httptest.NewRecorder()
	publicHandler(newStore(t)).ServeHTTP(rec, httptest.NewRequest("GET", "/api/token", nil))
	if rec.Code == 200 {
		t.Fatal("public handler served /api/token")
	}
}

func TestPutChecksum(t *testing.T) {
	withSizes(t, 4, 5<<30, 1<<20)
	s, f := newStoreFake(t)
	sum := sha256.Sum256([]byte("payload"))
	good := hex.EncodeToString(sum[:])
	put := func(body, want string) error {
		_, err := s.Put("img", Private, strings.NewReader(body), 1<<20, 0, want)
		return err
	}
	if err := put("payload", strings.ToUpper(good)); err != nil { // case-insensitive, multipart (4 byte parts)
		t.Fatalf("matching sum: %v", err)
	}
	if err := put("truncated", good); !errors.Is(err, ErrChecksum) {
		t.Fatalf("want ErrChecksum, got %v", err)
	}
	if f.aborts != 1 || f.pending() != 0 {
		t.Fatalf("the mismatching multipart upload must be aborted: aborts %d pending %d", f.aborts, f.pending())
	}
	if err := put("payload", "xyz"); !errors.Is(err, ErrBadSum) {
		t.Fatalf("want ErrBadSum, got %v", err)
	}
	if got, _ := read(t, s, Private, "img"); got != "payload" {
		t.Fatalf("a refused upload replaced the good file: %q", got)
	}
	// single-part path: nothing is written at all
	partSize = 1 << 10
	puts := f.puts
	if err := put("short", good); !errors.Is(err, ErrChecksum) || f.puts != puts {
		t.Fatalf("single part mismatch: %v puts %d->%d", err, puts, f.puts)
	}
}

func TestMetrics(t *testing.T) {
	s := newStore(t)
	dir := t.TempDir()
	writeToken(t, dir, "tok", time.Now())
	a := NewTokenAuth(dir)
	reg := &metrics{reqs: map[[3]string]uint64{}, uploads: map[string]uint64{}, started: time.Now()}
	reg.addCollector(storeCollector(s))
	reg.addCollector(tokenCollector(a))

	h := reg.instrument("upload", uploadHandler(s, a, 1<<20))
	for _, c := range []struct{ auth, path string }{
		{"Bearer tok", "/v1/files/a?visibility=private"},
		{"Bearer tok", "/v1/files/a?visibility=public"}, // clash
		{"", "/v1/files/b"}, // unauthorized
	} {
		req := httptest.NewRequest("PUT", c.path, strings.NewReader("data"))
		if c.auth != "" {
			req.Header.Set("Authorization", c.auth)
		}
		h.ServeHTTP(httptest.NewRecorder(), req)
	}
	reg.countUpload(nil, 4)
	reg.countUpload(ErrClash, 0)

	rec := httptest.NewRecorder()
	reg.ServeHTTP(rec, httptest.NewRequest("GET", "/metrics", nil))
	out := rec.Body.String()
	for _, want := range []string{
		`fileserver_http_requests_total{mode="upload",method="PUT",code="201"} 1`,
		`fileserver_http_requests_total{mode="upload",method="PUT",code="409"} 1`,
		`fileserver_http_requests_total{mode="upload",method="PUT",code="401"} 1`,
		`fileserver_uploads_total{result="ok"} 1`,
		`fileserver_uploads_total{result="clash"} 1`,
		`fileserver_upload_bytes_total 4`,
		`fileserver_files{visibility="private"} 1`,
		`fileserver_files{visibility="public"} 0`,
		`# TYPE fileserver_bytes gauge`,
		`fileserver_bytes{visibility="private"} 4`,
		`fileserver_bytes{visibility="public"} 0`,
		`fileserver_token_rotated_timestamp_seconds `,
		`fileserver_http_requests_in_flight 0`,
	} {
		if !strings.Contains(out, want) {
			t.Errorf("metrics output lacks %q", want)
		}
	}
	for _, gone := range []string{"disk_free", "no_space"} {
		if strings.Contains(out, gone) {
			t.Errorf("metrics still mention %q", gone)
		}
	}
	if strings.Contains(out, "fileserver_token_rotated_timestamp_seconds 0\n") {
		t.Error("rotation time should be set")
	}
	if strings.Contains(out, "tok") && strings.Contains(out, "Bearer") {
		t.Error("metrics must never contain the token")
	}
}

func TestAdminInfo(t *testing.T) {
	s := newStore(t)
	_ = put(t, s, "a", Public, "12345")
	_ = put(t, s, "b", Private, "123")
	info := func(quota int64) map[string]any {
		h := adminHandler(s, NewTokenAuth(t.TempDir()), 1<<20, adminConfig{PublicURL: "https://files.example", UploadURL: "http://upload.example:8082", QuotaBytes: quota})
		rec := httptest.NewRecorder()
		h.ServeHTTP(rec, httptest.NewRequest("GET", "/api/info", nil))
		var m map[string]any
		_ = json.Unmarshal(rec.Body.Bytes(), &m)
		if rec.Code != 200 {
			t.Fatalf("got %d %s", rec.Code, rec.Body)
		}
		return m
	}
	m := info(1000)
	if m["publicUrl"] != "https://files.example" || m["uploadUrl"] != "http://upload.example:8082" || m["usedBytes"].(float64) != 8 || m["capacityBytes"].(float64) != 1000 || m["maxFileBytes"].(float64) != 1<<20 {
		t.Fatalf("got %v", m)
	}
	if info(0)["capacityBytes"].(float64) != 0 {
		t.Fatal("no quota means capacity 0")
	}
}

func TestSigningUsesUnsignedPayloadForParts(t *testing.T) {
	// the fake verifies every signature (an error fails the test); this pins the payload hashes the client sends
	withSizes(t, 4, 5<<30, 1<<20)
	f := newFakeS3(t)
	var seen []string
	inner := f.srv.Config.Handler
	f.srv.Config.Handler = http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		seen = append(seen, r.Method+" "+r.URL.RawQuery+" "+r.Header.Get("x-amz-content-sha256"))
		inner.ServeHTTP(w, r)
	})
	s, _ := NewStore(f.cfg())
	if _, err := s.Put("n", Private, strings.NewReader("0123456789"), 100, 0, ""); err != nil {
		t.Fatal(err)
	}
	var parts int
	for _, l := range seen {
		if strings.HasPrefix(l, "PUT partNumber") {
			parts++
			if !strings.HasSuffix(l, unsignedPayload) {
				t.Errorf("part not UNSIGNED-PAYLOAD: %s", l)
			}
		}
	}
	if parts != 3 {
		t.Fatalf("parts %d, requests %v", parts, seen)
	}
}

func TestMetricsMethodLabelIsBounded(t *testing.T) {
	reg := &metrics{reqs: map[[3]string]uint64{}, uploads: map[string]uint64{}, started: time.Now()}
	h := reg.instrument("public", http.NotFoundHandler())
	for _, m := range []string{"GET", "FOO", "BAR1", "BAR2", "PROPFIND"} {
		h.ServeHTTP(httptest.NewRecorder(), httptest.NewRequest(m, "/x", nil))
	}
	rec := httptest.NewRecorder()
	reg.ServeHTTP(rec, httptest.NewRequest("GET", "/metrics", nil))
	out := rec.Body.String()
	if !strings.Contains(out, `method="other",code="404"} 4`) || !strings.Contains(out, `method="GET",code="404"} 1`) {
		t.Fatalf("unexpected method labels:\n%s", out)
	}
	for _, bad := range []string{"FOO", "BAR1", "PROPFIND"} {
		if strings.Contains(out, bad) {
			t.Fatalf("client-chosen method %q became a label", bad)
		}
	}
}
