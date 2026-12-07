const byId = id => document.getElementById(id);
const canvas = byId('liveCanvas');
const context = canvas.getContext('2d');
const layers = [...document.querySelectorAll('[data-layer]')];
const pill = byId('connectionPill');
const chip = document.querySelector('.live-chip');
const capture = byId('captureButton');

const commands = [
  ['정지', '차량에 정지를 요청합니다.'],
  ['좌회전', '대상을 정렬하기 위해 왼쪽으로 돌도록 요청합니다.'],
  ['우회전', '대상을 정렬하기 위해 오른쪽으로 돌도록 요청합니다.'],
  ['전진', '대상 쪽으로 전진하도록 요청합니다.'],
  ['후진', '대상과의 위치를 맞추기 위해 뒤로 이동하도록 요청합니다.'],
  ['수거 요청', '정렬 조건을 충족했습니다. 롤러 구동과 수거는 UNO가 제어합니다.'],
];
const phases = {
  acquire: '대상 확인 중',
  search: '대상 탐색 중',
  track: '대상 추적 중',
  coast: '직전 명령 유지 중',
  lost: '대상을 놓침',
};

let layer = 'roi';
let current = null;

function setText(element, value) {
  if (element.textContent !== value) element.textContent = value;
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
}

function showStatus(frame) {
  const connected = Boolean(frame);
  pill.dataset.connected = chip.dataset.connected = String(connected);
  setText(pill.querySelector('span'), connected ? 'v3 · USB 연결' : 'v3 · USB 대기');
  setText(pill.querySelector('small'), connected ? `${frame.fps.toFixed(1)} FPS · 프레임 ${frame.seq}` : '실시간 영상 수신 대기');
  setText(chip.querySelector('span'), connected ? `${frame.w} × ${frame.h}` : '대기');
  byId('liveWaiting').hidden = connected;
  capture.disabled = !connected;

  const hasTarget = Boolean(frame?.selected?.length);
  const state = connected ? (hasTarget ? '분변 1개 추적 중' : '선택된 분변 없음') : 'Nicla Vision 연결 대기';
  const [command, description] = commands[frame?.sig] ?? ['—', connected ? '명령 데이터가 없습니다.' : '영상과 명령이 수신되면 표시됩니다.'];
  const error = frame?.steer?.err;
  setText(byId('statusTitle'), state);
  setText(byId('statusBadge'), connected ? (phases[frame.steer?.phase] ?? '수신 중') : '대기');
  setText(byId('stageTarget'), hasTarget ? '분변 1개' : '—');
  setText(byId('stagePosition'), error ? `ΔX ${error[0]} · ΔY ${error[1]} px` : '—');
  setText(byId('stageStability'), command);
  setText(byId('planTitle'), command);
  setText(byId('planConfidence'), commands[frame?.sig] ? `UART ${frame.sig}` : 'UART —');
  setText(byId('planStrategy'), description);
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

document.title = 'Nicla Cleaner · v3 라이브';
byId('liveFrame').hidden = false;
setText(byId('planPriority'), 'Nicla → UNO 명령');
setText(byId('stageStability').previousElementSibling, 'UNO에 보낸 명령');
setText(byId('stagePosition').previousElementSibling, '정렬 오차');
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
  await poll();
  setTimeout(refresh, 125);
}

refresh();
