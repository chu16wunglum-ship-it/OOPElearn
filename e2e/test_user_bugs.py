"""Browser tests for the learning flow, against a throwaway local server.

    pytest e2e/test_user_bugs.py -v

Starts Django on a temporary SQLite database and media folder, so it never touches
real data or the deployed site. Needs ffmpeg (for a 7-second test video).
The C# test sends a sample program to the Judge0 runner; skip it with E2E_SKIP_CODE_RUN=1.
"""
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest
from playwright.sync_api import expect

ROOT = Path(__file__).resolve().parent.parent
PASSWORD = f'E2e-{secrets.token_urlsafe(9)}'


@pytest.fixture(scope='module')
def server(tmp_path_factory):
    if not shutil.which('ffmpeg'):
        pytest.skip('ffmpeg is required to build the test video')
    tmp = tmp_path_factory.mktemp('site')
    media = tmp / 'media'
    (media / 'lesson_videos').mkdir(parents=True)
    for folder in ('pretest', 'exam'):
        shutil.copytree(ROOT / 'media' / folder, media / folder)
    subprocess.run(
        ['ffmpeg', '-loglevel', 'error', '-f', 'lavfi', '-i', 'color=c=0x4f46e5:s=320x180:d=7:r=10',
         '-c:v', 'libvpx', '-an', str(media / 'lesson_videos/e2e.webm')], check=True,
    )
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    # Real environment variables win over .env.
    env = dict(
        os.environ, DATABASE_URL=f'sqlite:///{tmp}/e2e.sqlite3', MEDIA_ROOT=str(media), DEBUG='True',
        ALLOWED_HOSTS='127.0.0.1', GEMINI_API_KEY='', ANTHROPIC_API_KEY='',
        E2E_PASSWORD=PASSWORD, E2E_ANSWER_KEY=str(tmp / 'answers.json'),
    )
    manage = [sys.executable, str(ROOT / 'manage.py')]
    subprocess.run(manage + ['migrate', '--noinput', '-v', '0'], env=env, cwd=ROOT, check=True)
    subprocess.run(manage + ['shell', '-c', "exec(open('e2e/seed_local.py', encoding='utf-8').read(), {})"],
                   env=env, cwd=ROOT, check=True)
    log = (tmp / 'server.log').open('w')
    process = subprocess.Popen(manage + ['runserver', f'127.0.0.1:{port}', '--noreload'],
                               env=env, cwd=ROOT, stdout=log, stderr=log)
    url = f'http://127.0.0.1:{port}'
    try:
        for _ in range(100):
            try:
                urllib.request.urlopen(f'{url}/accounts/login/', timeout=2).read(1)
                break
            except OSError:
                time.sleep(0.2)
        answers = json.loads((tmp / 'answers.json').read_text())
        yield url, answers
    finally:
        process.terminate()
        process.wait(timeout=10)
        log.close()


@pytest.fixture(scope='module')
def site(browser, server):
    url, answers = server
    context = browser.new_context(base_url=url, viewport={'width': 1280, 'height': 900})
    page = context.new_page()
    page.errors = []
    page.on('pageerror', lambda error: page.errors.append(str(error)))
    page.goto('/accounts/login/')
    page.fill('#login-username', 'e2e_student')
    page.fill('#password-field', PASSWORD)
    page.click('button[type=submit]:has-text("เข้าสู่ระบบ")')
    expect(page).to_have_url(re.compile('/courses/student/'))
    page.answers = answers
    yield page
    context.close()


def answer_all_and_submit(page, count):
    cards = page.locator('form .quiz-question-card')
    expect(cards).to_have_count(count)
    for index in range(count):
        card = cards.nth(index)
        name = card.locator('input[type=radio]').first.get_attribute('name')
        question = name.removeprefix('question_')
        if question in page.answers:
            card.locator(f'input[value="{page.answers[question]}"]').check()
        else:
            card.locator('input[type=radio]').first.check()
    page.get_by_role('button', name='ส่งคำตอบ').click()
    expect(page.get_by_text(f'จาก {count} ข้อ').first).to_be_visible()


def open_lesson(page, unit, part=0):
    page.goto('/courses/student/')
    page.locator('.card-course', has_text=f'หน่วยที่ {unit} ').locator('a.list-group-item').nth(part).click()
    expect(page).to_have_url(re.compile(r'/courses/lessons/\d+/'))


def watch_to_end(page):
    video = page.locator('#html5-player')
    page.wait_for_function("document.querySelector('#html5-player').readyState > 0")
    video.evaluate('v => { v.muted = true; return v.play(); }')
    page.wait_for_function("document.querySelector('#html5-player').ended", timeout=40_000)


def win_boss(page):
    lesson = re.search(r'lessons/(\d+)', page.url).group(1)
    page.goto(f'/exams/lesson/{lesson}/boss-battle/')
    correct = {str(choice) for choice in page.answers.values()}
    end = page.locator('#boss-end-title')
    choices = page.locator('#boss-choices button:visible:not([disabled])')
    with page.expect_response(lambda r: r.url.endswith('/boss-battle/finish/'), timeout=90_000):
        while True:
            page.wait_for_function(
                """() => document.querySelector('#boss-end-title').offsetParent
                    || [...document.querySelectorAll('#boss-choices button')].some(b => b.offsetParent && !b.disabled)""",
            )
            if end.is_visible():
                break
            ids = choices.evaluate_all('els => els.map(el => el.dataset.choiceId)')
            button = page.locator(f'#boss-choices button[data-choice-id="{next(i for i in ids if i in correct)}"]')
            button.click()
            expect(button.and_(choices)).to_have_count(0)
    expect(end).to_contain_text('ชนะแล้ว')


