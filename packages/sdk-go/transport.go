// @implements COM-3163
// @implements COM-3163.emit_multilang_runtime_trace
// @implements COM-3194
// @implements COM-3194.sync_ts_go_trace_levels
// Transport layer: receiver.json discovery, HTTP trace ingest, trace level sync, and loopback framed TCP.
package tracesdk

import (
	"bytes"
	"context"
	"crypto/rand"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"time"
)

const (
	// MaxFrameBytes is the maximum framed payload size accepted by tracestorage (8 MiB).
	MaxFrameBytes = 8 * 1024 * 1024
	// MaxBatchSize is the maximum number of events sent in one batch.
	MaxBatchSize = 256
	// DefaultIngestPath is appended when an HTTP receiver URL has an empty or "/" path.
	DefaultIngestPath = "/api/traces/ingest"
	// DefaultLevelsPath is the se-server HTTP endpoint serving active per-element trace level overrides.
	DefaultLevelsPath = "/api/traces/levels"
)

// EndpointKind distinguishes HTTP trace ingest from loopback framed TCP.
type EndpointKind string

const (
	EndpointHTTP EndpointKind = "http"
	EndpointTCP  EndpointKind = "tcp"
)

// ResolvedEndpoint describes the active destination for trace batches.
type ResolvedEndpoint struct {
	Kind       EndpointKind
	URL        string
	Host       string
	Port       int
	Token      string
	ProjectDir string
}

var (
	loopbackAddrRe = regexp.MustCompile(`^127\.0\.0\.1:(\d{1,5})$`)
	hexTokenRe     = regexp.MustCompile(`^[0-9a-f]{64}$`)
)

// NormalizeIngestURL validates an HTTP(S) URL and defaults empty or "/" paths to DefaultIngestPath.
func NormalizeIngestURL(rawURL string) (string, error) {
	parsed, err := url.Parse(strings.TrimSpace(rawURL))
	if err != nil {
		return "", err
	}
	if parsed.Scheme != "http" && parsed.Scheme != "https" {
		return "", fmt.Errorf("unsupported trace ingest scheme: %q", parsed.Scheme)
	}
	if parsed.Host == "" {
		return "", errors.New("trace ingest URL missing host")
	}
	if parsed.Path == "" || parsed.Path == "/" {
		parsed.Path = DefaultIngestPath
	}
	return parsed.String(), nil
}

// NormalizeTraceLevelsURL validates an HTTP(S) URL for trace level sync and defaults empty or "/" paths to DefaultLevelsPath.
func NormalizeTraceLevelsURL(rawURL string) (string, error) {
	parsed, err := url.Parse(strings.TrimSpace(rawURL))
	if err != nil {
		return "", err
	}
	if parsed.Scheme != "http" && parsed.Scheme != "https" {
		return "", fmt.Errorf("unsupported trace levels scheme: %q", parsed.Scheme)
	}
	if parsed.Host == "" {
		return "", errors.New("trace levels URL missing host")
	}
	if parsed.Path == "" || parsed.Path == "/" {
		parsed.Path = DefaultLevelsPath
	}
	return parsed.String(), nil
}

// DeriveTraceLevelsURL derives the se-server trace-levels sync URL from an HTTP ingest URL.
func DeriveTraceLevelsURL(ingestURL string) (string, error) {
	parsed, err := url.Parse(strings.TrimSpace(ingestURL))
	if err != nil {
		return "", err
	}
	if parsed.Scheme != "http" && parsed.Scheme != "https" {
		return "", fmt.Errorf("unsupported trace ingest scheme: %q", parsed.Scheme)
	}
	if parsed.Host == "" {
		return "", errors.New("trace ingest URL missing host")
	}
	parsed.RawQuery = ""
	parsed.Fragment = ""
	trimmed := strings.TrimRight(parsed.Path, "/")
	switch {
	case strings.HasSuffix(trimmed, "/api/traces/ingest"):
		parsed.Path = strings.TrimSuffix(trimmed, "/api/traces/ingest") + DefaultLevelsPath
	case strings.HasSuffix(trimmed, "/api/traces"):
		parsed.Path = strings.TrimSuffix(trimmed, "/api/traces") + DefaultLevelsPath
	default:
		parsed.Path = DefaultLevelsPath
	}
	return parsed.String(), nil
}

