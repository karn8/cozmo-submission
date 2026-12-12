const settings = document.querySelector('#settings');
const country = document.querySelector('#country');
const currency = document.querySelector('#currency');
const start = document.querySelector('#start');
const finish = document.querySelector('#finish');
const muteMic = document.querySelector('#mute-mic');
const status = document.querySelector('#status');
const startupStatus = document.querySelector('#startup-status');
const startupMessage = document.querySelector('#startup-message');
const preview = document.querySelector('#preview');
const savedPreview = document.querySelector('#saved-preview');
const viewfinderEmpty = document.querySelector('#viewfinder-empty');
const evidence = document.querySelector('#evidence');
const frameCount = document.querySelector('#frame-count');
const lastFrame = document.querySelector('#last-frame');
const manifest = document.querySelector('#manifest');
const bookDetections = document.querySelector('#book-detections');
const lastSweep = document.querySelector('#last-sweep');
const conversation = document.querySelector('#conversation');
const conversationPanel = document.querySelector('#conversation-panel');
const liveTranscript = document.querySelector('#live-transcript');
const voiceGuide = document.querySelector('#voice-guide');
const liveCamera = document.querySelector('#live-camera');
const voiceLabel = document.querySelector('#voice-state');
const voiceCaption = document.querySelector('#voice-caption');
const captureHint = document.querySelector('#capture-hint');
const canvas = document.createElement('canvas');
let sweep;

const voiceLabels = {
  idle: 'Ready to talk',
  connecting: 'Connecting',
  welcoming: 'Getting ready to say hello',
  listening: 'Listening',
  muted: 'Microphone muted',
  thinking: 'Thinking',
  speaking: 'Speaking',
  saving: 'Saving evidence',
  finished: 'Walkthrough complete',
  offline: 'Disconnected',
};

function voiceState(state) {
  if (state === 'listening' && sweep?.micMuted) state = 'muted';
  if (voiceGuide.dataset.voice === state) return;
  voiceGuide.dataset.voice = state;
  voiceLabel.textContent = voiceLabels[state];
}

function showStartup(message = '') {
  startupMessage.textContent = message;
  startupStatus.hidden = !message;
}

function captureStatus(message, state = '') {
  status.textContent = message;
  status.dataset.state = state;
}

function showFrame(id, count, ref) {
  frameCount.textContent = count + (count === 1 ? ' frame saved' : ' frames saved');
  if (!ref) return;
  lastFrame.href = `/evidence/${id}/${ref}`;
  lastFrame.hidden = false;
}

function showEvidenceLinks(id, hasDetections) {
  manifest.href = `/evidence/${id}/manifest.json`;
  manifest.hidden = false;
  bookDetections.href = `/evidence/${id}/book_detections.json`;
  bookDetections.hidden = !hasDetections;
}

function showSavedPreview() {
  if (lastFrame.hidden) return;
  savedPreview.src = lastFrame.href;
  savedPreview.hidden = false;
  viewfinderEmpty.hidden = true;
}

function showLastSweep(id) {
  if (!/^[a-f0-9]{32}$/.test(id)) return;
  lastSweep.href = '/?sweep=' + id;
  lastSweep.hidden = false;
}

function forgetSweep(id) {
  try {
    if (localStorage.getItem('cozmo.lastSweep') === id) localStorage.removeItem('cozmo.lastSweep');
  } catch {}
  if (lastSweep.getAttribute('href') === '/?sweep=' + id) {
    lastSweep.hidden = true;
    lastSweep.removeAttribute('href');
  }
}

async function showStoredSweep() {
  try {
    const id = localStorage.getItem('cozmo.lastSweep');
    if (!/^[a-f0-9]{32}$/.test(id)) return;
    const response = await fetch(`/evidence/${id}/manifest.json`, { cache: 'no-store' });
    if (response.status === 404) forgetSweep(id);
    else if (response.ok && localStorage.getItem('cozmo.lastSweep') === id) showLastSweep(id);
  } catch {}
}

