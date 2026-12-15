// SPDX-License-Identifier: MIT
package connectorprotocol

import (
	"encoding/json"
	"os"
	"reflect"
	"testing"
)

type nativeTakeoverVectorFile struct {
	SchemaVersion int               `json:"schemaVersion"`
	SpecSection   string            `json:"specSection"`
	ErrorCodes    map[string]string `json:"errorCodes"`

	GatewayNegotiation   []gatewayNegotiationVector  `json:"gatewayNegotiation"`
	HostHandshake        []hostHandshakeVector       `json:"hostHandshake"`
	InvalidHostResponses []invalidHostResponseVector `json:"invalidHostResponses"`
	DeliveryConversion   []deliveryConversionVector  `json:"deliveryConversion"`
}

type gatewayNegotiationVector struct {
	ID               string                      `json:"id"`
	Description      string                      `json:"description"`
	Capabilities     GatewayTakeoverCapabilities `json:"capabilities"`
	PriorState       NativeTakeoverState         `json:"priorState"`
	Request          CodingRegistrationRequest   `json:"request"`
	ExpectError      bool                        `json:"expectError"`
	ExpectedResponse *CodingRegistrationResponse `json:"expectedResponse,omitempty"`
	ExpectedState    *NativeTakeoverState        `json:"expectedState,omitempty"`
}

type hostHandshakeStep struct {
	Action             string                      `json:"action"`
	Request            *CodingRegistrationRequest  `json:"request,omitempty"`
	Response           *CodingRegistrationResponse `json:"response,omitempty"`
	ExpectedState      *NativeTakeoverState        `json:"expectedState,omitempty"`
	ExpectedShouldSend *bool                       `json:"expectedShouldSend,omitempty"`
	ExpectedRequest    *CodingRegistrationRequest  `json:"expectedRequest,omitempty"`
	Binding            *NativeBinding              `json:"binding,omitempty"`
	StartNewSession    bool                        `json:"startNewSession,omitempty"`
	ExpectError        bool                        `json:"expectError,omitempty"`
	ExpectedDelivery   *TakeoverDeliveryPlan       `json:"expectedDelivery,omitempty"`
	ExpectedBinding    *NativeBinding              `json:"expectedBinding,omitempty"`
}

type hostHandshakeVector struct {
	ID           string              `json:"id"`
	Description  string              `json:"description"`
	Host         HostTakeoverOptions `json:"host"`
	InitialState NativeTakeoverState `json:"initialState"`
	Steps        []hostHandshakeStep `json:"steps"`
}

type invalidHostResponseVector struct {
	ID          string                     `json:"id"`
	Description string                     `json:"description"`
	Host        HostTakeoverOptions        `json:"host"`
	PriorState  NativeTakeoverState        `json:"priorState"`
	Request     CodingRegistrationRequest  `json:"request"`
	Response    CodingRegistrationResponse `json:"response"`
	ExpectError bool                       `json:"expectError"`
}

type deliveryConversionVector struct {
	ID               string                `json:"id"`
	Description      string                `json:"description"`
	State            NativeTakeoverState   `json:"state"`
	Binding          NativeBinding         `json:"binding"`
	StartNewSession  bool                  `json:"startNewSession"`
	ExpectError      bool                  `json:"expectError"`
	ExpectedDelivery *TakeoverDeliveryPlan `json:"expectedDelivery,omitempty"`
	ExpectedBinding  *NativeBinding        `json:"expectedBinding,omitempty"`
}

func loadNativeTakeoverVectors(t *testing.T) nativeTakeoverVectorFile {
	t.Helper()
	raw, err := os.ReadFile("tests/vectors/native-binding-takeover.json")
	if err != nil {
		t.Fatalf("read vectors: %v", err)
	}
	var vectors nativeTakeoverVectorFile
	if err := json.Unmarshal(raw, &vectors); err != nil {
		t.Fatalf("unmarshal vectors: %v", err)
	}
	if vectors.SchemaVersion != 1 {
		t.Fatalf("unexpected schemaVersion: %d", vectors.SchemaVersion)
	}
	if vectors.ErrorCodes["sessionMissing"] != ErrorSessionMissing {
		t.Fatalf("expected sessionMissing=%q, got %q", ErrorSessionMissing, vectors.ErrorCodes["sessionMissing"])
	}
	return vectors
}