// ResolveTraceLevelsEndpoint resolves the se-server HTTP endpoint for syncing per-element trace levels.
// Returns nil when unattached or when only a TCP-only receiver without an HTTP URL is configured.
func ResolveTraceLevelsEndpoint(traceLevelsURL, receiverURL, projectDir, token string) *ResolvedEndpoint {
	envLevelsURL := strings.TrimSpace(traceLevelsURL)
	if envLevelsURL == "" {
		envLevelsURL = strings.TrimSpace(os.Getenv("SPEC_EDITOR_TRACE_LEVELS_URL"))
	}
	envProject := strings.TrimSpace(projectDir)
	if envProject == "" {
		envProject = strings.TrimSpace(os.Getenv("SPEC_EDITOR_PROJECT"))
	}
	envToken := strings.TrimSpace(token)
	if envToken == "" {
		envToken = strings.TrimSpace(os.Getenv("SPEC_EDITOR_TOKEN"))
	}
	if envToken == "" {
		envToken = strings.TrimSpace(os.Getenv("SPEC_EDITOR_RECEIVER_TOKEN"))
	}

	if envLevelsURL != "" {
		normalized, err := NormalizeTraceLevelsURL(envLevelsURL)
		if err != nil {
			return nil
		}
		return &ResolvedEndpoint{
			Kind:       EndpointHTTP,
			URL:        normalized,
			Token:      envToken,
			ProjectDir: envProject,
		}
	}

	envReceiverURL := strings.TrimSpace(receiverURL)
	if envReceiverURL == "" {
		envReceiverURL = strings.TrimSpace(os.Getenv("SPEC_EDITOR_RECEIVER_URL"))
	}
	if envReceiverURL == "" && envProject != "" {
		if desc, err := ReadReceiverDescriptor(envProject); err == nil && desc != nil {
			rawDescLevels := strings.TrimSpace(desc.LevelsURL)
			if rawDescLevels == "" {
				rawDescLevels = strings.TrimSpace(desc.TraceLevelsURL)
			}
			if rawDescLevels != "" {
				if normalized, err := NormalizeTraceLevelsURL(rawDescLevels); err == nil {
					tok := desc.Token
					if tok == "" {
						tok = envToken
					}
					return &ResolvedEndpoint{
						Kind:       EndpointHTTP,
						URL:        normalized,
						Token:      tok,
						ProjectDir: envProject,
					}
				}
			}
		}
	}

	ep := ResolveEndpoint(receiverURL, projectDir, token)
	if ep == nil || ep.Kind != EndpointHTTP || ep.URL == "" {
		return nil
	}
	derived, err := DeriveTraceLevelsURL(ep.URL)
	if err != nil {
		return nil
	}
	return &ResolvedEndpoint{
		Kind:       EndpointHTTP,
		URL:        derived,
		Token:      ep.Token,
		ProjectDir: ep.ProjectDir,
	}
}

// ReadReceiverDescriptor reads and validates <projectDir>/.spec-editor/runtime/tracestorage/receiver.json
// (or <projectDir>/runtime/tracestorage/receiver.json for legacy runtime layouts).
func ReadReceiverDescriptor(projectDir string) (*ReceiverDescriptor, error) {
	candidates := []string{
		filepath.Join(projectDir, ".spec-editor", "runtime", "tracestorage", "receiver.json"),
		filepath.Join(projectDir, "runtime", "tracestorage", "receiver.json"),
	}
	var lastErr error
	for _, descriptorPath := range candidates {
		info, err := os.Lstat(descriptorPath)
		if err != nil {
			lastErr = err
			continue
		}
		if !info.Mode().IsRegular() {
			lastErr = errors.New("receiver descriptor is not a regular file")
			continue
		}
		raw, err := os.ReadFile(descriptorPath)
		if err != nil {
			lastErr = err
			continue
		}
		var desc ReceiverDescriptor
		if err := json.Unmarshal(raw, &desc); err != nil {
			lastErr = err
			continue
		}
		if desc.Version != 1 || desc.State != "ready" {
			lastErr = errors.New("receiver descriptor not ready")
			continue
		}
		if desc.Mode != "" && desc.Mode != "receiver" {
			lastErr = errors.New("receiver descriptor mode is not receiver")
			continue
		}
		return &desc, nil
	}
	if lastErr != nil {
		return nil, lastErr
	}
	return nil, errors.New("receiver descriptor not found")
}

