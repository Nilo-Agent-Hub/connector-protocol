// SPDX-License-Identifier: MIT
package connectorprotocol

import (
	"errors"
	"fmt"
	"strings"
)

// ErrorSessionMissing is the wire error code returned when a reference-dispatched
// native session is confirmed absent on the host.
const ErrorSessionMissing = "session_missing"

// CodingRegistrationRequest carries the optional reference-dispatch and
// native-binding takeover flags on a coding registration request.
// All fields are omitted on the legacy (round-1) registration shape for
// compatibility with strict legacy parsers.
type CodingRegistrationRequest struct {
	DispatchByRef          *bool `json:"dispatchByRef,omitempty"`
	ResumeByRef            *bool `json:"resumeByRef,omitempty"`
	TakeOverNativeBindings *bool `json:"takeOverNativeBindings,omitempty"`
}

// CodingRegistrationResponse carries the gateway offers and acknowledgements
// returned from coding registration.
type CodingRegistrationResponse struct {
	OffersDispatchByRef         bool `json:"offersDispatchByRef,omitempty"`
	OffersNativeBindingTakeover bool `json:"offersNativeBindingTakeover,omitempty"`
	DispatchByRef               bool `json:"dispatchByRef,omitempty"`
	TakeOverNativeBindings      bool `json:"takeOverNativeBindings,omitempty"`
}

// GatewayTakeoverCapabilities describes which optional reference-dispatch and
// native-binding takeover extensions a gateway supports.
type GatewayTakeoverCapabilities struct {
	SupportsDispatchByRef         bool `json:"supportsDispatchByRef"`
	SupportsNativeBindingTakeover bool `json:"supportsNativeBindingTakeover"`
}

// HostTakeoverOptions describes a coding host's reference-dispatch and
// native-binding takeover capabilities and requirements.
type HostTakeoverOptions struct {
	WantsDispatchByRef  bool `json:"wantsDispatchByRef"`
	SupportsResumeByRef bool `json:"supportsResumeByRef"`
	RequiresTakeover    bool `json:"requiresTakeover"`
}

// NativeTakeoverState tracks durable host takeover state alongside live
// per-instance reference-dispatch negotiation state.
type NativeTakeoverState struct {
	DurableTakeover             bool `json:"durableTakeover"`
	ReferenceDispatchActive     bool `json:"referenceDispatchActive"`
	ResumeByRef                 bool `json:"resumeByRef"`
	OrdinaryOutput              bool `json:"ordinaryOutput"`
	OffersDispatchByRef         bool `json:"offersDispatchByRef"`
	OffersNativeBindingTakeover bool `json:"offersNativeBindingTakeover"`
}

// GatewayNegotiationResult holds the registration response and updated host
// negotiation state produced by a gateway.
type GatewayNegotiationResult struct {
	Response CodingRegistrationResponse `json:"response"`
	State    NativeTakeoverState        `json:"state"`
}

// HostTakeoverDecision describes whether a host should send a follow-up
// registration request after inspecting gateway offers and current state.
type HostTakeoverDecision struct {
	ShouldSend bool                      `json:"shouldSend"`
	Request    CodingRegistrationRequest `json:"request"`
}

// NativeBindingStatus represents the lifecycle state of a bound native session.
type NativeBindingStatus string

const (
	NativeBindingActive  NativeBindingStatus = "active"
	NativeBindingStale   NativeBindingStatus = "stale"
	NativeBindingRevoked NativeBindingStatus = "revoked"
)

// NativeBinding captures the minimal protocol-relevant state of a native
// session binding across takeover conversion.
type NativeBinding struct {
	BindingID    string              `json:"bindingId"`
	TopicID      string              `json:"topicId"`
	SessionRef   string              `json:"sessionRef"`
	Status       NativeBindingStatus `json:"status"`
	HistoryCount int                 `json:"historyCount"`
}

// TakeoverDeliveryPlan describes how a gateway dispatches work for a topic
// with an existing native binding.
type TakeoverDeliveryPlan struct {
	UseReferenceDispatch bool   `json:"useReferenceDispatch"`
	SessionRef           string `json:"sessionRef"`
	NewSession           bool   `json:"newSession"`
	MarkedStale          bool   `json:"markedStale"`
}

