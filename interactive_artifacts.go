// SPDX-License-Identifier: MIT
package connectorprotocol

import (
	"encoding/json"
	"fmt"
	"regexp"
	"slices"
	"strings"
	"unicode"
	"unicode/utf8"
)

const (
	InteractiveBridgeProtocol       = "nilo.app/v1"
	InteractiveMCPAppsCompatVersion = "2026-01-26"

	InteractiveMaxTitleRunes   = 160
	InteractiveMaxAppIDLength  = 64
	InteractiveMaxSummaryRunes = 200
	InteractiveMaxAssetRefs    = 50
	InteractiveMaxCapabilities = 16
	InteractiveMaxHTMLBytes    = 2 * 1024 * 1024
	InteractiveMaxMediaBytes   = 16 * 1024 * 1024
	InteractiveMaxStateBytes   = 256 * 1024
	InteractiveMaxContextBytes = 16 * 1024
	InteractiveMaxContentBytes = 64 * 1024
	InteractiveStateCapability = "interactive.state"
	InteractiveStateFeature    = "interactive.state.v1"
)

var (
	ArtifactRoles = []string{"report", "preview", "deliverable", "data", "interactive"}

	InteractiveDefaultCapabilities = []string{
		"assets.read",
		"chat.compose",
		"state.store",
	}

	InteractiveExplicitCapabilities = []string{
		"ui.message",
		"media.image.generate",
		"media.speech.generate",
		"space.items.read",
		"space.items.create",
	}

	InteractiveCapabilities = []string{
		"assets.read",
		"state.store",
		"chat.compose",
		"ui.message",
		"media.image.generate",
		"media.speech.generate",
		"space.items.read",
		"space.items.create",
	}

	interactiveAppIDPattern = regexp.MustCompile(`^[a-z0-9][a-z0-9._-]{0,63}$`)
	canonicalUUIDPattern    = regexp.MustCompile(`^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$`)
)

// InteractiveAssetBinding maps a bound conversation asset ID and optional alias.
type InteractiveAssetBinding struct {
	ID    string `json:"id"`
	Alias string `json:"alias,omitempty"`
}

// InteractiveAppInput carries interactive metadata attached at message bind time.
type InteractiveAppInput struct {
	Presentation string                    `json:"presentation,omitempty"`
	AgentState   string                    `json:"agentState,omitempty"`
	AppID        string                    `json:"appId,omitempty"`
	Summary      string                    `json:"summary,omitempty"`
	Capabilities []string                  `json:"capabilities,omitempty"`
	AssetIDs     []string                  `json:"assetIds,omitempty"`
	AssetAliases map[string]string         `json:"assetAliases,omitempty"`
	Bindings     []InteractiveAssetBinding `json:"-"`
}

// AttachmentArtifactInput is the write-once per-message artifact metadata payload.
type AttachmentArtifactInput struct {
	Title string               `json:"title,omitempty"`
	Role  string               `json:"role,omitempty"`
	App   *InteractiveAppInput `json:"app,omitempty"`
}

// InteractiveMessageContext carries structured context sent from an interactive view.
type InteractiveMessageContext struct {
	AppID                string          `json:"appId,omitempty"`
	ArtifactAttachmentID string          `json:"artifactAttachmentId"`
	SelectedAssetIDs     []string        `json:"selectedAssetIds,omitempty"`
	Data                 json.RawMessage `json:"data,omitempty"`
}

func validDisplayLine(value string, maxRunes int) bool {
	if value == "" || strings.TrimSpace(value) != value || utf8.RuneCountInString(value) > maxRunes {
		return false
	}
	return strings.IndexFunc(value, unicode.IsControl) < 0
}

func validUUID(value string) bool {
	return canonicalUUIDPattern.MatchString(value)
}

