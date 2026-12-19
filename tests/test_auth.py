import pytest

from cognivault import auth

from .conftest import PASSWORD


def test_password_hash_roundtrip():
    h = auth.hash_password("correct horse battery")
    assert h.startswith("scrypt$") or "$" in h
    assert auth.verify_password("correct horse battery", h)
    assert not auth.verify_password("wrong password!!", h)
    assert auth.hash_password("correct horse battery") != h  # salted


def test_verify_rejects_garbage_hash():
    assert not auth.verify_password("x" * 12, "not-a-hash")


@pytest.mark.parametrize("bad", ["", "a", "has space", "x" * 40, "semi;colon"])
def test_bad_usernames(bad):
    with pytest.raises(auth.InvalidInput):
        auth.normalize_username(bad)


def test_username_is_lowercased():
    assert auth.normalize_username("  Alice.B ") == "alice.b"


def test_short_password_rejected(vault):
    with pytest.raises(auth.InvalidInput, match="at least"):
        auth.create_user(vault.db, "shorty", "short")


def test_duplicate_user_rejected(vault):
    auth.create_user(vault.db, "sam", PASSWORD)
    with pytest.raises(auth.InvalidInput, match="taken"):
        auth.create_user(vault.db, "SAM", PASSWORD)


def test_login_session_logout(vault):
    auth.create_user(vault.db, "sam", PASSWORD, "Sam")
    token, csrf, user = auth.login(vault.db, "Sam", PASSWORD, auth.LoginThrottle())
    assert user.username == "sam" and len(token) > 30 and len(csrf) > 20
    u2, csrf2 = auth.session_user(vault.conn, token)
    assert u2.id == user.id and csrf2 == csrf
    stored = vault.conn.execute("SELECT token_sha256 FROM sessions").fetchone()[0]
    assert token not in stored  # only a digest is kept
    auth.logout(vault.db, token)
    with pytest.raises(auth.AuthError):
        auth.session_user(vault.conn, token)


def test_each_login_is_a_new_session(vault):
    auth.create_user(vault.db, "sam", PASSWORD)
    t1, _, _ = auth.login(vault.db, "sam", PASSWORD, auth.LoginThrottle())
    t2, _, _ = auth.login(vault.db, "sam", PASSWORD, auth.LoginThrottle())
    assert t1 != t2


def test_wrong_password_and_unknown_user_same_error(vault):
    auth.create_user(vault.db, "sam", PASSWORD)
    th = auth.LoginThrottle()
    with pytest.raises(auth.AuthError) as a:
        auth.login(vault.db, "sam", "wrong-password-1", th)
    with pytest.raises(auth.AuthError) as b:
        auth.login(vault.db, "nobody", "wrong-password-1", th)
    assert str(a.value) == str(b.value)


def test_throttle_after_repeated_failures(vault):
    auth.create_user(vault.db, "sam", PASSWORD)
    th = auth.LoginThrottle()
    for _ in range(5):
        with pytest.raises(auth.AuthError):
            auth.login(vault.db, "sam", "wrong-password-1", th)
    with pytest.raises(auth.Throttled):
        auth.login(vault.db, "sam", PASSWORD, th)


def test_disabled_user_cannot_sign_in_and_loses_sessions(vault):
    u = auth.create_user(vault.db, "sam", PASSWORD)
    token, _, _ = auth.login(vault.db, "sam", PASSWORD, auth.LoginThrottle())
    auth.set_disabled(vault.db, u.id, True)
    with pytest.raises(auth.AuthError):
        auth.session_user(vault.conn, token)
    with pytest.raises(auth.AuthError):
        auth.login(vault.db, "sam", PASSWORD, auth.LoginThrottle())


def test_expired_session(vault):
    auth.create_user(vault.db, "sam", PASSWORD)
    token, _, _ = auth.login(vault.db, "sam", PASSWORD, auth.LoginThrottle())
    with vault.db.tx() as c:
        c.execute("UPDATE sessions SET expires_at = '2000-01-01T00:00:00+00:00'")
    with pytest.raises(auth.AuthError):
        auth.session_user(vault.conn, token)


@pytest.mark.parametrize("token", [None, "", "x" * 500, "unknown-token"])
def test_bad_tokens(vault, token):
    with pytest.raises(auth.AuthError):
        auth.session_user(vault.conn, token)


def test_bootstrap_code_is_single_use(tmp_path):
    code = auth.ensure_bootstrap_code(tmp_path)
    assert auth.ensure_bootstrap_code(tmp_path) == code  # stable until used
    assert oct(auth.bootstrap_code_path(tmp_path).stat().st_mode)[-3:] == "600"
    assert not auth.consume_bootstrap_code(tmp_path, "wrong-code")
    assert auth.consume_bootstrap_code(tmp_path, f"  {code} ")
    assert not auth.consume_bootstrap_code(tmp_path, code)


def test_public_user_has_no_secrets(vault):
    u = auth.create_user(vault.db, "sam", PASSWORD, is_admin=True)
    pub = u.public()
    assert pub["is_admin"] is True
    assert not any("password" in k or "hash" in k for k in pub)
    assert all("password_hash" not in r for r in auth.list_users(vault.conn))
