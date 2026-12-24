package main

import (
	"context"
	"net/http"
	"net/http/httptest"
	"testing"
)

func TestMediaHandler(t *testing.T) {
	stub := mediaHandler(func(_ context.Context, messageID, chatJID string) (*mediaBlob, error) {
		switch messageID {
		case "missing":
			return nil, errMediaNotFound
		case "textonly":
			return nil, errNotMedia
		case "huge":
			return nil, errStreamMediaTooLarge
		default:
			return &mediaBlob{
				Data:        []byte("OggS-test-audio"),
				ContentType: "audio/ogg",
				Filename:    "voice.ogg",
				SHA256Hex:   "deadbeef",
			}, nil
		}
	})

	cases := []struct {
		name   string
		method string
		url    string
		want   int
	}{
		{"reject POST", http.MethodPost, "/api/media?chat_jid=123@lid&message_id=ok", http.StatusMethodNotAllowed},
		{"missing params", http.MethodGet, "/api/media?chat_jid=123@lid", http.StatusBadRequest},
		{"invalid jid", http.MethodGet, "/api/media?chat_jid=../bad&message_id=ok", http.StatusBadRequest},
		{"not found", http.MethodGet, "/api/media?chat_jid=123@lid&message_id=missing", http.StatusNotFound},
		{"not media", http.MethodGet, "/api/media?chat_jid=123@lid&message_id=textonly", http.StatusBadRequest},
		{"too large", http.MethodGet, "/api/media?chat_jid=123@lid&message_id=huge", http.StatusRequestEntityTooLarge},
		{"ok audio", http.MethodGet, "/api/media?chat_jid=123@lid&message_id=ok", http.StatusOK},
	}

	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			req := httptest.NewRequest(tc.method, tc.url, nil)
			rec := httptest.NewRecorder()
			stub(rec, req)
			if rec.Code != tc.want {
				t.Fatalf("got HTTP %d, want %d", rec.Code, tc.want)
			}
			if tc.want == http.StatusOK {
				if ct := rec.Header().Get("Content-Type"); ct != "audio/ogg" {
					t.Errorf("Content-Type = %q, want audio/ogg", ct)
				}
				if h := rec.Header().Get("X-Media-SHA256"); h != "deadbeef" {
					t.Errorf("X-Media-SHA256 = %q, want deadbeef", h)
				}
				if body := rec.Body.String(); body != "OggS-test-audio" {
					t.Errorf("body = %q, want OggS-test-audio", body)
				}
			}
		})
	}
}

func TestExtractDirectPathFromURL(t *testing.T) {
	full := "https://mmg.whatsapp.net/v/t62.7117-24/850159795_n.enc?ccb=11-4&oh=01_abc&oe=6AF9E78E&_nc_sid=5e03e0&mms3=true"
	want := "/v/t62.7117-24/850159795_n.enc?ccb=11-4&oh=01_abc&oe=6AF9E78E&_nc_sid=5e03e0&mms3=true"
	if got := extractDirectPathFromURL(full); got != want {
		t.Fatalf("extractDirectPathFromURL(full) = %q, want %q", got, want)
	}

	alreadyPath := "/v/t62.7118-24/123_n.enc?ccb=11-4&oh=01_xyz"
	if got := extractDirectPathFromURL(alreadyPath); got != alreadyPath {
		t.Fatalf("extractDirectPathFromURL(alreadyPath) = %q, want %q", got, alreadyPath)
	}
}
