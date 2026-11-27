import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from cmf_control_message import (
    ControlMessage,
    build_cycle_messages,
    energy_saver_message,
    service_guard_message,
)
from rapp_conflict_manager import RAppConflictManager
from rapp_cmf_cd_agent import CMFCDAgent
from rapp_cr_agent import CRConflictResolutionAgent


def _standalone_manager(tmp_path, strategy="priority_service", mode="standalone"):
    cd_agent = CMFCDAgent(ledger_db_path=tmp_path / f"{mode}-{strategy}.db")
    return RAppConflictManager(mode, strategy=strategy, cd_agent=cd_agent)


def _energy_intent(domain="camera"):
    return {"ACTION": "POWER_DOWN", "TARGET_DOMAIN": domain, "SOURCE": "feeder"}


def test_energy_message_requires_a_reduction_action():
    # Sem ação nenhuma ou ação de observação não há mensagem candidata:
    # no artigo só há mensagem de controle quando há intenção real.
    assert energy_saver_message({}) is None
    assert energy_saver_message({"ACTION": "MONITOR"}) is None
    # Qualquer ação declarada é mensagem de controle rastreável (artigo:
    # TODAS as mensagens de controle são avaliadas pelo CD Agent) — mas só
    # ações de redução acionam a classificação local legada.
    message = energy_saver_message(_energy_intent())
    assert message.source == "energy_saver"
    assert message.control_target == "camera"
    assert message.comparison_parameters() == {"energy_action": "POWER_DOWN"}


def test_service_guard_message_requests_full_power_for_critical_service():
    message = service_guard_message(["camera"], [], {"live_power_percent": 100.0})
    assert message.source == "service_guard"
    assert message.control_target == "camera"
    assert message.comparison_parameters()["guard_action"] == "FULL_POWER_GUARD"
    assert message.comparison_parameters()["power_percent"] == 100.0


def test_build_cycle_messages_returns_guard_then_candidate():
    messages = build_cycle_messages(
        ["camera"], [], _energy_intent(), {"live_power_percent": 80.0}, cycle=7
    )
    assert [item.source for item in messages] == ["service_guard", "energy_saver"]
    assert messages[0].cycle == 7


def test_healthy_service_emits_no_control_message():
    # Fig. 2/3 do artigo: mensagem de controle existe apenas quando o xApp
    # tem uma intenção real; serviço saudável não gera mensagem.
    assert service_guard_message([], [], {}) is None
    assert build_cycle_messages([], [], None, {}, cycle=1) == []
    # E o ciclo com apenas um dos lados também é válido (uma só mensagem).
    only_guard = build_cycle_messages(["camera"], [], None, {}, cycle=2)
    assert [item.source for item in only_guard] == ["service_guard"]
    assert only_guard[0].comparison_parameters() == {
        "guard_action": "FULL_POWER_GUARD",
        "power_percent": 100.0,
    }


def test_article_path_detects_direct_conflict_in_standalone(tmp_path):
    manager = _standalone_manager(tmp_path)
    decision = {"energy_saver": "ALLOWED", "action": "POWER_DOWN", "live_power_percent": 100.0}
    # Direct (artigo): mesmo control target + PARÂMETRO COMPARTILHADO com
    # valor divergente — a intent declara POWER_PERCENT numericamente.
    energy_intent = dict(_energy_intent("camera"), POWER_PERCENT=70)

    result = manager.process_control_messages(
        decision,
        slicer_intent={"STATE": "CRITICAL", "TARGET_DOMAIN": "camera"},
        energy_intent=energy_intent,
        cycle=3,
    )

    assert result["classification_article"] == "direct"
    assert result["classification_source"] == "article_dcd"
    assert result["article_conflicts"][0]["origin"] == "dcd"
    assert result["article_conflicts"][0]["parameter"] == "power_percent"
    assert result["resolution"] == "critical_service_priority"
    assert result["verdict"] == "blocked"
    assert result["resolution_applied"] is True
    assert decision["energy_saver"] == "BLOCKED"
    assert decision["action"] == "FULL_POWER_GUARD"
    # Mensagens do ciclo foram observadas no ledger (espírito do SDL).
    manager.cd_agent.conn.execute("SELECT COUNT(*) FROM cmf_control_ledger")
    assert manager.cd_agent.conn.execute(
        "SELECT COUNT(*) FROM cmf_control_ledger"
    ).fetchone()[0] == 2
    manager.cd_agent.close()


