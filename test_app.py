import io
import os
import tempfile

from fastapi.testclient import TestClient
from PIL import Image

# Isolate test DB and uploads in a temp directory
tmp_dir = tempfile.mkdtemp(prefix="santa_test_")
os.environ["DATA_DIR"] = tmp_dir
os.environ["INVITE_CODE"] = "6055"
os.environ["ADMIN_KEY"] = "test-admin-secret"
os.environ["REVEAL_AT"] = "2099-01-01T00:00:00Z"

import app as santa_app  # noqa: E402

client = TestClient(santa_app.app)


def make_png_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), color=(220, 40, 60)).save(buf, format="PNG")
    return buf.getvalue()


def test_full_flow():
    # 1. Landing page renders + security headers
    r = client.get("/")
    assert r.status_code == 200
    assert "6055 чат" in r.text
    assert "/static/collage.js" in r.text
    assert r.headers.get("x-frame-options") == "DENY"
    assert r.headers.get("referrer-policy") == "no-referrer"
    assert r.headers.get("x-content-type-options") == "nosniff"

    # 2. Wrong invite code rejected
    r = client.post(
        "/api/submit",
        data={"author_name": "Аноним", "message": "С новым годом!", "invite_code": "0000"},
    )
    assert r.status_code == 403

    # 3. Empty submission (no text and no collage) rejected
    r = client.post(
        "/api/submit",
        data={"author_name": "Аноним", "message": "", "invite_code": "6055"},
    )
    assert r.status_code == 400

    # 4. Three participants submit cards (first is collage-only without text!)
    tokens = []
    for i, name in enumerate(["Николай", "Админ", "Приваткер"]):
        files = {"image": ("collage.png", make_png_bytes(), "image/png")} if i == 0 else None
        msg = "" if i == 0 else f"Поздравление от {name} с Новым Годом!"
        r = client.post(
            "/api/submit",
            data={
                "author_name": name,
                "message": msg,
                "invite_code": "6055",
            },
            files=files,
        )
        assert r.status_code == 200, r.text
        payload = r.json()
        assert payload["ok"] is True
        tokens.append((name, payload["token"]))

    # 5. Before reveal, card page shows waiting room
    r = client.get(f"/card/{tokens[0][1]}")
    assert r.status_code == 200
    assert "ждёт Нового года" in r.text

    # 6. Admin login via POST sets cookie and blocks CSRF-less POST
    r = client.post("/admin/login", data={"key": "wrong-key"}, follow_redirects=False)
    assert r.status_code == 401

    r = client.post("/admin/login", data={"key": "test-admin-secret"}, follow_redirects=False)
    assert r.status_code == 303
    assert "santa_admin_key" in r.cookies

    # CSRF check: cookie without csrf_token should fail with 403
    r_no_csrf = client.post("/admin/shuffle", follow_redirects=False)
    assert r_no_csrf.status_code == 403

    # With valid CSRF token from admin page
    r_admin = client.get("/admin")
    assert r_admin.status_code == 200
    assert santa_app.ADMIN_CSRF_TOKEN in r_admin.text

    r = client.post(
        "/admin/shuffle",
        data={"csrf_token": santa_app.ADMIN_CSRF_TOKEN},
        follow_redirects=False,
    )
    assert r.status_code == 303

    # 7. Every participant gets someone else's card (derangement check)
    assigned_authors = set()
    for name, tok in tokens:
        r = client.get(f"/card/{tok}")
        assert r.status_code == 200
        assert "Тебе выпала случайная открытка от:" in r.text
        assert f"от: {name}" not in r.text
        for other_name, _ in tokens:
            if f"от: {other_name}" in r.text:
                assigned_authors.add(other_name)

    assert len(assigned_authors) == 3, f"Expected all 3 cards distributed, got {assigned_authors}"

    # 8. Invalid upload filename rejected
    r_bad_file = client.get("/uploads/not-a-valid-hash.png")
    assert r_bad_file.status_code == 400

    print("ALL TESTS PASSED!")


if __name__ == "__main__":
    test_full_flow()
