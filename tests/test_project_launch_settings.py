"""Per-project defaults for launching test scenario games."""

from uuid import uuid4

from tests.test_adventure_drafts import technical_v2_graph

DEFAULT_SETTINGS = {
    "collect_duration_sec": 120,
    "voting_duration_sec": 60,
    "roll_duration_sec": 60,
    "players": 4,
}


def _create_project(client, headers, title="Launch settings project"):
    draft_id = str(uuid4())
    saved = client.put(
        f"/api/author/adventure-drafts/{draft_id}",
        headers=headers,
        json={"expected_revision": 0, "document": technical_v2_graph()},
    )
    assert saved.status_code == 200, saved.text
    promoted = client.post(
        f"/api/author/adventure-drafts/{draft_id}/project",
        headers=headers,
        json={"expected_revision": saved.json()["revision"]},
    )
    assert promoted.status_code == 200, promoted.text
    return promoted.json()["project_id"]


def test_launch_settings_defaults_persist_and_are_used_by_new_game(client, admin):
    project_id = _create_project(client, admin)
    url = f"/api/author/projects/{project_id}/launch-settings"

    initial = client.get(url, headers=admin)
    assert initial.status_code == 200, initial.text
    assert initial.json() == DEFAULT_SETTINGS

    custom = {
        "collect_duration_sec": 30,
        "voting_duration_sec": 20,
        "roll_duration_sec": 15,
        "players": 2,
    }
    updated = client.put(url, headers=admin, json=custom)
    assert updated.status_code == 200, updated.text
    assert updated.json() == custom
    assert client.get(url, headers=admin).json() == custom

    launched = client.post(
        f"/api/author/projects/{project_id}/scenario-games",
        headers=admin,
        json={"request_key": f"settings-{uuid4()}", **custom},
    )
    assert launched.status_code == 201, launched.text
    campaign = client.get(f"/api/campaigns/{launched.json()['campaign_id']}", headers=admin)
    assert campaign.status_code == 200, campaign.text
    scenario = campaign.json()["scenario"]
    assert scenario["collect_duration_sec"] == 30
    assert scenario["voting_duration_sec"] == 20
    assert scenario["roll_duration_sec"] == 15
    assert len([seat for seat in campaign.json()["seats"] if seat["role"] == "player"]) == 2


def test_launch_settings_require_owner_and_validate_bounds(client, admin, root):
    project_id = _create_project(client, admin)
    url = f"/api/author/projects/{project_id}/launch-settings"

    other = client.post(
        "/api/admin/users",
        headers=root,
        json={"name": "Other author settings", "password": "secret2", "platform_role": "admin"},
    )
    assert other.status_code == 201, other.text
    from tests.conftest import login

    other_headers = login(client, "Other author settings", "secret2")
    assert client.get(url, headers=other_headers).status_code == 404
    assert client.put(url, headers=other_headers, json=DEFAULT_SETTINGS).status_code == 404

    for bad in (
        {**DEFAULT_SETTINGS, "collect_duration_sec": 0},
        {**DEFAULT_SETTINGS, "collect_duration_sec": 3601},
        {**DEFAULT_SETTINGS, "voting_duration_sec": 0},
        {**DEFAULT_SETTINGS, "roll_duration_sec": 3601},
        {**DEFAULT_SETTINGS, "players": 0},
        {**DEFAULT_SETTINGS, "players": 7},
        {**DEFAULT_SETTINGS, "players": 2.5},
        {**DEFAULT_SETTINGS, "extra": True},
    ):
        response = client.put(url, headers=admin, json=bad)
        assert response.status_code == 422, (bad, response.text)

    # Invalid updates do not overwrite the persisted defaults.
    assert client.get(url, headers=admin).json() == DEFAULT_SETTINGS