// ResolveEndpoint resolves the trace ingest destination from explicit config, environment
// variables, or <project>/runtime/tracestorage/receiver.json. Returns nil when unattached.
func ResolveEndpoint(receiverURL, projectDir, token string) *ResolvedEndpoint {
	envURL := strings.TrimSpace(receiverURL)
	if envURL == "" {
		envURL = strings.TrimSpace(os.Getenv("SPEC_EDITOR_RECEIVER_URL"))
	}
	envProject := strings.TrimSpace(projectDir)
	if envProject == "" {
		envProject = strings.TrimSpace(os.Getenv("SPEC_EDITOR_PROJECT"))
	}
	envToken := strings.TrimSpace(token)
	if envToken == "" {
		envToken = strings.TrimSpace(os.Getenv("SPEC_EDITOR_TOKEN"))
	}
	if envToken == "" {
		envToken = strings.TrimSpace(os.Getenv("SPEC_EDITOR_RECEIVER_TOKEN"))
	}

	if envURL != "" {
		normalized, err := NormalizeIngestURL(envURL)
		if err != nil {
			return nil
		}
		return &ResolvedEndpoint{
			Kind:       EndpointHTTP,
			URL:        normalized,
			Token:      envToken,
			ProjectDir: envProject,
		}
	}

	if envProject != "" {
		desc, err := ReadReceiverDescriptor(envProject)
		if err != nil || desc == nil {
			return nil
		}
		if strings.TrimSpace(desc.IngestURL) != "" {
			if normalized, err := NormalizeIngestURL(desc.IngestURL); err == nil {
				tok := desc.Token
				if tok == "" {
					tok = envToken
				}
				return &ResolvedEndpoint{
					Kind:       EndpointHTTP,
					URL:        normalized,
					Token:      tok,
					ProjectDir: envProject,
				}
			}
		}
		if desc.Address != "" && hexTokenRe.MatchString(desc.Token) {
			matches := loopbackAddrRe.FindStringSubmatch(desc.Address)
			if len(matches) == 2 {
				port, err := strconv.Atoi(matches[1])
				if err == nil && port > 0 && port < 65536 {
					return &ResolvedEndpoint{
						Kind:       EndpointTCP,
						Host:       "127.0.0.1",
						Port:       port,
						Token:      desc.Token,
						ProjectDir: envProject,
					}
				}
			}
		}
	}

	return nil
}

// SendBatchOptions controls a single batch transmission.
type SendBatchOptions struct {
	Timeout    time.Duration
	HTTPFormat HTTPFormat
	RequestID  string
}

// SendBatch delivers a non-empty batch of runtime trace events to endpoint.
func SendBatch(ctx context.Context, endpoint *ResolvedEndpoint, events []RuntimeTraceEvent, opts SendBatchOptions) error {
	if endpoint == nil || len(events) == 0 {
		return nil
	}
	reqID := opts.RequestID
	if reqID == "" {
		reqID = newUUID()
	}
	timeout := opts.Timeout
	if timeout <= 0 {
		timeout = 2 * time.Second
	}
	if endpoint.Kind == EndpointHTTP {
		format := opts.HTTPFormat
		if format == "" {
			format = HTTPFormatJSON
		}
		return sendHTTPBatch(ctx, endpoint, events, reqID, timeout, format)
	}
	return sendTCPBatch(ctx, endpoint, events, reqID, timeout)
}

func sendHTTPBatch(
	ctx context.Context,
	endpoint *ResolvedEndpoint,
	events []RuntimeTraceEvent,
	requestID string,
	timeout time.Duration,
	format HTTPFormat,
) error {
	var body []byte
	var contentType string
	if format == HTTPFormatNDJSON {
		var buf bytes.Buffer
		for _, ev := range events {
			line, err := json.Marshal(ev)
			if err != nil {
				return err
			}
			buf.Write(line)
			buf.WriteByte('\n')
		}
		body = buf.Bytes()
		contentType = "application/x-ndjson"
	} else {
		payload := struct {
			RequestID  string              `json:"request_id"`
			Events     []RuntimeTraceEvent `json:"events"`
			Operations []RuntimeTraceEvent `json:"operations"`
		}{
			RequestID:  requestID,
			Events:     events,
			Operations: events,
		}
		var err error
		body, err = json.Marshal(payload)
		if err != nil {
			return err
		}
		contentType = "application/json"
	}

	if len(body) > MaxFrameBytes {
		return errors.New("trace ingest payload exceeds 8MiB")
	}

	reqCtx, cancel := context.WithTimeout(ctx, timeout)
	defer cancel()

	req, err := http.NewRequestWithContext(reqCtx, http.MethodPost, endpoint.URL, bytes.NewReader(body))
	if err != nil {
		return err
	}
	req.Header.Set("Content-Type", contentType)
	req.Header.Set("X-Spec-Editor-Request-Id", requestID)
	if endpoint.Token != "" {
		req.Header.Set("Authorization", "Bearer "+endpoint.Token)
	}
	if endpoint.ProjectDir != "" {
		req.Header.Set("X-Spec-Editor-Project", endpoint.ProjectDir)
	}

	client := &http.Client{Timeout: timeout}
	resp, err := client.Do(req)
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	_, _ = io.Copy(io.Discard, io.LimitReader(resp.Body, 4096))

	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		return fmt.Errorf("trace ingest HTTP status %d", resp.StatusCode)
	}
	return nil
}

