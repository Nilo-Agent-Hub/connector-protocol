package connectorprotocol

import (
	_ "embed"
	"encoding/json"
	"fmt"
)

//go:embed tools/catalog.json
var hostCatalog []byte

// HostTools returns independent copies of the packaged definitions.
func HostTools(capability string) ([]json.RawMessage, error) {
	var catalog map[string][]json.RawMessage
	if err := json.Unmarshal(hostCatalog, &catalog); err != nil {
		return nil, err
	}
	tools, ok := catalog[capability]
	if !ok {
		return nil, fmt.Errorf("unknown host-tool capability: %s", capability)
	}
	return tools, nil
}