// TakeoverDeliveryResult pairs the delivery plan with the updated binding state.
type TakeoverDeliveryResult struct {
	Delivery TakeoverDeliveryPlan `json:"delivery"`
	Binding  NativeBinding        `json:"binding"`
}

func takeoverBoolPtr(v bool) *bool {
	return &v
}

func boolVal(v *bool) bool {
	return v != nil && *v
}

// NewLegacyRegistrationRequest builds the legacy registration shape with all
// optional reference-dispatch and takeover fields omitted.
func NewLegacyRegistrationRequest() CodingRegistrationRequest {
	return CodingRegistrationRequest{}
}

// NewReferenceDispatchRegistrationRequest builds a reference-only registration
// request without native-binding takeover.
func NewReferenceDispatchRegistrationRequest(resumeByRef bool) CodingRegistrationRequest {
	return CodingRegistrationRequest{
		DispatchByRef: takeoverBoolPtr(true),
		ResumeByRef:   takeoverBoolPtr(resumeByRef),
	}
}

// NewTakeoverRegistrationRequest builds a registration request requesting
// durable takeover of existing native bindings alongside both reference flags.
func NewTakeoverRegistrationRequest() CodingRegistrationRequest {
	return CodingRegistrationRequest{
		DispatchByRef:          takeoverBoolPtr(true),
		ResumeByRef:            takeoverBoolPtr(true),
		TakeOverNativeBindings: takeoverBoolPtr(true),
	}
}

// IsLegacyShape reports whether all optional reference-dispatch and takeover
// extension fields are omitted.
func (r CodingRegistrationRequest) IsLegacyShape() bool {
	return r.DispatchByRef == nil && r.ResumeByRef == nil && r.TakeOverNativeBindings == nil
}

// Validate checks internal consistency of a coding registration request.
func (r CodingRegistrationRequest) Validate() error {
	reqDispatch := boolVal(r.DispatchByRef)
	reqResume := boolVal(r.ResumeByRef)
	reqTakeover := boolVal(r.TakeOverNativeBindings)
	if reqTakeover && (!reqDispatch || !reqResume) {
		return errors.New("takeOverNativeBindings:true requires both dispatchByRef:true and resumeByRef:true")
	}
	if reqResume && !reqDispatch {
		return errors.New("resumeByRef:true requires dispatchByRef:true")
	}
	return nil
}

// Validate checks internal consistency of a coding registration response.
func (r CodingRegistrationResponse) Validate() error {
	if r.TakeOverNativeBindings && !r.DispatchByRef {
		return errors.New("invalid registration response: takeOverNativeBindings:true requires dispatchByRef:true")
	}
	return nil
}

// Validate checks internal consistency of gateway takeover capabilities.
func (c GatewayTakeoverCapabilities) Validate() error {
	if c.SupportsNativeBindingTakeover && !c.SupportsDispatchByRef {
		return errors.New("gateway cannot support native binding takeover without dispatchByRef")
	}
	return nil
}

// Validate checks internal consistency of host takeover options.
func (o HostTakeoverOptions) Validate() error {
	if o.RequiresTakeover && (!o.WantsDispatchByRef || !o.SupportsResumeByRef) {
		return errors.New("host requiring takeover must enable both dispatchByRef and resumeByRef")
	}
	if o.SupportsResumeByRef && !o.WantsDispatchByRef {
		return errors.New("host cannot enable resumeByRef without dispatchByRef")
	}
	return nil
}

// Validate checks internal consistency of a native binding record.
func (b NativeBinding) Validate() error {
	if strings.TrimSpace(b.BindingID) == "" {
		return errors.New("bindingId must be non-empty")
	}
	if strings.TrimSpace(b.TopicID) == "" {
		return errors.New("topicId must be non-empty")
	}
	switch b.Status {
	case NativeBindingActive, NativeBindingStale, NativeBindingRevoked:
	default:
		return fmt.Errorf("unsupported native binding status: %q", b.Status)
	}
	if b.HistoryCount < 0 {
		return errors.New("historyCount must be non-negative")
	}
	return nil
}