func equalRegistrationRequest(a, b CodingRegistrationRequest) bool {
	eqPtr := func(x, y *bool) bool {
		if x == nil && y == nil {
			return true
		}
		if x == nil || y == nil {
			return false
		}
		return *x == *y
	}
	return eqPtr(a.DispatchByRef, b.DispatchByRef) &&
		eqPtr(a.ResumeByRef, b.ResumeByRef) &&
		eqPtr(a.TakeOverNativeBindings, b.TakeOverNativeBindings)
}

func TestNativeTakeoverGatewayVectors(t *testing.T) {
	vectors := loadNativeTakeoverVectors(t)
	if len(vectors.GatewayNegotiation) == 0 {
		t.Fatal("expected gatewayNegotiation vectors")
	}
	for _, tc := range vectors.GatewayNegotiation {
		t.Run(tc.ID, func(t *testing.T) {
			got, err := NegotiateNativeBindingTakeover(tc.Capabilities, tc.PriorState, tc.Request)
			if tc.ExpectError {
				if err == nil {
					t.Fatalf("expected error, got result %+v", got)
				}
				return
			}
			if err != nil {
				t.Fatalf("unexpected error: %v", err)
			}
			if tc.ExpectedResponse != nil && got.Response != *tc.ExpectedResponse {
				t.Fatalf("response mismatch:\n got:  %+v\n want: %+v", got.Response, *tc.ExpectedResponse)
			}
			if tc.ExpectedState != nil && got.State != *tc.ExpectedState {
				t.Fatalf("state mismatch:\n got:  %+v\n want: %+v", got.State, *tc.ExpectedState)
			}
		})
	}
}

func TestNativeTakeoverHostHandshakeVectors(t *testing.T) {
	vectors := loadNativeTakeoverVectors(t)
	if len(vectors.HostHandshake) == 0 {
		t.Fatal("expected hostHandshake vectors")
	}
	for _, tc := range vectors.HostHandshake {
		t.Run(tc.ID, func(t *testing.T) {
			state := tc.InitialState
			for idx, step := range tc.Steps {
				switch step.Action {
				case "applyResponse":
					if step.Request == nil || step.Response == nil {
						t.Fatalf("step %d: missing request or response", idx)
					}
					next, err := HostApplyTakeoverResponse(tc.Host, state, *step.Request, *step.Response)
					if step.ExpectError {
						if err == nil {
							t.Fatalf("step %d: expected error, got state %+v", idx, next)
						}
						continue
					}
					if err != nil {
						t.Fatalf("step %d: unexpected error: %v", idx, err)
					}
					if step.ExpectedState != nil && next != *step.ExpectedState {
						t.Fatalf("step %d: state mismatch:\n got:  %+v\n want: %+v", idx, next, *step.ExpectedState)
					}
					state = next

				case "nextRequest":
					decision, err := HostNextTakeoverRequest(tc.Host, state)
					if step.ExpectError {
						if err == nil {
							t.Fatalf("step %d: expected error, got decision %+v", idx, decision)
						}
						continue
					}
					if err != nil {
						t.Fatalf("step %d: unexpected error: %v", idx, err)
					}
					if step.ExpectedShouldSend != nil && decision.ShouldSend != *step.ExpectedShouldSend {
						t.Fatalf("step %d: shouldSend=%v, want %v", idx, decision.ShouldSend, *step.ExpectedShouldSend)
					}
					if step.ExpectedRequest != nil && !equalRegistrationRequest(decision.Request, *step.ExpectedRequest) {
						t.Fatalf("step %d: request mismatch:\n got:  %+v\n want: %+v", idx, decision.Request, *step.ExpectedRequest)
					}

				case "disconnect":
					state = DisconnectTakeoverInstance(state)
					if step.ExpectedState != nil && state != *step.ExpectedState {
						t.Fatalf("step %d: state after disconnect mismatch:\n got:  %+v\n want: %+v", idx, state, *step.ExpectedState)
					}

				case "resolveDelivery":
					if step.Binding == nil {
						t.Fatalf("step %d: missing binding", idx)
					}
					res, err := ResolveTakeoverDelivery(state, *step.Binding, step.StartNewSession)
					if step.ExpectError {
						if err == nil {
							t.Fatalf("step %d: expected error, got %+v", idx, res)
						}
						continue
					}
					if err != nil {
						t.Fatalf("step %d: unexpected error: %v", idx, err)
					}
					if step.ExpectedDelivery != nil && res.Delivery != *step.ExpectedDelivery {
						t.Fatalf("step %d: delivery mismatch:\n got:  %+v\n want: %+v", idx, res.Delivery, *step.ExpectedDelivery)
					}
					if step.ExpectedBinding != nil && res.Binding != *step.ExpectedBinding {
						t.Fatalf("step %d: binding mismatch:\n got:  %+v\n want: %+v", idx, res.Binding, *step.ExpectedBinding)
					}

				default:
					t.Fatalf("step %d: unknown action %q", idx, step.Action)
				}
			}
		})
	}
}

