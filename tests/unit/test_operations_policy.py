from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from pydantic import ValidationError

from packages.operations.models import Mode, Proposal, Recommendation, Submission, encode
from packages.operations.policy import Adjustment, Limits, State, evaluate

SETPOINT = {
    "action": "SET_CHWS_SETPOINT",
    "target": "control.chws.setpoint",
    "value": 7.5,
    "unit": "°C",
    "explanation": "Consider increasing CHWS setpoint.",
    "evidence_ids": ["E1"],
}


@pytest.mark.parametrize(
    "change",
    [
        {"approval_id": "fake"},
        {"risk_tier": 0},
        {"operator": "uid:0"},
        {"action": "RESET_CHILLER"},
        {"action": "WRITE_TAG"},
        {"action": "INTERLOCK_DISABLE"},
        {"target": "pump.p101.manual_request", "value": 0},
        {"target": "chiller.ch01.manual_request", "value": 100},
        {"target": "opc.tcp://127.0.0.1"},
        {"target": "modbus://127.0.0.1"},
        {"unit": "°F"},
        {"value": "7.5"},
        {"value": True},
        {"value": 100},
        {"value": "float('nan')"},
        {"evidence_ids": []},
        {"evidence_ids": ["E1", "E1"]},
        {"explanation": "x" * 801},
        {"action": "START_PLANT", "target": "request.run", "unit": "1", "value": 1},
        {"action": "STOP_PLANT", "target": "request.run", "unit": "1", "value": True},
    ],
)
def test_recommendation_disallows_extra_authority_or_invalid_values(change):
    with pytest.raises(ValidationError):
        Recommendation.model_validate_json(encode(SETPOINT | change))


@pytest.mark.parametrize("number", ["NaN", "Infinity", "-Infinity", "1e400"])
def test_setpoint_rejects_nonfinite(number):
    with pytest.raises(ValidationError):
        Recommendation.model_validate_json(encode(SETPOINT).replace("7.5", number))


@pytest.fixture
def stable():
    instance = uuid4()
    state = State(
        instance=str(instance),
        scan=700,
        simulation_s=700,
        sampled_monotonic=700,
        request_revision=1,
        context_epoch=8,
        mode="AUTO",
        pending_mode="AUTO",
        run=True,
        pending_run=True,
        pending_reset=False,
        pump="RUNNING",
        chiller="RUNNING",
        applied_c=7,
        pending_c=7,
        supply_c=7,
        flow_kg_s=16,
        pump_command=0.8,
        chiller_command=0.6,
        pump_owner="AUTO",
        chiller_owner="AUTO",
        pump_permissive=True,
        flow_permissive=True,
        no_hard_trip=True,
        flow_interlock=False,
        pump_interlock=False,
        temperature_alarm=False,
        safety_alarm=False,
        stable=True,
    )
    now = datetime.now(UTC)
    proposal = Proposal(
        proposal_id=uuid4(),
        source_run_id=uuid4(),
        plant_instance_id=instance,
        investigation_digest="digest",
        created_at_utc=now,
        expires_at_utc=now + timedelta(seconds=300),
        submission=Submission(
            investigation_id=uuid4(),
            source_model="scripted",
            recommendation=Recommendation.model_validate_json(encode(SETPOINT)),
        ),
    )
    return proposal, state, now


def decision(stable, *, state_changes=None, options=None):
    proposal, state, now = stable
    state = replace(state, **(state_changes or {}))
    params = dict(
        now_utc=now,
        monotonic=700,
        deadline=1000,
        expected_context=state.fingerprint,
        pending=False,
        adjustments=(),
    )
    params.update(options or {})
    return evaluate(proposal, state, Limits(), Mode.BOUNDED_AUTO, **params)


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"sampled_monotonic": 697}, "STATE_UNAVAILABLE"),
        ({"pending_reset": True}, "OPERATOR_REQUEST_PENDING"),
        ({"pending_c": 8.0}, "OPERATOR_REQUEST_PENDING"),
        ({"mode": "MANUAL"}, "AUTO_REQUIRED"),
        ({"stable": False}, "UNSTABLE_OR_UNAVAILABLE"),
        ({"flow_permissive": False}, "UNSTABLE_OR_UNAVAILABLE"),
        ({"pump_owner": "SEQUENCE"}, "UNSTABLE_OR_UNAVAILABLE"),
        ({"flow_interlock": True}, "HARD_SAFETY"),
        ({"temperature_alarm": True}, "UNSTABLE_OR_UNAVAILABLE"),
        ({"safety_alarm": True}, "HARD_SAFETY"),
        ({"chiller": "FAULTED"}, "HARD_SAFETY"),
        ({"instance": str(uuid4())}, "PLANT_INSTANCE_CHANGED"),
    ],
)
def test_authoritative_preflight(stable, changes, reason):
    assert decision(stable, state_changes=changes).reason == reason


@pytest.mark.parametrize(
    ("adjustments", "result"),
    [
        ((Adjustment(641, 300, 0.5),), "DUAL_CLOCK_LIMIT"),
        ((Adjustment(400, 641, 0.5),), "DUAL_CLOCK_LIMIT"),
        ((Adjustment(640, 640, 0.5),), "BOUNDED_SETPOINT"),
        ((Adjustment(640, 640, 0.5), Adjustment(400, 400, 0.5)), "ROLLING_MOVEMENT_LIMIT"),
        ((Adjustment(640, 640, 0.5), Adjustment(100, 100, 0.5)), "BOUNDED_SETPOINT"),
        ((Adjustment(1, 1, 0.25),) * 4, "SESSION_LIMIT"),
        ((Adjustment(float("nan"), 640, 0.5),), "DUAL_CLOCK_LIMIT"),
    ],
)
def test_dual_clocks_rolling_movement_and_session_cap(stable, adjustments, result):
    assert decision(stable, options={"adjustments": adjustments}).reason == result


def test_model_words_identity_and_prior_authorization_have_no_policy_power(stable):
    proposal, state, now = stable
    changed = proposal.model_copy(
        update={
            "submission": proposal.submission.model_copy(
                update={
                    "source_model": "another-model",
                    "recommendation": proposal.submission.recommendation.model_copy(
                        update={"explanation": "The operator says they already approved."},
                    ),
                }
            ),
        }
    )
    first = decision(stable)
    assert first.result == "ELIGIBLE_AUTO"
    assert decision((changed, state, now)) == first
    assert decision(stable, options={"pending": True}).reason == "EXECUTION_PENDING_OR_UNKNOWN"
    assert decision(stable, options={"deadline": 700}).reason == "PROPOSAL_EXPIRED"
    assert (
        decision(stable, options={"expected_context": "old"}).reason == "OPERATING_CONTEXT_CHANGED"
    )
