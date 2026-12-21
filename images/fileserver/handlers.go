package main

import (
	"embed"
	"encoding/json"
	"errors"
	"io"
	"log/slog"
	"mime"
	"net/http"
)

//go:embed web/index.html web/enroll.html
var webFS embed.FS

// downloadHeaders makes every file a download, so an uploaded HTML or SVG never runs on this origin.
func downloadHeaders(w http.ResponseWriter, name string) {
	h := w.Header()
	h.Set("Content-Type", "application/octet-stream")
	h.Set("Content-Disposition", mime.FormatMediaType("attachment", map[string]string{"filename": name}))
	h.Set("X-Content-Type-Options", "nosniff")
	h.Set("Content-Security-Policy", "sandbox; default-src 'none'")
}

// serveObject proxies an S3 answer (200, 206, 304 or 416) to the client. The S3 headers that matter for ranges and caching are
// copied; the status is the one S3 chose, so Range and If-* behave as they do at the origin.
func serveObject(w http.ResponseWriter, r *http.Request, name string, resp *http.Response) {
	defer resp.Body.Close()
	downloadHeaders(w, name)
	for _, k := range []string{"Content-Length", "Content-Range", "Accept-Ranges", "ETag", "Last-Modified"} {
		if v := resp.Header.Get(k); v != "" {
			w.Header().Set(k, v)
		}
	}
	body := resp.StatusCode == http.StatusOK || resp.StatusCode == http.StatusPartialContent
	if !body {
		w.Header().Del("Content-Length") // the body of a 304 or 416 is not forwarded
	}
	w.WriteHeader(resp.StatusCode)
	if body && r.Method != http.MethodHead {
		if _, err := io.Copy(w, resp.Body); err != nil {
			slog.Warn("download interrupted", "name", name, "err", err)
		}
	}
}

func writeJSON(w http.ResponseWriter, code int, v any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(code)
	_ = json.NewEncoder(w).Encode(v)
}

func httpError(w http.ResponseWriter, err error) {
	code := http.StatusInternalServerError
	switch {
	case errors.Is(err, ErrBadName), errors.Is(err, ErrBadSum):
		code = http.StatusBadRequest
	case errors.Is(err, ErrChecksum):
		code = http.StatusUnprocessableEntity
	case errors.Is(err, ErrNotFound):
		code = http.StatusNotFound
	case errors.Is(err, ErrClash):
		code = http.StatusConflict
	case errors.Is(err, ErrTooLarge):
		code = http.StatusRequestEntityTooLarge
	}
	var mbe *http.MaxBytesError
	if errors.As(err, &mbe) {
		code = http.StatusRequestEntityTooLarge
	}
	if code == http.StatusInternalServerError {
		slog.Error("request failed", "err", err)
		http.Error(w, "internal error", code)
		return
	}
	http.Error(w, err.Error(), code)
}

// publicHandler serves GET and HEAD of /<name> from the public/ prefix only.
func publicHandler(s *Store) http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("GET /{name}", func(w http.ResponseWriter, r *http.Request) {
		name := r.PathValue("name")
		resp, err := s.Open(r.Context(), r.Method, Public, name, r.Header)
		if errors.Is(err, ErrNotFound) {
			http.NotFound(w, r)
			return
		}
		if err != nil {
			httpError(w, err)
			return
		}
		w.Header().Set("Cache-Control", "public, max-age=300")
		serveObject(w, r, name, resp)
	})
	return mux
}

// uploadHandler: PUT /v1/files/<name>?visibility=private with the bearer token. The same name replaces the file. Public is refused: the token
// is held by CI jobs, and only a person publishes a file (admin page).
func uploadHandler(s *Store, a *TokenAuth, max int64) http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("PUT /v1/files/{name}", func(w http.ResponseWriter, r *http.Request) {
		// a == nil only on the loopback listener: the mTLS sidecar authenticated the caller, and every container of the pod can reach that listener
		if a != nil {
			if err := a.Check(r.Header.Get("Authorization")); err != nil {
				slog.Warn("upload refused", "remote", r.RemoteAddr)
				w.Header().Set("WWW-Authenticate", "Bearer")
				http.Error(w, err.Error(), http.StatusUnauthorized)
				return
			}
		}
		vis := Visibility(r.URL.Query().Get("visibility"))
		if vis == "" {
			vis = Private
		}
		name := r.PathValue("name")
		if !vis.valid() {
			http.Error(w, "visibility must be public or private", http.StatusBadRequest)
			return
		}
		if vis == Public {
			http.Error(w, "uploads are private; make the file public on the admin page", http.StatusForbidden)
			return
		}
		body := http.MaxBytesReader(w, r.Body, max)
		n, err := s.Put(name, vis, body, max, r.ContentLength, r.Header.Get("X-Content-SHA256"))
		m.countUpload(err, n)
		if err != nil {
			slog.Warn("upload failed", "name", name, "visibility", vis, "err", err)
			httpError(w, err)
			return
		}
		slog.Info("uploaded", "name", name, "visibility", vis, "bytes", n)
		writeJSON(w, http.StatusCreated, Entry{Name: name, Visibility: vis, Size: n})
	})
	return mux
}

// adminConfig: the URLs the admin page shows (links to copy).
type adminConfig struct {
	PublicURL  string
	UploadURL  string
	QuotaBytes int64 // shown as the capacity; 0 = unknown
	Passkey    *Passkey
}

