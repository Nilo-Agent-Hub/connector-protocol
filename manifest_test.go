package connectorprotocol

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"os"
	"testing"
)

func TestManifestValidationAndApprovalIdentity(t *testing.T) {
	valid := Manifest{SchemaVersion: 1, ID: "org.example.echo", Name: "Echo 示例", Version: "1.2.0-rc.1", Protocol: Protocol{Major: 1}, Capabilities: []string{"channel.receive", "channel.send"}}
	if err := valid.Validate(); err != nil {
		t.Fatal(err)
	}
	for name, mutate := range map[string]func(*Manifest){
		"official-looking short id": func(m *Manifest) { m.ID = "codex" },
		"path traversal id":         func(m *Manifest) { m.ID = "org.example/../echo" },
		"control in display name":   func(m *Manifest) { m.Name = "Echo\nOfficial" },
		"unknown permission":        func(m *Manifest) { m.Capabilities = append(m.Capabilities, "shell.exec") },
		"duplicate permission":      func(m *Manifest) { m.Capabilities = append(m.Capabilities, "channel.send") },
		"missing receive":           func(m *Manifest) { m.Capabilities = []string{"channel.send", "channel.stream"} },
		"future protocol":           func(m *Manifest) { m.Protocol.Minor = ProtocolMinor + 1 },
	} {
		t.Run(name, func(t *testing.T) {
			m := valid
			m.Capabilities = append([]string{}, valid.Capabilities...)
			mutate(&m)
			if m.Validate() == nil {
				t.Fatal("unsupported manifest accepted")
			}
		})
	}
	reordered := valid
	reordered.Capabilities = []string{"channel.send", "channel.receive"}
	if !Equal(&valid, &reordered) || valid.Digest() != reordered.Digest() {
		t.Fatal("capability ordering changes approval identity")
	}
	if reordered.Capabilities[0] != "channel.send" {
		t.Fatal("digest mutated caller's declaration")
	}
	duplicates := valid
	duplicates.Capabilities = []string{"channel.send", "channel.send"}
	if Equal(&duplicates, &valid) || Equal(&valid, &duplicates) {
		t.Fatal("duplicate capability changed approval comparison into a subset check")
	}
	reordered.Version = "1.2.1"
	if Equal(&valid, &reordered) || valid.Digest() == reordered.Digest() {
		t.Fatal("upgraded version reuses owner approval")
	}
}

func TestChannelInteractionsIsOptionalMessageCapability(t *testing.T) {
	m := Manifest{SchemaVersion: 1, ID: "org.example.channel", Name: "Channel", Version: "1.0.0", Protocol: Protocol{Major: 1, Minor: 2}, Capabilities: []string{"channel.receive", "channel.send", "channel.interactions"}}
	if err := m.Validate(); err != nil {
		t.Fatal(err)
	}
	if !m.Has("channel.interactions") || m.Has("runtime.manage") {
		t.Fatal("channel interactions require no runtime management")
	}
}

func TestManifestLegacyDigestUnchangedWithoutSessionRecovery(t *testing.T) {
	legacy := Manifest{
		SchemaVersion: 1,
		ID:            "org.example.echo",
		Name:          "Echo 示例",
		Version:       "1.2.0-rc.1",
		Protocol:      Protocol{Major: 1, Minor: 0},
		Capabilities:  []string{"channel.receive", "channel.send"},
	}
	canonical := `{"schemaVersion":1,"id":"org.example.echo","name":"Echo 示例","version":"1.2.0-rc.1","protocol":{"major":1,"minor":0},"capabilities":["channel.receive","channel.send"]}`
	sum := sha256.Sum256([]byte(canonical))
	want := hex.EncodeToString(sum[:])
	if got := legacy.Digest(); got != want {
		t.Fatalf("legacy manifest digest changed: got %s want %s", got, want)
	}
	raw, err := json.Marshal(legacy)
	if err != nil {
		t.Fatal(err)
	}
	if string(raw) != canonical {
		t.Fatalf("legacy manifest serialization changed: got %s want %s", string(raw), canonical)
	}
}

