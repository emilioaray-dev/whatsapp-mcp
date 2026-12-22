package main

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"net/http"
	"path/filepath"
	"strings"

	"go.mau.fi/whatsmeow"
)

const maxStreamMediaBytes uint64 = 25 * 1024 * 1024

var (
	errMediaNotFound = errors.New("media message not found")
	errNotMedia      = errors.New("not a media message")
	errStreamMediaTooLarge = errors.New("media exceeds streaming size limit")
)

type mediaBlob struct {
	Data        []byte
	ContentType string
	Filename    string
	SHA256Hex   string
}

type mediaFetcher func(ctx context.Context, messageID, chatJID string) (*mediaBlob, error)

func mediaContentType(mediaType, filename string) string {
	ext := strings.ToLower(filepath.Ext(filename))
	switch ext {
	case ".ogg", ".oga", ".opus":
		return "audio/ogg"
	case ".mp3":
		return "audio/mpeg"
	case ".m4a", ".aac":
		return "audio/mp4"
	case ".wav":
		return "audio/wav"
	case ".jpg", ".jpeg":
		return "image/jpeg"
	case ".png":
		return "image/png"
	case ".webp":
		return "image/webp"
	case ".mp4":
		return "video/mp4"
	case ".pdf":
		return "application/pdf"
	}
	switch mediaType {
	case "audio":
		return "audio/ogg"
	case "image":
		return "image/jpeg"
	case "video":
		return "video/mp4"
	default:
		return "application/octet-stream"
	}
}

// downloadMediaBytes downloads WhatsApp media into memory without persisting to /data/store.
func downloadMediaBytes(ctx context.Context, client *whatsmeow.Client, messageStore *MessageStore, messageID, chatJID string) (*mediaBlob, error) {
	if !validChatJID(chatJID) {
		return nil, fmt.Errorf("invalid chat JID")
	}

	mediaType, filename, url, mediaKey, fileSHA256, fileEncSHA256, fileLength, err := messageStore.GetMediaInfo(messageID, chatJID)
	if err != nil {
		return nil, fmt.Errorf("%w: %v", errMediaNotFound, err)
	}
	if mediaType == "" {
		return nil, errNotMedia
	}
	if fileLength > maxStreamMediaBytes {
		return nil, errStreamMediaTooLarge
	}
	if url == "" || len(mediaKey) == 0 || len(fileSHA256) == 0 || len(fileEncSHA256) == 0 || fileLength == 0 {
		return nil, fmt.Errorf("incomplete media information for download")
	}

	if filename = safeFilename(filename); filename == "" {
		filename = "media"
	}

	var waMediaType whatsmeow.MediaType
	switch mediaType {
	case "image":
		waMediaType = whatsmeow.MediaImage
	case "video":
		waMediaType = whatsmeow.MediaVideo
	case "audio":
		waMediaType = whatsmeow.MediaAudio
	case "document":
		waMediaType = whatsmeow.MediaDocument
	default:
		return nil, fmt.Errorf("unsupported media type: %s", mediaType)
	}

	downloader := &MediaDownloader{
		URL:           url,
		DirectPath:    extractDirectPathFromURL(url),
		MediaKey:      mediaKey,
		FileLength:    fileLength,
		FileSHA256:    fileSHA256,
		FileEncSHA256: fileEncSHA256,
		MediaType:     waMediaType,
	}

	mediaData, err := client.Download(ctx, downloader)
	if err != nil {
		return nil, fmt.Errorf("failed to download media: %v", err)
	}
	if uint64(len(mediaData)) > maxStreamMediaBytes {
		return nil, errStreamMediaTooLarge
	}

	sum := sha256.Sum256(mediaData)
	return &mediaBlob{
		Data:        mediaData,
		ContentType: mediaContentType(mediaType, filename),
		Filename:    filename,
		SHA256Hex:   hex.EncodeToString(sum[:]),
	}, nil
}

func mediaHandler(fetch mediaFetcher) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodGet {
			http.Error(w, "Method not allowed", http.StatusMethodNotAllowed)
			return
		}
		q := r.URL.Query()
		chatJID := strings.TrimSpace(q.Get("chat_jid"))
		messageID := strings.TrimSpace(q.Get("message_id"))
		if chatJID == "" || messageID == "" {
			http.Error(w, "chat_jid and message_id are required", http.StatusBadRequest)
			return
		}
		if !validChatJID(chatJID) {
			http.Error(w, "Invalid chat JID", http.StatusBadRequest)
			return
		}

		blob, err := fetch(r.Context(), messageID, chatJID)
		if err != nil {
			switch {
			case errors.Is(err, errMediaNotFound):
				http.Error(w, "Media not found", http.StatusNotFound)
			case errors.Is(err, errNotMedia):
				http.Error(w, "Message has no media", http.StatusBadRequest)
			case errors.Is(err, errStreamMediaTooLarge):
				http.Error(w, "Media too large", http.StatusRequestEntityTooLarge)
			default:
				fmt.Printf("Media stream failed: %v\n", err)
				http.Error(w, "Failed to download media", http.StatusInternalServerError)
			}
			return
		}

		w.Header().Set("Content-Type", blob.ContentType)
		w.Header().Set("X-Media-SHA256", blob.SHA256Hex)
		w.Header().Set("X-Media-Filename", blob.Filename)
		w.Header().Set("Cache-Control", "no-store")
		w.WriteHeader(http.StatusOK)
		_, _ = w.Write(blob.Data)
	}
}
