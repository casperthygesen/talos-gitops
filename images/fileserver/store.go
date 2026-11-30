package main

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"log/slog"
	"net/http"
	"sort"
	"strings"
	"sync"
	"time"
	"unicode"
	"unicode/utf8"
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

// Tunables, package variables so tests can use tiny sizes.
var (
	partSize      = 16 << 20       // upload part buffered in memory; never more than one per upload (S3 minimum is 5 MiB except the last part)
	copyThreshold = int64(5 << 30) // CopyObject limit; larger objects are copied with UploadPartCopy
	copyPartSize  = int64(256 << 20)
)

// Store keeps files in an S3 bucket as public/<name> and private/<name>.
type Store struct {
	c  *s3Client
	mu sync.Mutex // serialises the clash check and the write or move, not the data transfer
}

// NewStore only validates the configuration; it does not talk to the bucket, so a briefly unreachable S3 does not stop the start.
func NewStore(cfg s3Config) (*Store, error) {
	c, err := newS3Client(cfg)
	if err != nil {
		return nil, err
	}
	return &Store{c: c}, nil
}

func objKey(v Visibility, name string) string { return string(v) + "/" + name }

func (s *Store) exists(v Visibility, name string) (bool, error) {
	_, ok, err := s.c.head(objKey(v, name))
	return ok, err
}

// Put streams r to S3 and returns the stored size. Bodies up to one part are a single PutObject; larger ones are a multipart
// upload that becomes visible only at CompleteMultipartUpload, and is aborted on any error. wantSum is an optional hex SHA-256 of the body.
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

	key := objKey(vis, name)
	lr := io.LimitReader(r, max+1)
	h := sha256.New()
	buf := make([]byte, partSize)
	var (
		total    int64
		uploadID string
		parts    []s3Part
		n        int
	)
	abort := func() {
		if uploadID != "" {
			if err := s.c.abort(key, uploadID); err != nil {
				slog.Warn("abort multipart upload failed", "key", key, "err", err)
			}
		}
	}
	for {
		var err error
		n, err = io.ReadFull(lr, buf)
		last := errors.Is(err, io.EOF) || errors.Is(err, io.ErrUnexpectedEOF)
		if err != nil && !last {
			abort()
			return 0, err
		}
		total += int64(n)
		h.Write(buf[:n])
		if total > max {
			abort()
			return 0, ErrTooLarge
		}
		if last && uploadID == "" {
			break // fits in one part
		}
		if n > 0 {
			if uploadID == "" {
				if uploadID, err = s.c.createMultipart(key); err != nil {
					return 0, err
				}
			}
			etag, err := s.c.uploadPart(key, uploadID, len(parts)+1, buf[:n])
			if err != nil {
				abort()
				return 0, err
			}
			parts = append(parts, s3Part{PartNumber: len(parts) + 1, ETag: etag})
		}
		if last {
			break
		}
	}
	sum := h.Sum(nil)
	if want != nil && !bytes.Equal(sum, want) {
		abort()
		return 0, ErrChecksum
	}

	s.mu.Lock()
	defer s.mu.Unlock()
	if clash, err := s.exists(vis.other(), name); err != nil || clash {
		abort()
		if err != nil {
			return 0, err
		}
		return 0, ErrClash
	}
	if uploadID == "" {
		if err := s.c.put(key, buf[:n], hex.EncodeToString(sum)); err != nil {
			return 0, err
		}
		return total, nil
	}
	if err := s.c.complete(key, uploadID, parts); err != nil {
		abort()
		return 0, err
	}
	return total, nil
}

// Open starts a GET (or HEAD) of the object with the client's Range and conditional headers. The caller closes the body.
// The response status is 200, 206, 304 or 416; a missing object is ErrNotFound.
func (s *Store) Open(ctx context.Context, method string, vis Visibility, name string, in http.Header) (*http.Response, error) {
	if !validName(name) || !vis.valid() {
		return nil, ErrNotFound
	}
	h := http.Header{}
	for _, k := range []string{"Range", "If-Range", "If-Match", "If-None-Match", "If-Modified-Since", "If-Unmodified-Since"} {
		if v := in.Get(k); v != "" {
			h.Set(k, v)
		}
	}
	resp, err := s.c.get(ctx, method, objKey(vis, name), h)
	if err != nil {
		if isS3NotFound(err) {
			return nil, ErrNotFound
		}
		return nil, err
	}
	return resp, nil
}

func (s *Store) List() ([]Entry, error) {
	var out []Entry
	for _, v := range []Visibility{Public, Private} {
		prefix := string(v) + "/"
		objs, err := s.c.list(prefix)
		if err != nil {
			return nil, err
		}
		for _, o := range objs {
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
		if err := s.c.delete(objKey(v, name)); err != nil {
			return err
		}
		found = true
	}
	if !found {
		return ErrNotFound
	}
	return nil
}

// Move changes a file's visibility with a server-side copy, then deletes the source.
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
	src, dst := objKey(to.other(), name), objKey(to, name)
	size, ok, err := s.c.head(src)
	if err != nil {
		return err
	}
	if !ok {
		return ErrNotFound
	}
	if err := s.copyObject(src, dst, size); err != nil {
		return fmt.Errorf("move: %w", err)
	}
	if err := s.c.delete(src); err != nil {
		return fmt.Errorf("move: %w", err)
	}
	return nil
}

func (s *Store) copyObject(src, dst string, size int64) error {
	if size <= copyThreshold {
		return s.c.copy(src, dst)
	}
	id, err := s.c.createMultipart(dst)
	if err != nil {
		return err
	}
	var parts []s3Part
	for off := int64(0); off < size; off += copyPartSize {
		last := min(off+copyPartSize, size) - 1
		etag, err := s.c.uploadPartCopy(dst, id, len(parts)+1, src, off, last)
		if err != nil {
			_ = s.c.abort(dst, id)
			return err
		}
		parts = append(parts, s3Part{PartNumber: len(parts) + 1, ETag: etag})
	}
	if err := s.c.complete(dst, id, parts); err != nil {
		_ = s.c.abort(dst, id)
		return err
	}
	return nil
}