def test_article_path_detects_indirect_conflict_across_domains(tmp_path):
    manager = _standalone_manager(tmp_path)
    decision = {"energy_saver": "ALLOWED", "action": "POWER_DOWN"}

    result = manager.process_control_messages(
        decision,
        slicer_intent=None,
        vehicle_intent={"XAPP": "vehicle_control", "STATE": "WARNING"},
        energy_intent=_energy_intent("camera"),
        cycle=4,
    )

    # Sem degradação de potência explícita, os pares de energia/câmera usam o
    # mesmo Parameter Group (affect_power/radio_capacity): ICD.
    assert result["classification_article"] == "indirect"
    assert result["classification_source"] == "article_icd"
    assert result["conflicts"][0]["origin"] == "icd"
    assert result["resolution"] == "warning_service_guard"
    assert decision["energy_saver"] == "CONDITIONAL"
    manager.cd_agent.close()


def test_shadow_mode_classifies_but_never_mutates_decision(tmp_path):
    manager = _standalone_manager(tmp_path, mode="shadow")
    decision = {"energy_saver": "ALLOWED", "action": "POWER_DOWN", "live_power_percent": 100.0}
    energy_intent = dict(_energy_intent("camera"), POWER_PERCENT=70)

    result = manager.process_control_messages(
        decision,
        slicer_intent={"STATE": "CRITICAL", "TARGET_DOMAIN": "camera"},
        energy_intent=energy_intent,
        cycle=5,
    )

    assert result["classification"] == "direct"
    assert result["resolution"] == "shadow_observed"
    assert result["resolution_applied"] is False
    assert decision == {"energy_saver": "ALLOWED", "action": "POWER_DOWN", "live_power_percent": 100.0}
    manager.cd_agent.close()


