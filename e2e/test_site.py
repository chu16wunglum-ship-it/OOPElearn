"""End-to-end smoke tests for the deployed site (Playwright + pytest).

Setup (once):
    pip install -r e2e/requirements.txt
    playwright install chromium

Run (credentials come from the environment, never from the code):
    export E2E_STUDENT_USER=std05 E2E_STUDENT_PASS='...'
    export E2E_TEACHER_USER=...   E2E_TEACHER_PASS='...'      # optional
    export BASE_URL=https://oopelearn.onrender.com            # default
    pytest e2e -v

Tests that need a login are skipped when the matching variables are not set.
The code-room test sends a one-line program to the public Judge0 runner; skip it with
E2E_SKIP_CODE_RUN=1.
"""
import os
import re
import urllib.request

import pytest
from playwright.sync_api import Page, expect

BASE = os.environ.get('BASE_URL', 'https://oopelearn.onrender.com').rstrip('/')
STUDENT = (os.environ.get('E2E_STUDENT_USER'), os.environ.get('E2E_STUDENT_PASS'))
TEACHER = (os.environ.get('E2E_TEACHER_USER'), os.environ.get('E2E_TEACHER_PASS'))

needs_student = pytest.mark.skipif(not all(STUDENT), reason='E2E_STUDENT_USER/PASS not set')
needs_teacher = pytest.mark.skipif(not all(TEACHER), reason='E2E_TEACHER_USER/PASS not set')


@pytest.fixture(scope='session')
def base_url():
    return BASE


@pytest.fixture(scope='session', autouse=True)
def warm_up():
    """Free Render instances sleep when idle; wake the app once before the tests start."""
    try:
        urllib.request.urlopen(f'{BASE}/accounts/login/', timeout=120).read(1)
    except Exception:
        pass


@pytest.fixture(autouse=True)
def _timeouts(page: Page):
    page.set_default_timeout(30_000)
    page.set_default_navigation_timeout(60_000)


def login(page: Page, user: str, password: str):
    page.goto('/accounts/login/')
    page.fill('#login-username', user)
    page.fill('#password-field', password)
    page.click('button[type=submit]:has-text("เข้าสู่ระบบ")')
    page.wait_for_load_state('networkidle')


def logout(page: Page):
    page.click('.dash-nav-logout-btn')
    page.wait_for_load_state('networkidle')


# --------------------------------------------------------------------------- public / anonymous
def test_home_and_login_page_load(page: Page):
    page.goto('/')
    expect(page).to_have_title(re.compile('OOPElearn'))
    page.goto('/accounts/login/')
    expect(page.locator('#login-username')).to_be_visible()
    expect(page.locator('#password-field')).to_be_visible()


def test_static_assets_served(page: Page):
    response = page.request.get('/static/css/style.css')
    assert response.ok
    assert 'text/css' in response.headers.get('content-type', '')


@pytest.mark.parametrize('path', [
    '/courses/student/', '/courses/teacher/', '/courses/teacher/charts/',
    '/courses/code-room/', '/exams/boss-battles/',
])
def test_protected_pages_redirect_to_login(page: Page, path):
    page.goto(path)
    expect(page).to_have_url(re.compile(r'/accounts/login/\?next='))


def test_wrong_password_is_rejected(page: Page):
    login(page, 'no-such-user', 'wrong-password')
    expect(page).to_have_url(re.compile(r'/accounts/login/'))
    expect(page.locator('.alert-danger, .errorlist, .text-danger').first).to_be_visible()


def test_media_directory_listing_not_exposed(page: Page):
    assert page.request.get('/media/').status in (403, 404)


# --------------------------------------------------------------------------- student
@needs_student
def test_student_login_lands_on_student_dashboard(page: Page):
    login(page, *STUDENT)
    expect(page).to_have_url(re.compile(r'/courses/student/'))
    expect(page.get_by_role('heading', name=re.compile('เส้นทางการเรียนรู้'))).to_be_visible()


@needs_student
def test_student_navigation_pages_load(page: Page):
    login(page, *STUDENT)
    for path, marker in [
        ('/courses/student/', 'บทเรียนของฉัน'),
        ('/courses/code-room/', 'ห้อง Test code'),
        ('/exams/boss-battles/', None),
    ]:
        response = page.goto(path)
        assert response.status == 200, path
        if marker:
            expect(page.locator('body')).to_contain_text(marker)