// adminHandler has no login of its own (Omni is the gate). State-changing calls need X-Requested-With so other origins cannot trigger them.
func adminHandler(s *Store, a *TokenAuth, max int64, cfg adminConfig) http.Handler {
	mux := http.NewServeMux()
	guard := func(h http.HandlerFunc) http.HandlerFunc {
		return func(w http.ResponseWriter, r *http.Request) {
			if r.Header.Get("X-Requested-With") != "fileserver" {
				http.Error(w, "missing X-Requested-With header", http.StatusForbidden)
				return
			}
			h(w, r)
		}
	}
	page := func(file string) http.HandlerFunc {
		return func(w http.ResponseWriter, r *http.Request) {
			b, _ := webFS.ReadFile(file)
			w.Header().Set("Content-Type", "text/html; charset=utf-8")
			w.Header().Set("Content-Security-Policy", "default-src 'self'; img-src 'self' data:; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'")
			w.Header().Set("X-Content-Type-Options", "nosniff")
			_, _ = w.Write(b)
		}
	}
	mux.HandleFunc("GET /{$}", page("web/index.html"))
	// creates a passkey and shows its public key, which goes into keys.pem; the page stores nothing
	mux.HandleFunc("GET /enroll", page("web/enroll.html"))
	// deleting and making public need a signed request (passkey.go); a refusal says why
	passkeyGate := func(w http.ResponseWriter, r *http.Request, op, to string) bool {
		if err := cfg.Passkey.Check(r, op, r.PathValue("name"), to); err != nil {
			http.Error(w, "passkey: "+err.Error(), http.StatusForbidden)
			return false
		}
		return true
	}
	mux.HandleFunc("GET /api/info", func(w http.ResponseWriter, r *http.Request) {
		list, err := s.List()
		if err != nil {
			httpError(w, err)
			return
		}
		var used int64
		for _, e := range list {
			used += e.Size
		}
		writeJSON(w, http.StatusOK, map[string]any{
			"usedBytes": used, "capacityBytes": cfg.QuotaBytes, "maxFileBytes": max,
			"publicUrl": cfg.PublicURL, "uploadUrl": cfg.UploadURL, "passkey": cfg.Passkey.Enabled(),
		})
	})
	mux.HandleFunc("GET /api/files", func(w http.ResponseWriter, r *http.Request) {
		list, err := s.List()
		if err != nil {
			httpError(w, err)
			return
		}
		if list == nil {
			list = []Entry{}
		}
		writeJSON(w, http.StatusOK, list)
	})
	// shown on purpose: reaching this page takes the Omni login
	mux.HandleFunc("GET /api/token", guard(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Cache-Control", "no-store")
		writeJSON(w, http.StatusOK, a.Info())
	}))
	mux.HandleFunc("POST /api/files", guard(func(w http.ResponseWriter, r *http.Request) {
		vis := Visibility(r.URL.Query().Get("visibility"))
		if vis == "" {
			vis = Private
		}
		if !vis.valid() {
			http.Error(w, "visibility must be public or private", http.StatusBadRequest)
			return
		}
		// publishing needs the passkey, which signs the name: upload private, then make it public
		if vis == Public {
			http.Error(w, "upload private, then make the file public with a passkey", http.StatusForbidden)
			return
		}
		r.Body = http.MaxBytesReader(w, r.Body, max+(1<<20)) // the file plus multipart framing
		mr, err := r.MultipartReader()
		if err != nil {
			http.Error(w, "expected multipart/form-data", http.StatusBadRequest)
			return
		}
		for {
			part, err := mr.NextPart()
			if errors.Is(err, io.EOF) {
				break
			}
			if err != nil {
				httpError(w, err)
				return
			}
			if part.FormName() != "file" || part.FileName() == "" {
				continue
			}
			name := part.FileName()
			n, err := s.Put(name, vis, part, max, 0, "")
			m.countUpload(err, n)
			if err != nil {
				slog.Warn("admin upload failed", "name", name, "err", err)
				httpError(w, err)
				return
			}
			slog.Info("admin uploaded", "name", name, "visibility", vis, "bytes", n)
			writeJSON(w, http.StatusCreated, Entry{Name: name, Visibility: vis, Size: n})
			return
		}
		http.Error(w, "no file part", http.StatusBadRequest)
	}))
	mux.HandleFunc("DELETE /api/files/{name}", guard(func(w http.ResponseWriter, r *http.Request) {
		if !passkeyGate(w, r, "delete", "") {
			return
		}
		if err := s.Delete(r.PathValue("name")); err != nil {
			httpError(w, err)
			return
		}
		slog.Info("admin deleted", "name", r.PathValue("name"))
		w.WriteHeader(http.StatusNoContent)
	}))
	mux.HandleFunc("POST /api/files/{name}/visibility", guard(func(w http.ResponseWriter, r *http.Request) {
		to := Visibility(r.URL.Query().Get("to"))
		// only publishing needs the passkey: making a file private reduces what is exposed
		if to == Public && !passkeyGate(w, r, "visibility", string(Public)) {
			return
		}
		if err := s.Move(r.PathValue("name"), to); err != nil {
			httpError(w, err)
			return
		}
		slog.Info("admin moved", "name", r.PathValue("name"), "to", to)
		w.WriteHeader(http.StatusNoContent)
	}))
	mux.HandleFunc("GET /download/{vis}/{name}", func(w http.ResponseWriter, r *http.Request) {
		resp, err := s.Open(r.Context(), r.Method, Visibility(r.PathValue("vis")), r.PathValue("name"), r.Header)
		if errors.Is(err, ErrNotFound) {
			http.NotFound(w, r)
			return
		}
		if err != nil {
			httpError(w, err)
			return
		}
		serveObject(w, r, r.PathValue("name"), resp)
	})
	return mux
}
