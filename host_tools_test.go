package connectorprotocol

import (
	"bytes"
	"encoding/json"
	"os"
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
