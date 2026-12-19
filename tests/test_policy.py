import pytest

from cognivault import policy
from cognivault.policy import Forbidden, NotFound

from .conftest import SAMPLE_DOCS, doc_id, ingest


def test_roles_rank():
    a = policy.Actor(1, "x", 1, "editor")
    assert a.at_least("viewer") and a.at_least("editor") and not a.at_least("owner")
    with pytest.raises(Forbidden):
        policy.require(a, "owner")


def test_non_member_gets_not_found(team):
    with pytest.raises(NotFound):
        team.actor("outsider", team.ws)


def test_viewer_cannot_upload(vault, team):
    with pytest.raises(Forbidden):
        vault.submit_upload(team.actor("viewer"), "a.md", b"# A\n\nText.")


def test_private_document_hidden_from_other_members(vault, team):
    editor = team.actor("editor")
    vault.submit_upload(editor, "private.md", b"# Private\n\nEditor notes only.", shared=False)
    ingest(vault, editor)
    viewer = team.actor("viewer")
    assert [d["name"] for d in vault.list_documents(viewer)] == []
    assert [d["name"] for d in vault.list_documents(editor)] == ["private.md"]
    # Owners see everything in their workspace.
    assert [d["name"] for d in vault.list_documents(team.actor("owner"))] == ["private.md"]


def test_grants_round_trip(vault, team):
    owner = team.actor("owner")
    ingest(vault, owner, SAMPLE_DOCS / "algorithms.md")
    d = doc_id(vault, owner, "algorithms.md")
    viewer_id = team.users["viewer"].id
    g = policy.set_grants(vault.db, owner, d, False, [viewer_id])
    assert g["workspace"] is False and viewer_id in g["users"]
    assert policy.can_view_document(vault.conn, team.actor("viewer"), d)
    assert not policy.can_view_document(vault.conn, team.actor("editor"), d)
    policy.set_grants(vault.db, owner, d, False, [])
    assert not policy.can_view_document(vault.conn, team.actor("viewer"), d)


def test_grants_need_editor_and_members(vault, team):
    owner = team.actor("owner")
    ingest(vault, owner, SAMPLE_DOCS / "algorithms.md")
    d = doc_id(vault, owner, "algorithms.md")
    with pytest.raises(Forbidden):
        policy.set_grants(vault.db, team.actor("viewer"), d, True, [])
    with pytest.raises((ValueError, NotFound)):
        policy.set_grants(vault.db, owner, d, True, [team.users["outsider"].id])


def test_grant_change_bumps_epoch(vault, team):
    owner = team.actor("owner")
    ingest(vault, owner, SAMPLE_DOCS / "algorithms.md")
    before = policy.epoch(vault.conn, team.ws)
    policy.set_grants(vault.db, owner, doc_id(vault, owner, "algorithms.md"), False, [])
    assert policy.epoch(vault.conn, team.ws) > before


def test_cross_workspace_document_is_not_found(vault, team):
    owner = team.actor("owner")
    ingest(vault, owner, SAMPLE_DOCS / "algorithms.md")
    d = doc_id(vault, owner, "algorithms.md")
    outsider = team.actor("outsider", team.other_ws)
    with pytest.raises(NotFound):
        vault.get_document(outsider, d)
    with pytest.raises(NotFound):
        policy.require_document(vault.conn, outsider, d)


def test_membership_management(vault, team):
    owner = team.actor("owner")
    with pytest.raises(Forbidden):
        policy.set_member(vault.db, team.actor("editor"), team.users["viewer"].id, "editor")
    with pytest.raises(Forbidden):
        policy.set_member(vault.db, owner, team.users["owner"].id, "viewer")
    policy.set_member(vault.db, owner, team.users["viewer"].id, None)
    with pytest.raises(NotFound):
        team.actor("viewer")
    roles = {m["username"]: m["role"] for m in policy.list_members(vault.conn, owner)}
    assert roles == {"owner": "owner", "editor": "editor"}


def test_workspace_names_unique(vault, team):
    with pytest.raises(ValueError):
        policy.create_workspace(vault.db, "Team  library", None)
    with pytest.raises(ValueError):
        policy.create_workspace(vault.db, "   ", None)


def test_workspaces_for_user(vault, team):
    names = {w["name"]: w["role"] for w in policy.workspaces_for(vault.conn, team.users["viewer"].id)}
    assert names == {"Team library": "viewer"}


def test_allowed_generations_respect_grants(vault, team):
    owner = team.actor("owner")
    ingest(vault, owner, SAMPLE_DOCS / "algorithms.md", SAMPLE_DOCS / "databases.md")
    assert len(policy.allowed_generations(vault.conn, owner)) == 2
    policy.set_grants(vault.db, owner, doc_id(vault, owner, "databases.md"), False, [])
    assert len(policy.allowed_generations(vault.conn, team.actor("viewer"))) == 1
    only = policy.allowed_generations(vault.conn, owner, mimes=["text/markdown"])
    assert len(only) == 2