func TestSessionRecoveryAndNCP2PointerContractVectors(t *testing.T) {
	raw, err := os.ReadFile("tests/vectors/ncp2-pointer-contract.json")
	if err != nil {
		t.Fatal(err)
	}
	var vectors struct {
		SessionMissingError string   `json:"sessionMissingError"`
		RetiredMirrorOps    []string `json:"retiredMirrorOps"`
		ActiveOps           []string `json:"activeOps"`
		ValidSessionRecovery []struct {
			Value              json.RawMessage `json:"value"`
			EffectiveOnMissing string          `json:"effectiveOnMissing"`
		} `json:"validSessionRecovery"`
		InvalidSessionRecovery []json.RawMessage `json:"invalidSessionRecovery"`
		ValidManifests         []json.RawMessage `json:"validManifests"`
		InvalidManifests       []json.RawMessage `json:"invalidManifests"`
	}
	if err := json.Unmarshal(raw, &vectors); err != nil {
		t.Fatal(err)
	}
	if WorkErrorSessionMissing != vectors.SessionMissingError {
		t.Fatalf("session_missing mismatch: %q != %q", WorkErrorSessionMissing, vectors.SessionMissingError)
	}
	for _, op := range vectors.RetiredMirrorOps {
		if !IsNCP2RetiredMirrorOp(op) {
			t.Fatalf("retired mirror op not recognized: %s", op)
		}
	}
	for _, op := range vectors.ActiveOps {
		if IsNCP2RetiredMirrorOp(op) {
			t.Fatalf("active op marked retired: %s", op)
		}
	}
	for _, item := range vectors.ValidSessionRecovery {
		var decoded map[string]any
		if err := json.Unmarshal(item.Value, &decoded); err != nil {
			t.Fatal(err)
		}
		if err := ValidateSessionRecovery(decoded); err != nil {
			t.Fatalf("valid sessionRecovery rejected (%s): %v", string(item.Value), err)
		}
		var sr SessionRecovery
		if err := json.Unmarshal(item.Value, &sr); err != nil {
			t.Fatalf("unmarshal valid sessionRecovery (%s): %v", string(item.Value), err)
		}
		if err := sr.Validate(); err != nil {
			t.Fatalf("validate valid sessionRecovery (%s): %v", string(item.Value), err)
		}
		if got := sr.EffectiveOnMissing(); got != item.EffectiveOnMissing {
			t.Fatalf("effectiveOnMissing(%s) = %q, want %q", string(item.Value), got, item.EffectiveOnMissing)
		}
	}
	for _, invalid := range vectors.InvalidSessionRecovery {
		var decoded any
		if err := json.Unmarshal(invalid, &decoded); err != nil {
			t.Fatal(err)
		}
		if obj, ok := decoded.(map[string]any); ok {
			if ValidateSessionRecovery(obj) == nil {
				t.Fatalf("invalid sessionRecovery accepted by ValidateSessionRecovery: %s", string(invalid))
			}
		}
		var sr SessionRecovery
		if json.Unmarshal(invalid, &sr) == nil {
			t.Fatalf("invalid sessionRecovery accepted by UnmarshalJSON: %s", string(invalid))
		}
	}
	for _, rawManifest := range vectors.ValidManifests {
		var m Manifest
		if err := json.Unmarshal(rawManifest, &m); err != nil {
			t.Fatalf("unmarshal valid manifest (%s): %v", string(rawManifest), err)
		}
		if err := m.Validate(); err != nil {
			t.Fatalf("validate valid manifest (%s): %v", string(rawManifest), err)
		}
	}
	for _, rawManifest := range vectors.InvalidManifests {
		var m Manifest
		err := json.Unmarshal(rawManifest, &m)
		if err == nil {
			err = m.Validate()
		}
		if err == nil {
			t.Fatalf("invalid manifest accepted: %s", string(rawManifest))
		}
	}

	base := Manifest{SchemaVersion: 1, ID: "org.example.agent", Name: "Agent", Version: "1.0.0", Protocol: Protocol{Major: 1, Minor: 4}, Capabilities: []string{"channel.receive", "channel.send"}}
	resumable := base
	resumable.SessionRecovery = &SessionRecovery{ResumeByRef: true}
	ephemeral := base
	ephemeral.SessionRecovery = &SessionRecovery{ResumeByRef: false, OnMissing: SessionMissingNewSessionWithNotice}
	if Equal(&base, &resumable) || base.Digest() == resumable.Digest() {
		t.Fatal("adding sessionRecovery must change approval identity")
	}
	if Equal(&resumable, &ephemeral) || resumable.Digest() == ephemeral.Digest() {
		t.Fatal("distinct sessionRecovery declarations must have distinct approval identity")
	}
	copyResumable := base
	copyResumable.SessionRecovery = &SessionRecovery{ResumeByRef: true}
	if !Equal(&resumable, &copyResumable) || resumable.Digest() != copyResumable.Digest() {
		t.Fatal("equal sessionRecovery declarations must match")
	}
	invalidStruct := base
	invalidStruct.SessionRecovery = &SessionRecovery{ResumeByRef: true, OnMissing: SessionMissingNewSessionWithNotice}
	if invalidStruct.Validate() == nil {
		t.Fatal("struct validation accepted resumeByRef=true with new_session_with_notice")
	}
}
