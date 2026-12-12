import pytest
from pydantic import ValidationError

from reccy.checks import Outcome, Report, Result


@pytest.mark.parametrize('outcome', list(Outcome))
def test_same_observation_can_be_advisory_or_required(outcome: Outcome) -> None:
    result = Result(
        key='streamo.forwarding.unmuted', outcome=outcome, detail='Mute state'
    )
    inspection = Report(results=[result], required=[])
    recovery = Report(results=[result], required=[result.key])

    issues = [] if outcome == Outcome.passed else [result]
    assert inspection.ok
    assert inspection.warnings == issues
    assert inspection.failures == []
    assert recovery.ok == (outcome == Outcome.passed)
    assert recovery.failures == issues
    assert recovery.warnings == []


def test_missing_checks_follow_supplied_results_without_changing_snapshot() -> None:
    mute = Result(key='unmuted', outcome=Outcome.failed, detail='Muted')
    light = Result(key='lighting', outcome=Outcome.skipped, detail='Scan omitted')
    snapshot = [light, mute]
    report = Report(results=snapshot, required=['midi', 'unmuted', 'audio'])

    missing = [
        Result(key=k, outcome=Outcome.unknown, detail='No result supplied')
        for k in ['midi', 'audio']
    ]
    assert snapshot == [light, mute]
    assert report.results == [light, mute, *missing]
    assert report.failures == [mute, *missing]
    assert report.warnings == [light]
    assert not report.ok


def test_missing_snapshot_blocks_after_json_round_trip() -> None:
    report = Report(results=[], required=['audio'])
    assert set(report.model_dump()) == {'results', 'required'}
    restored = Report.model_validate_json(report.model_dump_json())
    assert restored == report
    assert not restored.ok
    assert restored.failures[0].outcome == Outcome.unknown


def test_duplicate_observations_cannot_mask_a_failure() -> None:
    passed = Result(key='audio', outcome=Outcome.passed, detail='Online')
    failed = Result(key='audio', outcome=Outcome.failed, detail='Offline')
    with pytest.raises(ValidationError, match='Duplicate result key'):
        Report(results=[failed, passed], required=[])


@pytest.mark.parametrize('required', [[], [''], ['audio', 'audio']])
def test_reject_invalid_expectations_without_results(required: list[str]) -> None:
    with pytest.raises(ValidationError):
        Report(results=[], required=required)


def test_removing_required_evidence_cannot_turn_a_failure_into_success() -> None:
    report = Report(results=[], required=['audio'])
    failures = report.failures
    report.results.clear()
    restored = Report.model_validate_json(report.model_dump_json())
    assert not report.ok and not restored.ok
    assert report.failures == restored.failures == failures
