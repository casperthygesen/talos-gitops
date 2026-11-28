// mosquitto-exporter: a Prometheus exporter for the Mosquitto $SYS topics, derived from
// github.com/rommelandrea/mosquitto-exporter. Configured by environment variables only.
package main

import (
	"crypto/tls"
	"crypto/x509"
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

var unsafe = regexp.MustCompile(`[^a-zA-Z0-9_]`)

// collector holds the last value of every $SYS topic seen.
type collector struct {
	mu     sync.Mutex
	values map[string]float64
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
	c := &collector{values: map[string]float64{}}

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
		t := cl.Subscribe("$SYS/#", 0, func(_ mqtt.Client, m mqtt.Message) { c.update(m.Topic(), m.Payload()) })
		if t.Wait() && t.Error() != nil {
			log.Printf("subscribe: %v", t.Error())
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
	reg.MustRegister(c)
	http.Handle("/metrics", promhttp.HandlerFor(reg, promhttp.HandlerOpts{}))
	log.Fatal(http.ListenAndServe(bind, nil))
}