function marketLabel(saved = {}) {
  const savedCountry = saved.country ?? country.value;
  const savedCurrency = saved.currency ?? currency.value;
  const option = [...country.options].find(choice => choice.value === savedCountry);
  return [option && option.value ? option.textContent : savedCountry, savedCurrency].filter(Boolean).join(' · ');
}

function rememberSweep(id) {
  history.replaceState(null, '', '/?sweep=' + id);
  try { localStorage.setItem('cozmo.lastSweep', id); } catch {}
  showLastSweep(id);
}

async function restoreSweep(id) {
  if (!/^[a-f0-9]{32}$/.test(id)) return;
  const base = '/evidence/' + id + '/';
  try {
    const [saved, books] = await Promise.all([
      fetch(base + 'manifest.json', { cache: 'no-store' }),
      fetch(base + 'book_detections.json', { cache: 'no-store' }),
    ]);
    if (saved.status === 404) {
      forgetSweep(id);
      if (!sweep && new URLSearchParams(location.search).get('sweep') === id) {
        history.replaceState(null, '', '/');
        captureStatus('Saved walkthrough unavailable');
      }
      return;
    }
    if (!saved.ok) throw new Error('Could not open that walkthrough.');
    const { sweep: market, frames, completed, events = [], shelf_map = [] } = await saved.json();
    if (market.country === 'EN' && market.currency === 'GBP') market.country = 'GB';
    const detections = books.ok ? await books.json() : [];
    if (sweep) return;
    inventory.openSweep(id);
    sweepViews.open(id, marketLabel(market), completed
      ? 'Review the evidence and confirm inventory items.'
      : 'The walkthrough ended early. Review the saved evidence.');
    sweepViews.addFrames(frames);
    sweepViews.addDetections(detections);
    sweepViews.showShelfMap(shelf_map);
    conversation.replaceChildren();
    const savedConversation = { turns: new Map() };
    for (const event of events) {
      if (event.type === 'hint_requested' || event.type === 'voice_note') sweepViews.addNote(event);
      if (event.type === 'transcript') addTranscript(savedConversation, { ...event, finished: true });
    }
    for (const frame of frames) inventory.addFrame(frame.frame_ref, frame.elapsed_ms);
    claim.open(id, frames);
    if (detections.length) inventory.showDetections(detections);
    else inventory.finishDetections();
    evidence.hidden = false;
    for (const control of [country, currency]) {
      control.value = market[control.id] ?? '';
      if (control.selectedIndex === -1) control.value = '';
    }
    showFrame(id, frames.length, frames.at(-1)?.frame_ref);
    showSavedPreview();
    showEvidenceLinks(id, detections.length > 0);
    captureStatus('Saved walkthrough');
    voiceState('finished');
    voiceCaption.textContent = 'Start a new walkthrough to use the live guide.';
  } catch {
    if (!sweep) captureStatus('Could not open that walkthrough.', 'error');
  }
}

function send(session, message) {
  if (session.socket?.readyState === WebSocket.OPEN) {
    session.socket.send(JSON.stringify(message));
  }
}

function toBase64(buffer) {
  const bytes = new Uint8Array(buffer);
  return btoa(String.fromCharCode(...bytes));
}

function sendFrame(session) {
  if (session.framePending || !preview.videoWidth || session.socket.bufferedAmount > 256_000) return;
  const scale = Math.min(1, 1920 / Math.max(preview.videoWidth, preview.videoHeight));
  canvas.width = Math.round(preview.videoWidth * scale);
  canvas.height = Math.round(preview.videoHeight * scale);
  canvas.getContext('2d').drawImage(preview, 0, 0, canvas.width, canvas.height);
  let jpeg = canvas.toDataURL('image/jpeg', 0.82).split(',')[1];
  if (jpeg.length > 680_000) jpeg = canvas.toDataURL('image/jpeg', 0.6).split(',')[1];
  if (jpeg.length > 680_000) return;
  session.framePending = true;
  send(session, { type: 'frame', data: jpeg });
}

