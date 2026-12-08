const byId = id => document.getElementById(id);
const canvas = byId('liveCanvas');
const context = canvas.getContext('2d');
const layers = [...document.querySelectorAll('[data-layer]')];
const pill = byId('connectionPill');
const capture = byId('captureButton');
const hud = byId('driveHud');
const chart = byId('tofChart');
const chartWindow = 15000;
const readings = [];

const commands = [
  ['정지', '■'],
  ['좌회전', '←'],
  ['우회전', '→'],
  ['전진', '↑'],
  ['후진', '↓'],
  ['수거 요청', '✓'],
];
const phases = {
  acquire: '대상 확인',
  search: '탐색',
  track: '정렬',
  coast: '대상 재확인',
  lost: '탐색',
};
const motionPhases = { 1: '정렬', 2: '정렬', 3: '이동', 4: '이동', 5: '수거 요청' };
const vehicleTasks = { IDLE: '대기', MOVE: '이동', ALIGN: '정렬', STOP: '정지', COLLECT: '수거 중', VERIFY: '재확인' };
const detectionLabels = { stool: '분변', urine: '소변' };

let layer = 'roi';
let current = null;
let visionTask = '카메라 연결 대기';

function setText(element, value) {
  if (element.textContent !== value) element.textContent = value;
}

function drawTof(frame) {
  const now = performance.now();
  const mm = Number.isFinite(frame?.tof_mm) && frame.tof_mm > 0 ? frame.tof_mm : null;
  if (frame) readings.push([now, mm]);
  else readings.length = 0;
  while (readings.length && readings[0][0] < now - chartWindow) readings.shift();
  setText(byId('tofValue'), mm === null ? '—' : `${mm} mm`);

  const ctx = chart.getContext('2d');
  const values = readings.map(([, value]) => value).filter(value => value !== null);
  const left = 48;
  const right = chart.width - 12;
  const top = 12;
  const bottom = chart.height - 13;
  ctx.clearRect(0, 0, chart.width, chart.height);
  ctx.font = '17px system-ui, sans-serif';
  ctx.fillStyle = '#91a6aa';
  if (!values.length) {
    ctx.textAlign = 'center';
    ctx.fillText('ToF 데이터 대기 중', chart.width / 2, chart.height / 2);
    return;
  }

  const min = Math.max(0, Math.floor((Math.min(...values) - 5) / 20) * 20);
  const max = Math.max(min + 40, Math.ceil((Math.max(...values) + 5) / 20) * 20);
  const x = time => right - (now - time) * (right - left) / chartWindow;
  const y = value => bottom - (value - min) * (bottom - top) / (max - min);
  const gridValues = [min, (min + max) / 2, max];
  ctx.textAlign = 'right';
  ctx.textBaseline = 'middle';
  ctx.strokeStyle = '#283b40';
  ctx.lineWidth = 1;
  ctx.beginPath();
  for (const value of gridValues) {
    ctx.fillText(String(value), left - 6, y(value));
    ctx.moveTo(left, y(value));
    ctx.lineTo(right, y(value));
  }
  for (const seconds of [0, 5, 10, 15]) {
    const gridX = x(now - seconds * 1000);
    ctx.moveTo(gridX, top);
    ctx.lineTo(gridX, bottom);
  }
  ctx.stroke();

  ctx.strokeStyle = ctx.fillStyle = '#78d8b1';
  ctx.lineWidth = 3;
  ctx.beginPath();
  let previous = null;
  for (const [time, value] of readings) {
    if (value !== null) {
      if (previous !== null && time - previous < 1000) ctx.lineTo(x(time), y(value));
      else ctx.moveTo(x(time), y(value));
    }
    previous = value === null ? null : time;
  }
  ctx.stroke();
  if (mm !== null) {
    ctx.beginPath();
    ctx.arc(x(now), y(mm), 4, 0, Math.PI * 2);
    ctx.fill();
  }
}

function drawCross(point, color) {
  if (!point) return;
  const [x, y] = point;
  context.strokeStyle = color;
  context.beginPath();
  context.moveTo(x - 4, y);
  context.lineTo(x + 4, y);
  context.moveTo(x, y - 4);
  context.lineTo(x, y + 4);
  context.stroke();
}

function drawRoller(roller) {
  if (!roller) return;
  const color = roller.stop_requested ? '#ff8a80' : '#83bcff';
  context.save();
  context.beginPath();
  context.moveTo(...roller.trigger_line[0]);
  context.lineTo(...roller.trigger_line[1]);
  context.strokeStyle = '#182235';
  context.lineWidth = 4.5;
  context.stroke();
  context.strokeStyle = color;
  context.lineWidth = 2;
  context.stroke();
  context.restore();
}