type rawTraceLevelEntry struct {
	Element      string `json:"element"`
	ElementID    string `json:"element_id"`
	Host         string `json:"host"`
	Level        string `json:"level"`
	Flag         bool   `json:"flag"`
	TTLExpiresMS *int64 `json:"ttl_expires_ms"`
	ExpiresMS    *int64 `json:"expires_ms"`
}

// ParseTraceLevelsResponse parses the JSON payload returned by se-server's trace levels endpoint.
// Supports object envelopes ({"levels": {...}} or {"levels": [...]} / "overrides" / "settings" / "items")
// as well as a top-level JSON array of observation_config entries.
func ParseTraceLevelsResponse(raw []byte, host string) ([]RemoteTraceLevel, error) {
	trimmed := bytes.TrimSpace(raw)
	if len(trimmed) == 0 {
		return nil, nil
	}

	byElem := make(map[string]RemoteTraceLevel)
	exactHost := make(map[string]bool)
	addEntry := func(e rawTraceLevelEntry) {
		id := strings.TrimSpace(e.Element)
		if id == "" {
			id = strings.TrimSpace(e.ElementID)
		}
		if id == "" {
			return
		}
		lvl, ok := normalizeTraceLevel(e.Level)
		if !ok {
			return
		}
		entryHost := strings.TrimSpace(e.Host)
		if host != "" && entryHost != "" && entryHost != "*" && entryHost != host {
			return
		}
		isExact := host != "" && entryHost == host
		if _, exists := byElem[id]; exists && exactHost[id] && !isExact {
			return
		}
		exp := e.TTLExpiresMS
		if exp == nil {
			exp = e.ExpiresMS
		}
		byElem[id] = RemoteTraceLevel{
			ElementID:    id,
			Host:         entryHost,
			Level:        lvl,
			Flag:         e.Flag,
			TTLExpiresMS: exp,
		}
		exactHost[id] = isExact
	}

	switch trimmed[0] {
	case '[':
		var entries []rawTraceLevelEntry
		if err := json.Unmarshal(trimmed, &entries); err != nil {
			return nil, fmt.Errorf("invalid trace levels array JSON: %w", err)
		}
		for _, e := range entries {
			addEntry(e)
		}
	case '{':
		var envelope map[string]json.RawMessage
		if err := json.Unmarshal(trimmed, &envelope); err != nil {
			return nil, fmt.Errorf("invalid trace levels object JSON: %w", err)
		}
		for _, key := range []string{"levels", "overrides", "settings", "items"} {
			val, ok := envelope[key]
			if !ok {
				continue
			}
			valTrimmed := bytes.TrimSpace(val)
			if len(valTrimmed) == 0 || bytes.Equal(valTrimmed, []byte("null")) {
				continue
			}
			switch valTrimmed[0] {
			case '[':
				var entries []rawTraceLevelEntry
				if err := json.Unmarshal(valTrimmed, &entries); err != nil {
					return nil, fmt.Errorf("invalid trace levels %q array JSON: %w", key, err)
				}
				for _, e := range entries {
					addEntry(e)
				}
			case '{':
				var levelMap map[string]json.RawMessage
				if err := json.Unmarshal(valTrimmed, &levelMap); err != nil {
					return nil, fmt.Errorf("invalid trace levels %q map JSON: %w", key, err)
				}
				for elemID, itemRaw := range levelMap {
					var lvlStr string
					if err := json.Unmarshal(itemRaw, &lvlStr); err == nil {
						addEntry(rawTraceLevelEntry{Element: elemID, Level: lvlStr})
						continue
					}
					var entry rawTraceLevelEntry
					if err := json.Unmarshal(itemRaw, &entry); err == nil {
						if entry.Element == "" && entry.ElementID == "" {
							entry.Element = elemID
						}
						addEntry(entry)
					}
				}
			}
		}
	default:
		return nil, errors.New("invalid trace levels JSON response")
	}

	out := make([]RemoteTraceLevel, 0, len(byElem))
	for _, entry := range byElem {
		out = append(out, entry)
	}
	return out, nil
}