function playAudio(session, encoded) {
  const bytes = Uint8Array.from(atob(encoded), character => character.charCodeAt(0));
  const pcm = new Int16Array(bytes.buffer);
  if (!pcm.length) return;
  const audio = session.audio;
  const buffer = audio.createBuffer(1, pcm.length, 24_000);
  const channel = buffer.getChannelData(0);
  for (let i = 0; i < pcm.length; i++) channel[i] = pcm[i] / 32768;
  const source = audio.createBufferSource();
  source.buffer = buffer;
  source.connect(audio.destination);
  const startAt = Math.max(audio.currentTime, session.playAt);
  session.welcomePending = false;
  session.replyComplete = false;
  clearTimeout(session.welcomeTimer);
  showStartup();
  session.speaking.add(source);
  source.onended = () => {
    session.speaking.delete(source);
    if (sweep !== session || session.speaking.size) return;
    liveCamera.removeAttribute('data-speaking');
    if (session.capturing && session.replyComplete) voiceState('listening');
  };
  source.start(startAt);
  session.playAt = startAt + buffer.duration;
  liveCamera.setAttribute('data-speaking', '');
  voiceState('speaking');
}

function stopAudio(session) {
  for (const source of session.speaking) source.stop();
  session.speaking.clear();
  session.playAt = 0;
  liveCamera.removeAttribute('data-speaking');
}

function addTranscript(session, { speaker, text, finished }) {
  let line = session.turns.get(speaker);
  if (!line && text) {
    line = document.createElement('li');
    const label = document.createElement('strong');
    label.textContent = speaker === 'guide' ? 'Guide ' : 'You ';
    line.append(label);
    conversation.append(line);
    session.turns.set(speaker, line);
    if (speaker === 'guide') voiceCaption.textContent = '';
  }
  if (line && text) line.append(text);
  if (speaker === 'guide' && text) {
    voiceCaption.append(text);
    voiceCaption.scrollTop = voiceCaption.scrollHeight;
  }
  if (speaker === 'you' && finished && session.capturing && !session.speaking.size) voiceState('thinking');
  if (finished) session.turns.delete(speaker);
  conversation.scrollTop = conversation.scrollHeight;
}

function startCapture(session, id) {
  clearTimeout(session.connectTimer);
  session.id = id;
  session.capturing = true;
  session.welcomePending = true;
  voiceState('welcoming');
  voiceCaption.textContent = '';
  showStartup('Waiting for the guide to say hello…');
  // Give the greeting a head start. The mic still opens if the reply is slow.
  session.welcomeTimer = setTimeout(() => {
    session.welcomePending = false;
    showStartup('The guide is taking a little longer. You can start showing the room.');
    if (session.capturing) voiceState('listening');
  }, 5000);
  captureStatus('Documenting your contents', 'live');
  evidence.hidden = false;
  inventory.openSweep(id);
  sweepViews.open(id, marketLabel(), 'Evidence and camera guidance appear here as you go.');
  start.hidden = true;
  finish.textContent = 'Stop';
  finish.setAttribute('aria-label', 'Stop walkthrough');
  session.microphone.port.onmessage = ({ data }) => {
    if (session.capturing && !session.micMuted && !session.welcomePending && session.socket.bufferedAmount < 750_000) {
      send(session, { type: 'audio', data: toBase64(data) });
      session.micStreaming = true;
    }
  };
  session.input.connect(session.microphone).connect(session.audio.destination);
  sendFrame(session);
  session.frameTimer = setInterval(() => sendFrame(session), 1000);
}

function stopCapture(session) {
  session.capturing = false;
  clearInterval(session.frameTimer);
  clearTimeout(session.welcomeTimer);
  showStartup();
  if (liveCamera.open) liveCamera.close();
  conversationPanel.append(conversation);
  muteMic.disabled = true;
  if (session.microphone) session.microphone.port.onmessage = null;
  session.input?.disconnect();
  session.microphone?.disconnect();
  session.media?.getTracks().forEach(track => track.stop());
  preview.srcObject = null;
  viewfinderEmpty.hidden = false;
}