function drawFrame() {
  context.clearRect(0, 0, canvas.width, canvas.height);
  if (!current) return;
  const { frame, image } = current;
  if (canvas.width !== image.naturalWidth || canvas.height !== image.naturalHeight) {
    canvas.width = image.naturalWidth;
    canvas.height = image.naturalHeight;
  }
  context.drawImage(image, 0, 0);
  if (layer === 'raw') return;
  const selected = frame.selected?.[0];
  const box = layer === 'fomo' ? selected?.fomo_bbox : selected?.bbox;
  context.strokeStyle = layer === 'fomo' ? '#57d6ff' : '#6ded8f';
  context.lineWidth = 2;
  if (box) context.strokeRect(...box);
  drawCross(frame.steer?.target, '#ffd579');
  drawCross(frame.steer?.lock, '#ffffff');
  if (layer === 'roi') drawRoller(frame.roller_contact);
}

function showStatus(frame) {
  const connected = Boolean(frame);
  pill.dataset.connected = String(connected);
  setText(pill.querySelector('span'), connected ? (frame.diagnostic ? 'v3 · USB 진단' : 'v3 · USB 연결') : 'v3 · USB 대기');
  setText(pill.querySelector('small'), connected ? `${frame.fps.toFixed(1)} FPS · 프레임 ${frame.seq}` : '실시간 영상 수신 대기');
  byId('liveWaiting').hidden = connected;
  capture.disabled = !connected;

  const targetKinds = Object.keys(detectionLabels).filter(kind => frame?.target_kinds?.includes(kind));
  const state = !connected ? '카메라 연결 대기' : !targetKinds.length ? '탐색' :
    frame.roller_contact?.stop_requested ? '정지선 도달' :
    (motionPhases[frame.sig] ?? phases[frame.steer?.phase] ?? '대상 확인');
  const command = Number.isInteger(frame?.sig) ? commands[frame.sig] : undefined;
  hud.hidden = !command;
  if (command) {
    hud.dataset.sig = frame.sig;
    setText(byId('driveHudSource'), `Nicla → UNO · UART ${frame.sig}`);
    setText(byId('driveHudLabel'), command[0]);
    setText(byId('driveHudSymbol'), command[1]);
  }
  const error = frame?.steer?.err;
  visionTask = state;
  const target = byId('liveTarget');
  setText(target, connected ? targetKinds.map(kind => detectionLabels[kind]).join(' · ') || '없음' : '—');
  setText(byId('liveError'), error ? `X ${error[0]} / Y ${error[1]} px` : '—');
  drawTof(frame);
}

function selectLayer(name) {
  layer = name;
  for (const button of layers) {
    const selected = button.dataset.layer === name;
    button.classList.toggle('active', selected);
    button.setAttribute('aria-pressed', String(selected));
  }
  drawFrame();
}

async function pollVehicle() {
  try {
    const response = await fetch('/api/vehicle/state', { cache: 'no-store', signal: AbortSignal.timeout(1200) });
    if (response.ok) {
      const vehicle = await response.json();
      if (vehicle.configured !== false) {
        return vehicle.connected ? (vehicleTasks[vehicle.task] ?? '차량 상태 대기') : '차량 연결 대기';
      }
    }
  } catch {
    return '상태 수신 대기';
  }
  return null;
}

async function poll() {
  try {
    const after = current ? `?after=${current.frame.version}` : '';
    const response = await fetch(`/api/v3/frame${after}`, { cache: 'no-store', signal: AbortSignal.timeout(1200) });
    if (response.status === 204) return;
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const frame = await response.json();
    if (frame.connected) {
      const image = new Image();
      image.src = `data:image/jpeg;base64,${frame.jpeg}`;
      await image.decode();
      current = { frame, image };
    } else {
      current = null;
    }
  } catch {
    current = null;
  }
  showStatus(current?.frame);
  drawFrame();
}

document.title = 'Rollie Paw · v3 라이브';
const brand = document.querySelector('.brand');
brand.setAttribute('aria-label', 'Rollie Paw');
setText(brand.querySelector('strong'), 'Rollie Paw');
setText(brand.querySelector('div:last-child > span'), 'NICLA VISION');
byId('liveFrame').hidden = false;
byId('tofCard').hidden = false;
byId('liveReadings').hidden = false;
byId('liveTarget').parentElement.hidden = false;
document.querySelector('.status-heading .live-status-label[hidden]').hidden = false;
setText(layers.find(button => button.dataset.layer === 'roi'), '검출 박스');
capture.title = '현재 영상과 박스 PNG 저장';
layers.find(button => button.dataset.layer === 'fomo').title = 'v3가 선택한 대상의 FOMO 셀';
layers.find(button => button.dataset.layer === 'roi').title = 'v3가 선택한 대상의 최종 박스';
for (const button of layers) button.addEventListener('click', () => selectLayer(button.dataset.layer));
capture.addEventListener('click', () => {
  if (!current) return;
  const download = document.createElement('a');
  download.download = `nicla-v3-${current.frame.seq}.png`;
  download.href = canvas.toDataURL('image/png');
  download.click();
});
selectLayer(layer);
showStatus();

async function refresh() {
  const [, vehicleTask] = await Promise.all([poll(), pollVehicle()]);
  setText(byId('statusTitle'), vehicleTask ?? visionTask);
  setTimeout(refresh, 125);
}

refresh();
