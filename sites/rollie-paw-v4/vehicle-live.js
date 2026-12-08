(() => {
  const byId = id => document.getElementById(id);
  const camera = byId('camera-image');
  const box = byId('detection-box');
  const kind = byId('detected-kind');
  const phase = byId('phase-title');
  const moves = ['■ 정지', '← 좌회전', '→ 우회전', '↑ 전진', '↓ 후진', '✓ 수거 요청'];
  const visionTasks = ['정지 요청', '정렬 요청', '정렬 요청', '이동 요청', '이동 요청', '수거 요청'];
  const tasks = { IDLE: '대기', MOVE: '이동', ALIGN: '정렬', STOP: '정지', COLLECT: '수거 중', VERIFY: '재확인' };
  const labels = { stool: '분변', urine: '소변' };
  const history = [];
  let current = null;

  byId('scenario-panel').hidden = true;
  byId('settings-toggle').hidden = true;
  document.querySelector('.app-preview').textContent = 'USB 라이브';
  camera.removeAttribute('src');
  camera.alt = '';
  byId('tof-empty').textContent = '거리 데이터 대기 중';

  function renderVehicle(vehicle) {
    let task = '차량 상태 대기';
    if (vehicle?.configured === false) {
      task = current ? (visionTasks[current.sig] ?? '대기') : '카메라 연결 대기';
    } else if (vehicle?.connected) {
      task = tasks[vehicle.task] ?? task;
    } else if (vehicle) {
      task = '차량 연결 대기';
    }
    if (phase.textContent !== task) phase.textContent = task;
  }

  function renderCamera(frame) {
    if (frame) {
      camera.src = 'data:image/jpeg;base64,' + frame.jpeg;
      camera.alt = 'Nicla Vision 실시간 카메라';
    } else {
      camera.removeAttribute('src');
      camera.alt = '';
    }
    const detected = (frame?.target_kinds ?? []).filter(name => labels[name]);
    const detection = frame ? detected.map(name => labels[name]).join(' · ') || '없음' : '—';
    if (kind.textContent !== detection) kind.textContent = detection;
    kind.dataset.kind = detected.length ? detected[0] : 'empty';
    const movement = moves[frame?.sig];
    byId('movement-label').textContent = movement ?? '';
    byId('movement-badge').hidden = !movement;
    const bounds = frame?.selected?.[0]?.bbox;
    box.hidden = !bounds || !frame.w || !frame.h;
    if (!box.hidden) {
      const [x, y, w, h] = bounds;
      Object.assign(box.style, { left: `${100 * x / frame.w}%`, top: `${100 * y / frame.h}%`,
        width: `${100 * w / frame.w}%`, height: `${100 * h / frame.h}%` });
    }

    const distance = frame?.tof_mm;
    const valid = Number.isFinite(distance) && distance > 0;
    byId('tof-value').textContent = valid ? distance : '—';
    byId('tof-unit').hidden = !valid;
    byId('tof-trend').hidden = !valid;
    byId('tof-empty').hidden = valid;
    if (valid) {
      const now = performance.now();
      history.push([now, distance]);
      while (history.length && now - history[0][0] > 15000) history.shift();
      const values = history.map(([, mm]) => mm);
      const min = Math.min(...values) - 5;
      const max = Math.max(...values) + 5;
      const points = history.map(([t, mm]) => [242 - (now - t) / 15000 * 240, 29 - (mm - min) / (max - min) * 21]);
      const graph = byId('tof-trend');
      graph.querySelector('svg').setAttribute('aria-label', '최근 15초 ToF 거리 그래프');
      graph.querySelector('small').textContent = '최근 15초';
      graph.querySelector('polyline').setAttribute('points', points.map(point => point.join(',')).join(' '));
      graph.querySelector('circle').setAttribute('cy', points[points.length - 1][1]);
    } else {
      history.length = 0;
    }
  }

  async function get(path) {
    const response = await fetch(path, { cache: 'no-store', signal: AbortSignal.timeout(1000) });
    if (response.status === 204) return undefined;
    return response.ok ? response.json() : null;
  }

  async function refresh() {
    const after = current ? '?after=' + current.version : '';
    const [frame, vehicle] = await Promise.all([
      get('/api/v3/frame' + after).catch(() => null),
      get('/api/vehicle/state').catch(() => null),
    ]);
    if (frame !== undefined) {
      current = frame?.connected ? frame : null;
      renderCamera(current);
    }
    renderVehicle(vehicle);
    setTimeout(refresh, 125);
  }

  renderCamera(null);
  refresh();
})();
