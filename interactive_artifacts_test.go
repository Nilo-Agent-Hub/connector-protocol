// SPDX-License-Identifier: MIT
package connectorprotocol

import (
	"bytes"
	"strings"
	"testing"
)

func TestManifestNCP14Accepted(t *testing.T) {
	m := Manifest{
		SchemaVersion: 1,
		ID:            "org.example.interactive",
		Name:          "Interactive Connector",
		Version:       "1.4.0",
		Protocol:      Protocol{Major: 1, Minor: 4},
		Capabilities:  []string{"channel.receive", "channel.send", "channel.attachments", "turn.artifacts"},
	}
	if err := m.Validate(); err != nil {
		t.Fatalf("expected valid NCP 1.4 manifest, got %v", err)
	}
}

func TestAttachmentArtifactNormalizationAndValidation(t *testing.T) {
	id1 := "11111111-1111-4111-8111-111111111111"
	id2 := "22222222-2222-4222-8222-222222222222"

	valid := AttachmentArtifactInput{
		Title: "  Storyboard Canvas  ",
		Role:  "interactive",
		App: &InteractiveAppInput{
			AppID:        "storyboard-canvas",
			Summary:      "6 frames with annotations",
			Capabilities: []string{"media.image.generate", "ui.message"},
			AssetIDs:     []string{strings.ToUpper(id1), id2},
			AssetAliases: map[string]string{strings.ToUpper(id1): "frame-1"},
		},
	}
	got, err := NormalizeAndValidateAttachmentArtifact(valid)
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	if got.Title != "Storyboard Canvas" {
		t.Fatalf("unexpected title: %q", got.Title)
	}
	wantCaps := []string{"assets.read", "chat.compose", "media.image.generate", "state.store", "ui.message"}
	if strings.Join(got.App.Capabilities, ",") != strings.Join(wantCaps, ",") {
		t.Fatalf("unexpected capabilities: %v", got.App.Capabilities)
	}
	if got.App.AssetIDs[0] != id1 || got.App.AssetAliases[id1] != "frame-1" {
		t.Fatalf("expected canonical lower-case UUIDs, got %+v", got.App)
	}

	// Canonical equality for write-once checks regardless of capability order.
	reordered := valid
	reorderedApp := *valid.App
	reorderedApp.Capabilities = []string{"ui.message", "media.image.generate", "assets.read"}
	reordered.App = &reorderedApp
	a, err := CanonicalArtifactMetaJSON(valid)
	if err != nil {
		t.Fatal(err)
	}
	b, err := CanonicalArtifactMetaJSON(reordered)
	if err != nil {
		t.Fatal(err)
	}
	if !bytes.Equal(a, b) {
		t.Fatalf("canonical JSON differs:\n%s\n%s", a, b)
	}

	// Role='interactive' without explicit app block populates default capabilities.
	minimal, err := NormalizeAndValidateAttachmentArtifact(AttachmentArtifactInput{Role: "interactive"})
	if err != nil {
		t.Fatal(err)
	}
	if minimal.App == nil || strings.Join(minimal.App.Capabilities, ",") != "assets.read,chat.compose,state.store" {
		t.Fatalf("unexpected default interactive app block: %+v", minimal.App)
	}

	invalidCases := map[string]AttachmentArtifactInput{
		"empty":                 {},
		"unknown role":          {Role: "widget"},
		"control char in title": {Title: "Bad\nTitle", Role: "report"},
		"app without role":      {Role: "report", App: &InteractiveAppInput{AppID: "a"}},
		"uppercase appId":       {Role: "interactive", App: &InteractiveAppInput{AppID: "BadApp"}},
		"unknown capability":    {Role: "interactive", App: &InteractiveAppInput{Capabilities: []string{"shell.exec"}}},
		"duplicate capability":  {Role: "interactive", App: &InteractiveAppInput{Capabilities: []string{"ui.message", "ui.message"}}},
		"bad asset uuid":        {Role: "interactive", App: &InteractiveAppInput{AssetIDs: []string{"not-a-uuid"}}},
		"duplicate asset uuid":  {Role: "interactive", App: &InteractiveAppInput{AssetIDs: []string{id1, strings.ToUpper(id1)}}},
		"unbound alias":         {Role: "interactive", App: &InteractiveAppInput{AssetIDs: []string{id1}, AssetAliases: map[string]string{id2: "x"}}},
	}
	for name, tc := range invalidCases {
		t.Run(name, func(t *testing.T) {
			if _, err := NormalizeAndValidateAttachmentArtifact(tc); err == nil {
				t.Fatalf("expected error for %s", name)
			}
		})
	}
}