func TestNativeTakeoverInvalidHostResponseVectors(t *testing.T) {
	vectors := loadNativeTakeoverVectors(t)
	if len(vectors.InvalidHostResponses) == 0 {
		t.Fatal("expected invalidHostResponses vectors")
	}
	for _, tc := range vectors.InvalidHostResponses {
		t.Run(tc.ID, func(t *testing.T) {
			before := tc.PriorState
			got, err := HostApplyTakeoverResponse(tc.Host, tc.PriorState, tc.Request, tc.Response)
			if tc.ExpectError && err == nil {
				t.Fatalf("expected error, got %+v", got)
			}
			if !tc.ExpectError && err != nil {
				t.Fatalf("unexpected error: %v", err)
			}
			if !reflect.DeepEqual(tc.PriorState, before) {
				t.Fatal("priorState was mutated")
			}
		})
	}
}

func TestNativeTakeoverDeliveryConversionVectors(t *testing.T) {
	vectors := loadNativeTakeoverVectors(t)
	if len(vectors.DeliveryConversion) == 0 {
		t.Fatal("expected deliveryConversion vectors")
	}
	for _, tc := range vectors.DeliveryConversion {
		t.Run(tc.ID, func(t *testing.T) {
			res, err := ResolveTakeoverDelivery(tc.State, tc.Binding, tc.StartNewSession)
			if tc.ExpectError {
				if err == nil {
					t.Fatalf("expected error, got %+v", res)
				}
				return
			}
			if err != nil {
				t.Fatalf("unexpected error: %v", err)
			}
			if tc.ExpectedDelivery != nil && res.Delivery != *tc.ExpectedDelivery {
				t.Fatalf("delivery mismatch:\n got:  %+v\n want: %+v", res.Delivery, *tc.ExpectedDelivery)
			}
			if tc.ExpectedBinding != nil && res.Binding != *tc.ExpectedBinding {
				t.Fatalf("binding mismatch:\n got:  %+v\n want: %+v", res.Binding, *tc.ExpectedBinding)
			}
		})
	}
}

func TestCodingRegistrationWireJSONShape(t *testing.T) {
	legacy := NewLegacyRegistrationRequest()
	if !legacy.IsLegacyShape() {
		t.Fatal("expected legacy shape")
	}
	raw, err := json.Marshal(legacy)
	if err != nil {
		t.Fatal(err)
	}
	if string(raw) != "{}" {
		t.Fatalf("expected legacy JSON {}, got %s", raw)
	}

	refNoResume := NewReferenceDispatchRegistrationRequest(false)
	raw, err = json.Marshal(refNoResume)
	if err != nil {
		t.Fatal(err)
	}
	if string(raw) != `{"dispatchByRef":true,"resumeByRef":false}` {
		t.Fatalf("unexpected ref-only JSON: %s", raw)
	}

	takeover := NewTakeoverRegistrationRequest()
	raw, err = json.Marshal(takeover)
	if err != nil {
		t.Fatal(err)
	}
	if string(raw) != `{"dispatchByRef":true,"resumeByRef":true,"takeOverNativeBindings":true}` {
		t.Fatalf("unexpected takeover JSON: %s", raw)
	}
}

