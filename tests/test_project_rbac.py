from __future__ import annotations

import base64
from dataclasses import replace
from pathlib import Path

from fastapi.testclient import TestClient

from georisk_core.config import GeoRiskSettings
from georisk_core.tile_server import create_app


def _make_client(tmp_path: Path) -> TestClient:
    cfg = replace(
        GeoRiskSettings.from_env(),
        data_root=tmp_path,
        projects_root=tmp_path / "projects",
        kb_root=tmp_path / "kb",
        kb_db_path=tmp_path / "kb.sqlite3",
        default_project="",
        database_url=None,
    )
    app = create_app(cfg)
    return TestClient(app)


def _hdr(user: str, role: str = "member") -> dict[str, str]:
    return {
        "x-georisk-auth-enforced": "1",
        "x-georisk-user": user,
        "x-georisk-role": role,
    }


def test_empty_workspace_has_no_demo_and_enforces_two_tier_rbac(tmp_path: Path) -> None:
    client = _make_client(tmp_path)

    # Fresh workspace has ZERO demo projects
    r0 = client.get("/api/projects", headers=_hdr("alice", "member"))
    assert r0.status_code == 200
    d0 = r0.json()
    assert d0["projects"] == []
    assert d0["active_project"] == ""
    assert d0["actor"]["system_role"] == "member"

    # Unauthenticated enforced call returns 401
    r_unauth = client.get("/api/projects", headers={"x-georisk-auth-enforced": "1"})
    assert r_unauth.status_code == 401

    # Alice creates Project A -> automatically becomes owner
    ra = client.post(
        "/api/projects",
        headers=_hdr("alice", "member"),
        json={"name": "巴东真实项目", "project_id": "proj_badong", "region": "湖北"},
    )
    assert ra.status_code == 200
    assert ra.json()["project"]["my_role"] == "owner"

    # Bob cannot see or access Alice's project
    rb_list = client.get("/api/projects", headers=_hdr("bob", "member"))
    assert rb_list.status_code == 200
    assert rb_list.json()["projects"] == []

    assert client.get("/api/projects/proj_badong/layers", headers=_hdr("bob", "member")).status_code == 403
    assert client.get("/api/projects/proj_badong/inventory", headers=_hdr("bob", "member")).status_code == 403
    assert client.get("/api/projects/proj_badong/artifacts", headers=_hdr("bob", "member")).status_code == 403
    assert client.delete("/api/projects/proj_badong", headers=_hdr("bob", "member")).status_code == 403

    # System admin sees and manages all projects without being an explicit member
    r_adm = client.get("/api/projects", headers=_hdr("admin", "sys_admin"))
    assert r_adm.status_code == 200
    assert len(r_adm.json()["projects"]) == 1
    assert r_adm.json()["projects"][0]["my_role"] == "sys_admin"
    assert client.get("/api/projects/proj_badong/inventory", headers=_hdr("admin", "sys_admin")).status_code == 200

    # Alice adds Bob as viewer -> Bob can read but cannot write or manage members
    r_add = client.post(
        "/api/projects/proj_badong/members",
        headers=_hdr("alice", "member"),
        json={"username": "bob", "role": "viewer"},
    )
    assert r_add.status_code == 200
    assert len(r_add.json()["members"]) == 2

    assert client.get("/api/projects/proj_badong/inventory", headers=_hdr("bob", "member")).status_code == 200
    assert client.post(
        "/api/projects/proj_badong/artifacts",
        headers=_hdr("bob", "member"),
        json={"title": "越权写入", "content_text": "nope"},
    ).status_code == 403
    assert client.post(
        "/api/projects/proj_badong/members",
        headers=_hdr("bob", "member"),
        json={"username": "charlie", "role": "editor"},
    ).status_code == 403

    # Promote Bob to editor -> can write artifacts, still cannot delete project or manage members
    assert client.post(
        "/api/projects/proj_badong/members",
        headers=_hdr("alice", "member"),
        json={"username": "bob", "role": "editor"},
    ).status_code == 200
    assert client.post(
        "/api/projects/proj_badong/artifacts",
        headers=_hdr("bob", "member"),
        json={"title": "编辑者报告", "content_text": "ok"},
    ).status_code == 200
    assert client.delete("/api/projects/proj_badong", headers=_hdr("bob", "member")).status_code == 403
    assert client.post(
        "/api/projects/proj_badong/members",
        headers=_hdr("bob", "member"),
        json={"username": "charlie", "role": "viewer"},
    ).status_code == 403

    # Last owner guard: Alice cannot remove herself when she is the sole owner
    assert client.delete("/api/projects/proj_badong/members/alice", headers=_hdr("alice", "member")).status_code == 400