def test_factory_reads_greenran_cmf_mode_env(tmp_path, monkeypatch):
    monkeypatch.setenv("GREENRAN_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("GREENRAN_CMF_LEDGER_DB", str(tmp_path / "factory.db"))
    monkeypatch.setenv("GREENRAN_CMF_MODE", "standalone")
    monkeypatch.setenv("GREENRAN_CMF_STRATEGY", "priority_energy")
    manager = RAppConflictManager.from_environment()
    assert manager.mode == "standalone"
    assert manager.strategy == "priority_energy"

    decision = {"energy_saver": "ALLOWED", "action": "POWER_DOWN"}
    result = manager.process_control_messages(
        decision,
        slicer_intent={"STATE": "CRITICAL", "TARGET_DOMAIN": "camera"},
        energy_intent=_energy_intent("camera"),
        cycle=6,
    )
    assert result["resolution"] == "priority_energy_allowed"
    assert result["verdict"] == "allowed"
    assert decision["control_trial_mode"] == "cmf_standalone_priority_energy"
    manager.cd_agent.close()


def test_factory_defaults_to_disabled_without_env(tmp_path, monkeypatch):
    for env in (
        "GREENRAN_CMF_MODE",
        "GREENRAN_CMF_STRATEGY",
        "GREENRAN_ORCHESTRATOR_INTERVAL",
    ):
        monkeypatch.delenv(env, raising=False)
    manager = RAppConflictManager.from_environment()
    assert manager.mode == "disabled"
    assert manager.cd_agent is None


def test_imcd_degradation_reports_implicit_without_decision_mutation(tmp_path):
    manager = _standalone_manager(tmp_path)
    for _ in range(6):
        manager.cd_agent.note_network_observation(
            "camera",
            {"throughput_mbps": 50.0, "latency_ms": 10.0},
        )
    manager.cd_agent.observe_control_message(
        source="energy_saver",
        control_target="camera",
        parameters={"energy_action": "POWER_DOWN"},
        verdict="allowed",
        cycle=1,
    )
    for _ in range(3):
        manager.cd_agent.note_network_observation(
            "camera",
            {"throughput_mbps": 5.0, "latency_ms": 900.0},
        )
    decision = {
        "energy_saver": "ALLOWED",
        "action": "CONDITIONAL_REDUCE",
        "live_power_percent": 100.0,
    }
    # A candidata compartilha power_percent com a mensagem vigente, então
    # DCD (targets diferentes) e ICD (entrada descartada por parâmetro
    # compartilhado) ficam silentes — resta só o relato implícito do ImCD.
    energy_intent = dict(_energy_intent("camera"), POWER_PERCENT=70)
    result = manager.process_control_messages(
        decision,
        energy_intent=energy_intent,
        cycle=9,
    )
    assert result["classification_article"] == "implicit"
    assert result["implicit_conflicts"][0]["origin"] == "imcd"
    assert result["resolution"] == "implicit_reported_not_applied"
    assert result["resolution_applied"] is False
    manager.cd_agent.close()


def test_legacy_method_contract_is_preserved(tmp_path):
    manager = _standalone_manager(tmp_path)
    # Direct (local): alvo da intent coincide com o serviço crítico.
    decision = {"energy_saver": "ALLOWED", "action": "POWER_DOWN"}
    result = manager.resolve_baseline_intents(
        {"STATE": "CRITICAL"},
        _energy_intent("camera"),
        None,
        decision,
    )
    assert result["classification"] == "direct"
    assert result["classification_source"] == "legacy_local_rule"
    assert result["controller"] == "baseline_service_states"
    assert decision["energy_saver"] == "BLOCKED"

    # Indirect (local): serviço crítico em domínio DIFERENTE do alvo.
    decision2 = {"energy_saver": "ALLOWED", "action": "POWER_DOWN"}
    result2 = manager.resolve_baseline_intents(
        {"STATE": "CRITICAL"},
        _energy_intent("sensor"),
        None,
        decision2,
    )
    assert result2["classification"] == "indirect"
    assert decision2["energy_saver"] == "BLOCKED"
    manager.cd_agent.close()


def test_cr_agent_strategy_matrix_on_article_conflicts():
    contexts = {
        "priority_service": (
            "critical_service_priority",
            "direct",
            "blocked",
        ),
        "priority_energy": (
            "priority_energy_allowed",
            "direct",
            "allowed",
        ),
        "disabled": (
            "disabled_no_resolution",
            "direct",
            "allowed",
        ),
    }
    conflicts = [{"type": "direct", "origin": "dcd"}]
    for strategy, (resolution, classification, verdict) in contexts.items():
        agent = CRConflictResolutionAgent(strategy)
        decision = {
            "energy_saver": "CONDITIONAL",
            "app2_metrics": {"available": True},
            "priority_violation": "APP2_MTC_CRITICAL",
        }
        result = agent.resolve(
            classification,
            conflicts,
            ["sensor"],
            [],
            decision,
            conflict_noun="control-message",
        )
        assert result["resolution"] == resolution
        assert result["verdict"] == verdict


def test_invalid_cr_strategy_is_rejected():
    with pytest.raises(ValueError, match="invalid CR strategy"):
        CRConflictResolutionAgent("automatic")


def test_datalake_adds_cmf_columns_only_when_cmf_fields_present(tmp_path):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
    from rapp_data_lake import DataLake

    # Decisão SEM campos CMF: colunas não materializam (contrato histórico).
    plain = DataLake(str(tmp_path / "plain.db"))
    plain.record_decision({"timestamp": 1, "energy_saver": "ALLOWED"})
    plain_columns = {
        row[1]
        for row in plain.conn.execute("PRAGMA table_info(decisions_history)")
    }
    assert "rapp_cmf_result_json" not in plain_columns
    plain.close()

    # Decisão COM campos CMF: colunas migram on-demand e persistem o JSON.
    cmf = DataLake(str(tmp_path / "cmf.db"))
    result = {
        "schema": "greenran.cmf.process.v1",
        "classification": "direct",
        "classification_source": "article_dcd",
        "resolution": "critical_service_priority",
        "resolution_applied": True,
        "verdict": "blocked",
    }
    cmf.record_decision({
        "timestamp": 2,
        "energy_saver": "BLOCKED",
        "rapp_cmf_result_json": result,
        "cmf_mode": "standalone",
        "cmf_strategy": "priority_service",
        "cmf_classification": "direct",
        "cmf_classification_source": "article_dcd",
        "cmf_verdict": "blocked",
    })
    row = cmf.conn.execute(
        "SELECT rapp_cmf_result_json, cmf_mode, cmf_verdict "
        "FROM decisions_history ORDER BY id DESC LIMIT 1"
    ).fetchone()
    assert json.loads(row[0])["classification"] == "direct"
    assert row[1] == "standalone"
    assert row[2] == "blocked"
    cmf.close()


def test_parameter_group_definitions_store_persisted(tmp_path):
    # Fig. 2: loja "Parameter Group definitions" no Database do RIC.
    manager = _standalone_manager(tmp_path)
    rows = manager.cd_agent.conn.execute(
        "SELECT name, parameters_json FROM cmf_parameter_groups ORDER BY name"
    ).fetchall()
    definitions = {name: json.loads(params) for name, params in rows}
    assert "affect_power" in definitions
    assert "power_percent" in definitions["affect_power"]
    manager.cd_agent.close()


def test_service_guard_conflicts_with_energy_reduction_in_effect(tmp_path):
    # Cenário canônico do artigo (MRO vs. xApp de energia): a redução de
    # energia foi permitida e segue em efeito; o serviço degrada e o
    # service_guard pede potência cheia → conflito DCD (power_percent).
    manager = _standalone_manager(tmp_path)

    first = manager.process_control_messages(
        {"energy_saver": "ALLOWED", "action": "POWER_DOWN"},
        energy_intent=dict(_energy_intent("camera"), POWER_PERCENT=70),
        cycle=1,
    )
    assert first["classification"] == "none"  # sem serviço degradado, sem guard

    second = manager.process_control_messages(
        {"energy_saver": "ALLOWED", "action": "POWER_DOWN"},
        slicer_intent={"STATE": "CRITICAL", "TARGET_DOMAIN": "camera"},
        cycle=2,
    )
    assert second["classification_article"] == "direct"
    assert second["classification_source"] == "article_dcd"
    # O CR Agent decide sobre as mensagens que chegam: com serviço crítico
    # a estratégia priority_service faz o guard prevalecer (allowed) e o
    # controle efetivo vira FULL_POWER_GUARD (redução neutralizada).
    assert second["verdict"] == "blocked"
    assert second["resolution"] == "critical_service_priority"
    assert second["resolution_applied"] is True
    assert second["message_verdicts"] == {"service_guard": "allowed"}
    # Veredito registrado na mensagem do ciclo (DCD5); a mensagem anterior
    # permanece com o veredito que teve quando aprovada (histórico).
    rows = manager.cd_agent.conn.execute(
        "SELECT source, verdict FROM cmf_control_ledger ORDER BY id"
    ).fetchall()
    assert rows == [
        ("energy_saver", "allowed"),
        ("service_guard", "allowed"),
    ]
    manager.cd_agent.close()


def test_feeder_intent_format_produces_article_conflicts(tmp_path):
    # Formato EXATO escrito pelo cmf_conflict_intent_feeder.py: a candidata
    # de energia chega sem POWER_PERCENT numérico, então o conflito sai via
    # ICD (Parameter Groups), e o guard prevalece com serviço crítico.
    feeder_source = "controlled_conflict_test_fixture"
    manager = _standalone_manager(tmp_path)
    decision = {"energy_saver": "ALLOWED", "action": "POWER_DOWN"}
    result = manager.process_control_messages(
        decision,
        slicer_intent={
            "STATE": "CRITICAL",
            "TARGET_DOMAIN": "camera",
            "SOURCE": feeder_source,
        },
        energy_intent={
            "ACTION": "POWER_DOWN",
            "TARGET_DOMAIN": "camera",
            "SOURCE": feeder_source,
        },
        cycle=1,
    )
    assert result["classification_article"] == "indirect"
    assert result["classification_source"] == "article_icd"
    # CR por mensagem: guard vence (allowed), redução é vetada (blocked).
    assert result["message_verdicts"] == {
        "service_guard": "allowed",
        "energy_saver": "blocked",
    }
    assert result["verdict"] == "blocked"
    assert decision["action"] == "FULL_POWER_GUARD"
    # Ledger registra as duas mensagens com seus vereditos (DCD5/ICD3).
    rows = manager.cd_agent.conn.execute(
        "SELECT source, verdict FROM cmf_control_ledger ORDER BY id"
    ).fetchall()
    assert rows == [("service_guard", "allowed"), ("energy_saver", "blocked")]
    manager.cd_agent.close()


def test_control_message_serialization_round_trip():
    message = ControlMessage(
        source="service_guard",
        control_target="camera",
        parameters={"power_percent": 90.0, "_note": "metadata"},
        cycle=11,
    )
    payload = message.to_payload()
    assert payload["schema"] == "greenran.cmf.control_message.v2"
    assert message.comparison_parameters() == {"power_percent": 90.0}
    dumped = json.dumps(payload, ensure_ascii=False)
    assert json.loads(dumped)["control_target"] == "camera"
