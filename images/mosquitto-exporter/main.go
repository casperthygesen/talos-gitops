// mosquitto-exporter: a Prometheus exporter for the Mosquitto $SYS topics, derived from
// github.com/rommelandrea/mosquitto-exporter, and for JSON readings on any topic, described by a JSON file (CONFIG_FILE).
// The rest is configured by environment variables.
package main

import (
	"bytes"
	"crypto/tls"
	"crypto/x509"
	"encoding/json"
	"log"
	"fmt"
	"net/http"
	"os"
	"regexp"
	"sort"
	"strconv"
	"strings"
	"sync"
	"time"

	mqtt "github.com/eclipse/paho.mqtt.golang"
	"github.com/prometheus/client_golang/prometheus"
	"github.com/prometheus/client_golang/prometheus/promhttp"
)

// $SYS topics that only ever grow; every other numeric topic is a gauge.
var counters = map[string]bool{
	"$SYS/broker/bytes/received":            true,
	"$SYS/broker/bytes/sent":                true,
	"$SYS/broker/messages/received":         true,
	"$SYS/broker/messages/sent":             true,
	"$SYS/broker/publish/bytes/received":    true,
	"$SYS/broker/publish/bytes/sent":        true,
	"$SYS/broker/publish/messages/received": true,
	"$SYS/broker/publish/messages/sent":     true,
	"$SYS/broker/publish/messages/dropped":  true,
	"$SYS/broker/uptime":                    true,
	"$SYS/broker/clients/total":             true,
}

// ruleConfig is one entry of CONFIG_FILE: every message on Topic is a JSON object whose Fields become metrics.
// Labels maps a label name to the index of a topic segment (shelly/<sensor>/status/x: {"sensor": 1}); the label "topic" is always set.
type ruleConfig struct {
	Topic  string         `json:"topic"`
	Labels map[string]int `json:"labels"`
	Fields []fieldConfig  `json:"fields"`
}

type fieldConfig struct {
	Path   string `json:"path"` // dotted path into the JSON object, e.g. aenergy.total
	Metric string `json:"metric"`
	Help   string `json:"help"`
	Type   string `json:"type"` // gauge (default) or counter
}

type field struct {
	path   string
	metric string
	desc   *prometheus.Desc
	kind   prometheus.ValueType
}

type rule struct {
	topic    string
	labelIdx []int // topic segment of each label, in label name order
	fields   []field
}

var (
	metricName = regexp.MustCompile(`^[a-zA-Z_:][a-zA-Z0-9_:]*$`)
	labelName  = regexp.MustCompile(`^[a-zA-Z_][a-zA-Z0-9_]*$`)
)

// loadRules reads and validates CONFIG_FILE.
func loadRules(path string) ([]*rule, error) {
	raw, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}
	var cfg struct {
		Readings []ruleConfig `json:"readings"`
	}
	dec := json.NewDecoder(bytes.NewReader(raw))
	dec.DisallowUnknownFields()
	if err := dec.Decode(&cfg); err != nil {
		return nil, fmt.Errorf("%s: %w", path, err)
	}
	seen := map[string]bool{}
	var rules []*rule
	for _, rc := range cfg.Readings {
		if rc.Topic == "" || len(rc.Fields) == 0 {
			return nil, fmt.Errorf("%s: a reading needs a topic and fields", path)
		}
		names := make([]string, 0, len(rc.Labels))
		for n, i := range rc.Labels {
			if !labelName.MatchString(n) || n == "topic" || i < 0 {
				return nil, fmt.Errorf("%s: invalid label %q for %s", path, n, rc.Topic)
			}
			names = append(names, n)
		}
		sort.Strings(names)
		r := &rule{topic: rc.Topic}
		for _, n := range names {
			r.labelIdx = append(r.labelIdx, rc.Labels[n])
		}
		for _, fc := range rc.Fields {
			kind := prometheus.GaugeValue
			switch fc.Type {
			case "", "gauge":
			case "counter":
				kind = prometheus.CounterValue
			default:
				return nil, fmt.Errorf("%s: unknown type %q for %s", path, fc.Type, fc.Metric)
			}
			if fc.Path == "" || !metricName.MatchString(fc.Metric) || seen[fc.Metric] {
				return nil, fmt.Errorf("%s: invalid or duplicate metric %q", path, fc.Metric)
			}
			seen[fc.Metric] = true
			r.fields = append(r.fields, field{fc.Path, fc.Metric, prometheus.NewDesc(fc.Metric, fc.Help, append(append([]string{}, names...), "topic"), nil), kind})
		}
		rules = append(rules, r)
	}
	return rules, nil
}

// lookup returns the number (or boolean as 0/1) at a dotted path of a decoded JSON object.
func lookup(msg map[string]any, path string) (float64, bool) {
	var cur any = msg
	for _, key := range strings.Split(path, ".") {
		m, ok := cur.(map[string]any)
		if !ok {
			return 0, false
		}
		cur = m[key]
	}
	switch v := cur.(type) {
	case float64:
		return v, true
	case bool:
		if v {
			return 1, true
		}
		return 0, true
	}
	return 0, false
}

var unsafe = regexp.MustCompile(`[^a-zA-Z0-9_]`)

type readingKey struct{ topic, metric string }

type reading struct {
	f      field
	labels []string // label values, the topic last
	value  float64
	at     time.Time
}

// collector holds the last value of every $SYS topic seen and the last JSON readings.
type collector struct {
	mu       sync.Mutex
	values   map[string]float64
	readings map[readingKey]reading
	ttl      time.Duration
}

func (c *collector) Describe(chan<- *prometheus.Desc) {}