func TestNativeTakeoverEndToEndInstanceReplacement(t *testing.T) {
	caps := GatewayTakeoverCapabilities{
		SupportsDispatchByRef:         true,
		SupportsNativeBindingTakeover: true,
	}
	hostOpts := HostTakeoverOptions{
		WantsDispatchByRef:  true,
		SupportsResumeByRef: true,
		RequiresTakeover:    true,
	}

	var gwState NativeTakeoverState
	var hostState NativeTakeoverState

	// Round 1 (legacy shape)
	r1Req := NewLegacyRegistrationRequest()
	gwRes, err := NegotiateNativeBindingTakeover(caps, gwState, r1Req)
	if err != nil {
		t.Fatal(err)
	}
	gwState = gwRes.State
	hostState, err = HostApplyTakeoverResponse(hostOpts, hostState, r1Req, gwRes.Response)
	if err != nil {
		t.Fatal(err)
	}

	// Round 2 (takeover)
	decision, err := HostNextTakeoverRequest(hostOpts, hostState)
	if err != nil || !decision.ShouldSend {
		t.Fatalf("expected round-2 takeover request, got decision=%+v err=%v", decision, err)
	}
	gwRes, err = NegotiateNativeBindingTakeover(caps, gwState, decision.Request)
	if err != nil {
		t.Fatal(err)
	}
	gwState = gwRes.State
	hostState, err = HostApplyTakeoverResponse(hostOpts, hostState, decision.Request, gwRes.Response)
	if err != nil {
		t.Fatal(err)
	}
	if !gwState.DurableTakeover || !hostState.OrdinaryOutput {
		t.Fatalf("expected active durable takeover, gw=%+v host=%+v", gwState, hostState)
	}

	// Convert active binding on first dispatch.
	binding := NativeBinding{
		BindingID:    "bind-replace-1",
		TopicID:      "topic-replace-1",
		SessionRef:   "native-ref-replace-1",
		Status:       NativeBindingActive,
		HistoryCount: 22,
	}
	deliv, err := ResolveTakeoverDelivery(gwState, binding, false)
	if err != nil {
		t.Fatal(err)
	}
	if !deliv.Delivery.MarkedStale || deliv.Binding.Status != NativeBindingStale || deliv.Binding.SessionRef != "native-ref-replace-1" || deliv.Binding.HistoryCount != 22 {
		t.Fatalf("unexpected first-dispatch conversion: %+v", deliv)
	}
	binding = deliv.Binding

	// Simulate instance replacement: gateway keeps durable state across disconnect;
	// replacement host starts with empty in-memory state.
	gwState = DisconnectTakeoverInstance(gwState)
	replacementHostState := NativeTakeoverState{}

	// Replacement host round 1 with legacy shape must NOT reclassify gateway topics.
	gwRes, err = NegotiateNativeBindingTakeover(caps, gwState, NewLegacyRegistrationRequest())
	if err != nil {
		t.Fatal(err)
	}
	gwState = gwRes.State
	if !gwState.DurableTakeover || gwState.ReferenceDispatchActive {
		t.Fatalf("expected durable takeover preserved and live dispatch inactive after round 1, got %+v", gwState)
	}
	replacementHostState, err = HostApplyTakeoverResponse(hostOpts, replacementHostState, NewLegacyRegistrationRequest(), gwRes.Response)
	if err != nil {
		t.Fatal(err)
	}

	// Replacement host round 2 re-establishes live instance idempotently.
	decision, err = HostNextTakeoverRequest(hostOpts, replacementHostState)
	if err != nil || !decision.ShouldSend {
		t.Fatalf("expected round 2 from replacement host, got %+v err=%v", decision, err)
	}
	gwRes, err = NegotiateNativeBindingTakeover(caps, gwState, decision.Request)
	if err != nil {
		t.Fatal(err)
	}
	gwState = gwRes.State
	replacementHostState, err = HostApplyTakeoverResponse(hostOpts, replacementHostState, decision.Request, gwRes.Response)
	if err != nil {
		t.Fatal(err)
	}
	if !replacementHostState.OrdinaryOutput || !gwState.ReferenceDispatchActive {
		t.Fatalf("expected ordinary output restored, gw=%+v host=%+v", gwState, replacementHostState)
	}

	// Converted binding remains stale, retains original sessionRef & history, and does not re-migrate.
	deliv, err = ResolveTakeoverDelivery(gwState, binding, false)
	if err != nil {
		t.Fatal(err)
	}
	if deliv.Delivery.MarkedStale || deliv.Delivery.SessionRef != "native-ref-replace-1" || deliv.Binding.HistoryCount != 22 || deliv.Binding.Status != NativeBindingStale {
		t.Fatalf("unexpected post-reconnect delivery: %+v", deliv)
	}
}
