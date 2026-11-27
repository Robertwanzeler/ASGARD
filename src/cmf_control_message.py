#!/usr/bin/env python3
"""Control-message bus do CMF — Adamczyk & Kliks (IEEE Comm. Mag. 2023).

Converte as fontes de controle do rApp GreenRAN (intents dos xApps de
arquivo + decisão efetiva do baseline allocator) nas mensagens de controle
com o schema do artigo: source (xApp origem), control_target (user/cell/
bearer — aqui, domínio de serviço), parameters modificados e control time
span. Essas mensagens alimentam o CD Agent (DCD/ICD) e o ledger
``cmf_control_ledger``; os eventos exportados ficam em
``cmf_observed_events.jsonl``.

Fonte independente exigida pelo artigo (≥2 xApps emitindo mensagens):
- ``service_guard``  — mensagem do lado do serviço: protege serviço
  degradado (papel análogo ao MRO no artigo);
- ``energy_saver``   — mensagem de redução de potência (papel análogo a
  um xApp de energia/MLB), hoje alimentada pela intent do feeder
  ``cmf_conflict_intent_feeder.py``.

Chaves que começam com ``_`` são metadados e não participam da
comparação de parâmetros do DCD/ICD (mesma regra do CD Agent).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Dict, Iterable, List, Optional

SCHEMA = "greenran.cmf.control_message.v2"

ENERGY_REDUCTION_ACTIONS = {
    "POWER_DOWN",
    "POWER_DOWN_ECO",
    "REDUCE_POWER",
    "CONDITIONAL_REDUCE",
}

SERVICE_SOURCES = "service_guard"
ENERGY_SOURCES = "energy_saver"
BASELINE_SOURCES = "baseline_allocator"

_GUARD_ACTION_CRITICAL = "FULL_POWER_GUARD"
_GUARD_ACTION_WARNING = "CONDITIONAL_REDUCE"


@dataclass
class ControlMessage:
    """Uma mensagem de controle RAN (schema do artigo, seção DCD)."""

    source: str
    control_target: str
    parameters: Dict[str, Any]
    control_span_s: float = 0.0
    verdict: str = "allowed"
    cycle: Optional[int] = None
    decision_id: Optional[int] = None
    conflicts: List[Dict[str, Any]] = field(default_factory=list)
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_payload(self) -> Dict[str, Any]:
        payload = asdict(self)
        payload["schema"] = SCHEMA
        return payload

    def comparison_parameters(self) -> Dict[str, Any]:
        """Parâmetros que entram na comparação DCD/ICD (sem metadados ``_``)."""
        return {
            str(key): value
            for key, value in (self.parameters or {}).items()
            if not str(key).startswith("_")
        }


def _normalized_upper(value: Any) -> str:
    return str(value or "").strip().upper()


def _numeric(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number else None


def energy_action_from_intent(
    energy_intent: Optional[Dict[str, Any]],
    decision: Optional[Dict[str, Any]] = None,
) -> str:
    """Ação de energia normalizada da **intent recebida do xApp**.

    A mensagem candidata representa uma intenção de controle que chega
    pela Message Infrastructure (Fig. 2) — o controle já efetivo vive no
    ledger como mensagem registrada, então a decisão do ciclo NÃO gera
    mensagem nova. ``""`` quando não é uma redução; estados de
    observação (``MONITOR``) nunca são intenções de controle.
    """
    del decision  # intencional: só intents recebidas geram mensagens novas
    action = _normalized_upper(
        (energy_intent or {}).get("ACTION")
        or (energy_intent or {}).get("action")
    )
    return action if action in ENERGY_REDUCTION_ACTIONS else ""


def service_guard_message(
    critical: Iterable[str],
    warning: Iterable[str],
    decision: Optional[Dict[str, Any]] = None,
    *,
    cycle: Optional[int] = None,
) -> Optional[ControlMessage]:
    """Mensagem de controle do lado do serviço (fonte ``service_guard``).

    Só existe quando há serviço degradado — é uma intenção de controle
    real, como a mensagem do MRO no artigo: serviço crítico pede potência
    cheia (``FULL_POWER_GUARD`` com ``power_percent=100``) e serviço em
    aviso pede redução condicional (``CONDITIONAL_REDUCE``). Serviço
    saudável não gera mensagem (não há intenção a avaliar).
    """
    critical_domains = [str(item) for item in (critical or [])]
    warning_domains = [str(item) for item in (warning or [])]
    degraded = critical_domains + warning_domains
    if not degraded:
        return None
    target = degraded[0]
    parameters: Dict[str, Any] = {}
    if critical_domains:
        parameters["guard_action"] = _GUARD_ACTION_CRITICAL
        # A intenção é numérica e explícita: potência cheia.
        parameters["power_percent"] = 100.0
    else:
        parameters["guard_action"] = _GUARD_ACTION_WARNING
    metadata = {"affected_services": degraded}
    return ControlMessage(
        source=SERVICE_SOURCES,
        control_target=target,
        parameters=parameters,
        verdict="allowed",
        cycle=cycle,
        metadata=metadata,
    )


def energy_saver_message(
    energy_intent: Optional[Dict[str, Any]],
    decision: Optional[Dict[str, Any]] = None,
    *,
    cycle: Optional[int] = None,
) -> Optional[ControlMessage]:
    """Mensagem de controle do xApp de energia (fonte ``energy_saver``).

    ``None`` quando não há intenção real de redução de potência — sem
    intenção não há mensagem candidata e o CD Agent não tem nada novo a
    avaliar (as mensagens vigentes continuam no ledger).
    """
    action = energy_action_from_intent(energy_intent, decision)
    if not action:
        return None
    intent = energy_intent if isinstance(energy_intent, dict) else {}
    target = _normalized_upper(
        intent.get("TARGET_DOMAIN") or intent.get("target_domain")
    ).lower()
    parameters: Dict[str, Any] = {"energy_action": action}
    # Potência explícita pedida pela intent (quando declarada numericamente).
    for key in ("POWER_PERCENT", "power_percent"):
        value = _numeric(intent.get(key))
        if value is not None:
            parameters["power_percent"] = value
            break
    metadata = {
        "intent_source": str(
            intent.get("SOURCE") or intent.get("source") or ""
        ),
    }
    return ControlMessage(
        source=ENERGY_SOURCES,
        control_target=target or "shared_radio",
        parameters=parameters,
        verdict="allowed",
        cycle=cycle,
        metadata=metadata,
    )


def build_cycle_messages(
    critical: Iterable[str],
    warning: Iterable[str],
    energy_intent: Optional[Dict[str, Any]],
    decision: Optional[Dict[str, Any]] = None,
    *,
    cycle: Optional[int] = None,
) -> List[ControlMessage]:
    """Mensagens de controle de um ciclo, na ordem do fluxo do artigo.

    Só entram na lista mensagens que representam **intenções de controle
    reais** (Fig. 2 do artigo: todas as mensagens dos xApps são
    redirecionadas ao CM; sem intenção não há mensagem). Primeiro a
    mensagem do lado do serviço (``service_guard``), depois a candidata
    de energia (``energy_saver``) — como na Fig. 3 do artigo.
    """
    messages: List[ControlMessage] = []
    guard = service_guard_message(critical, warning, decision, cycle=cycle)
    if guard is not None:
        messages.append(guard)
    candidate = energy_saver_message(energy_intent, decision, cycle=cycle)
    if candidate is not None:
        messages.append(candidate)
    return messages
