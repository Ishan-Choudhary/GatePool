#!/usr/bin/env python3
"""Standalone smoke test script for GatePool live AWS SAM endpoints."""

import argparse
import base64
import json
import os
import sys
import time
import urllib.error
import urllib.request
import uuid
from typing import Any

DEFAULT_API_URL = "https://atolra9nm3.execute-api.ap-south-1.amazonaws.com"
DEFAULT_USER_POOL_ID = "ap-south-1_XYb3kzdeC"
DEFAULT_CLIENT_ID = "ja3nhlt8dug8893kvs4vcqve1"
DEFAULT_REGION = "ap-south-1"

# Minimal valid 1x1 PNG bytes for testing presigned S3 PUT upload.
TINY_PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


def http_json(
    method: str,
    url: str,
    body: dict[str, Any] | None = None,
    token: str | None = None,
    extra_headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, Any]]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if extra_headers:
        headers.update(extra_headers)
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as err:
        raw = err.read().decode("utf-8")
        try:
            payload = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            payload = {"raw": raw}
        return err.code, payload


def http_put_bytes(url: str, data: bytes, content_type: str) -> int:
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": content_type},
        method="PUT",
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        return resp.status


def cognito_signup_raw(region: str, client_id: str, email: str, password: str) -> tuple[int, dict[str, Any]]:
    endpoint = f"https://cognito-idp.{region}.amazonaws.com/"
    return http_json(
        "POST",
        endpoint,
        body={
            "ClientId": client_id,
            "Username": email,
            "Password": password,
            "UserAttributes": [{"Name": "email", "Value": email}],
        },
        extra_headers={
            "Content-Type": "application/x-amz-json-1.1",
            "X-Amz-Target": "AWSCognitoIdentityProviderService.SignUp",
        },
    )


def cognito_login_password(region: str, client_id: str, email: str, password: str) -> str:
    endpoint = f"https://cognito-idp.{region}.amazonaws.com/"
    status, data = http_json(
        "POST",
        endpoint,
        body={
            "AuthFlow": "USER_PASSWORD_AUTH",
            "ClientId": client_id,
            "AuthParameters": {"USERNAME": email, "PASSWORD": password},
        },
        extra_headers={
            "Content-Type": "application/x-amz-json-1.1",
            "X-Amz-Target": "AWSCognitoIdentityProviderService.InitiateAuth",
        },
    )
    if status != 200:
        raise RuntimeError(f"Cognito login failed for {email}: {status} {data}")
    return data["AuthenticationResult"]["IdToken"]


def bootstrap_temp_users(region: str, user_pool_id: str, client_id: str) -> tuple[list[str], list[str]]:
    import boto3

    idp = boto3.client("cognito-idp", region_name=region)
    emails: list[str] = []
    tokens: list[str] = []
    for idx in (1, 2):
        email = f"smoketest.{uuid.uuid4().hex[:8]}.{idx}@nmims.edu.in"
        password = f"GatePool#{uuid.uuid4().hex[:6]}9"
        idp.admin_create_user(
            UserPoolId=user_pool_id,
            Username=email,
            UserAttributes=[
                {"Name": "email", "Value": email},
                {"Name": "email_verified", "Value": "true"},
            ],
            MessageAction="SUPPRESS",
        )
        idp.admin_set_user_password(
            UserPoolId=user_pool_id,
            Username=email,
            Password=password,
            Permanent=True,
        )
        token = cognito_login_password(region, client_id, email, password)
        emails.append(email)
        tokens.append(token)
    return emails, tokens


def cleanup_temp_users(region: str, user_pool_id: str, emails: list[str]) -> None:
    if not emails:
        return
    import boto3

    idp = boto3.client("cognito-idp", region_name=region)
    for email in emails:
        try:
            idp.admin_delete_user(UserPoolId=user_pool_id, Username=email)
        except Exception as exc:
            print(f"[WARN] Failed to delete temp Cognito user {email}: {exc}")


def assert_eq(actual: Any, expected: Any, label: str) -> None:
    if actual != expected:
        raise AssertionError(f"{label}: expected {expected!r}, got {actual!r}")


