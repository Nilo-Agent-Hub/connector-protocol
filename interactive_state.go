// SPDX-License-Identifier: MIT
package connectorprotocol

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"strings"
)

var ErrInteractiveContentTooLarge = errors.New("interactive content exceeds 64 KiB")

// InteractiveStatePublish is the connector POST body. The host supplies the
// source conversation separately. Pointers distinguish a missing CAS from zero.
type InteractiveStatePublish struct {
	ArtifactAttachmentID string          `json:"artifactAttachmentId"`
	ExpectedVersion      *int            `json:"expectedVersion"`
	ExpectedRevision     *int64          `json:"expectedRevision"`
	OperationID          string          `json:"operationId"`
	Content              json.RawMessage `json:"content"`
}

// Normalize validates publication and sorts object keys without rounding JSON
// numbers. The result can be used to compare retries of the same operation.
func (in InteractiveStatePublish) Normalize() (InteractiveStatePublish, error) {
	if !validUUID(in.ArtifactAttachmentID) || in.ExpectedVersion == nil || *in.ExpectedVersion < 1 ||
		*in.ExpectedVersion > 1<<31-1 || in.ExpectedRevision == nil || *in.ExpectedRevision < 0 ||
		*in.ExpectedRevision > 1<<53-1 || len(in.OperationID) == 0 || len(in.OperationID) > 128 ||
		strings.IndexFunc(in.OperationID, func(r rune) bool { return r < '!' || r > '~' }) >= 0 {
		return InteractiveStatePublish{}, fmt.Errorf("invalid interactive publish parameters")
	}
	var obj map[string]any
	d := json.NewDecoder(bytes.NewReader(in.Content))
	d.UseNumber()
	if !json.Valid(in.Content) || d.Decode(&obj) != nil || obj == nil {
		return InteractiveStatePublish{}, fmt.Errorf("interactive content must be an object")
	}
	var buf bytes.Buffer
	enc := json.NewEncoder(&buf)
	enc.SetEscapeHTML(false)
	if err := enc.Encode(obj); err != nil {
		return InteractiveStatePublish{}, err
	}
	in.Content = bytes.TrimSuffix(buf.Bytes(), []byte("\n"))
	if len(in.Content) > InteractiveMaxContentBytes {
		return InteractiveStatePublish{}, ErrInteractiveContentTooLarge
	}
	in.ArtifactAttachmentID = strings.ToLower(in.ArtifactAttachmentID)
	return in, nil
}