// FetchTraceLevels queries se-server over HTTP for active per-element trace level overrides.
func FetchTraceLevels(
	ctx context.Context,
	endpoint *ResolvedEndpoint,
	host string,
	timeout time.Duration,
) ([]RemoteTraceLevel, error) {
	if endpoint == nil || endpoint.Kind != EndpointHTTP || endpoint.URL == "" {
		return nil, nil
	}
	if timeout <= 0 {
		timeout = 2 * time.Second
	}

	parsed, err := url.Parse(endpoint.URL)
	if err != nil {
		return nil, err
	}
	if host != "" {
		q := parsed.Query()
		if q.Get("host") == "" {
			q.Set("host", host)
			parsed.RawQuery = q.Encode()
		}
	}

	reqCtx, cancel := context.WithTimeout(ctx, timeout)
	defer cancel()

	req, err := http.NewRequestWithContext(reqCtx, http.MethodGet, parsed.String(), nil)
	if err != nil {
		return nil, err
	}
	req.Header.Set("Accept", "application/json")
	if endpoint.Token != "" {
		req.Header.Set("Authorization", "Bearer "+endpoint.Token)
	}
	if endpoint.ProjectDir != "" {
		req.Header.Set("X-Spec-Editor-Project", endpoint.ProjectDir)
	}

	client := &http.Client{Timeout: timeout}
	resp, err := client.Do(req)
	if err != nil {
		return nil, err
	}
	defer resp.Body.Close()

	body, err := io.ReadAll(io.LimitReader(resp.Body, MaxFrameBytes))
	if err != nil {
		return nil, err
	}
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		return nil, fmt.Errorf("trace levels HTTP status %d", resp.StatusCode)
	}
	return ParseTraceLevelsResponse(body, host)
}

func sendTCPBatch(
	ctx context.Context,
	endpoint *ResolvedEndpoint,
	events []RuntimeTraceEvent,
	requestID string,
	timeout time.Duration,
) error {
	framePayload := struct {
		Token      string              `json:"token"`
		RequestID  string              `json:"request_id"`
		Operations []RuntimeTraceEvent `json:"operations"`
	}{
		Token:      endpoint.Token,
		RequestID:  requestID,
		Operations: events,
	}
	payloadBytes, err := json.Marshal(framePayload)
	if err != nil {
		return err
	}
	if len(payloadBytes) > MaxFrameBytes {
		return errors.New("receiver frame exceeds 8MiB")
	}

	addr := net.JoinHostPort(endpoint.Host, strconv.Itoa(endpoint.Port))
	dialer := net.Dialer{Timeout: timeout}
	conn, err := dialer.DialContext(ctx, "tcp", addr)
	if err != nil {
		return err
	}
	defer conn.Close()

	if tcpConn, ok := conn.(*net.TCPConn); ok {
		_ = tcpConn.SetNoDelay(true)
	}
	_ = conn.SetDeadline(time.Now().Add(timeout))

	var header [4]byte
	binary.BigEndian.PutUint32(header[:], uint32(len(payloadBytes)))
	if _, err := conn.Write(header[:]); err != nil {
		return err
	}
	if _, err := conn.Write(payloadBytes); err != nil {
		return err
	}

	var ackHeader [4]byte
	if _, err := io.ReadFull(conn, ackHeader[:]); err != nil {
		return err
	}
	ackLen := binary.BigEndian.Uint32(ackHeader[:])
	if ackLen > MaxFrameBytes {
		return errors.New("receiver ACK frame exceeds 8MiB")
	}
	ackBytes := make([]byte, ackLen)
	if _, err := io.ReadFull(conn, ackBytes); err != nil {
		return err
	}

	var ack struct {
		Ok  json.RawMessage `json:"Ok"`
		Err string          `json:"Err"`
	}
	if err := json.Unmarshal(ackBytes, &ack); err != nil {
		return fmt.Errorf("invalid receiver ACK JSON: %w", err)
	}
	if ack.Err != "" {
		return errors.New(ack.Err)
	}
	return nil
}

func newUUID() string {
	var b [16]byte
	if _, err := rand.Read(b[:]); err != nil {
		binary.BigEndian.PutUint64(b[0:8], uint64(time.Now().UnixNano()))
	}
	b[6] = (b[6] & 0x0f) | 0x40
	b[8] = (b[8] & 0x3f) | 0x80
	return fmt.Sprintf("%s-%s-%s-%s-%s",
		hex.EncodeToString(b[0:4]),
		hex.EncodeToString(b[4:6]),
		hex.EncodeToString(b[6:8]),
		hex.EncodeToString(b[8:10]),
		hex.EncodeToString(b[10:16]),
	)
}