func TestValidateInteractiveMessageContext(t *testing.T) {
	raw := []byte(`{"appId":"storyboard","artifactAttachmentId":"11111111-1111-4111-8111-111111111111","selectedAssetIds":["22222222-2222-4222-8222-222222222222"],"data":{"note":"keep lighting"}}`)
	ctx, err := ValidateInteractiveMessageContext(raw)
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	if ctx.AppID != "storyboard" || len(ctx.SelectedAssetIDs) != 1 {
		t.Fatalf("unexpected context: %+v", ctx)
	}
	if _, err := ValidateInteractiveMessageContext([]byte(`{"artifactAttachmentId":"bad"}`)); err == nil {
		t.Fatal("expected invalid UUID rejection")
	}
	if _, err := ValidateInteractiveMessageContext([]byte(`{"artifactAttachmentId":"11111111-1111-4111-8111-111111111111","unknown":true}`)); err == nil {
		t.Fatal("expected unknown field rejection")
	}
}

func TestInlinePublishContract(t *testing.T) {
	defaults := AttachmentArtifactInput{Role: "interactive", App: &InteractiveAppInput{Presentation: "card", AgentState: "none"}}
	a, _ := CanonicalArtifactMetaJSON(defaults)
	b, _ := CanonicalArtifactMetaJSON(AttachmentArtifactInput{Role: "interactive"})
	if !bytes.Equal(a, b) || bytes.Contains(a, []byte("presentation")) {
		t.Fatalf("default digest changed: %s %s", a, b)
	}
	for _, app := range []InteractiveAppInput{{Presentation: "stage"}, {AgentState: "publish"}, {AppID: "a", AgentState: "read"}} {
		if _, err := NormalizeAndValidateAttachmentArtifact(AttachmentArtifactInput{Role: "interactive", App: &app}); err == nil {
			t.Fatalf("accepted %+v", app)
		}
	}
	app := InteractiveAppInput{Presentation: "inline", AgentState: "publish", AppID: "canvas"}
	normalized, err := NormalizeAndValidateAttachmentArtifact(AttachmentArtifactInput{Role: "interactive", App: &app})
	if err != nil || normalized.App.Presentation != "inline" || normalized.App.AgentState != "publish" {
		t.Fatal(normalized, err)
	}
	tools, err := HostTools(InteractiveStateCapability)
	if err != nil || len(tools) != 1 || !bytes.Contains(tools[0], []byte("agent_hub_app_state")) {
		t.Fatal(err)
	}
}

func TestInteractiveStatePublishValidation(t *testing.T) {
	version, revision := 1, int64(0)
	in := InteractiveStatePublish{ArtifactAttachmentID: "AAAAAAAA-1111-4111-8111-111111111111", OperationID: "op-1", ExpectedVersion: &version, ExpectedRevision: &revision, Content: []byte(`{ "z": 9007199254740993, "a": "<" }`)}
	got, err := in.Normalize()
	if err != nil || string(got.Content) != `{"a":"<","z":9007199254740993}` || got.ArtifactAttachmentID != strings.ToLower(in.ArtifactAttachmentID) {
		t.Fatal(got, err)
	}
	for _, bad := range []string{"[]", "null", "1", "{}{}"} {
		in.Content = []byte(bad)
		if _, err := in.Normalize(); err == nil {
			t.Fatal(bad)
		}
	}
	in.Content = []byte(`{"x":"` + strings.Repeat("x", 65528) + `"}`)
	if _, err := in.Normalize(); err != nil {
		t.Fatal(err)
	}
	in.Content = []byte(`{"x":"` + strings.Repeat("x", 65529) + `"}`)
	if _, err := in.Normalize(); err != ErrInteractiveContentTooLarge {
		t.Fatal(err)
	}
	in.Content = []byte("{}")
	in.ExpectedRevision = nil
	if _, err := in.Normalize(); err == nil {
		t.Fatal("missing revision")
	}
}
