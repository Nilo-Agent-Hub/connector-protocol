# SPDX-License-Identifier: MIT
"""Shared coding registration & durable native-binding takeover contracts."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Optional, Union

ERROR_SESSION_MISSING = "session_missing"

NATIVE_BINDING_ACTIVE = "active"
NATIVE_BINDING_STALE = "stale"
NATIVE_BINDING_REVOKED = "revoked"
NATIVE_BINDING_STATUSES = (
    NATIVE_BINDING_ACTIVE,
    NATIVE_BINDING_STALE,
    NATIVE_BINDING_REVOKED,
)


def _require_bool(value: Any, field: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"{field} must be a boolean")
    return value


def _optional_bool(mapping: Mapping[str, Any], key: str) -> Optional[bool]:
    if key not in mapping:
        return None
    return _require_bool(mapping[key], key)


def _check_mapping_keys(mapping: Mapping[str, Any], allowed: set[str], label: str) -> None:
    if not isinstance(mapping, Mapping):
        raise ValueError(f"{label} must be an object")
    unknown = set(mapping.keys()) - allowed
    if unknown:
        names = ", ".join(sorted(str(k) for k in unknown))
        raise ValueError(f"unknown {label} field(s): {names}")


@dataclass(frozen=True)
class CodingRegistrationRequest:
    """Optional reference-dispatch and native-binding takeover flags on coding registration."""

    dispatch_by_ref: Optional[bool] = None
    resume_by_ref: Optional[bool] = None
    take_over_native_bindings: Optional[bool] = None

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> CodingRegistrationRequest:
        _check_mapping_keys(
            raw,
            {"dispatchByRef", "resumeByRef", "takeOverNativeBindings"},
            "CodingRegistrationRequest",
        )
        return cls(
            dispatch_by_ref=_optional_bool(raw, "dispatchByRef"),
            resume_by_ref=_optional_bool(raw, "resumeByRef"),
            take_over_native_bindings=_optional_bool(raw, "takeOverNativeBindings"),
        )

    def to_dict(self) -> dict[str, bool]:
        out: dict[str, bool] = {}
        if self.dispatch_by_ref is not None:
            out["dispatchByRef"] = self.dispatch_by_ref
        if self.resume_by_ref is not None:
            out["resumeByRef"] = self.resume_by_ref
        if self.take_over_native_bindings is not None:
            out["takeOverNativeBindings"] = self.take_over_native_bindings
        return out

    def is_legacy_shape(self) -> bool:
        return (
            self.dispatch_by_ref is None
            and self.resume_by_ref is None
            and self.take_over_native_bindings is None
        )


@dataclass(frozen=True)
class CodingRegistrationResponse:
    """Gateway offers and acknowledgements returned from coding registration."""

    offers_dispatch_by_ref: bool = False
    offers_native_binding_takeover: bool = False
    dispatch_by_ref: bool = False
    take_over_native_bindings: bool = False

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> CodingRegistrationResponse:
        _check_mapping_keys(
            raw,
            {
                "offersDispatchByRef",
                "offersNativeBindingTakeover",
                "dispatchByRef",
                "takeOverNativeBindings",
            },
            "CodingRegistrationResponse",
        )
        return cls(
            offers_dispatch_by_ref=_require_bool(raw.get("offersDispatchByRef", False), "offersDispatchByRef"),
            offers_native_binding_takeover=_require_bool(
                raw.get("offersNativeBindingTakeover", False), "offersNativeBindingTakeover"
            ),
            dispatch_by_ref=_require_bool(raw.get("dispatchByRef", False), "dispatchByRef"),
            take_over_native_bindings=_require_bool(
                raw.get("takeOverNativeBindings", False), "takeOverNativeBindings"
            ),
        )

    def to_dict(self) -> dict[str, bool]:
        out: dict[str, bool] = {}
        if self.offers_dispatch_by_ref:
            out["offersDispatchByRef"] = True
        if self.offers_native_binding_takeover:
            out["offersNativeBindingTakeover"] = True
        if self.dispatch_by_ref:
            out["dispatchByRef"] = True
        if self.take_over_native_bindings:
            out["takeOverNativeBindings"] = True
        return out


@dataclass(frozen=True)
class GatewayTakeoverCapabilities:
    """Gateway capability flags for reference dispatch and native-binding takeover."""

    supports_dispatch_by_ref: bool = False
    supports_native_binding_takeover: bool = False

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> GatewayTakeoverCapabilities:
        _check_mapping_keys(
            raw,
            {"supportsDispatchByRef", "supportsNativeBindingTakeover"},
            "GatewayTakeoverCapabilities",
        )
        return cls(
            supports_dispatch_by_ref=_require_bool(raw.get("supportsDispatchByRef", False), "supportsDispatchByRef"),
            supports_native_binding_takeover=_require_bool(
                raw.get("supportsNativeBindingTakeover", False), "supportsNativeBindingTakeover"
            ),
        )


@dataclass(frozen=True)
class HostTakeoverOptions:
    """Host capability and takeover requirement configuration."""

    wants_dispatch_by_ref: bool = False
    supports_resume_by_ref: bool = False
    requires_takeover: bool = False

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> HostTakeoverOptions:
        _check_mapping_keys(
            raw,
            {"wantsDispatchByRef", "supportsResumeByRef", "requiresTakeover"},
            "HostTakeoverOptions",
        )
        return cls(
            wants_dispatch_by_ref=_require_bool(raw.get("wantsDispatchByRef", False), "wantsDispatchByRef"),
            supports_resume_by_ref=_require_bool(raw.get("supportsResumeByRef", False), "supportsResumeByRef"),
            requires_takeover=_require_bool(raw.get("requiresTakeover", False), "requiresTakeover"),
        )


@dataclass(frozen=True)
class NativeTakeoverState:
    """Durable takeover state paired with live per-instance reference-dispatch state."""

    durable_takeover: bool = False
    reference_dispatch_active: bool = False
    resume_by_ref: bool = False
    ordinary_output: bool = False
    offers_dispatch_by_ref: bool = False
    offers_native_binding_takeover: bool = False

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> NativeTakeoverState:
        _check_mapping_keys(
            raw,
            {
                "durableTakeover",
                "referenceDispatchActive",
                "resumeByRef",
                "ordinaryOutput",
                "offersDispatchByRef",
                "offersNativeBindingTakeover",
            },
            "NativeTakeoverState",
        )
        return cls(
            durable_takeover=_require_bool(raw.get("durableTakeover", False), "durableTakeover"),
            reference_dispatch_active=_require_bool(
                raw.get("referenceDispatchActive", False), "referenceDispatchActive"
            ),
            resume_by_ref=_require_bool(raw.get("resumeByRef", False), "resumeByRef"),
            ordinary_output=_require_bool(raw.get("ordinaryOutput", False), "ordinaryOutput"),
            offers_dispatch_by_ref=_require_bool(raw.get("offersDispatchByRef", False), "offersDispatchByRef"),
            offers_native_binding_takeover=_require_bool(
                raw.get("offersNativeBindingTakeover", False), "offersNativeBindingTakeover"
            ),
        )

    def to_dict(self) -> dict[str, bool]:
        return {
            "durableTakeover": self.durable_takeover,
            "referenceDispatchActive": self.reference_dispatch_active,
            "resumeByRef": self.resume_by_ref,
            "ordinaryOutput": self.ordinary_output,
            "offersDispatchByRef": self.offers_dispatch_by_ref,
            "offersNativeBindingTakeover": self.offers_native_binding_takeover,
        }


@dataclass(frozen=True)
class GatewayNegotiationResult:
    """Gateway arbitration response and updated takeover state."""

    response: CodingRegistrationResponse
    state: NativeTakeoverState


@dataclass(frozen=True)
class HostTakeoverDecision:
    """Host two-step handshake follow-up registration decision."""

    should_send: bool
    request: CodingRegistrationRequest


@dataclass(frozen=True)
class NativeBinding:
    """Protocol-relevant state of a bound native session."""

    binding_id: str
    topic_id: str
    session_ref: str
    status: str
    history_count: int

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> NativeBinding:
        _check_mapping_keys(
            raw,
            {"bindingId", "topicId", "sessionRef", "status", "historyCount"},
            "NativeBinding",
        )
        binding_id = raw.get("bindingId")
        topic_id = raw.get("topicId")
        session_ref = raw.get("sessionRef")
        status = raw.get("status")
        history_count = raw.get("historyCount")
        if not isinstance(binding_id, str):
            raise ValueError("bindingId must be a string")
        if not isinstance(topic_id, str):
            raise ValueError("topicId must be a string")
        if not isinstance(session_ref, str):
            raise ValueError("sessionRef must be a string")
        if not isinstance(status, str):
            raise ValueError("status must be a string")
        if isinstance(history_count, bool) or not isinstance(history_count, int):
            raise ValueError("historyCount must be an integer")
        return cls(
            binding_id=binding_id,
            topic_id=topic_id,
            session_ref=session_ref,
            status=status,
            history_count=history_count,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "bindingId": self.binding_id,
            "topicId": self.topic_id,
            "sessionRef": self.session_ref,
            "status": self.status,
            "historyCount": self.history_count,
        }


@dataclass(frozen=True)
class TakeoverDeliveryPlan:
    """Resolved delivery parameters for a topic with an existing native binding."""

    use_reference_dispatch: bool
    session_ref: str
    new_session: bool
    marked_stale: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "useReferenceDispatch": self.use_reference_dispatch,
            "sessionRef": self.session_ref,
            "newSession": self.new_session,
            "markedStale": self.marked_stale,
        }


@dataclass(frozen=True)
class TakeoverDeliveryResult:
    """Resolved delivery plan paired with the updated binding record."""

    delivery: TakeoverDeliveryPlan
    binding: NativeBinding


def _as_request(value: Union[CodingRegistrationRequest, Mapping[str, Any]]) -> CodingRegistrationRequest:
    if isinstance(value, CodingRegistrationRequest):
        return value
    return CodingRegistrationRequest.from_dict(value)


def _as_response(value: Union[CodingRegistrationResponse, Mapping[str, Any]]) -> CodingRegistrationResponse:
    if isinstance(value, CodingRegistrationResponse):
        return value
    return CodingRegistrationResponse.from_dict(value)


def _as_gateway_caps(value: Union[GatewayTakeoverCapabilities, Mapping[str, Any]]) -> GatewayTakeoverCapabilities:
    if isinstance(value, GatewayTakeoverCapabilities):
        return value
    return GatewayTakeoverCapabilities.from_dict(value)


def _as_host_options(value: Union[HostTakeoverOptions, Mapping[str, Any]]) -> HostTakeoverOptions:
    if isinstance(value, HostTakeoverOptions):
        return value
    return HostTakeoverOptions.from_dict(value)


def _as_state(value: Union[NativeTakeoverState, Mapping[str, Any]]) -> NativeTakeoverState:
    if isinstance(value, NativeTakeoverState):
        return value
    return NativeTakeoverState.from_dict(value)


def _as_binding(value: Union[NativeBinding, Mapping[str, Any]]) -> NativeBinding:
    if isinstance(value, NativeBinding):
        return value
    return NativeBinding.from_dict(value)


def new_legacy_registration_request() -> CodingRegistrationRequest:
    return CodingRegistrationRequest()


def new_reference_dispatch_registration_request(resume_by_ref: bool) -> CodingRegistrationRequest:
    return CodingRegistrationRequest(
        dispatch_by_ref=True,
        resume_by_ref=_require_bool(resume_by_ref, "resumeByRef"),
    )


def new_takeover_registration_request() -> CodingRegistrationRequest:
    return CodingRegistrationRequest(
        dispatch_by_ref=True,
        resume_by_ref=True,
        take_over_native_bindings=True,
    )


def validate_coding_registration_request(
    req: Union[CodingRegistrationRequest, Mapping[str, Any]],
) -> CodingRegistrationRequest:
    parsed = _as_request(req)
    for field_name, val in (
        ("dispatchByRef", parsed.dispatch_by_ref),
        ("resumeByRef", parsed.resume_by_ref),
        ("takeOverNativeBindings", parsed.take_over_native_bindings),
    ):
        if val is not None:
            _require_bool(val, field_name)
    req_dispatch = parsed.dispatch_by_ref is True
    req_resume = parsed.resume_by_ref is True
    req_takeover = parsed.take_over_native_bindings is True
    if req_takeover and (not req_dispatch or not req_resume):
        raise ValueError("takeOverNativeBindings:true requires both dispatchByRef:true and resumeByRef:true")
    if req_resume and not req_dispatch:
        raise ValueError("resumeByRef:true requires dispatchByRef:true")
    return parsed


def validate_coding_registration_response(
    resp: Union[CodingRegistrationResponse, Mapping[str, Any]],
) -> CodingRegistrationResponse:
    parsed = _as_response(resp)
    _require_bool(parsed.offers_dispatch_by_ref, "offersDispatchByRef")
    _require_bool(parsed.offers_native_binding_takeover, "offersNativeBindingTakeover")
    _require_bool(parsed.dispatch_by_ref, "dispatchByRef")
    _require_bool(parsed.take_over_native_bindings, "takeOverNativeBindings")
    if parsed.take_over_native_bindings and not parsed.dispatch_by_ref:
        raise ValueError("invalid registration response: takeOverNativeBindings:true requires dispatchByRef:true")
    return parsed


def validate_gateway_takeover_capabilities(
    caps: Union[GatewayTakeoverCapabilities, Mapping[str, Any]],
) -> GatewayTakeoverCapabilities:
    parsed = _as_gateway_caps(caps)
    _require_bool(parsed.supports_dispatch_by_ref, "supportsDispatchByRef")
    _require_bool(parsed.supports_native_binding_takeover, "supportsNativeBindingTakeover")
    if parsed.supports_native_binding_takeover and not parsed.supports_dispatch_by_ref:
        raise ValueError("gateway cannot support native binding takeover without dispatchByRef")
    return parsed


def validate_host_takeover_options(
    opts: Union[HostTakeoverOptions, Mapping[str, Any]],
) -> HostTakeoverOptions:
    parsed = _as_host_options(opts)
    _require_bool(parsed.wants_dispatch_by_ref, "wantsDispatchByRef")
    _require_bool(parsed.supports_resume_by_ref, "supportsResumeByRef")
    _require_bool(parsed.requires_takeover, "requiresTakeover")
    if parsed.requires_takeover and (not parsed.wants_dispatch_by_ref or not parsed.supports_resume_by_ref):
        raise ValueError("host requiring takeover must enable both dispatchByRef and resumeByRef")
    if parsed.supports_resume_by_ref and not parsed.wants_dispatch_by_ref:
        raise ValueError("host cannot enable resumeByRef without dispatchByRef")
    return parsed


def validate_native_binding(binding: Union[NativeBinding, Mapping[str, Any]]) -> NativeBinding:
    parsed = _as_binding(binding)
    if not isinstance(parsed.binding_id, str) or not parsed.binding_id.strip():
        raise ValueError("bindingId must be non-empty")
    if not isinstance(parsed.topic_id, str) or not parsed.topic_id.strip():
        raise ValueError("topicId must be non-empty")
    if parsed.status not in NATIVE_BINDING_STATUSES:
        raise ValueError(f"unsupported native binding status: {parsed.status!r}")
    if isinstance(parsed.history_count, bool) or not isinstance(parsed.history_count, int) or parsed.history_count < 0:
        raise ValueError("historyCount must be a non-negative integer")
    return parsed


def negotiate_native_binding_takeover(
    caps: Union[GatewayTakeoverCapabilities, Mapping[str, Any]],
    prior: Union[NativeTakeoverState, Mapping[str, Any]],
    req: Union[CodingRegistrationRequest, Mapping[str, Any]],
) -> GatewayNegotiationResult:
    """Arbitrate a coding registration request on the gateway side."""
    parsed_caps = validate_gateway_takeover_capabilities(caps)
    parsed_prior = _as_state(prior)
    parsed_req = validate_coding_registration_request(req)

    offers_dispatch = parsed_caps.supports_dispatch_by_ref
    offers_takeover = parsed_caps.supports_dispatch_by_ref and parsed_caps.supports_native_binding_takeover

    req_dispatch = parsed_req.dispatch_by_ref is True
    req_resume = parsed_req.resume_by_ref is True
    req_takeover = parsed_req.take_over_native_bindings is True

    dispatch_ack = False
    takeover_ack = False
    durable = parsed_prior.durable_takeover
    ref_active = False
    resume_active = False
    ordinary = False

    if req_takeover:
        if offers_takeover:
            dispatch_ack = True
            takeover_ack = True
            durable = True
            ref_active = True
            resume_active = True
            ordinary = True
    elif req_dispatch:
        if offers_dispatch:
            dispatch_ack = True
            ref_active = True
            resume_active = req_resume
            ordinary = durable and ref_active

    return GatewayNegotiationResult(
        response=CodingRegistrationResponse(
            offers_dispatch_by_ref=offers_dispatch,
            offers_native_binding_takeover=offers_takeover,
            dispatch_by_ref=dispatch_ack,
            take_over_native_bindings=takeover_ack,
        ),
        state=NativeTakeoverState(
            durable_takeover=durable,
            reference_dispatch_active=ref_active,
            resume_by_ref=resume_active,
            ordinary_output=ordinary,
            offers_dispatch_by_ref=offers_dispatch,
            offers_native_binding_takeover=offers_takeover,
        ),
    )


def host_next_takeover_request(
    opts: Union[HostTakeoverOptions, Mapping[str, Any]],
    state: Union[NativeTakeoverState, Mapping[str, Any]],
) -> HostTakeoverDecision:
    """Decide whether a host should send a second-step registration request."""
    parsed_opts = validate_host_takeover_options(opts)
    parsed_state = _as_state(state)

    if not parsed_opts.wants_dispatch_by_ref:
        return HostTakeoverDecision(should_send=False, request=new_legacy_registration_request())

    if parsed_opts.requires_takeover:
        if parsed_state.reference_dispatch_active and parsed_state.durable_takeover:
            return HostTakeoverDecision(should_send=False, request=new_legacy_registration_request())
        if parsed_state.durable_takeover:
            if not parsed_state.offers_dispatch_by_ref:
                return HostTakeoverDecision(should_send=False, request=new_legacy_registration_request())
            if parsed_state.offers_native_binding_takeover:
                return HostTakeoverDecision(should_send=True, request=new_takeover_registration_request())
            return HostTakeoverDecision(
                should_send=True,
                request=new_reference_dispatch_registration_request(True),
            )
        if not (parsed_state.offers_dispatch_by_ref and parsed_state.offers_native_binding_takeover):
            return HostTakeoverDecision(should_send=False, request=new_legacy_registration_request())
        return HostTakeoverDecision(should_send=True, request=new_takeover_registration_request())

    if parsed_state.reference_dispatch_active or not parsed_state.offers_dispatch_by_ref:
        return HostTakeoverDecision(should_send=False, request=new_legacy_registration_request())
    return HostTakeoverDecision(
        should_send=True,
        request=new_reference_dispatch_registration_request(parsed_opts.supports_resume_by_ref),
    )


def host_apply_takeover_response(
    opts: Union[HostTakeoverOptions, Mapping[str, Any]],
    state: Union[NativeTakeoverState, Mapping[str, Any]],
    req: Union[CodingRegistrationRequest, Mapping[str, Any]],
    resp: Union[CodingRegistrationResponse, Mapping[str, Any]],
) -> NativeTakeoverState:
    """Validate a gateway registration response and advance durable/live host state."""
    parsed_opts = validate_host_takeover_options(opts)
    parsed_state = _as_state(state)
    parsed_req = validate_coding_registration_request(req)
    parsed_resp = validate_coding_registration_response(resp)

    req_dispatch = parsed_req.dispatch_by_ref is True
    req_resume = parsed_req.resume_by_ref is True
    req_takeover = parsed_req.take_over_native_bindings is True

    if parsed_resp.dispatch_by_ref and not req_dispatch:
        raise ValueError("unsolicited dispatchByRef:true acknowledgement")
    if (
        parsed_resp.take_over_native_bindings
        and not req_takeover
        and not (parsed_opts.requires_takeover and parsed_state.durable_takeover)
    ):
        raise ValueError("unsolicited takeOverNativeBindings:true acknowledgement")

    durable = parsed_state.durable_takeover or (
        parsed_resp.dispatch_by_ref and parsed_resp.take_over_native_bindings
    )
    ref_active = parsed_resp.dispatch_by_ref
    return NativeTakeoverState(
        durable_takeover=durable,
        reference_dispatch_active=ref_active,
        resume_by_ref=ref_active and req_resume,
        ordinary_output=durable and ref_active,
        offers_dispatch_by_ref=parsed_resp.offers_dispatch_by_ref,
        offers_native_binding_takeover=(
            parsed_resp.offers_dispatch_by_ref and parsed_resp.offers_native_binding_takeover
        ),
    )


def disconnect_takeover_instance(
    state: Union[NativeTakeoverState, Mapping[str, Any]],
) -> NativeTakeoverState:
    """Clear live instance state on standby, disconnect, or replacement while keeping durable takeover."""
    parsed_state = _as_state(state)
    return NativeTakeoverState(durable_takeover=parsed_state.durable_takeover)


def resolve_takeover_delivery(
    state: Union[NativeTakeoverState, Mapping[str, Any]],
    binding: Union[NativeBinding, Mapping[str, Any]],
    start_new_session: bool = False,
) -> TakeoverDeliveryResult:
    """Compute the delivery plan and updated binding state for a topic with a native binding."""
    parsed_state = _as_state(state)
    parsed_binding = validate_native_binding(binding)
    _require_bool(start_new_session, "startNewSession")

    if not parsed_state.reference_dispatch_active:
        raise ValueError("delivery requires a live negotiated reference-dispatch instance")
    if parsed_binding.status == NATIVE_BINDING_REVOKED:
        raise ValueError("revoked native binding cannot be converted or dispatched")
    if not parsed_state.durable_takeover:
        return TakeoverDeliveryResult(
            delivery=TakeoverDeliveryPlan(
                use_reference_dispatch=False,
                session_ref="",
                new_session=False,
                marked_stale=False,
            ),
            binding=parsed_binding,
        )

    if start_new_session:
        marked_stale = parsed_binding.status == NATIVE_BINDING_ACTIVE
        updated = NativeBinding(
            binding_id=parsed_binding.binding_id,
            topic_id=parsed_binding.topic_id,
            session_ref=parsed_binding.session_ref,
            status=NATIVE_BINDING_STALE,
            history_count=parsed_binding.history_count,
        )
        return TakeoverDeliveryResult(
            delivery=TakeoverDeliveryPlan(
                use_reference_dispatch=True,
                session_ref="",
                new_session=True,
                marked_stale=marked_stale,
            ),
            binding=updated,
        )

    if parsed_binding.status == NATIVE_BINDING_ACTIVE:
        if not parsed_state.resume_by_ref:
            raise ValueError("converting active native binding requires resumeByRef:true")
        if not parsed_binding.session_ref.strip():
            raise ValueError("eligible active native binding requires non-empty sessionRef")
        updated = NativeBinding(
            binding_id=parsed_binding.binding_id,
            topic_id=parsed_binding.topic_id,
            session_ref=parsed_binding.session_ref,
            status=NATIVE_BINDING_STALE,
            history_count=parsed_binding.history_count,
        )
        return TakeoverDeliveryResult(
            delivery=TakeoverDeliveryPlan(
                use_reference_dispatch=True,
                session_ref=parsed_binding.session_ref,
                new_session=False,
                marked_stale=True,
            ),
            binding=updated,
        )

    return TakeoverDeliveryResult(
        delivery=TakeoverDeliveryPlan(
            use_reference_dispatch=True,
            session_ref=parsed_binding.session_ref,
            new_session=False,
            marked_stale=False,
        ),
        binding=parsed_binding,
    )
