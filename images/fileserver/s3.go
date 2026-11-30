package main

import (
	"fmt"
	"net/url"
	"strings"

	"github.com/minio/minio-go/v7"
	"github.com/minio/minio-go/v7/pkg/credentials"
)

// s3Config is the S3 connection, from the S3_* environment variables.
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

// newMinio builds the client without contacting the server: path-style addressing, static SigV4 credentials, and a fixed region
// so the SDK never probes the bucket location. It does not talk to S3 until the first request.
func newMinio(cfg s3Config) (*minio.Client, error) {
	if cfg.Region == "" {
		cfg.Region = "garage"
	}
	if err := cfg.validate(); err != nil {
		return nil, err
	}
	u, _ := url.Parse(cfg.Endpoint)
	return minio.New(u.Host, &minio.Options{
		Creds:        credentials.NewStaticV4(cfg.AccessKey, cfg.SecretKey, ""),
		Secure:       u.Scheme == "https",
		Region:       cfg.Region,
		BucketLookup: minio.BucketLookupPath,
	})
}
