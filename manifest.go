// SPDX-License-Identifier: MIT
// Package connectorprotocol defines the independently implementable NCP v1 contract (1.4).
package connectorprotocol

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"regexp"
	"slices"
	"strings"
	"unicode"
	"unicode/utf8"
)

const Version = "1.4.0"
const ProtocolMinor = 4

const InstanceHeader = "X-Nilo-Connector-Instance"
const LeaseSeconds = 90
const HeartbeatIntervalSeconds = 30

// WorkErrorSessionMissing is the permanent error code returned when a host
// confirms that a referenced native session (sessionRef) no longer exists.
const WorkErrorSessionMissing = "session_missing"

// Missing-session fallback policies for SessionRecovery.OnMissing.
const (
	SessionMissingRequireDecision      = "require_decision"
	SessionMissingNewSessionWithNotice = "new_session_with_notice"
)

// SessionMissingPolicies lists the allowed SessionRecovery.OnMissing values.
var SessionMissingPolicies = []string{SessionMissingRequireDecision, SessionMissingNewSessionWithNotice}

// NCP2RetiredMirrorOps lists NCP 1.x mirror-sync write operations retired from
// the NCP 2.0 minimal pointer contract.
var NCP2RetiredMirrorOps = []string{"coding.session.upsert", "catalog.upsert", "native.ingest"}

// IsNCP2RetiredMirrorOp reports whether op is an NCP 1.x mirror-sync write
// operation retired from the NCP 2.0 minimal pointer contract.
func IsNCP2RetiredMirrorOp(op string) bool { return slices.Contains(NCP2RetiredMirrorOps, op) }

// SessionRecovery declares whether a connector or agent can resume an existing
// native session by opaque sessionRef and how missing sessions are handled.
// It is behavioral metadata only and never grants additional Hub capabilities.
type SessionRecovery struct {
	ResumeByRef bool   `json:"resumeByRef"`
	OnMissing   string `json:"onMissing,omitempty"`
}

// Validate checks the sessionRecovery invariants. When ResumeByRef is true,
// OnMissing must not be new_session_with_notice (no silent rebinding).
func (s SessionRecovery) Validate() error {
	switch s.OnMissing {
	case "":
	case SessionMissingRequireDecision:
	case SessionMissingNewSessionWithNotice:
		if s.ResumeByRef {
			return fmt.Errorf("invalid sessionRecovery: resumeByRef requires %s", SessionMissingRequireDecision)
		}
	default:
		return fmt.Errorf("invalid sessionRecovery onMissing: %s", s.OnMissing)
	}
	return nil
}

// EffectiveOnMissing returns the effective missing-session policy.
func (s SessionRecovery) EffectiveOnMissing() string {
	if s.OnMissing != "" {
		return s.OnMissing
	}
	if s.ResumeByRef {
		return SessionMissingRequireDecision
	}
	return SessionMissingNewSessionWithNotice
}

// ValidateSessionRecovery validates a decoded JSON object against the
// sessionRecovery contract (used by manifests, NCP 2 hello, and runtime reports).
func ValidateSessionRecovery(raw map[string]any) error {
	if raw == nil {
		return fmt.Errorf("invalid sessionRecovery")
	}
	for key := range raw {
		if key != "resumeByRef" && key != "onMissing" {
			return fmt.Errorf("invalid sessionRecovery key: %s", key)
		}
	}
	resumeByRef, ok := raw["resumeByRef"].(bool)
	if !ok {
		return fmt.Errorf("invalid sessionRecovery resumeByRef")
	}
	var onMissing string
	if value, exists := raw["onMissing"]; exists {
		s, ok := value.(string)
		if !ok || (s != SessionMissingRequireDecision && s != SessionMissingNewSessionWithNotice) {
			return fmt.Errorf("invalid sessionRecovery onMissing")
		}
		onMissing = s
	}
	return (SessionRecovery{ResumeByRef: resumeByRef, OnMissing: onMissing}).Validate()
}

// UnmarshalJSON enforces strict wire validation so omitted resumeByRef, unknown
// keys, null/empty onMissing, and contradictory combinations are rejected.
func (s *SessionRecovery) UnmarshalJSON(data []byte) error {
	var raw map[string]any
	if err := json.Unmarshal(data, &raw); err != nil {
		return fmt.Errorf("invalid sessionRecovery")
	}
	if err := ValidateSessionRecovery(raw); err != nil {
		return err
	}
	s.ResumeByRef = raw["resumeByRef"].(bool)
	if v, ok := raw["onMissing"].(string); ok {
		s.OnMissing = v
	} else {
		s.OnMissing = ""
	}
	return nil
}

type Protocol struct {
	Major int `json:"major"`
	Minor int `json:"minor"`
}

type Manifest struct {
	SchemaVersion   int              `json:"schemaVersion"`
	ID              string           `json:"id"`
	Name            string           `json:"name"`
	Version         string           `json:"version"`
	Protocol        Protocol         `json:"protocol"`
	Capabilities    []string         `json:"capabilities"`
	SessionRecovery *SessionRecovery `json:"sessionRecovery,omitempty"`
}