// NormalizeAndValidateAttachmentArtifact validates and canonicalizes write-once
// attachment artifact metadata. It rejects unknown roles/capabilities, malformed
// identifiers, control characters, and non-interactive app blocks.
func NormalizeAndValidateAttachmentArtifact(input AttachmentArtifactInput) (AttachmentArtifactInput, error) {
	out := AttachmentArtifactInput{
		Title: strings.TrimSpace(input.Title),
		Role:  strings.TrimSpace(input.Role),
	}
	if out.Title != "" && !validDisplayLine(out.Title, InteractiveMaxTitleRunes) {
		return AttachmentArtifactInput{}, fmt.Errorf("invalid artifact title")
	}
	if out.Role != "" && !slices.Contains(ArtifactRoles, out.Role) {
		return AttachmentArtifactInput{}, fmt.Errorf("unsupported artifact role: %s", out.Role)
	}
	if input.App == nil {
		if out.Title == "" && out.Role == "" {
			return AttachmentArtifactInput{}, fmt.Errorf("empty attachment artifact metadata")
		}
		if out.Role == "interactive" {
			out.App = &InteractiveAppInput{
				Capabilities: slices.Clone(InteractiveDefaultCapabilities),
				Presentation: "card", AgentState: "none",
			}
		}
		return out, nil
	}
	if out.Role != "interactive" {
		return AttachmentArtifactInput{}, fmt.Errorf("app metadata requires role=interactive")
	}
	app := &InteractiveAppInput{
		Presentation: input.App.Presentation,
		AgentState:   input.App.AgentState,
		AppID:        strings.TrimSpace(input.App.AppID),
		Summary:      strings.TrimSpace(input.App.Summary),
	}
	if app.Presentation == "" {
		app.Presentation = "card"
	}
	if app.AgentState == "" {
		app.AgentState = "none"
	}
	if app.Presentation != "card" && app.Presentation != "inline" {
		return AttachmentArtifactInput{}, fmt.Errorf("invalid interactive presentation")
	}
	if app.AgentState != "none" && (app.AgentState != "publish" || app.AppID == "") {
		return AttachmentArtifactInput{}, fmt.Errorf("invalid interactive agentState or missing appId")
	}
	if app.AppID != "" && !interactiveAppIDPattern.MatchString(app.AppID) {
		return AttachmentArtifactInput{}, fmt.Errorf("invalid interactive appId")
	}
	if app.Summary != "" && !validDisplayLine(app.Summary, InteractiveMaxSummaryRunes) {
		return AttachmentArtifactInput{}, fmt.Errorf("invalid interactive summary")
	}
	if len(input.App.Capabilities) > InteractiveMaxCapabilities {
		return AttachmentArtifactInput{}, fmt.Errorf("too many interactive capabilities")
	}
	capSeen := map[string]bool{}
	caps := make([]string, 0, len(InteractiveDefaultCapabilities)+len(input.App.Capabilities))
	for _, c := range InteractiveDefaultCapabilities {
		capSeen[c] = true
		caps = append(caps, c)
	}
	explicitSeen := map[string]bool{}
	for _, raw := range input.App.Capabilities {
		if !slices.Contains(InteractiveCapabilities, raw) {
			return AttachmentArtifactInput{}, fmt.Errorf("unsupported interactive capability: %s", raw)
		}
		if explicitSeen[raw] {
			return AttachmentArtifactInput{}, fmt.Errorf("duplicate interactive capability: %s", raw)
		}
		explicitSeen[raw] = true
		if !capSeen[raw] {
			capSeen[raw] = true
			caps = append(caps, raw)
		}
	}
	slices.Sort(caps)
	app.Capabilities = caps

	if len(input.App.AssetIDs) > InteractiveMaxAssetRefs {
		return AttachmentArtifactInput{}, fmt.Errorf("too many interactive assetIds")
	}
	assetSeen := map[string]bool{}
	if len(input.App.AssetIDs) > 0 {
		app.AssetIDs = make([]string, 0, len(input.App.AssetIDs))
		for _, id := range input.App.AssetIDs {
			if !validUUID(id) {
				return AttachmentArtifactInput{}, fmt.Errorf("invalid interactive assetId")
			}
			canonical := strings.ToLower(id)
			if assetSeen[canonical] {
				return AttachmentArtifactInput{}, fmt.Errorf("duplicate interactive assetId")
			}
			assetSeen[canonical] = true
			app.AssetIDs = append(app.AssetIDs, canonical)
		}
	}
	if len(input.App.AssetAliases) > 0 {
		if len(input.App.AssetAliases) > InteractiveMaxAssetRefs {
			return AttachmentArtifactInput{}, fmt.Errorf("too many interactive asset aliases")
		}
		app.AssetAliases = make(map[string]string, len(input.App.AssetAliases))
		for id, alias := range input.App.AssetAliases {
			canonical := strings.ToLower(id)
			if !assetSeen[canonical] {
				return AttachmentArtifactInput{}, fmt.Errorf("asset alias references unbound assetId")
			}
			trimmed := strings.TrimSpace(alias)
			if !validDisplayLine(trimmed, 120) {
				return AttachmentArtifactInput{}, fmt.Errorf("invalid interactive asset alias")
			}
			app.AssetAliases[canonical] = trimmed
		}
	}
	out.App = app
	return out, nil
}

