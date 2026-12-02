(function () {
  const langs = JSON.parse(document.getElementById('code-languages').textContent);
  const $ = (id) => document.getElementById(id);
  const select = $('code-lang'), editor = $('code-editor'), out = $('code-output'), status = $('code-status');
  const runBtn = $('code-run');
  const csrf = (document.cookie.match(/csrftoken=([^;]+)/) || [])[1] || '';
  const key = (l) => 'coderoom:' + l;

  function load() {
    editor.value = localStorage.getItem(key(select.value)) || langs[select.value].starter;
  }
  select.addEventListener('change', load);
  editor.addEventListener('input', () => localStorage.setItem(key(select.value), editor.value));
  $('code-reset').addEventListener('click', () => {
    localStorage.removeItem(key(select.value));
    load();
  });
  editor.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
      e.preventDefault();
      if (!runBtn.disabled) runBtn.click();
    } else if (e.key === 'Enter' && !e.isComposing) {
      e.preventDefault();
      const start = editor.selectionStart;
      const line = editor.value.slice(0, start).split('\n').pop();
      const indent = line.match(/^ */)[0] + (/[{:]\s*$/.test(line) ? '    ' : '');
      editor.setRangeText('\n' + indent, start, editor.selectionEnd, 'end');
      editor.dispatchEvent(new Event('input'));
    } else if (e.key === 'Tab') {
      e.preventDefault();
      const s = editor.selectionStart;
      editor.setRangeText('    ', s, editor.selectionEnd, 'end');
      editor.dispatchEvent(new Event('input'));
    }
  });

  runBtn.addEventListener('click', async () => {
    runBtn.disabled = true;
    status.textContent = 'กำลังรัน...';
    out.textContent = '';
    try {
      const res = await fetch(runBtn.dataset.url || window.location.pathname + 'run/', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrf },
        body: JSON.stringify({ language: select.value, code: editor.value, stdin: $('code-stdin').value }),
      });
      const data = await res.json();
      if (!res.ok) {
        status.textContent = 'ผิดพลาด';
        out.textContent = data.error || 'เกิดข้อผิดพลาด';
      } else {
        status.textContent = data.status + (data.time ? ' · ' + data.time + ' วิ' : '');
        out.textContent = [data.compile_output, data.stderr, data.stdout].filter(Boolean).join('\n') || '(ไม่มีผลลัพธ์)';
      }
    } catch (err) {
      status.textContent = 'ผิดพลาด';
      out.textContent = 'ไม่สามารถติดต่อเซิร์ฟเวอร์ได้';
    } finally {
      runBtn.disabled = false;
    }
  });

  load();
})();
