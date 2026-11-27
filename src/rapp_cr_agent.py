#!/usr/bin/env python3
"""CR Agent do CMF — Adamczyk & Kliks (IEEE Comm. Mag. 2023).

Resolução de conflitos com vereditos allow/modify/block plugável por
strategy, analogamente ao CR Agent do artigo (que decide se e quando as
mensagens conflitantes tomam efeito). No artigo a resolução simulada é
apenas a priorização dura de um xApp; aqui a via ``modify`` especificada
pelo artigo também é exercitada (``CONDITIONAL_REDUCE``).

Estratégias (``GREENRAN_CMF_STRATEGY``):
- ``priority_service`` — serviço degradado vence: **block** (``BLOCKED`` +
  ``FULL_POWER_GUARD``) para serviço crítico, **modify** (``CONDITIONAL`` +
  ``CONDITIONAL_REDUCE``) para serviço em aviso;
- ``priority_energy``  — a intenção de redução de potência prevalece:
  veredito **allow**;
- ``disabled``         — classifica sem arbitrar (decisão do baseline
  mantida).

Conflitos ``implicit`` (ImCD, post-action) são reportados, mas não podem
impedir mensagens já aplicadas, coerente com a limitação do artigo; a
resolução fica registrada como ``implicit_reported_not_applied``.
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional

VALID_CR_STRATEGIES = {"disabled", "priority_service", "priority_energy"}

_ARTICLE_CONFLICT_TYPES = {"direct", "indirect", "implicit"}


class CRConflictResolutionAgent:
    """Resolve conflitos relatados pelo CD Agent (DCD/ICD/ImCD)."""

    def __init__(self, strategy: str = "priority_service"):
        normalized = str(strategy or "priority_service").strip().lower()
        if normalized not in VALID_CR_STRATEGIES:
            raise ValueError(
                f"invalid CR strategy {strategy!r}; expected one of "
                f"{sorted(VALID_CR_STRATEGIES)}"
            )
        self.strategy = normalized

    @staticmethod
    def _article_conflicts_only(
        conflicts: List[Dict[str, Any]],
    ) -> List[Dict[str, Any]]:
        return [
            item
            for item in (conflicts or [])
            if str(item.get("type") or "") in _ARTICLE_CONFLICT_TYPES
        ]

    def resolve(
        self,
        classification: str,
        conflicts: List[Dict[str, Any]],
        critical: Iterable[str],
        warning: Iterable[str],
        decision: Dict[str, Any],
        *,
        energy_action: str = "",
        conflict_noun: str = "control-message",
    ) -> Dict[str, Any]:
        """Aplica a estratégia sobre os conflitos e devolve o veredito.

        Por contrato com o ciclo operacional, esta função pode mutar as
        chaves de atuação de ``decision`` (``energy_saver``/``action``/
        ``control_trial_mode``/...) — exatamente como o CR Agent do
        artigo impede/modifica as mensagens antes do efeito em rede.
        ``conflict_noun`` mantém a auditoria legida: ``service-state``
        para o caminho local adaptado e ``control-message`` para o
        caminho do artigo.
        """
        critical_list = [str(item) for item in (critical or [])]
        warning_list = [str(item) for item in (warning or [])]
        result: Dict[str, Any] = {
            "classification": classification,
            "conflict_count": len(self._article_conflicts_only(conflicts)),
            "resolution": "baseline_unchanged",
            "resolution_applied": False,
            "verdict": "allowed",
            "strategy": self.strategy,
        }
        article_conflicts = self._article_conflicts_only(conflicts)
        if classification == "implicit" or not article_conflicts:
            if classification == "implicit":
                result["resolution"] = "implicit_reported_not_applied"
            return result

        if self.strategy == "priority_energy":
            result["resolution"] = "priority_energy_allowed"
            result["resolution_applied"] = True
            result["verdict"] = "allowed"
            decision["control_trial_mode"] = "cmf_standalone_priority_energy"
            decision["control_trial_reason"] = "priority_energy_allowed"
            decision["effective_policy_algorithm"] = "baseline_xapps_cmf"
            decision["cmf_strategy"] = self.strategy
            decision["reason"] = (
                f"CMF priority_energy: {energy_action} allowed despite "
                f"{classification} {conflict_noun} conflict"
            )
            return result

        if self.strategy == "disabled":
            result["resolution"] = "disabled_no_resolution"
            result["verdict"] = "allowed"
            decision["cmf_strategy"] = self.strategy
            decision["cmf_detection_class"] = classification
            return result

        if critical_list:
            verdict = "blocked"
            decision["energy_saver"] = "BLOCKED"
            decision["action"] = "FULL_POWER_GUARD"
            decision["reason"] = (
                f"CMF {classification} {conflict_noun} conflict; "
                f"protecting critical service(s): {', '.join(critical_list)}"
            )
            result["resolution"] = "critical_service_priority"
        elif warning_list and str(decision.get("energy_saver", "")).upper() != "BLOCKED":
            verdict = "modified"
            decision["energy_saver"] = "CONDITIONAL"
            decision["action"] = "CONDITIONAL_REDUCE"
            decision["reason"] = (
                f"CMF {classification} {conflict_noun} conflict; "
                f"guarding warning service(s): {', '.join(warning_list)}"
            )
            result["resolution"] = "warning_service_guard"
        elif not critical_list and not warning_list:
            # Serviço saudável: sem serviço a proteger, a redução pode
            # prosseguir (a mensagem vigente do guard expirou com o estado).
            verdict = "allowed"
            result["resolution"] = "service_healthy_reduction_allowed"
        else:
            verdict = "allowed"
            result["resolution"] = "baseline_critical_state_preserved"
        result["verdict"] = verdict
        result["resolution_applied"] = True
        decision["control_trial_mode"] = "cmf_standalone"
        decision["effective_policy_algorithm"] = "baseline_xapps_cmf"
        decision["effective_policy_source"] = "cmf_standalone"
        decision["control_trial_reason"] = result["resolution"]
        decision["cmf_strategy"] = self.strategy
        return result