// CanonicalArtifactMetaJSON encodes validated metadata deterministically for
// write-once equality checks and idempotency digests.
func CanonicalArtifactMetaJSON(input AttachmentArtifactInput) ([]byte, error) {
	normalized, err := NormalizeAndValidateAttachmentArtifact(input)
	if err != nil {
		return nil, err
	}
	// Preserve the pre-extension representation when hashing legacy metadata.
	if normalized.App != nil {
		if normalized.App.Presentation == "card" {
			normalized.App.Presentation = ""
		}
		if normalized.App.AgentState == "none" {
			normalized.App.AgentState = ""
		}
	}
	return json.Marshal(normalized)
}

// ValidateInteractiveMessageContext checks structured context returned from an
// interactive view with a user message.
func ValidateInteractiveMessageContext(raw []byte) (InteractiveMessageContext, error) {
	if len(raw) == 0 || len(raw) > InteractiveMaxContextBytes {
		return InteractiveMessageContext{}, fmt.Errorf("interactiveContext exceeds size limit")
	}
	var ctx InteractiveMessageContext
	dec := json.NewDecoder(strings.NewReader(string(raw)))
	dec.DisallowUnknownFields()
	if err := dec.Decode(&ctx); err != nil {
		return InteractiveMessageContext{}, fmt.Errorf("invalid interactiveContext JSON")
	}
	ctx.AppID = strings.TrimSpace(ctx.AppID)
	if ctx.AppID != "" && !interactiveAppIDPattern.MatchString(ctx.AppID) {
		return InteractiveMessageContext{}, fmt.Errorf("invalid interactiveContext appId")
	}
	if !validUUID(ctx.ArtifactAttachmentID) {
		return InteractiveMessageContext{}, fmt.Errorf("invalid interactiveContext artifactAttachmentId")
	}
	ctx.ArtifactAttachmentID = strings.ToLower(ctx.ArtifactAttachmentID)
	if len(ctx.SelectedAssetIDs) > InteractiveMaxAssetRefs {
		return InteractiveMessageContext{}, fmt.Errorf("too many selectedAssetIds")
	}
	seen := map[string]bool{}
	for i, id := range ctx.SelectedAssetIDs {
		if !validUUID(id) {
			return InteractiveMessageContext{}, fmt.Errorf("invalid selectedAssetId")
		}
		canonical := strings.ToLower(id)
		if seen[canonical] {
			return InteractiveMessageContext{}, fmt.Errorf("duplicate selectedAssetId")
		}
		seen[canonical] = true
		ctx.SelectedAssetIDs[i] = canonical
	}
	return ctx, nil
}
