"""版本档案与默认指针合成验收：CAS、删除保留、跨上下文隔离。"""

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from test_indicator_profiles import BODY, TOKEN, URL, create
from test_indicator_profiles import client as client  # noqa: F401

from cross_market.apps.api.main import create_app
from cross_market.modules.indicators.application.profile_archive import snapshot_hash
from cross_market.shared.config import Settings

DEFAULT = "/api/v1/indicators/profile-default"
CONTEXT = {"timeframe": "day", "price_adjustment": "raw", "market": "CN"}


def get_default(client, **changes):
    r = client.get(DEFAULT, headers=TOKEN, params={**CONTEXT, **changes})
    assert r.status_code == 200, r.text
    return r.json()


def pin(client, profile, expected=0, **context):
    return client.put(
        DEFAULT,
        headers=TOKEN,
        json={
            **CONTEXT,
            **context,
            "expected_revision": expected,
            "profile_id": profile["id"],
            "profile_version": profile["version"],
        },
    )


def version(client, profile, number=None):
    r = client.get(f"{URL}/{profile['id']}/versions/{number or profile['version']}", headers=TOKEN)
    assert r.status_code == 200, r.text
    value = r.json()
    assert snapshot_hash(value["profile"]) == value["snapshot_sha256"]
    return value


def snapshot(client):
    with sqlite3.connect(client.app.state.engine.url.database) as c:
        return tuple(c.iterdump())


def test_current_default_pins_version_through_updates_delete_and_restart(client):
    first = create(client)
    original = version(client, first)
    assert original["action"] == "CREATED" and original["profile"] == first
    initial = get_default(client)
    assert initial["revision"] == 0 and initial["pinned"] is None
    pinned = pin(client, first)
    assert pinned.status_code == 200, pinned.text
    assert pinned.json()["pinned"] == original
    updated = client.put(
        f"{URL}/{first['id']}",
        headers=TOKEN,
        json={**BODY, "name": "第二版", "parameters": {"ma_period": 30}, "version": 1},
    )
    assert updated.status_code == 200, updated.text
    second = updated.json()
    assert second["version"] == 2
    assert version(client, first) == original
    assert get_default(client)["pinned"]["profile"] == first
    history = client.get(f"{URL}/{first['id']}/versions", headers=TOKEN).json()
    assert history["total"] == 2 and [x["profile"]["version"] for x in history["items"]] == [2, 1]
    assert history["items"][0]["action"] == "UPDATED"
    assert client.delete(f"{URL}/{first['id']}?version=2", headers=TOKEN).status_code == 204
    assert client.get(f"{URL}/{first['id']}", headers=TOKEN).status_code == 404
    assert version(client, first) == original
    assert get_default(client)["pinned"]["profile"] == first
    with TestClient(create_app(Settings(api_token="test-token"))) as restarted:
        assert get_default(restarted)["pinned"] == original
    # 名称可复用，但默认仍指向旧ID旧版本，不跟随同名新配置。
    replacement = create(client)
    assert replacement["id"] != first["id"]
    assert get_default(client)["pinned"]["profile"]["id"] == first["id"]


def test_clear_preserves_revision_and_old_page_cannot_aba_overwrite(client):
    profile = create(client)
    assert pin(client, profile).json()["revision"] == 1
    cleared = client.post(
        DEFAULT + "/clear", headers=TOKEN, json={**CONTEXT, "expected_revision": 1}
    )
    assert cleared.status_code == 200
    assert cleared.json()["status"] == "UNSET" and cleared.json()["revision"] == 2
    state = snapshot(client)
    assert pin(client, profile, 0).json()["code"] == "DEFAULT_VERSION_CONFLICT"
    assert (
        client.post(
            DEFAULT + "/clear", headers=TOKEN, json={**CONTEXT, "expected_revision": 1}
        ).status_code
        == 409
    )
    assert snapshot(client) == state
    assert pin(client, profile, 2).json()["revision"] == 3


def test_default_contexts_are_independent_and_scope_checked(client):
    profile = create(client)
    assert pin(client, profile, market="CN").status_code == 200
    assert get_default(client, market="HK")["status"] == "UNSET"
    assert pin(client, profile, market="US").status_code == 200
    assert get_default(client, market="CN")["revision"] == 1
    hk = create(client, name="中国香港专用", market_scope="HK")
    state = snapshot(client)
    mismatch = pin(client, hk, expected=1)
    assert mismatch.status_code == 422 and mismatch.json()["code"] == "PROFILE_CONTEXT_MISMATCH"
    assert pin(client, hk, expected=0, price_adjustment="qfq").status_code == 422
    assert snapshot(client) == state
    minute = create(
        client,
        name="分钟专用",
        timeframe="m15",
        market_scope="CN",
        price_adjustment="vendor_unverified",
    )
    assert (
        pin(client, minute, timeframe="m15", price_adjustment="vendor_unverified").status_code
        == 200
    )


