"""Run against a fresh disposable Compose stack. Requires Python Playwright and Chrome."""

import csv
import os
import secrets
import subprocess
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[2]
ORIGIN = "http://localhost:3100"
API = "http://localhost:8100/api/v1"


def capture(page, filename):
    folder = os.getenv("BAYAN_UI_SCREENSHOTS")
    if folder:
        destination = Path(folder)
        destination.mkdir(parents=True, exist_ok=True)
        page.evaluate("document.fonts.ready.then(() => true)")
        page.screenshot(path=destination / filename, full_page=True, animations="disabled")


def run():
    password = secrets.token_urlsafe(18) + "A7"
    subprocess.run(
        ["docker", "compose", "-f", "compose.institution-test.yml", "exec", "-T", "api",
         "python", "/app/test_ui_owner.py"],
        cwd=ROOT, input=password + "\n", text=True, check=True,
    )
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome", args=["--no-sandbox"])
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        page.goto(ORIGIN + "/settings/members")
        page.wait_for_url("**/login?**")
        login(page, "owner@bayan.test", password)
        expect(page.get_by_role("heading", name="إدارة الموظفين")).to_be_visible()
        expect(page.get_by_text("owner@bayan.test", exact=True)).to_be_visible()
        page.get_by_role("button", name="إضافة موظف").click()
        dialog = page.get_by_role("dialog")
        dialog.get_by_label("اسم الموظف").fill("موظف اختبار")
        dialog.get_by_label("البريد الإلكتروني").fill("viewer@bayan.test")
        dialog.get_by_label("كلمة المرور").fill(password)
        # Invalid view grants must not be saved; the form remains correctable.
        dialog.get_by_label("المشاهد المسموحة").fill("v_unavailable_for_ui_test")
        dialog.get_by_role("button", name="حفظ العضوية").click()
        expect(dialog.get_by_role("alert")).to_contain_text("راجع الحقول")
        expect(dialog.get_by_label("البريد الإلكتروني")).to_have_value("viewer@bayan.test")
        dialog.get_by_label("المشاهد المسموحة").fill("v_student_profile")
        dialog.get_by_role("button", name="حفظ العضوية").click()
        member = page.get_by_role("row").filter(has_text="viewer@bayan.test")
        expect(member).to_contain_text("مشاهد")
        expect(member).to_contain_text("v_student_profile")
        owner_token = token_from(page)
        viewer = browser.new_page(viewport={"width": 390, "height": 844})
        viewer.goto(ORIGIN + "/settings/members")
        viewer.wait_for_url("**/login?**")
        login(viewer, "viewer@bayan.test", password)
        viewer_token = check_limited_role(viewer, "viewer")
        member.get_by_role("button", name="تعديل موظف اختبار").click()
        dialog.get_by_label("دور الموظف").select_option("analyst")
        dialog.get_by_role("button", name="حفظ العضوية").click()
        expect(member).to_contain_text("محلل")
        assert viewer.request.get(API + "/auth/me", headers=bearer(viewer_token)).status == 401
        viewer.close()
        capture(page, "members-desktop.png")
        page.set_viewport_size({"width": 390, "height": 844})
        expect(page.get_by_role("heading", name="إدارة الموظفين")).to_be_visible()
        page.wait_for_function("document.documentElement.scrollWidth <= window.innerWidth")
        # Check the actual member content, not just the document width.
        mobile_member = page.locator(".in-table tbody tr").filter(has_text="viewer@bayan.test")
        expect(mobile_member).to_be_visible()
        mobile_edit = mobile_member.get_by_role("button", name="تعديل موظف اختبار")
        mobile_edit.scroll_into_view_if_needed()
        expect(mobile_edit).to_be_in_viewport()
        capture(page, "members-mobile.png")
        page.get_by_role("button", name="إضافة موظف").click()
        expect(dialog.get_by_label("اسم الموظف")).to_be_visible()
        capture(page, "member-editor-mobile.png")
        dialog.get_by_role("button", name="إلغاء").click()
        page.set_viewport_size({"width": 1280, "height": 900})
        page.get_by_role("link", name="سجل التدقيق", exact=True).click()
        page.get_by_label("نوع العملية").select_option("member.create")
        page.get_by_role("button", name="تطبيق", exact=True).click()
        detail = page.locator("details").filter(has_text="إضافة موظف")
        expect(detail).to_have_count(1)
        detail.locator("summary").click()
        expect(detail.get_by_text("الموظف المعني", exact=True)).to_be_visible()
        with page.expect_download() as saved:
            page.get_by_role("button", name="تصدير الصفحة CSV").click()
        with saved.value.path().open(encoding="utf-8-sig", newline="") as f:
            records = list(csv.DictReader(f))
        assert len(records) == 1 and records[0]["event_type"] == "member.create"
        assert records[0]["decision"] == "allowed"
        capture(page, "audit-desktop.png")
        page.set_viewport_size({"width": 390, "height": 844})
        expect(page.get_by_role("heading", name="سجل التدقيق")).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        capture(page, "audit-mobile.png")
        limited = browser.new_page(viewport={"width": 390, "height": 844})
        limited.goto(ORIGIN + "/settings/members")
        limited.wait_for_url("**/login?**")
        login(limited, "viewer@bayan.test", password)
        token = check_limited_role(limited, "analyst")
        page.set_viewport_size({"width": 1280, "height": 900})
        page.goto(ORIGIN + "/settings/members")
        member.get_by_role("button", name="تعديل موظف اختبار").click()
        dialog.get_by_label("تفعيل العضوية").uncheck()
        dialog.get_by_role("button", name="حفظ العضوية").click()
        expect(member).to_contain_text("معطّل")
        assert limited.request.get(API + "/auth/me", headers=bearer(token)).status == 401
        limited.close()

        # Reactivate the same member with a deliberately empty grant.
        member.get_by_role("button", name="تعديل موظف اختبار").click()
        dialog.get_by_label("دور الموظف").select_option("viewer")
        dialog.get_by_label("المشاهد المسموحة").fill("")
        dialog.get_by_label("تفعيل العضوية").check()
        dialog.get_by_role("button", name="حفظ العضوية").click()
        expect(member).to_contain_text("نشط")
        expect(member).to_contain_text("دون مشاهد")
        assert page.request.get(API + "/auth/me", headers=bearer(token)).status == 401
        fresh = browser.new_page()
        fresh.goto(ORIGIN + "/settings/members")
        fresh.wait_for_url("**/login?**")
        login(fresh, "viewer@bayan.test", password)
        check_limited_role(fresh, "viewer")
        fresh.close()

        # An admin can use both panels, but cannot assign or edit the owner.
        page.get_by_role("button", name="إضافة موظف").click()
        dialog.get_by_label("اسم الموظف").fill("مسؤول اختبار")
        dialog.get_by_label("البريد الإلكتروني").fill("admin@bayan.test")
        dialog.get_by_label("كلمة المرور").fill(password)
        dialog.get_by_label("دور الموظف").select_option("admin")
        dialog.get_by_role("button", name="حفظ العضوية").click()
        expect(page.get_by_role("row").filter(has_text="admin@bayan.test")).to_contain_text("مسؤول المؤسسة")
        admin = browser.new_page()
        admin.goto(ORIGIN + "/settings/members")
        admin.wait_for_url("**/login?**")
        login(admin, "admin@bayan.test", password)
        expect(admin.get_by_role("row").filter(has_text="owner@bayan.test")).to_be_visible()
        expect(admin.get_by_role("row").filter(has_text="owner@bayan.test").get_by_role("button")).to_have_count(0)
        expect(admin.get_by_role("row").filter(has_text="admin@bayan.test").get_by_role("button")).to_have_count(0)
        admin.get_by_role("button", name="إضافة موظف").click()
        admin_dialog = admin.get_by_role("dialog")
        expect(admin_dialog.locator("option[value=owner]")).to_have_count(0)
        admin_dialog.get_by_role("button", name="إلغاء").click()
        owner_id = page.request.get(API + "/auth/me", headers=bearer(owner_token)).json()["principal"]["user_id"]
        admin_headers = bearer(token_from(admin))
        res = admin.request.patch(API + "/users/" + owner_id, headers=admin_headers, data={"role": "viewer"})
        assert res.status == 403
        res = admin.request.get(API + "/users", headers={**admin_headers, "X-Bayan-Tenant-Id": "foreign-tenant"})
        assert res.status == 403
        admin.get_by_role("link", name="سجل التدقيق", exact=True).click()
        admin.get_by_label("القرار").select_option("denied")
        admin.get_by_role("button", name="تطبيق", exact=True).click()
        expect(admin.locator("details").filter(has_text="تعديل عضوية").first).to_be_visible()
        expect(admin.locator("details").filter(has_text="تعديل عضوية").first).to_contain_text("ممنوع")
        capture(admin, "audit-denied.png")
        browser.close()
    print("Passed browser checks for login, validation, role changes, revocation, reactivation, role boundaries, denied audit events, filtered CSV and mobile.")


def bearer(token):
    return {"Authorization": "Bearer " + token}


def token_from(page):
    token = page.evaluate("localStorage.getItem('bayan.auth.token')")
    assert token
    return token


def check_limited_role(page, role):
    expect(page.get_by_role("main").get_by_role("alert")).to_contain_text("هذه المساحة متاحة")
    expect(page.get_by_role("button", name="إضافة موظف")).to_have_count(0)
    page.goto(ORIGIN + "/settings/audit")
    expect(page.get_by_role("main").get_by_role("alert")).to_contain_text("هذه المساحة متاحة")
    expect(page.get_by_role("button", name="تصدير الصفحة CSV")).to_have_count(0)
    token = token_from(page)
    headers = bearer(token)
    identity = page.request.get(API + "/auth/me", headers=headers)
    assert identity.status == 200 and identity.json()["principal"]["roles"] == [role]
    for endpoint in ("users", "audit", "audit/export.csv"):
        assert page.request.get(API + "/" + endpoint, headers=headers).status == 403
    return token


def login(page, email, password):
    page.locator('input[type="email"]').fill(email)
    page.locator('input[type="password"]').fill(password)
    page.locator('form button[type="submit"]').click()


if __name__ == "__main__":
    run()