// NegotiateNativeBindingTakeover arbitrates a coding host registration request
// on the gateway side and evolves durable and live takeover state.
func NegotiateNativeBindingTakeover(
	caps GatewayTakeoverCapabilities,
	prior NativeTakeoverState,
	req CodingRegistrationRequest,
) (GatewayNegotiationResult, error) {
	if err := caps.Validate(); err != nil {
		return GatewayNegotiationResult{}, err
	}
	if err := req.Validate(); err != nil {
		return GatewayNegotiationResult{}, err
	}

	offersDispatch := caps.SupportsDispatchByRef
	offersTakeover := caps.SupportsDispatchByRef && caps.SupportsNativeBindingTakeover

	resp := CodingRegistrationResponse{
		OffersDispatchByRef:         offersDispatch,
		OffersNativeBindingTakeover: offersTakeover,
	}
	next := NativeTakeoverState{
		DurableTakeover:             prior.DurableTakeover,
		OffersDispatchByRef:         offersDispatch,
		OffersNativeBindingTakeover: offersTakeover,
	}

	reqDispatch := boolVal(req.DispatchByRef)
	reqResume := boolVal(req.ResumeByRef)
	reqTakeover := boolVal(req.TakeOverNativeBindings)

	switch {
	case reqTakeover:
		if offersTakeover {
			resp.DispatchByRef = true
			resp.TakeOverNativeBindings = true
			next.DurableTakeover = true
			next.ReferenceDispatchActive = true
			next.ResumeByRef = true
			next.OrdinaryOutput = true
		}
	case reqDispatch:
		if offersDispatch {
			resp.DispatchByRef = true
			next.ReferenceDispatchActive = true
			next.ResumeByRef = reqResume
			next.OrdinaryOutput = next.DurableTakeover && next.ReferenceDispatchActive
		}
	default:
		// Legacy or round-1 registration preserves durable takeover without
		// activating live reference dispatch or reclassifying existing topics.
	}

	return GatewayNegotiationResult{Response: resp, State: next}, nil
}

// HostNextTakeoverRequest decides whether a host should send a second-step
// registration request after receiving gateway offers in round 1.
func HostNextTakeoverRequest(
	opts HostTakeoverOptions,
	state NativeTakeoverState,
) (HostTakeoverDecision, error) {
	if err := opts.Validate(); err != nil {
		return HostTakeoverDecision{}, err
	}
	if !opts.WantsDispatchByRef {
		return HostTakeoverDecision{ShouldSend: false, Request: NewLegacyRegistrationRequest()}, nil
	}
	if opts.RequiresTakeover {
		if state.ReferenceDispatchActive && state.DurableTakeover {
			return HostTakeoverDecision{ShouldSend: false, Request: NewLegacyRegistrationRequest()}, nil
		}
		if state.DurableTakeover {
			if !state.OffersDispatchByRef {
				return HostTakeoverDecision{ShouldSend: false, Request: NewLegacyRegistrationRequest()}, nil
			}
			if state.OffersNativeBindingTakeover {
				return HostTakeoverDecision{ShouldSend: true, Request: NewTakeoverRegistrationRequest()}, nil
			}
			return HostTakeoverDecision{ShouldSend: true, Request: NewReferenceDispatchRegistrationRequest(true)}, nil
		}
		if !(state.OffersDispatchByRef && state.OffersNativeBindingTakeover) {
			return HostTakeoverDecision{ShouldSend: false, Request: NewLegacyRegistrationRequest()}, nil
		}
		return HostTakeoverDecision{ShouldSend: true, Request: NewTakeoverRegistrationRequest()}, nil
	}

	if state.ReferenceDispatchActive {
		return HostTakeoverDecision{ShouldSend: false, Request: NewLegacyRegistrationRequest()}, nil
	}
	if !state.OffersDispatchByRef {
		return HostTakeoverDecision{ShouldSend: false, Request: NewLegacyRegistrationRequest()}, nil
	}
	return HostTakeoverDecision{
		ShouldSend: true,
		Request:    NewReferenceDispatchRegistrationRequest(opts.SupportsResumeByRef),
	}, nil
}

