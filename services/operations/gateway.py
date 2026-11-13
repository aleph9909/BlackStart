"""The simulation owner's delegated supervisory request authority."""

import json
import os
import sqlite3
import time
from collections.abc import Callable
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from packages.operations.models import (
    OPEN,
    PENDING,
    Action,
    Mode,
    Proposal,
    Status,
    Submission,
    digest,
    encode,
)
from packages.operations.policy import Adjustment, Decision, Limits, State, evaluate
from packages.protocols.runtime import RequestConflict
from services.operations.ledger import Ledger
from services.operations.proposals import Investigation
from services.operations.state import ScanObserver, reference
from services.operations.verification import Verification
from services.simulator.controlled import ControlledSample
from services.simulator.scan import ControlledScan


class Gateway:
    """Calls are synchronous and serialized by the simulation owner's event loop."""

    def __init__(
        self,
        simulation: ControlledScan,
        ledger: Ledger,
        source_run_id: UUID | None,
        *,
        limits: Limits | None = None,
        monotonic: Callable[[], float] = time.monotonic,
        utc: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        if simulation.config.dt_s != 1:
            raise ValueError("operations requires the one-second local simulation")
        limits = limits or Limits()
        self.ledger, self.limits = ledger, limits
        self.instance, self.source_run_id = uuid4(), source_run_id
        self.observer = ScanObserver(simulation, self.instance, limits)
        self.monotonic, self.utc = monotonic, utc
        self.verification: Verification | None = None
        self.failed = False
        with ledger.transaction():
            mode, epoch = ledger.mode()
            ledger.db.execute(
                "UPDATE settings SET mode = ?, epoch = ?", (Mode.PROPOSAL_ONLY, epoch + 1)
            )
            ledger.event(
                None,
                "OWNER_STARTED",
                {
                    "instance": str(self.instance),
                    "previous_mode": mode,
                    "policy": limits.digest,
                    "limits": asdict(limits),
                    "source_run_id": str(source_run_id) if source_run_id else None,
                    "actions": [action.value for action in Action],
                    "deployment": "SIMULATED_LOCAL",
                },
                utc(),
            )
            for row in list(ledger.db.execute("SELECT id, status FROM actions")):
                if row["status"] in PENDING:
                    ledger.transition(
                        row["id"], Status.UNKNOWN, {"reason": "OWNER_RESTARTED"}, utc()
                    )
                elif row["status"] in OPEN:
                    ledger.transition(
                        row["id"], Status.EXPIRED, {"reason": "OWNER_RESTARTED"}, utc()
                    )

    @property
    def operator(self) -> str:
        return f"uid:{os.geteuid()}"

    def bind_source(self, source: UUID) -> None:
        if self.source_run_id == source:
            return
        with self.ledger.transaction():
            self.ledger.event(
                None,
                "SOURCE_BOUND",
                {
                    "operator": self.operator,
                    "source_run_id": str(source),
                    "instance": str(self.instance),
                },
                self.utc(),
            )
            for row in self.ledger.db.execute(
                "SELECT id FROM actions WHERE status IN (?, ?, ?)", OPEN
            ).fetchall():
                self.ledger.transition(
                    row["id"], Status.EXPIRED, {"reason": "ACQUISITION_RUN_CHANGED"}, self.utc()
                )
        self.source_run_id = source

    def set_mode(self, mode: Mode) -> None:
        with self.ledger.transaction():
            current, epoch = self.ledger.mode()
            if mode == current:
                return
            self.ledger.db.execute("UPDATE settings SET mode = ?, epoch = ?", (mode, epoch + 1))
            self.ledger.event(
                None,
                "MODE_CHANGED",
                {
                    "operator": self.operator,
                    "mode": mode,
                    "epoch": epoch + 1,
                },
                self.utc(),
            )
            for row in self.ledger.db.execute(
                "SELECT id FROM actions WHERE status IN (?, ?)",
                (Status.AWAITING_APPROVAL, Status.APPROVED),
            ).fetchall():
                self.ledger.transition(
                    row["id"], Status.EXPIRED, {"reason": "POLICY_MODE_CHANGED"}, self.utc()
                )
            # Unassessed proposals survive enablement. Any evaluated approval is invalidated.
            if mode is Mode.DISABLED:
                for row in self.ledger.db.execute(
                    "SELECT id FROM actions WHERE status = ?", (Status.PROPOSED,)
                ).fetchall():
                    self.ledger.transition(
                        row["id"], Status.EXPIRED, {"reason": "OPERATIONS_DISABLED"}, self.utc()
                    )
            else:
                self.ledger.db.execute(
                    "UPDATE actions SET epoch = ? WHERE status = ?", (epoch + 1, Status.PROPOSED)
                )

    def register(self, submission: Submission, investigation: Investigation) -> Proposal:
        run = investigation.validate(submission)
        state = self.observer.current()
        now, monotonic = self.utc(), self.monotonic()
        if self.source_run_id is None or run != self.source_run_id:
            raise ValueError("evidence is from an unbound or prior acquisition run")
        if (
            state is None
            or not 0 <= monotonic - state.sampled_monotonic <= self.limits.max_sample_age_s
        ):
            raise ValueError("authoritative state is unavailable")
        proposal = Proposal(
            proposal_id=uuid4(),
            submission=submission,
            investigation_digest=investigation.artifact_digest,
            source_run_id=run,
            plant_instance_id=self.instance,
            created_at_utc=now,
            expires_at_utc=now + timedelta(seconds=self.limits.proposal_wall_s),
        )
        rec = submission.recommendation
        intent = digest((str(submission.investigation_id), rec.action, rec.target, rec.value))
        with self.ledger.transaction():
            mode, epoch = self.ledger.mode()
            if mode is Mode.DISABLED:
                raise ValueError("operations disabled")
            prior = self.ledger.db.execute(
                "SELECT proposal FROM actions WHERE intent = ?", (intent,)
            ).fetchone()
            if prior is not None:
                return Proposal.model_validate_json(prior["proposal"])
            self.ledger.db.execute(
                "INSERT INTO actions VALUES(?,?,?,?,?,?,?,?)",
                (
                    str(proposal.proposal_id),
                    Status.PROPOSED,
                    proposal.model_dump_json(),
                    state.fingerprint,
                    self.limits.digest,
                    epoch,
                    monotonic + self.limits.proposal_wall_s,
                    intent,
                ),
            )
            self.ledger.event(
                str(proposal.proposal_id),
                "PROPOSED",
                {
                    "proposal": proposal.model_dump(mode="json"),
                    "state": reference(state),
                    "policy": self.limits.digest,
                    "declared_source": run.hex,
                },
                now,
            )
        return proposal

    def _decision(
        self,
        row: sqlite3.Row,
        proposal: Proposal,
        state: State | None,
        now: datetime,
        monotonic: float,
    ) -> tuple[Decision, str]:
        mode, epoch = self.ledger.mode()
        pending = (
            self.ledger.db.execute(
                """SELECT 1 FROM attempts JOIN actions ON attempts.action_id = actions.id
               WHERE status IN (?, ?) OR (status = ? AND reconciled = 0) LIMIT 1""",
                (*PENDING, Status.UNKNOWN),
            ).fetchone()
            is not None
        )
        adjustments = tuple(
            Adjustment(entry["monotonic"], entry["scan"], entry["magnitude"])
            for entry in self.ledger.db.execute(
                "SELECT * FROM attempts WHERE instance = ? AND magnitude IS NOT NULL",
                (str(self.instance),),
            )
        )
        decision = evaluate(
            proposal,
            state,
            self.limits,
            mode,
            now_utc=now,
            monotonic=monotonic,
            deadline=row["deadline"],
            expected_context=row["context"],
            pending=pending,
            adjustments=adjustments,
        )
        if row["policy"] != self.limits.digest or row["epoch"] != epoch:
            decision = Decision("DENIED", decision.tier, "POLICY_CHANGED")
        if self.source_run_id is None or proposal.source_run_id != self.source_run_id:
            decision = Decision("DENIED", decision.tier, "ACQUISITION_RUN_CHANGED")
        if self.failed:
            decision = Decision("DENIED", decision.tier, "GATEWAY_FAILED")
        decision_id = self.ledger.event(
            row["id"],
            "POLICY_DECISION",
            {
                **asdict(decision),
                "policy_version": self.limits.version,
                "policy_digest": self.limits.digest,
                "policy_epoch": epoch,
                "mode": mode,
                "state": reference(state),
            },
            now,
        )
        return decision, decision_id

    def _reject(self, identity: str, decision: Decision, now: datetime) -> Status:
        status = (
            Status.EXPIRED
            if decision.reason in ("PROPOSAL_EXPIRED", "POLICY_CHANGED")
            else (Status.DENIED)
        )
        self.ledger.transition(identity, status, {"reason": decision.reason}, now)
        return status

    def approve(self, identity: str, expected_digest: str) -> Status:
        now, monotonic = self.utc(), self.monotonic()
        state = self.observer.current()
        with self.ledger.transaction():
            row = self.ledger.action(identity)
            if row["status"] not in (Status.PROPOSED, Status.AWAITING_APPROVAL):
                raise ValueError("proposal is not available for approval")
            proposal = Proposal.model_validate_json(row["proposal"])
            if expected_digest != proposal.digest:
                raise ValueError("approval digest does not match the displayed proposal")
            decision, decision_id = self._decision(row, proposal, state, now, monotonic)
            if decision.result == "DENIED":
                return self._reject(identity, decision, now)
            if decision.result != "REQUIRES_APPROVAL" or state is None:
                raise ValueError("this action does not accept operator approval")
            _, epoch = self.ledger.mode()
            rec = proposal.submission.recommendation
            validity = min(row["deadline"] - monotonic, self.limits.approval_wall_s)
            record = {
                "approval_id": str(uuid4()),
                "proposal_id": identity,
                "proposal_digest": proposal.digest,
                "policy_version": self.limits.version,
                "policy_digest": self.limits.digest,
                "policy_epoch": epoch,
                "plant_instance_id": str(self.instance),
                "state": reference(state),
                "context": state.fingerprint,
                "action": rec.action,
                "target": rec.target,
                "exact_value": rec.value,
                "approver_id": self.operator,
                "approved_at_utc": now.isoformat(),
                "expires_at_utc": (now + timedelta(seconds=validity)).isoformat(),
                "decision_id": decision_id,
            }
            self.ledger.db.execute(
                "INSERT INTO approvals VALUES(?,?,?,NULL)",
                (identity, encode(record), monotonic + validity),
            )
            self.ledger.transition(identity, Status.APPROVED, record, now)
        return Status.APPROVED

    def deny(self, identity: str) -> None:
        with self.ledger.transaction():
            if self.ledger.action(identity)["status"] not in OPEN:
                raise ValueError("proposal is not available for denial")
            self.ledger.transition(identity, Status.DENIED, {"operator": self.operator}, self.utc())

    def reconcile(self, identity: str, note: str) -> None:
        if not 1 <= len(note.strip()) <= 800:
            raise ValueError("record a reconciliation note")
        with self.ledger.transaction():
            if self.ledger.action(identity)["status"] != Status.UNKNOWN:
                raise ValueError("only unknown outcomes require reconciliation")
            updated = self.ledger.db.execute(
                "UPDATE attempts SET reconciled = 1 WHERE action_id = ? AND reconciled = 0",
                (identity,),
            )
            if updated.rowcount != 1:
                raise ValueError("unknown outcome already reconciled")
            self.ledger.event(
                identity, "RECONCILED", {"operator": self.operator, "note": note}, self.utc()
            )

    def submit_authorized_action(self, identity: str) -> Status:
        now, monotonic = self.utc(), self.monotonic()
        state = self.observer.current()
        ledger = self.ledger
        with ledger.transaction():
            row = ledger.action(identity)
            if row["status"] not in OPEN:
                return Status(row["status"])
            proposal = Proposal.model_validate_json(row["proposal"])
            decision, decision_id = self._decision(row, proposal, state, now, monotonic)
            if decision.result == "DENIED":
                return self._reject(identity, decision, now)
            assert state is not None
            rec = proposal.submission.recommendation
            approval_id = None
            approval_deadline = None
            approval_expiry = None
            if decision.result == "REQUIRES_APPROVAL":
                approval = ledger.db.execute(
                    "SELECT * FROM approvals WHERE action_id = ?", (identity,)
                ).fetchone()
                if approval is None:
                    ledger.transition(identity, Status.AWAITING_APPROVAL, {}, now)
                    return Status.AWAITING_APPROVAL
                approval_id, reason = self._check_approval(
                    approval, proposal, state, now, monotonic
                )
                if reason is not None:
                    ledger.transition(identity, Status.EXPIRED, {"reason": reason}, now)
                    return Status.EXPIRED
                approval_deadline = float(approval["deadline"])
                approval_expiry = datetime.fromisoformat(
                    json.loads(approval["record"])["expires_at_utc"]
                )
                ledger.db.execute(
                    "UPDATE approvals SET consumed_utc = ? WHERE action_id = ?",
                    (now.isoformat(), identity),
                )
            magnitude = (
                abs(float(rec.value) - state.applied_c)
                if rec.action == Action.SET_CHWS_SETPOINT
                else None
            )
            ledger.db.execute(
                "INSERT INTO attempts VALUES(?,?,?,?,?,?,0)",
                (
                    identity,
                    str(self.instance),
                    state.request_revision,
                    state.scan,
                    monotonic,
                    magnitude,
                ),
            )
            attempt_id = ledger.event(
                identity,
                "AUTHORIZED",
                {
                    "decision_id": decision_id,
                    "approval_id": approval_id,
                    "gateway": str(self.instance),
                    "target": rec.target,
                    "value": rec.value,
                    "state": reference(state),
                    "scan_deadline": state.scan
                    + (
                        self.limits.setpoint_scans
                        if magnitude is not None
                        else self.limits.sequence_scans
                    ),
                    "verification_wall_s": self.limits.verification_wall_s,
                },
                now,
            )
            ledger.transition(identity, Status.EXECUTING, {"attempt_id": attempt_id}, now)

        # No yield between completed-scan preflight, durable reservation and this request write.
        # Phase 3 also rejects a newer concurrent owner write under its own request lock.
        runtime = self.observer.simulation.runtime
        try:
            current_time = self.monotonic()
            if (
                current_time >= row["deadline"]
                or not 0 <= current_time - state.sampled_monotonic <= self.limits.max_sample_age_s
                or not proposal.created_at_utc <= self.utc() < proposal.expires_at_utc
                or (approval_deadline is not None and current_time >= approval_deadline)
                or (approval_expiry is not None and self.utc() >= approval_expiry)
            ):
                with ledger.transaction():
                    ledger.transition(
                        identity, Status.NOT_APPLIED, {"reason": "PREFLIGHT_AGED"}, self.utc()
                    )
                return Status.NOT_APPLIED
            runtime.write({rec.target: rec.value}, expected_revision=state.request_revision)
            self.verification = Verification(
                identity,
                rec,
                state.request_revision + 1,
                state.scan,
                self.monotonic(),
                state,
                self.limits,
            )
            with ledger.transaction():
                ledger.transition(
                    identity,
                    Status.SUBMITTED,
                    {
                        "attempt_id": attempt_id,
                        "simulation_s": state.simulation_s,
                        "scan": state.scan,
                        "request_revision": state.request_revision + 1,
                        "value": rec.value,
                    },
                    self.utc(),
                )
        except RequestConflict:
            with ledger.transaction():
                ledger.transition(
                    identity, Status.NOT_APPLIED, {"reason": "OPERATOR_WRITE"}, self.utc()
                )
            return Status.NOT_APPLIED
        except Exception as exc:
            self.failed = True
            self.verification = None
            with ledger.transaction():
                ledger.transition(
                    identity, Status.UNKNOWN, {"reason": type(exc).__name__}, self.utc()
                )
            return Status.UNKNOWN
        return Status.SUBMITTED

    def _check_approval(
        self,
        approval: sqlite3.Row,
        proposal: Proposal,
        state: State,
        now: datetime,
        monotonic: float,
    ) -> tuple[str | None, str | None]:
        record = json.loads(approval["record"])
        rec = proposal.submission.recommendation
        _, epoch = self.ledger.mode()
        if approval["consumed_utc"] is not None:
            return None, "APPROVAL_CONSUMED"
        if not (
            monotonic < approval["deadline"]
            and datetime.fromisoformat(record["approved_at_utc"])
            <= now
            < datetime.fromisoformat(record["expires_at_utc"])
        ):
            return None, "APPROVAL_EXPIRED"
        if (
            record["proposal_id"] != str(proposal.proposal_id)
            or record["proposal_digest"] != proposal.digest
            or record["context"] != state.fingerprint
            or record["policy_digest"] != self.limits.digest
            or record["policy_epoch"] != epoch
            or record["plant_instance_id"] != str(self.instance)
            or record["action"] != rec.action
            or record["target"] != rec.target
            or type(record["exact_value"]) is not type(rec.value)
            or record["exact_value"] != rec.value
            or record["approver_id"] != self.operator
        ):
            return None, "APPROVAL_BINDING"
        return str(UUID(record["approval_id"])), None

    def observe(self, sample: ControlledSample) -> None:
        now = self.monotonic()
        state = self.observer.observe(sample, now)
        self._observe_outcome(state, now)

    def check_timeout(self) -> None:
        attempt = self.verification
        now = self.monotonic()
        if (
            attempt is not None
            and now - attempt.accepted_monotonic >= self.limits.verification_wall_s
        ):
            self._observe_outcome(self.observer.current(), now)

    def _observe_outcome(self, state: State | None, monotonic: float) -> None:
        attempt = self.verification
        if attempt is None:
            return
        old_applied = attempt.applied
        status, reason = attempt.inspect(state, monotonic)
        now = self.utc()
        with self.ledger.transaction():
            self.ledger.event(
                attempt.action_id,
                "OBSERVATION",
                {
                    "state": reference(state),
                    "controller_applied": attempt.applied,
                    "physical_achieved": status == Status.OBSERVED_APPLIED,
                    "reason": reason,
                    "sequence": sorted(attempt.sequence),
                    "settled_scans": attempt.settled,
                    "actual_cooling_kw": (
                        self.observer.sample.physical.transition.observations.chiller.cooling_power_w
                        / 1000
                        if state is not None and self.observer.sample is not None
                        else None
                    ),
                },
                now,
            )
            if attempt.applied and not old_applied:
                self.ledger.event(
                    attempt.action_id, "CONTROLLER_APPLIED", {"state": reference(state)}, now
                )
            if status is not None:
                self.ledger.transition(attempt.action_id, status, {"reason": reason}, now)
                self.verification = None
