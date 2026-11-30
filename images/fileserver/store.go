package main

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"hash"
	"io"
	"io/fs"
	"net/http"
	"net/url"
	"sort"
	"strings"
	"sync"
	"time"
	"unicode"
	"unicode/utf8"

	"github.com/minio/minio-go/v7"
)

// Visibility is the key prefix (public/ or private/) a file lives under. There is no other metadata.
type Visibility string

const (
	Public  Visibility = "public"
	Private Visibility = "private"
)

func (v Visibility) valid() bool { return v == Public || v == Private }

func (v Visibility) other() Visibility {
	if v == Public {
		return Private
	}
	return Public
}

var (
	ErrBadName  = errors.New("invalid file name: one plain name, up to 255 bytes, no / or \\, no control characters, not starting with '.'")
	ErrNotFound = errors.New("not found")
	ErrClash    = errors.New("name exists with the other visibility")
	ErrTooLarge = errors.New("file too large")
	ErrBadSum   = errors.New("X-Content-SHA256 must be 64 hex characters")
	ErrChecksum = errors.New("body does not match X-Content-SHA256")
)

// maxName is NAME_MAX.
const maxName = 255

// validName: one plain name (fs.ValidPath), no / or \, no leading dot, valid UTF-8, no control characters.
func validName(n string) bool {
	return len(n) <= maxName &&
		fs.ValidPath(n) &&
		!strings.ContainsAny(n, `/\`) &&
		!strings.HasPrefix(n, ".") &&
		utf8.ValidString(n) &&
		strings.IndexFunc(n, unicode.IsControl) < 0
}

// Entry is one file as shown in the admin list.
type Entry struct {
	Name       string     `json:"name"`
	Visibility Visibility `json:"visibility"`
	Size       int64      `json:"size"`
	Modified   time.Time  `json:"modified"`
}

// partSize is the multipart part size of uploads. minio-go buffers exactly one part in memory (it uploads parts one after the
// other from a single buffer), so this is the peak memory of an upload. The S3 minimum is 5 MiB; a package var so tests can use that.
var partSize = uint64(16 << 20)

// copyPartSize is the part size minio-go uses for server-side copies above maxSingleCopy (UploadPartCopy); package vars for tests.
var (
	copyPartSize  = uint64(1 << 30)
	maxSingleCopy = int64(5 << 30)
)

// Store keeps files in an S3 bucket as public/<name> and private/<name>.
type Store struct {
	c      *minio.Client
	bucket string
	mu     sync.Mutex // serialises the clash checks and the move, not the data transfer
}

// NewStore only validates the configuration; it does not talk to the bucket, so a briefly unreachable S3 does not stop the start.
func NewStore(cfg s3Config) (*Store, error) {
	c, err := newMinio(cfg)
	if err != nil {
		return nil, err
	}
	return &Store{c: c, bucket: cfg.Bucket}, nil
}

func objKey(v Visibility, name string) string { return string(v) + "/" + name }

func isNoSuchKey(err error) bool {
	r := minio.ToErrorResponse(err)
	return r.StatusCode == http.StatusNotFound || r.Code == minio.NoSuchKey
}

// stat returns the size of the object, or ok=false when it does not exist.
func (s *Store) stat(v Visibility, name string) (size int64, ok bool, err error) {
	ctx, cancel := context.WithTimeout(context.Background(), shortTimeout)
	defer cancel()
	info, err := s.c.StatObject(ctx, s.bucket, objKey(v, name), minio.StatObjectOptions{})
	if err != nil {
		if isNoSuchKey(err) {
			return 0, false, nil
		}
		return 0, false, err
	}
	return info.Size, true, nil
}

func (s *Store) exists(v Visibility, name string) (bool, error) {
	_, ok, err := s.stat(v, name)
	return ok, err
}

const (
	shortTimeout = 2 * time.Minute
	copyTimeout  = 30 * time.Minute
)

// checkedReader hashes the body, enforces the size limit and, at the end of the body, runs verify. A reader error makes minio-go
// abort the multipart upload; returning an error instead of io.EOF is what stops it from completing, so a rejected body never
// becomes visible.
type checkedReader struct {
	r      io.Reader
	h      hash.Hash
	max    int64
	n      int64
	want   []byte
	verify func() error // called once, at EOF, before the upload is completed
}

func (c *checkedReader) Read(p []byte) (int, error) {
	n, err := c.r.Read(p)
	c.n += int64(n)
	c.h.Write(p[:n])
	if c.n > c.max {
		return n, ErrTooLarge
	}
	if errors.Is(err, io.EOF) {
		if c.want != nil && !bytes.Equal(c.h.Sum(nil), c.want) {
			return n, ErrChecksum
		}
		if verr := c.verify(); verr != nil {
			return n, verr
		}
	}
	return n, err
}

// Put streams r to S3 with a multipart upload of partSize parts (one buffered at a time) and returns the stored size. The object
// appears only when the SDK completes the upload at the end of the body; any error, a too large body or a checksum mismatch makes
// it abort the upload instead. wantSum is an optional hex SHA-256 of the body.
func (s *Store) Put(name string, vis Visibility, r io.Reader, max, sizeHint int64, wantSum string) (int64, error) {
	if !validName(name) || !vis.valid() {
		return 0, ErrBadName
	}
	var want []byte
	if wantSum = strings.TrimSpace(wantSum); wantSum != "" {
		var err error
		if want, err = hex.DecodeString(wantSum); err != nil || len(want) != sha256.Size {
			return 0, ErrBadSum
		}
	}
	if sizeHint > max {
		return 0, ErrTooLarge
	}
	if clash, err := s.exists(vis.other(), name); err != nil {
		return 0, err
	} else if clash {
		return 0, ErrClash
	}
	cr := &checkedReader{r: r, h: sha256.New(), max: max, want: want}
	// the last look at the other visibility, just before the SDK completes the upload
	cr.verify = func() error {
		s.mu.Lock()
		defer s.mu.Unlock()
		if clash, err := s.exists(vis.other(), name); err != nil {
			return err
		} else if clash {
			return ErrClash
		}
		return nil
	}
	// Size -1: the SDK streams from a single partSize buffer. No ctx timeout: the upload is bounded by the client's connection.
	// DisableContentSha256: parts are sent as UNSIGNED-PAYLOAD (not aws-chunked), the body is checked by our own SHA-256.
	_, err := s.c.PutObject(context.Background(), s.bucket, objKey(vis, name), cr, -1, minio.PutObjectOptions{
		PartSize:             partSize,
		NumThreads:           1,
		DisableContentSha256: true,
		ContentType:          "application/octet-stream",
	})
	if err != nil {
		// our own sentinel errors come back as they are; anything else is an S3 or network error
		return 0, err
	}
	return cr.n, nil
}

// Open starts a GET (or HEAD) of the object with the client's Range and conditional headers, through a presigned URL so that
// the status (200, 206, 304, 416) and the headers are S3's own. The caller closes the body. A missing object is ErrNotFound.
func (s *Store) Open(ctx context.Context, method string, vis Visibility, name string, in http.Header) (*http.Response, error) {
	if !validName(name) || !vis.valid() {
		return nil, ErrNotFound
	}
	var u *url.URL
	var err error
	if method == http.MethodHead {
		u, err = s.c.PresignedHeadObject(ctx, s.bucket, objKey(vis, name), time.Minute, nil)
	} else {
		method = http.MethodGet
		u, err = s.c.PresignedGetObject(ctx, s.bucket, objKey(vis, name), time.Minute, nil)
	}
	if err != nil {
		return nil, err
	}
	req, err := http.NewRequestWithContext(ctx, method, u.String(), nil)
	if err != nil {
		return nil, err
	}
	for _, k := range []string{"Range", "If-Range", "If-Match", "If-None-Match", "If-Modified-Since", "If-Unmodified-Since"} {
		if v := in.Get(k); v != "" {
			req.Header.Set(k, v)
		}
	}
	resp, err := http.DefaultClient.Do(req)
	if err != nil {
		return nil, err
	}
	switch resp.StatusCode {
	case http.StatusOK, http.StatusPartialContent, http.StatusNotModified, http.StatusRequestedRangeNotSatisfiable, http.StatusPreconditionFailed:
		return resp, nil
	case http.StatusNotFound:
		resp.Body.Close()
		return nil, ErrNotFound
	}
	defer resp.Body.Close()
	b, _ := io.ReadAll(io.LimitReader(resp.Body, 4<<10))
	return nil, fmt.Errorf("s3: status %d: %s", resp.StatusCode, b)
}

func (s *Store) List() ([]Entry, error) {
	var out []Entry
	ctx, cancel := context.WithTimeout(context.Background(), shortTimeout)
	defer cancel()
	for _, v := range []Visibility{Public, Private} {
		prefix := string(v) + "/"
		for o := range s.c.ListObjects(ctx, s.bucket, minio.ListObjectsOptions{Prefix: prefix, Recursive: true}) {
			if o.Err != nil {
				return nil, o.Err
			}
			name := strings.TrimPrefix(o.Key, prefix)
			if !validName(name) {
				continue
			}
			out = append(out, Entry{Name: name, Visibility: v, Size: o.Size, Modified: o.LastModified.UTC()})
		}
	}
	sort.Slice(out, func(i, j int) bool { return out[i].Name < out[j].Name })
	return out, nil
}

// Delete removes the name from both prefixes.
func (s *Store) Delete(name string) error {
	if !validName(name) {
		return ErrBadName
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	found := false
	for _, v := range []Visibility{Public, Private} {
		ok, err := s.exists(v, name)
		if err != nil {
			return err
		}
		if !ok {
			continue
		}
		ctx, cancel := context.WithTimeout(context.Background(), shortTimeout)
		err = s.c.RemoveObject(ctx, s.bucket, objKey(v, name), minio.RemoveObjectOptions{})
		cancel()
		if err != nil {
			return err
		}
		found = true
	}
	if !found {
		return ErrNotFound
	}
	return nil
}

// Move changes a file's visibility with a server-side copy, then deletes the source. CopyObject handles up to 5 GiB; minio-go's
// CopyObject does not split, so larger objects go through ComposeObject, which copies in copyPartSize ranges (UploadPartCopy).
func (s *Store) Move(name string, to Visibility) error {
	if !validName(name) || !to.valid() {
		return ErrBadName
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	if ok, err := s.exists(to, name); err != nil {
		return err
	} else if ok {
		return nil
	}
	size, ok, err := s.stat(to.other(), name)
	if err != nil {
		return err
	}
	if !ok {
		return ErrNotFound
	}
	ctx, cancel := context.WithTimeout(context.Background(), copyTimeout)
	defer cancel()
	src := minio.CopySrcOptions{Bucket: s.bucket, Object: objKey(to.other(), name)}
	dst := minio.CopyDestOptions{Bucket: s.bucket, Object: objKey(to, name), PartSize: copyPartSize}
	if size <= maxSingleCopy {
		_, err = s.c.CopyObject(ctx, dst, src)
	} else {
		_, err = s.c.ComposeObject(ctx, dst, src) // multipart server-side copy
	}
	if err != nil {
		return fmt.Errorf("move: %w", err)
	}
	if err := s.c.RemoveObject(ctx, s.bucket, src.Object, minio.RemoveObjectOptions{}); err != nil {
		return fmt.Errorf("move: %w", err)
	}
	return nil
}