// HostApplyTakeoverResponse validates a gateway registration response against
// the host's options and sent request, returning the updated host state.
func HostApplyTakeoverResponse(
	opts HostTakeoverOptions,
	state NativeTakeoverState,
	req CodingRegistrationRequest,
	resp CodingRegistrationResponse,
) (NativeTakeoverState, error) {
	if err := opts.Validate(); err != nil {
		return NativeTakeoverState{}, err
	}
	if err := req.Validate(); err != nil {
		return NativeTakeoverState{}, err
	}
	if err := resp.Validate(); err != nil {
		return NativeTakeoverState{}, err
	}

	reqDispatch := boolVal(req.DispatchByRef)
	reqResume := boolVal(req.ResumeByRef)
	reqTakeover := boolVal(req.TakeOverNativeBindings)

	if resp.DispatchByRef && !reqDispatch {
		return NativeTakeoverState{}, errors.New("unsolicited dispatchByRef:true acknowledgement")
	}
	if resp.TakeOverNativeBindings && !reqTakeover && !(opts.RequiresTakeover && state.DurableTakeover) {
		return NativeTakeoverState{}, errors.New("unsolicited takeOverNativeBindings:true acknowledgement")
	}

	next := NativeTakeoverState{
		DurableTakeover:             state.DurableTakeover,
		OffersDispatchByRef:         resp.OffersDispatchByRef,
		OffersNativeBindingTakeover: resp.OffersDispatchByRef && resp.OffersNativeBindingTakeover,
		ReferenceDispatchActive:     resp.DispatchByRef,
		ResumeByRef:                 resp.DispatchByRef && reqResume,
	}
	if resp.DispatchByRef && resp.TakeOverNativeBindings {
		next.DurableTakeover = true
	}
	next.OrdinaryOutput = next.DurableTakeover && next.ReferenceDispatchActive
	return next, nil
}

// DisconnectTakeoverInstance clears live per-instance negotiation flags on
// standby, disconnect, or instance replacement while preserving durable takeover.
func DisconnectTakeoverInstance(state NativeTakeoverState) NativeTakeoverState {
	return NativeTakeoverState{
		DurableTakeover: state.DurableTakeover,
	}
}

// ResolveTakeoverDelivery computes the delivery plan and updated binding state
// for a topic with an existing native binding.
func ResolveTakeoverDelivery(
	state NativeTakeoverState,
	binding NativeBinding,
	startNewSession bool,
) (TakeoverDeliveryResult, error) {
	if err := binding.Validate(); err != nil {
		return TakeoverDeliveryResult{}, err
	}
	if !state.ReferenceDispatchActive {
		return TakeoverDeliveryResult{}, errors.New("delivery requires a live negotiated reference-dispatch instance")
	}
	if binding.Status == NativeBindingRevoked {
		return TakeoverDeliveryResult{}, errors.New("revoked native binding cannot be converted or dispatched")
	}
	if !state.DurableTakeover {
		return TakeoverDeliveryResult{
			Delivery: TakeoverDeliveryPlan{
				UseReferenceDispatch: false,
				SessionRef:           "",
				NewSession:           false,
				MarkedStale:          false,
			},
			Binding: binding,
		}, nil
	}

	updated := binding
	if startNewSession {
		markedStale := binding.Status == NativeBindingActive
		updated.Status = NativeBindingStale
		return TakeoverDeliveryResult{
			Delivery: TakeoverDeliveryPlan{
				UseReferenceDispatch: true,
				SessionRef:           "",
				NewSession:           true,
				MarkedStale:          markedStale,
			},
			Binding: updated,
		}, nil
	}

	if binding.Status == NativeBindingActive {
		if !state.ResumeByRef {
			return TakeoverDeliveryResult{}, errors.New("converting active native binding requires resumeByRef:true")
		}
		if strings.TrimSpace(binding.SessionRef) == "" {
			return TakeoverDeliveryResult{}, errors.New("eligible active native binding requires non-empty sessionRef")
		}
		updated.Status = NativeBindingStale
		return TakeoverDeliveryResult{
			Delivery: TakeoverDeliveryPlan{
				UseReferenceDispatch: true,
				SessionRef:           binding.SessionRef,
				NewSession:           false,
				MarkedStale:          true,
			},
			Binding: updated,
		}, nil
	}

	// Previously converted (stale) binding stays inactive and retains its reference and history.
	return TakeoverDeliveryResult{
		Delivery: TakeoverDeliveryPlan{
			UseReferenceDispatch: true,
			SessionRef:           binding.SessionRef,
			NewSession:           false,
			MarkedStale:          false,
		},
		Binding: updated,
	}, nil
}
