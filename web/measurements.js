const measurements = (() => {
  const root = document.querySelector('#measurements');
  root.innerHTML = `
    <details>
      <summary>Measure saved frames</summary>
      <p>Choose a straight-on view. Mark both ends of a known distance, such as a shelf edge, then enter its length in centimetres. Each frame needs its own scale.</p>
      <form>
        <fieldset disabled>
          <div class="measure-fields">
            <label>Evidence frame<select name="frame"></select></label>
            <label>Mark on image
              <select name="target">
                <option value="scale">Known distance</option>
                <option value="length">Room length</option>
                <option value="width">Room width</option>
                <option value="height">Ceiling height</option>
                <option value="shelf">Shelving rectangle</option>
                <option value="cut_length">Corner cut-out length</option>
                <option value="cut_width">Corner cut-out width</option>
              </select>
            </label>
          </div>
          <p id="measure-help"></p>
          <canvas tabindex="0" aria-label="Mark two points by tapping, or use arrow keys and Enter" aria-describedby="measure-help"></canvas>
          <div class="measure-fields" id="scale-fields">
            <label>Known distance (cm)<input name="distance" type="number" min="0.01" max="100000" step="any" required></label>
            <label class="measure-apply"><input type="checkbox" name="apply"> Use this scale for outlined items on the same plane</label>
          </div>
          <div class="measure-actions">
            <button type="button" id="reset-marks">Reset points</button>
            <button type="submit" class="primary">Save measurement</button>
          </div>
        </fieldset>
      </form>
      <p role="status"></p>
      <ul class="rows"></ul>
    </details>`;

  const panel = root.querySelector('details');
  const form = root.querySelector('form');
  const fields = root.querySelector('fieldset');
  const { frame, target, distance, apply } = form.elements;
  const help = root.querySelector('#measure-help');
  const canvas = root.querySelector('canvas');
  const context = canvas.getContext('2d');
  const status = root.querySelector('[role="status"]');
  const list = root.querySelector('ul');
  let sweepId;
  let frames;
  let saved;
  let items;
  let image;
  let points = [];
  let cursor;

  function open(id, evidence) {
    sweepId = id;
    frames = evidence;
    root.hidden = !id || !frames?.length;
    panel.open = false;
    fields.disabled = true;
    frame.replaceChildren();
    image = null;
    canvas.hidden = true;
    list.replaceChildren();
    status.textContent = '';
  }

  async function request(path, options) {
    const response = await fetch('/api/sweeps/' + sweepId + '/' + path, { cache: 'no-store', ...options });
    const data = await response.json();
    if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : 'Check the frame and distance.');
    return data;
  }

  async function load() {
    if (!panel.open) return;
    const id = sweepId;
    const selected = frame.value;
    fields.disabled = true;
    status.textContent = 'Loading measurements…';
    try {
      const [details, inventory] = await Promise.all([request('measurements'), request('inventory')]);
      if (id !== sweepId || !panel.open) return;
      saved = details;
      items = inventory.filter(item => item.box_2d?.every(value => value > 0 && value < 1000));
      frame.replaceChildren(...frames.map(({ frame_ref }) => {
        const count = items.filter(item => item.frame_ref === frame_ref).length;
        const suffix = count ? ' · ' + count + (count === 1 ? ' item' : ' items') : '';
        return new Option('Frame ' + frame_ref.slice(7, 11) + suffix, frame_ref);
      }));
      frame.value = selected || Object.keys(saved.scales)[0] || items[0]?.frame_ref || frames[0].frame_ref;
      renderList();
      showFrame();
    } catch (error) {
      if (id === sweepId) status.textContent = error.message;
    }
  }

  function showFrame() {
    fields.disabled = false;
    status.textContent = '';
    const scale = saved.scales[frame.value];
    distance.value = scale?.distance_cm ?? '';
    apply.checked = scale?.apply_to_inventory ?? items.some(item => item.frame_ref === frame.value);
    for (const option of target.options) option.disabled = !scale && option.value !== 'scale';
    target.value = 'scale';
    canvas.hidden = true;
    const photo = new Image();
    image = photo;
    photo.onload = () => {
      if (photo !== image) return;
      canvas.width = photo.naturalWidth;
      canvas.height = photo.naturalHeight;
      canvas.hidden = false;
      draw();
    };
    photo.onerror = () => {
      if (photo === image) status.textContent = 'Could not open this frame.';
    };
    photo.src = '/evidence/' + sweepId + '/' + frame.value;
    resetPoints();
  }

  function resetPoints() {
    points = [];
    cursor = null;
    distance.disabled = target.value !== 'scale';
    root.querySelector('#scale-fields').hidden = distance.disabled;
    if (target.value === 'scale') {
      help.textContent = 'Tap both ends of the reference. Save it to enable room and shelf measurements.';
    } else if (target.value === 'shelf') {
      help.textContent = 'Tap opposite corners of one shelving unit against the wall. Mark each unit once.';
    } else {
      help.textContent = 'Mark a full span in the same plane as the reference. For L-shaped rooms, also mark both sides of the missing corner.';
    }
    draw();
  }

  function draw() {
    if (canvas.hidden) return;
    const { width, height } = canvas;
    context.drawImage(image, 0, 0);
    context.lineWidth = Math.max(width / 350, 2);
    context.shadowColor = 'black';
    context.shadowBlur = 3;
    if (apply.checked) {
      context.strokeStyle = '#88e3ff';
      for (const item of items) {
        if (item.frame_ref !== frame.value) continue;
        const [top, left, bottom, right] = item.box_2d;
        context.strokeRect(left * width / 1000, top * height / 1000,
          (right - left) * width / 1000, (bottom - top) * height / 1000);
      }
    }
    function segment(start, end, color, rectangle = false) {
      context.fillStyle = context.strokeStyle = color;
      const [left, top] = start;
      if (end) {
        const [right, bottom] = end;
        context.beginPath();
        if (rectangle) context.rect(left * width, top * height, (right - left) * width, (bottom - top) * height);
        else {
          context.moveTo(left * width, top * height);
          context.lineTo(right * width, bottom * height);
        }
        context.stroke();
      }
      for (const point of end ? [start, end] : [start]) {
        context.beginPath();
        context.arc(point[0] * width, point[1] * height, context.lineWidth * 2, 0, Math.PI * 2);
        context.fill();
      }
    }
    const scale = saved.scales[frame.value];
    if (scale) segment(scale.start, scale.end, '#5affa1');
    for (const mark of Object.values(saved.spans)) {
      if (mark.frame_ref === frame.value) segment(mark.start, mark.end, '#ffadf9');
    }
    for (const shelf of saved.shelves) {
      if (shelf.frame_ref === frame.value) segment(shelf.start, shelf.end, '#ffadf9', true);
    }
    if (points.length) segment(points[0], points[1], '#ffe65e', target.value === 'shelf');
    if (cursor) segment(cursor, null, 'white');
  }

  function addPoint(point) {
    if (points.length === 2) points = [];
    points.push(point);
    status.textContent = points.length === 1 ? 'Mark the other end.' : 'Two points selected.';
    draw();
  }

  canvas.addEventListener('click', event => {
    const bounds = canvas.getBoundingClientRect();
    cursor = null;
    addPoint([(event.clientX - bounds.left) / bounds.width, (event.clientY - bounds.top) / bounds.height]);
  });
  canvas.addEventListener('keydown', event => {
    const directions = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] };
    const move = directions[event.key];
    if (!move && event.key !== 'Enter' && event.key !== ' ') return;
    event.preventDefault();
    cursor ??= [0.5, 0.5];
    if (!move) return addPoint(cursor);
    const step = event.shiftKey ? 0.05 : 0.002;
    cursor = cursor.map((value, axis) => Math.max(0, Math.min(1, value + step * move[axis])));
    draw();
  });

  async function save(next) {
    const id = sweepId;
    root.inert = true;
    try {
      const data = await request('measurements', {
        method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(next),
      });
      if (id !== sweepId) return;
      saved = data;
      renderList();
      showFrame();
      status.textContent = 'Measurements saved.';
      document.dispatchEvent(new Event('measurements-saved'));
    } catch (error) {
      if (id === sweepId) status.textContent = error.message;
    } finally {
      root.inert = false;
    }
  }

  form.addEventListener('submit', event => {
    event.preventDefault();
    if (points.length !== 2) {
      status.textContent = 'Mark two points on the image first.';
      return;
    }
    const next = structuredClone(saved);
    const [start, end] = points;
    const mark = { frame_ref: frame.value, start, end };
    if (target.value === 'scale') {
      next.scales[frame.value] = { start, end, distance_cm: distance.valueAsNumber, apply_to_inventory: apply.checked };
    } else if (target.value === 'shelf') {
      next.shelves.push(mark);
    } else {
      next.spans[target.value] = mark;
    }
    save(next);
  });

  function renderList() {
    list.replaceChildren();
    function row(name, ref, removeMark) {
      const entry = document.createElement('li');
      const jump = document.createElement('button');
      jump.type = 'button';
      jump.textContent = name + ' · Frame ' + ref.slice(7, 11);
      jump.onclick = () => {
        frame.value = ref;
        showFrame();
        frame.focus();
      };
      const remove = document.createElement('button');
      remove.type = 'button';
      remove.textContent = 'Remove';
      remove.setAttribute('aria-label', 'Remove ' + jump.textContent);
      remove.onclick = () => {
        const next = structuredClone(saved);
        removeMark(next);
        save(next);
      };
      entry.append(jump, remove);
      list.append(entry);
    }
    for (const [ref, scale] of Object.entries(saved.scales)) {
      row(scale.distance_cm + ' cm reference', ref, next => delete next.scales[ref]);
    }
    for (const [name, mark] of Object.entries(saved.spans)) {
      row(target.querySelector('[value="' + name + '"]').textContent, mark.frame_ref, next => delete next.spans[name]);
    }
    saved.shelves.forEach((mark, index) => row('Shelf ' + (index + 1), mark.frame_ref, next => next.shelves.splice(index, 1)));
  }

  panel.addEventListener('toggle', load);
  document.addEventListener('inventory-changed', load);
  frame.addEventListener('change', showFrame);
  target.addEventListener('change', resetPoints);
  apply.addEventListener('change', draw);
  root.querySelector('#reset-marks').addEventListener('click', resetPoints);
  return { open };
})();