function closeSweep(session, message, state = 'error') {
  if (sweep !== session) return;
  sweep = undefined;
  clearTimeout(session.connectTimer);
  stopCapture(session);
  stopAudio(session);
  session.socket?.close();
  if (state === 'error' || state === 'cancelled') session.audio?.close().catch(() => {});
  if (session.id) showEvidenceLinks(session.id, session.hasDetections);
  if (session.id) inventory.finishDetections();
  showSavedPreview();
  start.disabled = false;
  start.hidden = false;
  country.disabled = false;
  currency.disabled = false;
  finish.disabled = true;
  captureStatus(message, state);
  sweepViews.setNote(state ? message : 'Review the evidence and confirm inventory items.');
  voiceState(state === 'cancelled' ? 'idle' : state === 'error' ? 'offline' : 'finished');
  voiceCaption.textContent = state ? 'Start a new walkthrough to use the guide.' : 'The recording has ended.';
  captureHint.hidden = true;
}

function handleReply(session, message) {
  switch (message.type) {
    case 'ready':
      startCapture(session, message.sweep_id);
      break;
    case 'audio':
      if (session.capturing) playAudio(session, message.data);
      break;
    case 'interrupted':
      stopAudio(session);
      session.turns.delete('guide');
      session.replyComplete = true;
      if (session.capturing) voiceState('listening');
      break;
    case 'transcript':
      addTranscript(session, message);
      break;
    case 'turn_complete':
      session.turns.clear();
      session.replyComplete = true;
      session.welcomePending = false;
      clearTimeout(session.welcomeTimer);
      showStartup();
      if (session.capturing && !session.speaking.size) voiceState('listening');
      break;
    case 'frame_saved':
      session.frames.push(message);
      session.framePending = false;
      showFrame(session.id, message.count, message.frame_ref);
      inventory.addFrame(message.frame_ref, message.elapsed_ms);
      sweepViews.addFrames([message]);
      break;
    case 'book_detection':
      session.hasDetections = true;
      inventory.showDetections([message]);
      sweepViews.addDetections([message]);
      if (message.shelf_map) sweepViews.showShelfMap(message.shelf_map);
      if (message.inventory_changed) inventory.refreshItems();
      break;
    case 'book_detection_failed':
      inventory.showDetectionError();
      break;
    case 'capture_hint':
      if (!session.capturing) break;
      captureHint.textContent = message.text;
      captureHint.hidden = false;
      sweepViews.addNote(message);
      break;
    case 'voice_finish':
    case 'capture_ended':
      beginSaving(session, message.message);
      break;
    case 'finished':
      session.hasDetections = message.books_analyzed > 0;
      inventory.refreshItems();
      rememberSweep(session.id);
      closeSweep(session, message.message ?? 'Walkthrough saved', '');
      if (message.completed === false) sweepViews.setNote('The walkthrough ended early. Check what was captured before using the draft.');
      claim.open(session.id, session.frames, session.audio);
      document.querySelector('#packet-tab').click();
      document.querySelector('#packet-view').focus();
      break;
    case 'error':
      closeSweep(session, message.message);
      break;
  }
}

