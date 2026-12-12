const inventory = (() => {
  const bookStatus = document.querySelector('#book-status');
  const bookFrame = document.querySelector('#book-frame');
  const bookList = document.querySelector('#book-list');
  const frameTools = document.querySelector('#book-frame-tools');
  const framePicker = document.querySelector('#book-frame-picker');
  const count = document.querySelector('#inventory-count');
  const list = document.querySelector('#inventory-list');
  const unidentified = document.querySelector('#unidentified-inventory');
  const unidentifiedHeading = document.querySelector('#unidentified-heading');
  const unidentifiedList = document.querySelector('#unidentified-list');
  const status = document.querySelector('#inventory-status');
  const tools = document.querySelector('#inventory-tools');
  const search = document.querySelector('#inventory-search');
  const download = document.querySelector('#inventory-export');
  const add = document.querySelector('#add-item');
  const dialog = document.querySelector('#item-dialog');
  const form = document.querySelector('#item-form');
  const heading = document.querySelector('#item-heading');
  const category = document.querySelector('#item-category');
  const bookFields = document.querySelector('#book-fields');
  const brand = document.querySelector('#brand-field');
  const printNote = document.querySelector('#print-note');
  const existingField = document.querySelector('#existing-item-field');
  const existing = document.querySelector('#existing-item');
  const frameSelect = document.querySelector('#item-frame-select');
  const frameLink = document.querySelector('#item-frame');
  const error = document.querySelector('#item-error');
  const remove = document.querySelector('#remove-item');
  const save = document.querySelector('#save-item');
  const cancel = document.querySelector('#cancel-item');
  const detailFields = ['name', 'author', 'publisher', 'edition', 'brand_model', 'material', 'notes'];
  let sweepId;
  let frames = [];
  let items = [];
  let analyzed = [];
  let detection;
  let editing;
  let pending = false;
  let loadVersion = 0;

  const endpoint = () => '/api/sweeps/' + sweepId + '/inventory';
  const frameUrl = ref => '/evidence/' + sweepId + '/' + ref;
  const itemName = item => item.name?.trim() || (item.category === 'book' ? 'Unreadable book' : 'Unidentified item');
  const frameName = ref => ref.split('/').at(-1);

  function isUnidentified(item) {
    const name = (item.name ?? item.title ?? item.description)?.trim();
    if (!name) return true;
    return item.category !== 'book' && !('title' in item) && !item.brand_model?.trim()
      && /^(?:(?:unknown|unidentified)(?: (?:object|item|device))?|(?:electronic )?device|item|object)$/i.test(name);
  }

  async function request(path, options) {
    const response = await fetch(path, { cache: 'no-store', ...options });
    if (!response.ok) {
      const { detail } = await response.json().catch(() => ({}));
      throw new Error(typeof detail === 'string' ? detail : 'The inventory request failed.');
    }
    if (response.status !== 204) return response.json();
  }

  function row(name, meta, action, onClick, ref) {
    const item = document.createElement('li');
    const description = document.createElement('div');
    const title = document.createElement('span');
    title.className = 'row-name';
    title.textContent = name;
    const detail = document.createElement('span');
    detail.className = 'row-meta';
    detail.textContent = meta;
    description.append(title, detail);
    const actions = document.createElement('div');
    actions.className = 'row-actions';
    if (ref) {
      const link = document.createElement('a');
      link.textContent = 'Frame';
      link.href = frameUrl(ref);
      link.target = '_blank';
      link.rel = 'noopener';
      actions.append(link);
    }
    if (action) {
      const button = document.createElement('button');
      button.type = 'button';
      button.textContent = action;
      button.setAttribute('aria-label', action + ' ' + name);
      button.addEventListener('click', onClick);
      actions.append(button);
    }
    item.append(description);
    if (actions.childElementCount) item.append(actions);
    return item;
  }

  function renderItems(message) {
    const query = search.value.trim().toLowerCase();
    const filtered = items.filter(item => [itemName(item), item.author, item.category, item.brand_model, item.material]
      .some(value => value?.toLowerCase().includes(query)));
    const identifiedRows = [];
    const unidentifiedRows = [];
    for (const item of filtered) {
      const rows = isUnidentified(item) ? unidentifiedRows : identifiedRows;
      rows.push(row(
        itemName(item),
        [categoryLabel(item.category), item.author || item.brand_model].filter(Boolean).join(' · '),
        item.frame_ref ? (item.provisional ? 'Review' : 'Edit') : '', () => openEditor(item), item.frame_ref,
      ));
    }
    count.textContent = items.length;
    tools.hidden = items.length === 0;
    if (sweepId) download.href = endpoint();
    list.replaceChildren(...identifiedRows);
    unidentifiedList.replaceChildren(...unidentifiedRows);
    unidentified.hidden = unidentifiedRows.length === 0;
    unidentifiedHeading.textContent = `Unidentified · ${unidentifiedRows.length}`;
    status.textContent = message || (filtered.length ? '' : items.length
      ? 'No items match your search.'
      : 'Detected books and items will appear here for review. You can also add an item from a saved frame.');
    status.hidden = !status.textContent;
  }

  function categoryLabel(value) {
    return [...category.options].find(option => option.value === value)?.textContent || value;
  }

  function renderDetections() {
    if (!detection) return;
    const { frame_ref, books, items: roomItems = [] } = detection;
    const rows = books.map((book, index) => {
      const match = items.find(item => item.id === book.track_id
        || (item.frame_ref === frame_ref && item.detection_index === index));
      return row(
        book.title || 'Unreadable title',
        ['Spine ' + (index + 1), book.spine_text, book.author, book.publisher, book.edition, book.appraisal_evidence]
          .filter(Boolean).join(' · '),
        match && !match.provisional ? 'Edit' : 'Review',
        () => match ? openEditor(match) : openEditor(null, {
          ...book, frame_ref, index, name: book.title, notes: book.appraisal_evidence,
        }),
      );
    });
    for (const observed of roomItems) {
      const match = items.find(item => item.id === observed.track_id);
      rows.push(row(
        observed.name,
        [categoryLabel(observed.category), observed.material, observed.brand_model].filter(Boolean).join(' · '),
        match && !match.provisional ? 'Edit' : 'Review',
        () => match ? openEditor(match) : openEditor(null, { ...observed, frame_ref }),
      ));
    }
    bookList.replaceChildren(...rows);
  }

  async function openSweep(id) {
    loadVersion++;
    sweepId = id;
    frames = [];
    items = [];
    analyzed = [];
    detection = null;
    add.disabled = true;
    search.value = '';
    unidentified.open = false;
    bookList.replaceChildren();
    bookFrame.hidden = true;
    frameTools.hidden = true;
    framePicker.replaceChildren();
    bookStatus.textContent = id ? 'Waiting for the first analyzed frame.' : 'Detected books and items appear here.';
    renderItems();
    await refreshItems();
  }

  async function refreshItems() {
    if (!sweepId || pending) return;
    const version = ++loadVersion;
    try {
      const loaded = await request(endpoint());
      if (version !== loadVersion || pending || !sweepId) return;
      items = loaded;
      renderItems();
      renderDetections();
    } catch (failure) {
      if (version === loadVersion && sweepId && !pending) renderItems(failure.message);
    }
  }

  function addFrame(ref, elapsed) {
    frames.push({ ref, elapsed });
    add.disabled = false;
  }

  function showDetection(result) {
    detection = result;
    const books = result.books.length;
    bookStatus.textContent = `${books} ${books === 1 ? 'spine' : 'spines'}`;
    if (result.items) {
      const objects = result.items.length;
      bookStatus.textContent += ` · ${objects} room ${objects === 1 ? 'item' : 'items'}`;
    }
    bookFrame.href = frameUrl(result.frame_ref);
    bookFrame.hidden = false;
    renderDetections();
  }

  function showDetections(results) {
    const followLatest = framePicker.selectedIndex === analyzed.length - 1;
    for (const result of results) {
      framePicker.add(new Option(frameName(result.frame_ref), analyzed.length));
      analyzed.push(result);
    }
    frameTools.hidden = analyzed.length < 2;
    if (followLatest) {
      framePicker.selectedIndex = analyzed.length - 1;
      showDetection(analyzed.at(-1));
    }
  }

  function showDetectionError() {
    if (framePicker.selectedIndex !== analyzed.length - 1) return;
    bookStatus.textContent = detection
      ? 'A newer frame could not be analyzed. Showing the previous result.'
      : 'Frame analysis failed. Hold steady for another sample.';
  }

  function finishDetections() {
    if (!detection) bookStatus.textContent = 'There are no saved observations.';
  }

  function setCategory() {
    const isBook = category.value === 'book';
    bookFields.hidden = !isBook;
    brand.hidden = isBook;
    printNote.hidden = category.value !== 'artwork';
    form.elements.namedItem('name').required = !isBook;
  }

  function fillEditor(item) {
    const observation = editing.observation;
    editing.item = item;
    category.value = item?.category || observation?.category || (observation ? 'book' : 'other');
    category.disabled = editing.index !== null;
    for (const name of detailFields) {
      form.elements.namedItem(name).value = item?.[name] || observation?.[name] || '';
    }
    const kind = category.value === 'book' ? 'book' : 'item';
    heading.textContent = item ? 'Edit item' : 'Add item';
    if (observation || item?.provisional) heading.textContent = 'Review ' + kind;
    if (observation && item) heading.textContent = 'Update book evidence';
    save.textContent = item?.provisional ? 'Confirm ' + kind : 'Save item';
    remove.hidden = !item || Boolean(observation);
    remove.textContent = 'Remove item';
    setCategory();
    error.textContent = '';
  }

  function openEditor(item, observation) {
    editing = { observation, index: observation?.index ?? item?.detection_index ?? null };
    const current = observation?.frame_ref || item?.frame_ref || frames.at(-1)?.ref;
    if (!current) return;
    frameSelect.replaceChildren(...frames.map(({ ref, elapsed }) =>
      new Option(frameName(ref) + ' · ' + Math.round(elapsed / 1000) + 's', ref)));
    frameSelect.value = current;
    frameSelect.disabled = editing.index !== null;
    frameLink.href = frameUrl(current);
    const books = items.filter(record => record.category === 'book');
    existingField.hidden = observation?.index == null || books.length === 0;
    existing.replaceChildren(new Option('Add as a new book', ''), ...books.map(book =>
      new Option(
        ['Update ' + itemName(book), frameName(book.frame_ref),
          book.detection_index === null ? '' : 'spine ' + (book.detection_index + 1)].filter(Boolean).join(' · '),
        book.id,
      )));
    fillEditor(item);
    dialog.showModal();
  }

  async function review(id) {
    if (!items.some(item => item.id === id)) await refreshItems();
    const item = items.find(record => record.id === id);
    if (!item || pending || dialog.open) return false;
    openEditor(item);
    return true;
  }

  function setPending(next) {
    if (next) loadVersion++;
    pending = next;
    save.disabled = remove.disabled = cancel.disabled = next;
  }

  function showUnidentified() {
    search.value = '';
    renderItems();
    if (unidentified.hidden) return;
    unidentified.open = true;
    unidentifiedHeading.focus();
  }

  search.addEventListener('input', () => {
    renderItems();
    unidentified.open = Boolean(search.value.trim() && !unidentified.hidden);
  });
  framePicker.addEventListener('change', () => showDetection(analyzed[framePicker.selectedIndex]));
  add.addEventListener('click', () => openEditor(null));
  category.addEventListener('change', setCategory);
  existing.addEventListener('change', () => fillEditor(items.find(item => item.id === existing.value)));
  frameSelect.addEventListener('change', () => { frameLink.href = frameUrl(frameSelect.value); });
  cancel.addEventListener('click', () => dialog.close());
  dialog.addEventListener('cancel', event => { if (pending) event.preventDefault(); });

  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (pending) return;
    const { item, index } = editing;
    const payload = { category: category.value, frame_ref: frameSelect.value, detection_index: index };
    for (const name of detailFields) payload[name] = form.elements.namedItem(name).value;
    if (category.value === 'book') payload.brand_model = payload.material = '';
    else payload.author = payload.publisher = payload.edition = '';
    setPending(true);
    try {
      const saved = await request(endpoint() + (item ? '/' + item.id : ''), {
        method: item ? 'PUT' : 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      items = item ? items.map(record => record.id === saved.id ? saved : record) : [...items, saved];
      search.value = '';
      renderItems(item ? 'Item updated.' : 'Item added.');
      renderDetections();
      dialog.close();
      document.dispatchEvent(new Event('inventory-changed'));
    } catch (failure) {
      error.textContent = failure.message;
    } finally {
      setPending(false);
      if (!dialog.open) refreshItems();
    }
  });

  remove.addEventListener('click', async () => {
    if (pending) return;
    if (remove.textContent === 'Remove item') {
      remove.textContent = 'Confirm removal';
      return;
    }
    setPending(true);
    try {
      await request(endpoint() + '/' + editing.item.id, { method: 'DELETE' });
      items = items.filter(item => item.id !== editing.item.id);
      renderItems('Item removed.');
      renderDetections();
      dialog.close();
      document.dispatchEvent(new Event('inventory-changed'));
    } catch (failure) {
      error.textContent = failure.message;
    } finally {
      setPending(false);
      if (!dialog.open) refreshItems();
    }
  });

  return { openSweep, addFrame, showDetections, showDetectionError, finishDetections, refreshItems,
    review, isUnidentified, showUnidentified };
})();
