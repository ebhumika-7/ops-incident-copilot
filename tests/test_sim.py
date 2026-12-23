from collections import Counter
from datetime import timedelta

from app.sim.world import ANCHOR, SERVICES, SPAN_MINUTES, build_world

WORLD = build_world()
SERVICE_NAMES = {service.name for service in SERVICES}


def scenario_start(scenario):
    return ANCHOR + timedelta(days=WORLD.scenarios.index(scenario))


def window_of(scenario):
    start = scenario_start(scenario)
    first, last = scenario.window
    return start + timedelta(minutes=first), start + timedelta(minutes=last)


def test_same_seed_gives_same_world():
    again = build_world()
    assert again.logs == WORLD.logs
    assert again.metrics == WORLD.metrics
    assert again.deployments == WORLD.deployments
    assert again.incidents == WORLD.incidents


def test_different_seed_changes_the_data():
    assert build_world(seed=7).logs != WORLD.logs


def test_one_incident_per_scenario():
    assert len(WORLD.incidents) == len(WORLD.scenarios) >= 5
    assert len({incident.id for incident in WORLD.incidents}) == len(WORLD.incidents)


def test_incident_text_does_not_reveal_the_answer():
    for scenario, incident in zip(WORLD.scenarios, WORLD.incidents, strict=True):
        text = f"{incident.title} {incident.description}".lower()
        assert scenario.root_cause.lower() not in text
        if scenario.bad_version:
            assert scenario.bad_version not in text


def test_scenario_timeline_is_consistent():
    for scenario in WORLD.scenarios:
        first, last = scenario.window
        assert 0 <= first < scenario.onset_minute < scenario.alert_minute <= last < SPAN_MINUTES


def test_rows_reference_known_services():
    for row in [*WORLD.logs, *WORLD.metrics, *WORLD.deployments]:
        assert row.service in SERVICE_NAMES


def test_log_levels_are_valid():
    assert {row.level for row in WORLD.logs} <= {"INFO", "WARN", "ERROR"}


def test_metric_points_are_unique_and_valid():
    keys = Counter((row.service, row.metric, row.ts) for row in WORLD.metrics)
    assert max(keys.values()) == 1
    assert all(row.value >= 0 for row in WORLD.metrics)


def test_every_scenario_has_a_runbook():
    titles = {runbook.title for runbook in WORLD.runbooks}
    for scenario in WORLD.scenarios:
        assert scenario.runbook_title in titles


def test_culprit_deploy_is_inside_the_window():
    for scenario in WORLD.scenarios:
        first, last = window_of(scenario)
        versions = {
            row.version
            for row in WORLD.deployments
            if row.service == scenario.culprit_service and first <= row.ts <= last
        }
        if scenario.bad_version:
            assert scenario.bad_version in versions
        else:
            assert not versions


def test_every_window_has_an_unrelated_deploy():
    for scenario in WORLD.scenarios:
        first, last = window_of(scenario)
        others = [
            row
            for row in WORLD.deployments
            if row.service != scenario.culprit_service and first <= row.ts <= last
        ]
        assert others


def test_errors_rise_after_onset():
    for scenario in WORLD.scenarios:
        first, last = window_of(scenario)
        onset = scenario_start(scenario) + timedelta(minutes=scenario.onset_minute)
        errors = [row for row in WORLD.logs if row.level == "ERROR" and first <= row.ts <= last]
        before = [row for row in errors if row.ts < onset]
        after = [row for row in errors if row.ts >= onset]
        assert len(after) >= 3
        assert len(after) > len(before)