settings.addEventListener('submit', async event => {
  event.preventDefault();
  if (sweep) return;
  if (!navigator.mediaDevices?.getUserMedia) {
    captureStatus('Camera and microphone require localhost or HTTPS.', 'error');
    voiceState('offline');
    return;
  }

  const session = { speaking: new Set(), turns: new Map(), playAt: 0, frames: [], micMuted: false };
  sweep = session;
  start.disabled = true;
  country.disabled = true;
  currency.disabled = true;
  evidence.hidden = lastFrame.hidden = manifest.hidden = bookDetections.hidden = true;
  savedPreview.hidden = true;
  viewfinderEmpty.hidden = false;
  inventory.openSweep(null);
  claim.open(null, []);
  sweepViews.open(null, marketLabel(), 'Connecting the camera and microphone…');
  frameCount.textContent = '0 frames saved';
  conversation.replaceChildren();
  captureHint.hidden = true;
  voiceCaption.textContent = 'I’ll say hello once we’re connected.';
  voiceState('connecting');
  captureStatus('Connecting camera and microphone…');
  muteMic.disabled = true;
  muteMic.textContent = 'Mute mic';
  muteMic.removeAttribute('data-muted');
  finish.disabled = false;
  finish.textContent = 'Cancel';
  finish.removeAttribute('aria-label');
  liveTranscript.append(conversation);
  showStartup('Allow camera and microphone access…');
  liveCamera.showModal();

  try {
    session.audio = new AudioContext();
    const audioReady = session.audio.resume();
    const workletReady = session.audio.audioWorklet.addModule('/web/microphone.js');
    const mediaReady = navigator.mediaDevices.getUserMedia({
      video: { facingMode: { ideal: 'environment' }, width: { ideal: 1920 } },
      audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true },
    }).then(media => {
      if (sweep !== session) {
        media.getTracks().forEach(track => track.stop());
        return;
      }
      session.media = media;
      preview.srcObject = media;
      muteMic.disabled = false;
      showStartup('Connecting to the live guide…');
    });
    await Promise.all([audioReady, workletReady, mediaReady]);
    if (sweep !== session) return;
    session.microphone = new AudioWorkletNode(session.audio, 'microphone');
    session.input = session.audio.createMediaStreamSource(session.media);

    captureStatus('Connecting to the live guide…');
    const socket = new WebSocket(new URL('/live', location.href.replace(/^http/, 'ws')));
    session.socket = socket;
    session.connectTimer = setTimeout(() => closeSweep(session, 'The live guide did not connect in time.'), 25_000);
    socket.onopen = () => send(session, {
      type: 'start', country: country.value, currency: currency.value, device: navigator.userAgent,
    });
    socket.onmessage = event => {
      if (sweep === session) handleReply(session, JSON.parse(event.data));
    };
    socket.onclose = () => closeSweep(session, 'The live connection closed. Start a new walkthrough to retry.');
  } catch (error) {
    const message = error.name === 'NotAllowedError' ? 'Allow camera and microphone access to start.' : error.message;
    closeSweep(session, message);
  }
});

muteMic.addEventListener('click', () => {
  const session = sweep;
  if (!session?.media) return;
  session.micMuted = !session.micMuted;
  for (const track of session.media.getAudioTracks()) track.enabled = !session.micMuted;
  muteMic.toggleAttribute('data-muted', session.micMuted);
  muteMic.textContent = session.micMuted ? 'Unmute mic' : 'Mute mic';
  if (session.micMuted && session.micStreaming) {
    send(session, { type: 'audio_end' });
    session.micStreaming = false;
  }
  if (['listening', 'muted'].includes(voiceGuide.dataset.voice)) voiceState('listening');
});

function beginSaving(session, message = 'Saving evidence…') {
  finish.disabled = true;
  captureStatus(message);
  voiceState('saving');
  stopCapture(session);
  stopAudio(session);
}

finish.addEventListener('click', () => {
  const session = sweep;
  if (!session) return;
  if (!session.capturing) {
    closeSweep(session, 'Walkthrough cancelled', 'cancelled');
    return;
  }
  beginSaving(session);
  send(session, { type: 'finish' });
});
liveCamera.addEventListener('cancel', event => {
  event.preventDefault();
  if (sweep && !sweep.capturing) finish.click();
  else finish.focus();
});

showStoredSweep();
sweepViews.updateMarket(marketLabel());
settings.addEventListener('change', () => {
  if (evidence.hidden) sweepViews.updateMarket(marketLabel());
});
restoreSweep(new URLSearchParams(location.search).get('sweep'));
