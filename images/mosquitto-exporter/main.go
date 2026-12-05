// mosquitto-exporter: a Prometheus exporter for the Mosquitto $SYS topics, derived from
// github.com/rommelandrea/mosquitto-exporter, and for the Shelly sensor readings on shelly/+/status/#.
// Configured by environment variables only.
package main

import (
	"crypto/tls"
	"crypto/x509"
	"encoding/json"
	"log"
	"net/http"
	"os"
	"regexp"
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

// Shelly status JSON fields that become metrics, labelled by sensor (shelly/<sensor>/status/...) and topic.
// A dotted path reads a nested object (aenergy.total).
var fields = map[string]*field{
	"tC":            {prometheus.NewDesc("shelly_temperature_celsius", "Temperature", []string{"sensor", "topic"}, nil), prometheus.GaugeValue},
	"rh":            {prometheus.NewDesc("shelly_humidity_percent", "Relative humidity", []string{"sensor", "topic"}, nil), prometheus.GaugeValue},
	"apower":        {prometheus.NewDesc("shelly_power_watts", "Active power", []string{"sensor", "topic"}, nil), prometheus.GaugeValue},
	"voltage":       {prometheus.NewDesc("shelly_voltage_volts", "Voltage", []string{"sensor", "topic"}, nil), prometheus.GaugeValue},
	"current":       {prometheus.NewDesc("shelly_current_amperes", "Current", []string{"sensor", "topic"}, nil), prometheus.GaugeValue},
	"aenergy.total": {prometheus.NewDesc("shelly_energy_watt_hours_total", "Energy consumed", []string{"sensor", "topic"}, nil), prometheus.CounterValue},
	"output":        {prometheus.NewDesc("shelly_output_on", "1 when the switch output is on", []string{"sensor", "topic"}, nil), prometheus.GaugeValue},
}

type field struct {
	desc *prometheus.Desc
	kind prometheus.ValueType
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

type readingKey struct{ topic, field string }

type reading struct {
	sensor string
	value  float64
	at     time.Time
}

// collector holds the last value of every $SYS topic seen and the last Shelly readings.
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
		ch <- prometheus.NewMetricWithTimestamp(r.at, prometheus.MustNewConstMetric(fields[k.field].desc, fields[k.field].kind, r.value, r.sensor, k.topic))
	}
}

// updateReading stores the fields listed in `fields` of a shelly/<sensor>/status/<component> message.
func (c *collector) updateReading(topic string, payload []byte) {
	parts := strings.Split(topic, "/")
	if len(parts) < 4 {
		return
	}
	var msg map[string]any
	if json.Unmarshal(payload, &msg) != nil {
		return
	}
	now := time.Now()
	c.mu.Lock()
	defer c.mu.Unlock()
	for path := range fields {
		if v, ok := lookup(msg, path); ok {
			c.readings[readingKey{topic, path}] = reading{sensor: parts[1], value: v, at: now}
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
	c := &collector{values: map[string]float64{}, readings: map[readingKey]reading{}, ttl: ttl}

	opts := mqtt.NewClientOptions().AddBroker(endpoint).SetCleanSession(true).SetAutoReconnect(true)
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
		for filter, handle := range map[string]func(string, []byte){"$SYS/#": c.update, "shelly/+/status/#": c.updateReading} {
			t := cl.Subscribe(filter, 0, func(_ mqtt.Client, m mqtt.Message) { handle(m.Topic(), m.Payload()) })
			if t.Wait() && t.Error() != nil {
				log.Printf("subscribe %s: %v", filter, t.Error())
			}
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
	log.Fatal(http.ListenAndServe(bind, nil))
}