@pytest.mark.parametrize(
    "change",
    [
        {"market": "ALL"},
        {"market": "US", "price_adjustment": "hfq"},
        {"timeframe": "m15"},
        {"timeframe": "m15", "price_adjustment": "vendor_unverified", "market": "HK"},
        {"extra": "1"},
    ],
)
def test_default_context_invalid_and_extra_query_rejected(client, change):
    assert client.get(DEFAULT, headers=TOKEN, params={**CONTEXT, **change}).status_code == 422


@pytest.mark.parametrize("value", [True, "0", 0.0, -1, 2147483647])
def test_default_cas_revision_strict_int(client, value):
    profile = create(client)
    r = client.put(
        DEFAULT,
        headers=TOKEN,
        json={
            **CONTEXT,
            "profile_id": profile["id"],
            "profile_version": 1,
            "expected_revision": value,
        },
    )
    assert r.status_code == 422


def test_old_history_is_immutable_and_failed_update_has_no_revision(client):
    a = create(client)
    b = create(client, name="占用")
    original = version(client, a)
    response = client.put(
        f"{URL}/{a['id']}", headers=TOKEN, json={**BODY, "name": b["name"], "version": 1}
    )
    assert response.status_code == 409
    assert version(client, a) == original
    rows = client.get(f"{URL}/{a['id']}/versions", headers=TOKEN).json()
    assert rows["total"] == 1
    assert client.get(f"{URL}/{a['id']}/versions/2", headers=TOKEN).status_code == 404
    baseline = snapshot(client)
    for _ in range(2):
        assert version(client, a) == original
        assert get_default(client)["status"] == "UNSET"
    assert snapshot(client) == baseline


def test_concurrent_default_same_revision_only_one_wins(client):
    profile = create(client)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: pin(client, profile), range(2)))
    assert sorted(r.status_code for r in results) == [200, 409]
    assert get_default(client)["revision"] == 1


def test_concurrent_profile_update_appends_only_successful_version(client):
    profile = create(client)

    def write(i):
        return client.put(
            f"{URL}/{profile['id']}", headers=TOKEN, json={**BODY, "name": f"并发{i}", "version": 1}
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(write, range(2)))
    assert sorted(r.status_code for r in results) == [200, 409]
    rows = client.get(f"{URL}/{profile['id']}/versions", headers=TOKEN).json()
    assert rows["total"] == 2 and [r["profile"]["version"] for r in rows["items"]] == [2, 1]


def test_archive_payload_and_column_tamper_fail_closed(client):
    profile = create(client)
    assert pin(client, profile).status_code == 200
    with sqlite3.connect(client.app.state.engine.url.database) as c:
        payload = json.loads(
            c.execute("SELECT snapshot FROM t_indicator_profile_revision").fetchone()[0]
        )
        payload["parameters"]["ma_period"] = 33
        c.execute("UPDATE t_indicator_profile_revision SET snapshot=?", (json.dumps(payload),))
    assert (
        client.get(f"{URL}/{profile['id']}/versions/1", headers=TOKEN).json()["code"]
        == "PROFILE_REVISION_CORRUPTED"
    )
    assert (
        client.get(DEFAULT, params=CONTEXT, headers=TOKEN).json()["code"]
        == "PROFILE_REVISION_CORRUPTED"
    )


@pytest.mark.parametrize(
    "route,method",
    [
        ("/profile-default", "get"),
        ("/profile-default", "put"),
        ("/profile-default/clear", "post"),
        ("/profiles/id/versions", "get"),
        ("/profiles/id/versions/1", "get"),
    ],
)
def test_all_archive_operations_require_auth(client, route, method):
    route = route.replace("/id/", "/" + str(uuid4()) + "/")
    assert client.request(method, "/api/v1/indicators" + route).status_code == 401


def test_history_pagination_and_request_bounds(client):
    profile = create(client)
    for i in range(1, 5):
        assert (
            client.put(
                f"{URL}/{profile['id']}", headers=TOKEN, json={**BODY, "version": i}
            ).status_code
            == 200
        )
    result = client.get(f"{URL}/{profile['id']}/versions?page=2&page_size=2", headers=TOKEN).json()
    assert [r["profile"]["version"] for r in result["items"]] == [3, 2]
    assert result["total"] == 5
    for query in ("page=0", "page_size=101"):
        assert (
            client.get(f"{URL}/{profile['id']}/versions?{query}", headers=TOKEN).status_code == 422
        )
    assert client.get(f"{URL}/{profile['id']}/versions/0", headers=TOKEN).status_code == 422
    assert (
        client.get(f"{URL}/{profile['id']}/versions/2147483648", headers=TOKEN).status_code == 422
    )