var identifier = regexp.MustCompile(`^[a-z][a-z0-9]*(?:-[a-z0-9]+)*(?:\.[a-z][a-z0-9]*(?:-[a-z0-9]+)*){2,}$`)
var version = regexp.MustCompile(`^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(?:-[0-9A-Za-z]+(?:[.-][0-9A-Za-z]+)*)?$`)

// Validate rejects capabilities this Hub cannot enforce. A declaration is never
// a grant: the owner approves this exact manifest during device pairing.
func (m Manifest) Validate() error {
	if m.SchemaVersion != 1 || (m.Protocol.Major != 1 || m.Protocol.Minor < 0 || m.Protocol.Minor > ProtocolMinor) {
		return fmt.Errorf("unsupported connector protocol")
	}
	if len(m.ID) > 128 || !identifier.MatchString(m.ID) {
		return fmt.Errorf("invalid namespaced connector id")
	}
	if utf8.RuneCountInString(m.Name) < 1 || utf8.RuneCountInString(m.Name) > 80 || strings.TrimSpace(m.Name) != m.Name || strings.IndexFunc(m.Name, unicode.IsControl) >= 0 {
		return fmt.Errorf("invalid connector name")
	}
	if len(m.Version) > 64 || !version.MatchString(m.Version) {
		return fmt.Errorf("invalid connector version")
	}
	if len(m.Capabilities) < 2 || len(m.Capabilities) > len(Capabilities) {
		return fmt.Errorf("invalid connector capabilities")
	}
	seen := map[string]bool{}
	for _, capability := range m.Capabilities {
		if seen[capability] {
			return fmt.Errorf("duplicate connector capability")
		}
		seen[capability] = true
		switch capability {
		case "channel.receive", "channel.send", "channel.stream", "conversation.create", "profile.write":
		case "channel.attachments", "channel.metadata", "channel.interactions", "runtime.manage", "native.sessions", "coding.sessions", "coding.actions", "coding.approvals", "files.read", "files.write", "media.generate", "questions", "stickers":
			if m.Protocol.Minor < 1 {
				return fmt.Errorf("capability requires NCP 1.1: %s", capability)
			}
		case "agent.delegation", "notify", "automation.wakeup", "space.items", "space.context", "space.issues.v1", "bot.self", "turn.artifacts", "conversation.read", "interactive.state":
			if m.Protocol.Minor < 3 {
				return fmt.Errorf("capability requires NCP 1.3: %s", capability)
			}
		default:
			return fmt.Errorf("unsupported connector capability: %s", capability)
		}
	}
	if !seen["channel.receive"] || !seen["channel.send"] {
		return fmt.Errorf("channel.receive and channel.send are required")
	}
	if m.SessionRecovery != nil {
		if err := m.SessionRecovery.Validate(); err != nil {
			return err
		}
	}
	return nil
}

func (m Manifest) Has(capability string) bool { return slices.Contains(m.Capabilities, capability) }

// Equal compares immutable approvals; capability order has no meaning.
func Equal(a, b *Manifest) bool {
	if a == nil || b == nil {
		return a == nil && b == nil
	}
	if a.SchemaVersion != b.SchemaVersion || a.ID != b.ID || a.Name != b.Name || a.Version != b.Version || a.Protocol != b.Protocol || len(a.Capabilities) != len(b.Capabilities) {
		return false
	}
	if (a.SessionRecovery == nil) != (b.SessionRecovery == nil) {
		return false
	}
	if a.SessionRecovery != nil && *a.SessionRecovery != *b.SessionRecovery {
		return false
	}
	left, right := slices.Clone(a.Capabilities), slices.Clone(b.Capabilities)
	slices.Sort(left)
	slices.Sort(right)
	return slices.Equal(left, right)
}

// Digest binds an owner approval to the displayed declaration. Capabilities
// are sorted before hashing canonical struct JSON; no whitespace is emitted.
func (m Manifest) Digest() string {
	m.Capabilities = slices.Clone(m.Capabilities)
	slices.Sort(m.Capabilities)
	raw, _ := json.Marshal(m)
	sum := sha256.Sum256(raw)
	return hex.EncodeToString(sum[:])
}

// Capabilities is the versioned, vendor-independent grant vocabulary.
var Capabilities = []string{"channel.receive", "channel.send", "channel.stream", "conversation.create", "conversation.read", "profile.write", "channel.attachments", "channel.metadata", "channel.interactions", "runtime.manage", "native.sessions", "coding.sessions", "coding.actions", "coding.approvals", "files.read", "files.write", "media.generate", "questions", "stickers", "agent.delegation", "notify", "automation.wakeup", "space.items", "space.context", "space.issues.v1", "bot.self", "turn.artifacts", "interactive.state"}