@needs_student
def test_student_cannot_open_teacher_pages(page: Page):
    login(page, *STUDENT)
    for path in ['/courses/teacher/', '/courses/teacher/charts/', '/courses/teacher/scores/', '/accounts/students/']:
        assert page.goto(path).status == 403, path


@needs_student
def test_student_can_open_first_lesson_and_see_resources(page: Page):
    login(page, *STUDENT)
    lessons = page.locator('a[href^="/courses/lessons/"]')
    if lessons.count() == 0:
        pytest.skip('student is not enrolled in any lesson yet')
    lessons.first.click()
    page.wait_for_load_state('networkidle')
    expect(page).to_have_url(re.compile(r'/courses/lessons/\d+/'))
    expect(page.locator('body')).to_contain_text('เกี่ยวกับบทเรียนนี้')
    # The resources card is only rendered when the teacher has uploaded files for the lesson.
    if page.locator('text=เอกสารประจำบท').count() == 0:
        pytest.skip('first lesson has no uploaded resources yet')
    expect(page.locator('a[href*="lesson_resources"], a[target=_blank]').first).to_be_visible()


@needs_student
def test_student_competency_is_shown_on_dashboard(page: Page):
    login(page, *STUDENT)
    if page.locator('.card-course').count() == 0:
        pytest.skip('student has no courses yet')
    if page.locator('summary:has-text("สมรรถะรายวิชา")').count() == 0:
        pytest.skip('no course has a competency filled in yet')
    expect(page.locator('summary:has-text("สมรรถะรายวิชา")').first).to_be_visible()


@needs_student
@pytest.mark.skipif(os.environ.get('E2E_SKIP_CODE_RUN') == '1', reason='E2E_SKIP_CODE_RUN=1')
def test_code_room_runs_java_hello_world(page: Page):
    login(page, *STUDENT)
    page.goto('/courses/code-room/')
    page.select_option('#code-lang', 'java')
    page.fill('#code-editor', (
        'public class Main { public static void main(String[] a) '
        '{ System.out.println("E2E-OK"); } }'
    ))
    page.click('#code-run')
    expect(page.locator('#code-output')).to_contain_text('E2E-OK', timeout=45_000)
    expect(page.locator('#code-status')).to_contain_text('Accepted')


@needs_student
def test_code_room_reports_compile_errors(page: Page):
    if os.environ.get('E2E_SKIP_CODE_RUN') == '1':
        pytest.skip('E2E_SKIP_CODE_RUN=1')
    login(page, *STUDENT)
    page.goto('/courses/code-room/')
    page.select_option('#code-lang', 'java')
    page.fill('#code-editor', 'public class Main { oops }')
    page.click('#code-run')
    expect(page.locator('#code-status')).not_to_have_text('', timeout=45_000)
    expect(page.locator('#code-status')).not_to_contain_text('Accepted')


@needs_student
def test_student_logout_blocks_dashboard(page: Page):
    login(page, *STUDENT)
    logout(page)
    page.goto('/courses/student/')
    expect(page).to_have_url(re.compile(r'/accounts/login/'))


# --------------------------------------------------------------------------- teacher
@needs_teacher
def test_teacher_login_and_pages(page: Page):
    login(page, *TEACHER)
    expect(page).to_have_url(re.compile(r'/courses/teacher/'))
    for path, marker in [
        ('/courses/teacher/charts/', 'กราฟสรุป'),
        ('/courses/teacher/scores/', 'คะแนน'),
        ('/accounts/students/', None),
    ]:
        response = page.goto(path)
        assert response.status == 200, path
        if marker:
            expect(page.locator('body')).to_contain_text(marker)


@needs_teacher
def test_teacher_charts_render_canvases(page: Page):
    login(page, *TEACHER)
    page.goto('/courses/teacher/charts/')
    expect(page.locator('#score-chart')).to_be_visible()
    expect(page.locator('#login-chart')).to_be_visible()


@needs_teacher
def test_teacher_cannot_open_code_room(page: Page):
    login(page, *TEACHER)
    assert page.goto('/courses/code-room/').status == 403
