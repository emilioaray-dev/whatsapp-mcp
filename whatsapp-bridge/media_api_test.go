package main

import (
	"bytes"
	"context"
	"database/sql"
	"mime/multipart"
	"net/http"
	"net/http/httptest"
	"testing"
	"time"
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

func TestTouchChatPreservesNameAndStoresOutgoing(t *testing.T) {
	db, err := sql.Open("sqlite3", ":memory:")
	if err != nil {
		t.Fatalf("open sqlite: %v", err)
	}
	defer db.Close()
	_, err = db.Exec(`
		CREATE TABLE chats (jid TEXT PRIMARY KEY, name TEXT, last_message_time TIMESTAMP);
		CREATE TABLE messages (
			id TEXT, chat_jid TEXT, sender TEXT, content TEXT, timestamp TIMESTAMP,
			is_from_me BOOLEAN, media_type TEXT, filename TEXT, url TEXT,
			media_key BLOB, file_sha256 BLOB, file_enc_sha256 BLOB, file_length INTEGER,
			PRIMARY KEY (id, chat_jid)
		);
	`)
	if err != nil {
		t.Fatalf("create tables: %v", err)
	}
	store := &MessageStore{db: db}

	t1 := time.Date(2026, 12, 23, 10, 0, 0, 0, time.UTC)
	t2 := time.Date(2026, 12, 24, 16, 0, 0, 0, time.UTC)
	if err := store.StoreChat("115157300695075@lid", "Jonathan Barajas", t1); err != nil {
		t.Fatalf("StoreChat: %v", err)
	}
	if err := store.TouchChat("115157300695075@lid", t2); err != nil {
		t.Fatalf("TouchChat: %v", err)
	}
	var gotName string
	if err := db.QueryRow("SELECT name FROM chats WHERE jid = ?", "115157300695075@lid").Scan(&gotName); err != nil {
		t.Fatalf("scan chat: %v", err)
	}
	if gotName != "Jonathan Barajas" {
		t.Fatalf("TouchChat overwrote name: got %q, want %q", gotName, "Jonathan Barajas")
	}
	if err := store.StoreMessage("MSG1", "115157300695075@lid", "584144871209", "hola", t2, true, "", "", "", nil, nil, nil, 0); err != nil {
		t.Fatalf("StoreMessage: %v", err)
	}
	var gotContent string
	var gotFromMe bool
	if err := db.QueryRow("SELECT content, is_from_me FROM messages WHERE id = 'MSG1'").Scan(&gotContent, &gotFromMe); err != nil {
		t.Fatalf("scan message: %v", err)
	}
	if gotContent != "hola" || !gotFromMe {
		t.Fatalf("got (%q, %v), want (hola, true)", gotContent, gotFromMe)
	}
}

func TestSendMediaHandler(t *testing.T) {
	var gotRecipient, gotCaption, gotFilename string
	var gotData []byte
	h := sendMediaHandler(func(recipient, caption, filename string, data []byte) (bool, string) {
		gotRecipient = recipient
		gotCaption = caption
		gotFilename = filename
		gotData = append([]byte(nil), data...)
		return true, "Message sent"
	})

	// 1. Reject GET
	rec := httptest.NewRecorder()
	h(rec, httptest.NewRequest(http.MethodGet, "/api/send-media", nil))
	if rec.Code != http.StatusMethodNotAllowed {
		t.Fatalf("GET got %d, want 405", rec.Code)
	}

	// 2. Valid PDF multipart upload
	var buf bytes.Buffer
	mw := multipart.NewWriter(&buf)
	_ = mw.WriteField("recipient", "584144871209@s.whatsapp.net")
	_ = mw.WriteField("caption", "Factura dic")
	fw, _ := mw.CreateFormFile("file", "../../evil/factura-2026-12.pdf")
	_, _ = fw.Write([]byte("%PDF-1.4 test"))
	_ = mw.Close()

	req := httptest.NewRequest(http.MethodPost, "/api/send-media", &buf)
	req.Header.Set("Content-Type", mw.FormDataContentType())
	rec = httptest.NewRecorder()
	h(rec, req)
	if rec.Code != http.StatusOK {
		t.Fatalf("POST valid got %d (%s), want 200", rec.Code, rec.Body.String())
	}
	if gotRecipient != "584144871209@s.whatsapp.net" || gotCaption != "Factura dic" || gotFilename != "factura-2026-12.pdf" || string(gotData) != "%PDF-1.4 test" {
		t.Fatalf("unexpected capture: recipient=%q caption=%q filename=%q data=%q", gotRecipient, gotCaption, gotFilename, string(gotData))
	}
}