func (c *collector) Collect(ch chan<- prometheus.Metric) {
	c.mu.Lock()
	defer c.mu.Unlock()
	for topic, v := range c.values {
		kind := prometheus.GaugeValue
		if counters[topic] {
			kind = prometheus.CounterValue
		}
		name := unsafe.ReplaceAllString(strings.TrimPrefix(topic, "$SYS/"), "_")
		ch <- prometheus.MustNewConstMetric(prometheus.NewDesc(name, topic, nil, nil), kind, v)
	}
	now := time.Now()
	for k, r := range c.readings {
		if now.Sub(r.at) > c.ttl { // a silent sensor drops out of /metrics
			delete(c.readings, k)
			continue
		}
		// the sample carries the message time, so the series ends 5 minutes after the last message
		ch <- prometheus.NewMetricWithTimestamp(r.at, prometheus.MustNewConstMetric(r.f.desc, r.f.kind, r.value, r.labels...))
	}
}

// updateReading stores the fields of r found in a JSON message.
func (c *collector) updateReading(r *rule, topic string, payload []byte) {
	parts := strings.Split(topic, "/")
	labels := make([]string, 0, len(r.labelIdx)+1)
	for _, i := range r.labelIdx {
		if i >= len(parts) {
			return
		}
		labels = append(labels, parts[i])
	}
	labels = append(labels, topic)
	var msg map[string]any
	if json.Unmarshal(payload, &msg) != nil {
		return
	}
	now := time.Now()
	c.mu.Lock()
	defer c.mu.Unlock()
	for _, f := range r.fields {
		if v, ok := lookup(msg, f.path); ok {
			c.readings[readingKey{topic, f.metric}] = reading{f: f, labels: labels, value: v, at: now}
		}
	}
}

func (c *collector) update(topic string, payload []byte) {
	v, err := strconv.ParseFloat(string(payload), 64) // skips the non-numeric version and timestamp topics
	if err != nil {
		return
	}
	c.mu.Lock()
	c.values[topic] = v
	c.mu.Unlock()
}

func env(key, def string) string {
	if v := os.Getenv(key); v != "" {
		return v
	}
	return def
}

func main() {
	endpoint := env("BROKER_ENDPOINT", "ssl://127.0.0.1:8883")
	bind := env("BIND_ADDRESS", ":9234")
	ttl, err := time.ParseDuration(env("READINGS_TTL", "15m"))
	if err != nil {
		log.Fatal(err)
	}
	var rules []*rule
	if path := os.Getenv("CONFIG_FILE"); path != "" {
		if rules, err = loadRules(path); err != nil {
			log.Fatal(err)
		}
	}
	c := &collector{values: map[string]float64{}, readings: map[readingKey]reading{}, ttl: ttl}

	opts := mqtt.NewClientOptions().AddBroker(endpoint).SetCleanSession(true).SetAutoReconnect(true).
		SetMaxReconnectInterval(10 * time.Second) // /healthz gates the broker's readiness
	if cert, key := os.Getenv("MQTT_CERT"), os.Getenv("MQTT_KEY"); cert != "" && key != "" {
		pair, err := tls.LoadX509KeyPair(cert, key)
		if err != nil {
			log.Fatal(err)
		}
		cfg := &tls.Config{Certificates: []tls.Certificate{pair}, MinVersion: tls.VersionTLS12}
		if ca := os.Getenv("MQTT_CA"); ca != "" {
			pem, err := os.ReadFile(ca)
			if err != nil {
				log.Fatal(err)
			}
			cfg.RootCAs = x509.NewCertPool()
			cfg.RootCAs.AppendCertsFromPEM(pem)
		}
		opts.SetTLSConfig(cfg)
	}
	// Subscribing on every (re)connect keeps the exporter working across broker restarts.
	opts.OnConnect = func(cl mqtt.Client) {
		subscribe := func(filter string, handle func(string, []byte)) {
			t := cl.Subscribe(filter, 0, func(_ mqtt.Client, m mqtt.Message) { handle(m.Topic(), m.Payload()) })
			if t.Wait() && t.Error() != nil {
				log.Printf("subscribe %s: %v", filter, t.Error())
			}
		}
		subscribe("$SYS/#", c.update)
		for _, r := range rules {
			subscribe(r.topic, func(topic string, payload []byte) { c.updateReading(r, topic, payload) })
		}
	}
	opts.OnConnectionLost = func(_ mqtt.Client, err error) { log.Printf("connection lost: %v", err) }
	cl := mqtt.NewClient(opts)
	for {
		if t := cl.Connect(); t.Wait() && t.Error() == nil {
			break
		} else {
			log.Printf("connect: %v", t.Error())
		}
		time.Sleep(5 * time.Second)
	}

	reg := prometheus.NewRegistry()
	reg.MustRegister(c, prometheus.NewGaugeFunc(prometheus.GaugeOpts{
		Name: "mosquitto_exporter_connected",
		Help: "1 when the exporter is connected to the broker",
	}, func() float64 {
		if cl.IsConnectionOpen() {
			return 1
		}
		return 0
	}))
	http.Handle("/metrics", promhttp.HandlerFor(reg, promhttp.HandlerOpts{}))
	// Probes the broker through this session: a kubelet TCP probe on the mTLS listener logs an OpenSSL error each time.
	http.HandleFunc("/healthz", func(w http.ResponseWriter, _ *http.Request) {
		if !cl.IsConnectionOpen() {
			http.Error(w, "not connected to the broker", http.StatusServiceUnavailable)
		}
	})
	log.Fatal(http.ListenAndServe(bind, nil))
}
