package main

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"strings"
	"time"
)

// headscaleAPI is the small part of Headscale's REST API (/api/v1) this
// service needs. The API key gives full control over Headscale, so it lives
// only in this process (read from a file, never logged).
type headscaleAPI struct {
	base   string // e.g. http://headscale:8080
	apiKey string
	hc     *http.Client
}

type hsUser struct {
	ID        string    `json:"id"`
	Name      string    `json:"name"`
	CreatedAt time.Time `json:"createdAt"`
}

type hsPreAuthKey struct {
	ID         string    `json:"id"`
	Key        string    `json:"key"`
	Reusable   bool      `json:"reusable"`
	Ephemeral  bool      `json:"ephemeral"`
	Expiration time.Time `json:"expiration"`
}

type hsNode struct {
	ID   string `json:"id"`
	Name string `json:"name"`
	User hsUser `json:"user"`
}

func (h *headscaleAPI) do(ctx context.Context, method, path string, in, out any) error {
	var body io.Reader
	if in != nil {
		b, err := json.Marshal(in)
		if err != nil {
			return err
		}
		body = bytes.NewReader(b)
	}
	req, err := http.NewRequestWithContext(ctx, method, strings.TrimRight(h.base, "/")+path, body)
	if err != nil {
		return err
	}
	req.Header.Set("Authorization", "Bearer "+h.apiKey)
	if in != nil {
		req.Header.Set("Content-Type", "application/json")
	}
	resp, err := h.hc.Do(req)
	if err != nil {
		return fmt.Errorf("headscale %s %s: %w", method, path, err)
	}
	defer resp.Body.Close()
	data, _ := io.ReadAll(io.LimitReader(resp.Body, 16<<20))
	if resp.StatusCode/100 != 2 {
		msg := strings.TrimSpace(string(data))
		if len(msg) > 300 {
			msg = msg[:300]
		}
		return fmt.Errorf("headscale %s %s: HTTP %d: %s", method, path, resp.StatusCode, msg)
	}
	if out != nil {
		if err := json.Unmarshal(data, out); err != nil {
			return fmt.Errorf("headscale %s %s: %w", method, path, err)
		}
	}
	return nil
}

func (h *headscaleAPI) CreateUser(ctx context.Context, name string) (hsUser, error) {
	var r struct {
		User hsUser `json:"user"`
	}
	err := h.do(ctx, "POST", "/api/v1/user", map[string]string{"name": name}, &r)
	return r.User, err
}

func (h *headscaleAPI) FindUser(ctx context.Context, name string) (hsUser, bool, error) {
	var r struct {
		Users []hsUser `json:"users"`
	}
	if err := h.do(ctx, "GET", "/api/v1/user?name="+url.QueryEscape(name), nil, &r); err != nil {
		return hsUser{}, false, err
	}
	for _, u := range r.Users {
		if u.Name == name {
			return u, true, nil
		}
	}
	return hsUser{}, false, nil
}

func (h *headscaleAPI) ListUsers(ctx context.Context) ([]hsUser, error) {
	var r struct {
		Users []hsUser `json:"users"`
	}
	err := h.do(ctx, "GET", "/api/v1/user", nil, &r)
	return r.Users, err
}

func (h *headscaleAPI) DeleteUser(ctx context.Context, id string) error {
	return h.do(ctx, "DELETE", "/api/v1/user/"+url.PathEscape(id), nil, nil)
}

// CreatePreAuthKey: single-use, not ephemeral (the PC and the phone stay
// registered), valid for ttl.
func (h *headscaleAPI) CreatePreAuthKey(ctx context.Context, userID string, ttl time.Duration) (hsPreAuthKey, error) {
	var r struct {
		PreAuthKey hsPreAuthKey `json:"preAuthKey"`
	}
	err := h.do(ctx, "POST", "/api/v1/preauthkey", map[string]any{
		"user": userID, "reusable": false, "ephemeral": false,
		"expiration": time.Now().Add(ttl).UTC().Format(time.RFC3339),
	}, &r)
	return r.PreAuthKey, err
}

func (h *headscaleAPI) ListNodes(ctx context.Context, user string) ([]hsNode, error) {
	var r struct {
		Nodes []hsNode `json:"nodes"`
	}
	path := "/api/v1/node"
	if user != "" {
		path += "?user=" + url.QueryEscape(user)
	}
	err := h.do(ctx, "GET", path, nil, &r)
	return r.Nodes, err
}

func (h *headscaleAPI) DeleteNode(ctx context.Context, id string) error {
	return h.do(ctx, "DELETE", "/api/v1/node/"+url.PathEscape(id), nil, nil)
}