def main() -> int:
    parser = argparse.ArgumentParser(description="GatePool live backend smoke test")
    parser.add_argument("--api-url", default=os.environ.get("GATEPOOL_API_URL", DEFAULT_API_URL))
    parser.add_argument("--region", default=os.environ.get("AWS_REGION", DEFAULT_REGION))
    parser.add_argument("--user-pool-id", default=os.environ.get("GATEPOOL_USER_POOL_ID", DEFAULT_USER_POOL_ID))
    parser.add_argument("--client-id", default=os.environ.get("GATEPOOL_CLIENT_ID", DEFAULT_CLIENT_ID))
    parser.add_argument("--token1", default=os.environ.get("GATEPOOL_TOKEN_1"))
    parser.add_argument("--token2", default=os.environ.get("GATEPOOL_TOKEN_2"))
    parser.add_argument("--email1")
    parser.add_argument("--password1")
    parser.add_argument("--email2")
    parser.add_argument("--password2")
    parser.add_argument(
        "--bootstrap-users",
        action="store_true",
        help="Create 2 temporary @nmims.edu.in Cognito users via boto3 and delete them afterward.",
    )
    parser.add_argument(
        "--screenshot",
        help="Optional path to a local Rapido/Ola/Uber JPG/PNG screenshot to test Textract /claim-captain + /verify-meetup + /settle.",
    )
    args = parser.parse_args()
    api_url = args.api_url.rstrip("/")

    print("1. Checking JWT authorization enforcement...")
    code, _ = http_json("GET", f"{api_url}/me/active-pool")
    assert_eq(code, 401, "Unauthenticated GET /me/active-pool")
    print("   PASS: Unauthenticated request rejected with 401")

    print("2. Checking Pre-Signup domain whitelist trigger (rejecting @gmail.com)...")
    code, data = cognito_signup_raw(
        args.region, args.client_id, f"blocked.{uuid.uuid4().hex[:6]}@gmail.com", "TestPass123"
    )
    if code == 200:
        raise AssertionError("Pre-Signup trigger allowed a @gmail.com signup!")
    print(f"   PASS: @gmail.com rejected ({code}: {data.get('message', data.get('__type'))})")

    temp_emails: list[str] = []
    try:
        if args.token1 and args.token2:
            t1, t2 = args.token1, args.token2
        elif args.email1 and args.password1 and args.email2 and args.password2:
            t1 = cognito_login_password(args.region, args.client_id, args.email1, args.password1)
            t2 = cognito_login_password(args.region, args.client_id, args.email2, args.password2)
        elif args.bootstrap_users:
            print("3. Bootstrapping 2 temporary @nmims.edu.in Cognito test users...")
            temp_emails, (t1, t2) = bootstrap_temp_users(args.region, args.user_pool_id, args.client_id)
            print(f"   PASS: Created & signed in {temp_emails[0]} and {temp_emails[1]}")
        else:
            print(
                "\nProvide two authenticated riders via --bootstrap-users, --token1/--token2, "
                "or --email1/--password1 & --email2/--password2 to run full stateful tests."
            )
            return 0

        print("4. Checking GET /me/active-pool & onboarding profile setup...")
        code, me1 = http_json("GET", f"{api_url}/me/active-pool", token=t1)
        assert_eq(code, 200, "GET /me/active-pool rider1")
        code, me2 = http_json("GET", f"{api_url}/me/active-pool", token=t2)
        assert_eq(code, 200, "GET /me/active-pool rider2")

        # Clean any leftover active pools for test users
        for tok, me in ((t1, me1), (t2, me2)):
            if me.get("active_pool"):
                http_json("POST", f"{api_url}/leave-room", {"pool_id": me["active_pool"]["pool_id"]}, token=tok)

        http_json(
            "POST",
            f"{api_url}/verify-id",
            {"action": "update_profile", "gender": "M", "payment_pref": "UPI", "upi_id": "captain@okaxis"},
            token=t1,
        )
        http_json(
            "POST",
            f"{api_url}/verify-id",
            {"action": "update_profile", "gender": "F", "payment_pref": "UPI", "upi_id": "rider2@okaxis"},
            token=t2,
        )
        print("   PASS: Profiles initialized")

        print("5. Checking POST /upload-url + S3 PUT...")
        code, up = http_json(
            "POST",
            f"{api_url}/upload-url",
            {"purpose": "ride_screenshot", "content_type": "image/png", "file_size": len(TINY_PNG_BYTES)},
            token=t1,
        )
        assert_eq(code, 200, "POST /upload-url")
        put_status = http_put_bytes(up["upload_url"], TINY_PNG_BYTES, "image/png")
        assert_eq(put_status, 200, "S3 presigned PUT")
        print(f"   PASS: Presigned upload succeeded ({up['s3_key']})")

        print("6. Checking POST /match (1/3 -> idempotent -> 2/3 -> women_only guard)...")
        code, w_err = http_json(
            "POST",
            f"{api_url}/match",
            {"gate": "MPSTME Main Gate", "hub": "GUNDAVALI_METRO", "women_only": True},
            token=t1,
        )
        assert_eq(code, 403, "Male user women_only guard")

        code, m1 = http_json(
            "POST",
            f"{api_url}/match",
            {"gate": "MPSTME Main Gate", "hub": "GUNDAVALI_METRO", "women_only": False, "priority": 0},
            token=t1,
        )
        assert_eq(code, 200, "POST /match rider1")
        pool_id_1 = m1["pool"]["pool_id"]
        assert_eq(m1["pool"]["status"], "SEARCHING", "1/3 status")
        assert_eq(m1["pool"]["expires_at"], None, "1/3 has no timer")

        code, m1_dup = http_json(
            "POST",
            f"{api_url}/match",
            {"gate": "MPSTME Main Gate", "hub": "GUNDAVALI_METRO", "women_only": False},
            token=t1,
        )
        assert_eq(code, 200, "POST /match idempotent")
        assert_eq(m1_dup["idempotent"], True, "Idempotent flag")
        assert_eq(m1_dup["pool"]["pool_id"], pool_id_1, "Idempotent same pool_id")

        code, m2 = http_json(
            "POST",
            f"{api_url}/match",
            {"gate": "MPSTME Main Gate", "hub": "GUNDAVALI_METRO", "women_only": False},
            token=t2,
        )
        assert_eq(code, 200, "POST /match rider2")
        assert_eq(m2["pool"]["pool_id"], pool_id_1, "Matched into rider1 pool")
        assert_eq(m2["pool"]["status"], "PARTIAL_OPEN", "2/3 status")
        assert m2["pool"]["expires_at"] is not None, "2/3 started 5-min timer"
        print(f"   PASS: Matched into pool {pool_id_1} (PARTIAL_OPEN)")

        print("7. Checking GET /pool/{id}, POST /pool/{id}/chat, POST /keep-waiting...")
        code, gp = http_json("GET", f"{api_url}/pool/{pool_id_1}", token=t1)
        assert_eq(code, 200, "GET /pool/{id}")
        code, ch = http_json("POST", f"{api_url}/pool/{pool_id_1}/chat", {"chip": "AT_MAIN_GATE"}, token=t1)
        assert_eq(code, 200, "POST /pool/{id}/chat")
        assert_eq(ch["message"]["text"], "At Main Gate", "Tactical chip text")

        code, kw1 = http_json("POST", f"{api_url}/keep-waiting", {"pool_id": pool_id_1}, token=t1)
        assert_eq(code, 200, "keep-waiting vote 1")
        assert_eq(kw1["timer_reset"], False, "1/2 keep-waiting does not reset yet")
        code, kw2 = http_json("POST", f"{api_url}/keep-waiting", {"pool_id": pool_id_1}, token=t2)
        assert_eq(code, 200, "keep-waiting vote 2")
        assert_eq(kw2["timer_reset"], True, "2/2 keep-waiting resets timer")
        print("   PASS: Chat & mutual Keep Waiting verified")

        print("8. Checking POST /leave-room (zero strike + excluded_users) & POST /depart-two...")
        code, lr2 = http_json("POST", f"{api_url}/leave-room", {"pool_id": pool_id_1}, token=t2)
        assert_eq(code, 200, "leave-room rider2")
        assert_eq(lr2["strikes_added"], 0, "Zero strike penalty on leave")

        code, m2_re = http_json(
            "POST",
            f"{api_url}/match",
            {"gate": "MPSTME Main Gate", "hub": "GUNDAVALI_METRO", "women_only": False},
            token=t2,
        )
        assert_eq(code, 200, "re-match rider2")
        if m2_re["pool"]["pool_id"] == pool_id_1:
            raise AssertionError("excluded_users failed: rider2 re-matched into left pool!")

        # Clean up both pools and create a fresh 2-rider pool for depart-two lock
        http_json("POST", f"{api_url}/leave-room", {"pool_id": pool_id_1}, token=t1)
        http_json("POST", f"{api_url}/leave-room", {"pool_id": m2_re["pool"]["pool_id"]}, token=t2)

        code, p1 = http_json(
            "POST",
            f"{api_url}/match",
            {"gate": "MPSTME Main Gate", "hub": "ANDHERI_STATION", "women_only": False},
            token=t1,
        )
        assert_eq(code, 200, "fresh match rider1")
        pool_id_2 = p1["pool"]["pool_id"]
        code, p2 = http_json(
            "POST",
            f"{api_url}/match",
            {"gate": "MPSTME Main Gate", "hub": "ANDHERI_STATION", "women_only": False},
            token=t2,
        )
        assert_eq(code, 200, "fresh match rider2")
        assert_eq(p2["pool"]["pool_id"], pool_id_2, "rider2 joined fresh pool")

        code, d1 = http_json("POST", f"{api_url}/depart-two", {"pool_id": pool_id_2}, token=t1)
        assert_eq(code, 200, "depart-two vote 1")
        assert_eq(d1["locked"], False, "1/2 depart-two not locked yet")
        code, d2 = http_json("POST", f"{api_url}/depart-two", {"pool_id": pool_id_2}, token=t2)
        assert_eq(code, 200, "depart-two vote 2")
        assert_eq(d2["locked"], True, "2/2 depart-two locked")
        assert_eq(d2["pool"]["status"], "MATCHED", "Locked status MATCHED")
        meetup_code = d2["pool"]["meetup_code"]
        assert meetup_code and len(meetup_code) == 4, "4-digit meetup_code generated"
        print(f"   PASS: Mutual depart-two locked MATCHED (meetup_code={meetup_code})")

        print("9. Checking POST /settle lock before MEETUP_VERIFIED...")
        code, settle_early = http_json(
            "POST",
            f"{api_url}/settle",
            {"pool_id": pool_id_2, "method": "UPI"},
            token=t2,
        )
        assert_eq(code, 403, "POST /settle rejected before MEETUP_VERIFIED")
        print("   PASS: Settlement locked prior to MEETUP_VERIFIED")

        if args.screenshot:
            print("10. Checking POST /claim-captain -> /driver-cancelled -> /claim-captain -> /verify-meetup -> /settle...")
            with open(args.screenshot, "rb") as fh:
                img_bytes = fh.read()
            ct = "image/png" if args.screenshot.lower().endswith(".png") else "image/jpeg"
            code, up2 = http_json(
                "POST",
                f"{api_url}/upload-url",
                {"purpose": "ride_screenshot", "content_type": ct, "file_size": len(img_bytes)},
                token=t1,
            )
            assert_eq(code, 200, "presign screenshot")
            assert_eq(http_put_bytes(up2["upload_url"], img_bytes, ct), 200, "upload screenshot")

            code, cc = http_json(
                "POST",
                f"{api_url}/claim-captain",
                {"pool_id": pool_id_2, "s3_key": up2["s3_key"]},
                token=t1,
            )
            assert_eq(code, 200, f"POST /claim-captain ({cc})")
            assert_eq(cc["pool"]["status"], "CAPTAIN_CLAIMED", "CAPTAIN_CLAIMED status")

            code, dc = http_json("POST", f"{api_url}/driver-cancelled", {"pool_id": pool_id_2}, token=t1)
            assert_eq(code, 200, "POST /driver-cancelled")
            assert_eq(dc["pool"]["status"], "MATCHED", "Reverted to MATCHED")

            code, cc2 = http_json(
                "POST",
                f"{api_url}/claim-captain",
                {"pool_id": pool_id_2, "s3_key": up2["s3_key"]},
                token=t1,
            )
            assert_eq(code, 200, "Re-claim captain")

            code, vm = http_json(
                "POST",
                f"{api_url}/verify-meetup",
                {"pool_id": pool_id_2, "meetup_code": meetup_code},
                token=t2,
            )
            assert_eq(code, 200, "POST /verify-meetup")
            assert_eq(vm["pool"]["status"], "MEETUP_VERIFIED", "MEETUP_VERIFIED status")

            code, st = http_json(
                "POST",
                f"{api_url}/settle",
                {"pool_id": pool_id_2, "method": "UPI"},
                token=t2,
            )
            assert_eq(code, 200, "POST /settle after meetup")
            assert_eq(st["settled"], True, "Settled flag")
            print("   PASS: Full Captain OCR -> cancel recovery -> meetup -> settle flow verified")
        else:
            print("10. Skipping Textract /claim-captain OCR test (pass --screenshot <file> to test live OCR).")
            http_json("POST", f"{api_url}/leave-room", {"pool_id": pool_id_2}, token=t1)
            http_json("POST", f"{api_url}/leave-room", {"pool_id": pool_id_2}, token=t2)

        print("\nALL SMOKE TESTS PASSED!")
        return 0
    finally:
        cleanup_temp_users(args.region, args.user_pool_id, temp_emails)


if __name__ == "__main__":
    sys.exit(main())
