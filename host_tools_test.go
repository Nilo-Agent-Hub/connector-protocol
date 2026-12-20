package connectorprotocol

import (
	"bytes"
	"encoding/json"
	"os"
	"slices"
	"testing"
)

func TestPackagedCatalog(t *testing.T) {
	data, err := os.ReadFile("tools/catalog.json")
	if err != nil {
		t.Fatal(err)
	}
	var catalog map[string][]json.RawMessage
	if err := json.Unmarshal(data, &catalog); err != nil {
		t.Fatal(err)
	}
	for capability, want := range catalog {
		got, err := HostTools(capability)
		if err != nil || len(got) != len(want) {
			t.Fatalf("%s: %v", capability, err)
		}
		for i := range want {
			if !bytes.Equal(got[i], want[i]) {
				t.Fatal(capability)
			}
		}
		m := Manifest{SchemaVersion: 1, ID: "org.example.tools", Name: "Tools", Version: "1.0.0", Protocol: Protocol{1, 3}, Capabilities: []string{"channel.send", "channel.receive", capability}}
		if err := m.Validate(); err != nil {
			t.Fatal(err)
		}
		m.Protocol.Minor = 2
		if m.Validate() == nil {
			t.Fatal("host tools require 1.3")
		}
	}
}

func TestSelfToolAndOptionalDelegationReference(t *testing.T) {
	for capability, name := range map[string]string{"bot.self": "agent_hub_self", "agent.delegation": "agent_hub_ask"} {
		tools, err := HostTools(capability)
		if err != nil {
			t.Fatal(err)
		}
		found := false
		for _, raw := range tools {
			var tool struct {
				Name        string
				InputSchema struct {
					Properties map[string]struct {
						Format    string
						Enum      []string
						MinLength int
						MaxLength int
					}
					Required             []string
					AdditionalProperties bool
				}
			}
			if err := json.Unmarshal(raw, &tool); err != nil {
				t.Fatal(err)
			}
			if tool.Name != name {
				continue
			}
			found = true
			s := tool.InputSchema
			if s.AdditionalProperties || s.Properties["matterId"].Format != "uuid" {
				t.Fatal(name)
			}
			for _, k := range s.Required {
				if k == "matterId" {
					t.Fatal("matterId must be optional")
				}
			}
			if capability == "bot.self" && (len(s.Required) != 1 || s.Required[0] != "action" ||
				!slices.Equal(s.Properties["action"].Enum, []string{"get", "matter_create", "matter_update", "matter_comment", "matter_link", "schedule_create", "schedule_list", "schedule_cancel"}) ||
				s.Properties["automationId"].Format != "uuid" ||
				s.Properties["text"].MinLength != 1 || s.Properties["text"].MaxLength != 8000) {
				t.Fatal("unexpected self actions")
			}
		}
		if !found {
			t.Fatal(name)
		}
	}
}

func TestSelfToolRequiresSeparateApproval(t *testing.T) {
	legacy := Manifest{SchemaVersion: 1, ID: "org.example.work", Name: "Work", Version: "1.0.0",
		Protocol: Protocol{1, 3}, Capabilities: []string{"channel.send", "channel.receive", "agent.delegation"}}
	extended := legacy
	extended.Capabilities = append(slices.Clone(legacy.Capabilities), "bot.self")
	if legacy.Validate() != nil || extended.Validate() != nil || legacy.Has("bot.self") || !extended.Has("bot.self") ||
		Equal(&legacy, &extended) || legacy.Digest() == extended.Digest() {
		t.Fatal("declaring bot.self must change approval identity without affecting the existing declaration")
	}
}