def test_everything_is_locked_before_the_pretest(site):
    open_lesson(site, 1)
    expect(site.locator('.video-locked-overlay')).to_be_visible()
    expect(site.get_by_test_id('final-exam-card')).to_contain_text('(0/6)')
    lesson = re.search(r'lessons/(\d+)', site.url).group(1)
    for kind in ('posttest', 'retest'):
        assert site.request.get(f'/exams/lesson/{lesson}/{kind}/take/').status == 403, kind


def test_pretest_has_all_thirty_questions(site):
    site.goto('/courses/student/')
    card = site.get_by_test_id('pretest-card')
    expect(card).to_contain_text('30 ข้อ')
    card.get_by_role('link', name='เริ่มทำแบบทดสอบ').click()
    answer_all_and_submit(site, 30)
    expect(site.get_by_text('แบบทดสอบก่อนเรียนไม่แสดงเฉลย')).to_be_visible()
    open_lesson(site, 6)
    expect(site.locator('.video-locked-overlay')).to_have_count(0)


def test_answer_files_cannot_be_downloaded(site):
    for path in ('exam/lesson1.docx', 'pretest/pretest.docx'):
        assert site.request.get(f'/media/{path}').status == 403, path


def test_video_cannot_be_skipped(site):
    open_lesson(site, 1)
    site.wait_for_function("document.querySelector('#html5-player').readyState > 0")
    video = site.locator('#html5-player')
    video.evaluate('v => { v.currentTime = 6.8; }')
    site.wait_for_function("!document.querySelector('#html5-player').seeking")
    assert video.evaluate('v => v.currentTime') < 2
    expect(site.locator('#posttest-start')).to_be_hidden()


def test_unit_quiz_pops_up_when_the_video_ends(site):
    open_lesson(site, 1)
    watch_to_end(site)
    modal = site.locator('#unitQuizModal')
    expect(modal).to_be_visible()
    expect(modal).to_contain_text('10 ข้อ')
    expect(site.locator('#posttest-start')).to_be_visible()
    modal.get_by_role('link', name='ทำแบบทดสอบท้ายหน่วย').click()
    answer_all_and_submit(site, 10)


def test_final_posttest_stays_locked_until_all_six_units(site):
    open_lesson(site, 1)
    win_boss(site)
    site.goto('/courses/student/')
    card = site.get_by_test_id('final-exam-card')
    expect(card).to_contain_text('(1/6)')
    expect(card.get_by_role('link', name='เริ่มทำแบบทดสอบหลังเรียน')).to_have_count(0)


def test_final_posttest_opens_after_six_units(site):
    for unit in range(2, 7):
        open_lesson(site, unit)
        lesson_url = site.url
        watch_to_end(site)
        if unit == 3:
            # The quiz waits for the second part of the unit.
            expect(site.locator('#posttest-start')).to_be_hidden()
            expect(site.locator('#unitQuizModal')).to_be_hidden()
            open_lesson(site, unit, part=1)
            watch_to_end(site)
        site.locator('#unitQuizModal').get_by_role('link', name='ทำแบบทดสอบท้ายหน่วย').click()
        answer_all_and_submit(site, 10)
        site.goto(lesson_url)
        win_boss(site)
    site.goto('/courses/student/')
    card = site.get_by_test_id('final-exam-card')
    expect(card).to_contain_text('เรียนครบแล้ว')
    card.get_by_role('link', name='เริ่มทำแบบทดสอบหลังเรียน').click()
    answer_all_and_submit(site, 30)
    site.goto('/courses/student/')
    expect(site.get_by_test_id('final-exam-card')).to_contain_text('30/30')
    expect(site.get_by_text('ครบแล้ว', exact=True)).to_have_count(7)  # 6 units, 7 lessons


@pytest.mark.skipif(os.environ.get('E2E_SKIP_CODE_RUN') == '1', reason='E2E_SKIP_CODE_RUN=1')
def test_code_room_runs_csharp_with_thai_input(site):
    site.goto('/courses/code-room/')
    expect(site.locator('#code-lang')).to_have_value('csharp')
    site.fill('#code-editor', (
        'using System;\nclass Program { static void Main() '
        '{ Console.WriteLine("สวัสดี " + Console.ReadLine()); } }'
    ))
    site.fill('#code-stdin', 'สมชาย')
    site.locator('#code-editor').press('Control+Enter')
    expect(site.locator('#code-output')).to_contain_text('สวัสดี สมชาย', timeout=60_000)
    expect(site.locator('#code-status')).to_contain_text('Accepted')


@pytest.mark.parametrize('width', [1280, 390])
def test_pages_do_not_scroll_sideways(site, width):
    site.set_viewport_size({'width': width, 'height': 844})
    for path in ('/courses/student/', '/courses/code-room/', '/exams/boss-battles/', None):
        if path:
            site.goto(path)
        else:
            site.goto('/courses/student/')
            site.locator('.card-course a.list-group-item').first.click()
            site.wait_for_load_state()
        overflow = site.evaluate('() => document.documentElement.scrollWidth - window.innerWidth')
        assert overflow <= 0, f'{path or "lesson"} at {width}px'
        site.screenshot(path=f'test-results/{width}-{(path or "lesson").strip("/").replace("/", "-")}.png', full_page=True)


def test_no_javascript_errors(site):
    assert site.errors == []
