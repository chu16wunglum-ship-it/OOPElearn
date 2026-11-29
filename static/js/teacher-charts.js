(function () {
  if (typeof Chart === 'undefined') return;
  const read = (id) => JSON.parse(document.getElementById(id).textContent);

  const score = read('score-chart-data');
  new Chart(document.getElementById('score-chart'), {
    type: 'bar',
    data: {
      labels: score.labels,
      datasets: [
        { label: 'ก่อนเรียน', data: score.pre, backgroundColor: '#a5b4fc', borderRadius: 4 },
        { label: 'หลังเรียน', data: score.post, backgroundColor: '#4f46e5', borderRadius: 4 },
        ...(score.during && score.during.some((v) => v !== null)
          ? [{ label: 'ระหว่างเรียน (เฉลี่ย %)', data: score.during, backgroundColor: '#34d399', borderRadius: 4 }]
          : []),
      ],
    },
    options: {
      responsive: true, maintainAspectRatio: false,
      scales: { y: { beginAtZero: true, max: 100, title: { display: true, text: 'คะแนนเฉลี่ย (%)' } } },
      plugins: { legend: { position: 'bottom' } },
    },
  });

  const login = read('login-chart-data');
  new Chart(document.getElementById('login-chart'), {
    type: 'line',
    data: {
      labels: login.labels,
      datasets: [
        { label: 'จำนวนครั้งที่เข้าใช้', data: login.logins, borderColor: '#4f46e5', backgroundColor: 'rgba(79,70,229,.12)', fill: true, tension: .3 },
        { label: 'จำนวนนักเรียน (คน)', data: login.users, borderColor: '#f59e0b', tension: .3 },
      ],
    },
    options: {
      responsive: true, maintainAspectRatio: false,
      scales: { y: { beginAtZero: true, ticks: { precision: 0 } } },
      plugins: { legend: { position: 'bottom' } },
    },
  });
})();
