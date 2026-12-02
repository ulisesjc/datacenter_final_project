from fastapi.testclient import TestClient

from app.main import create_app


def client_for(lc):
    return TestClient(create_app(lc, run_reaper=False))


def login(c, name="alice", pw="pw"):
    r = c.post("/login", json={"name": name, "password": pw})
    return r


def test_requires_auth(env):
    lc, _, _ = env
    with client_for(lc) as c:
        assert c.get("/servers").status_code == 401
        assert login(c, pw="nope").status_code == 401
        assert c.get("/servers", headers={"Authorization": "Bearer Zm9v.bad"}).status_code == 401


def test_full_flow_over_http(env):
    lc, _, _ = env
    with client_for(lc) as c:
        token = login(c).json()["token"]
        h = {"Authorization": f"Bearer {token}"}
        r = c.post("/servers", json={"name": "friends"}, headers=h)
        assert r.status_code == 202
        sid = r.json()["id"]
        assert r.json()["owner"] == "alice"
        lc.join_all()
        s = c.get(f"/servers/{sid}", headers=h).json()
        assert s["status"] == "READY" and s["address"] == "localhost:30100"

        assert c.post(f"/servers/{sid}/start", headers=h).status_code == 409
        assert c.post(f"/servers/{sid}/stop", headers=h).status_code == 202
        lc.join_all()
        assert c.get(f"/servers/{sid}", headers=h).json()["status"] == "ARCHIVED"

        events = c.get(f"/servers/{sid}/events", headers=h).json()
        assert [e["to_status"] for e in events if e["to_status"]] == ["STARTING", "READY", "STOPPING", "ARCHIVED"]

        assert c.delete(f"/servers/{sid}", headers=h).status_code == 409  # needs purge
        assert c.delete(f"/servers/{sid}?purge=true", headers=h).status_code == 202
        assert c.get(f"/servers/{sid}", headers=h).status_code == 404


def test_index_served(env):
    lc, _, _ = env
    with client_for(lc) as c:
        r = c.get("/")
        assert r.status_code == 200 and "Server Launcher" in r.text