def test_public_plus_project_kb_isolation(tmp_path: Path) -> None:
    client = _make_client(tmp_path)

    # Create two isolated projects
    assert client.post(
        "/api/projects",
        headers=_hdr("alice", "member"),
        json={"name": "项目甲", "project_id": "proj_alpha"},
    ).status_code == 200
    assert client.post(
        "/api/projects",
        headers=_hdr("bob", "member"),
        json={"name": "项目乙", "project_id": "proj_beta"},
    ).status_code == 200

    b64_pub = base64.b64encode("# 地质灾害风险评价国家标准\nDD 2019-08 规范要求。".encode("utf-8")).decode("ascii")
    b64_priv = base64.b64encode("# 项目甲机密勘查记录\n仅项目甲成员可见的钻孔台账。".encode("utf-8")).decode("ascii")

    # Member cannot upload to public standards KB (403); sys_admin can (200)
    assert client.post(
        "/api/kb/upload",
        headers=_hdr("alice", "member"),
        json={"kb_id": "standards", "filename": "std.md", "content_base64": b64_pub},
    ).status_code == 403
    r_pub = client.post(
        "/api/kb/upload",
        headers=_hdr("admin", "sys_admin"),
        json={"kb_id": "standards", "filename": "std.md", "content_base64": b64_pub},
    )
    assert r_pub.status_code == 200
    pub_doc_id = r_pub.json()["document"]["doc_id"]

    # Alice uploads to her project private KB -> succeeds
    r_priv = client.post(
        "/api/kb/upload",
        headers=_hdr("alice", "member"),
        json={"kb_id": "project:proj_alpha", "filename": "alpha_secret.md", "content_base64": b64_priv},
    )
    assert r_priv.status_code == 200
    priv_doc_id = r_priv.json()["document"]["doc_id"]

    # Bob sees public standard doc, NEVER sees Alice's private doc, and gets 403 reading or searching proj_alpha
    r_bob_docs = client.get("/api/kb/documents?project_id=proj_beta", headers=_hdr("bob", "member"))
    assert r_bob_docs.status_code == 200
    bob_fnames = {d["filename"] for d in r_bob_docs.json()["documents"]}
    assert "std.md" in bob_fnames
    assert "alpha_secret.md" not in bob_fnames

    assert client.get(f"/api/kb/documents/{pub_doc_id}", headers=_hdr("bob", "member")).status_code == 200
    assert client.get(f"/api/kb/documents/{priv_doc_id}", headers=_hdr("bob", "member")).status_code == 403
    assert client.delete(f"/api/kb/documents/{pub_doc_id}", headers=_hdr("alice", "member")).status_code == 403
    assert client.get("/api/kb/search?kb_id=project:proj_alpha&q=钻孔", headers=_hdr("bob", "member")).status_code == 403

    # Alice sees BOTH public standard and her own project private doc
    r_alice_docs = client.get("/api/kb/documents?project_id=proj_alpha", headers=_hdr("alice", "member"))
    assert r_alice_docs.status_code == 200
    alice_fnames = {d["filename"] for d in r_alice_docs.json()["documents"]}
    assert {"std.md", "alpha_secret.md"}.issubset(alice_fnames)


def test_slug_routing_rename_and_audit_logs_rbac(tmp_path: Path) -> None:
    client = _make_client(tmp_path)

    r_create = client.post(
        "/api/projects",
        headers=_hdr("alice", "member"),
        json={"name": "秭归县滑坡项目", "region": "湖北宜昌"},
    )
    assert r_create.status_code == 200
    proj = r_create.json()["project"]
    pid = proj["project_id"]
    assert proj["slug"].startswith("zigui")

    # Access project transparently via slug OR canonical project_id
    r_inv_slug = client.get(f"/api/projects/{proj['slug']}/inventory", headers=_hdr("alice", "member"))
    assert r_inv_slug.status_code == 200

    # Owner updates slug cleanly without breaking immutable project_id
    r_patch = client.patch(
        f"/api/projects/{pid}",
        headers=_hdr("alice", "member"),
        json={"slug": "zigui-2026", "name": "秭归县滑坡评估"},
    )
    assert r_patch.status_code == 200
    assert r_patch.json()["project"]["slug"] == "zigui-2026"
    assert client.get("/api/projects/zigui-2026/inventory", headers=_hdr("alice", "member")).status_code == 200

    # Add Bob as editor -> Bob cannot view project audit logs (403) or rename slug (403)
    assert client.post(
        f"/api/projects/{pid}/members",
        headers=_hdr("alice", "member"),
        json={"username": "bob", "role": "editor"},
    ).status_code == 200
    assert client.get(f"/api/projects/{pid}/audit-logs", headers=_hdr("bob", "member")).status_code == 403
    assert client.patch(
        f"/api/projects/{pid}",
        headers=_hdr("bob", "member"),
        json={"slug": "hijacked"},
    ).status_code == 403

    # Owner sees project audit logs with create, update, member.upsert recorded
    r_aud = client.get(f"/api/projects/{pid}/audit-logs", headers=_hdr("alice", "member"))
    assert r_aud.status_code == 200
    actions = {row["action"] for row in r_aud.json()["logs"]}
    assert {"project.create", "project.update", "member.upsert"}.issubset(actions)

    # Global audit logs are sys_admin-only
    assert client.get("/api/audit-logs", headers=_hdr("alice", "member")).status_code == 403
    assert client.get("/api/audit-logs", headers=_hdr("admin", "sys_admin")).status_code == 200

