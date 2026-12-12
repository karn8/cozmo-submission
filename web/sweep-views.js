const sweepViews = (() => {
  const tabs = [...document.querySelectorAll('.sweep-tabs [role="tab"]')];
  const panels = tabs.map(tab => document.getElementById(tab.getAttribute('aria-controls')));
  const note = document.querySelector('#sweep-note');
  const market = document.querySelector('#notebook-market');
  const savedCount = document.querySelector('#notebook-frames');
  const analyzedCount = document.querySelector('#notebook-analyzed');
  const notes = document.querySelector('#notebook-notes');
  const noNotes = document.querySelector('#notebook-empty');
  const shelfMap = document.querySelector('#shelf-map');
  const shelfRows = document.querySelector('#shelf-map-rows');
  const notebookEvidence = document.querySelector('#notebook-evidence');
  const notebookGallery = document.querySelector('#notebook-gallery');
  const evidenceView = document.querySelector('#evidence-view');
  const gallery = document.querySelector('#evidence-gallery');
  const galleryStatus = document.querySelector('#gallery-status');
  const filter = document.querySelector('#gallery-filter');
  const analyzedOnly = document.querySelector('#analyzed-only');
  const more = document.querySelector('#more-frames');
  const frames = new Map();
  const detections = new Map();
  const cards = new Map();
  const notebookCards = new Map();
  let sweepId;
  let limit = 12;

  function frameLink(ref) {
    const link = document.createElement('a');
    link.href = '/evidence/' + sweepId + '/' + ref;
    link.target = '_blank';
    link.rel = 'noopener';
    return link;
  }

  function frameLabel(ref) {
    return 'Frame ' + ref.split('/').at(-1).replace(/\.jpg$/, '');
  }

  function timestamp(elapsed) {
    const seconds = Math.floor(elapsed / 1000);
    return Math.floor(seconds / 60) + ':' + String(seconds % 60).padStart(2, '0');
  }

  function cardFor(cache, ref, elapsed) {
    if (!cache.has(ref)) {
      const card = document.createElement('li');
      const link = frameLink(ref);
      const photo = document.createElement('img');
      photo.alt = '';
      photo.loading = 'lazy';
      photo.decoding = 'async';
      photo.src = link.href;
      const title = document.createElement('strong');
      title.textContent = frameLabel(ref);
      const detail = document.createElement('span');
      link.append(photo, title, detail);
      card.append(link);
      cache.set(ref, { card, detail });
    }
    const { card, detail } = cache.get(ref);
    const total = detections.get(ref);
    detail.textContent = timestamp(elapsed) + (total === undefined ? '' : ' · ' + total + (total === 1 ? ' detection' : ' detections'));
    return card;
  }

  function renderCards(list, cache, visible) {
    visible.forEach(([ref, elapsed], index) => {
      const card = cardFor(cache, ref, elapsed);
      const current = list.children[index];
      if (current !== card) list.insertBefore(card, current || null);
    });
    while (list.children.length > visible.length) list.lastElementChild.remove();
  }

  function renderGallery() {
    const recent = [...frames].reverse();
    if (!panels[0].hidden) {
      notebookEvidence.hidden = recent.length === 0;
      const preferred = recent.filter(([ref]) => detections.has(ref));
      const others = recent.filter(([ref]) => !detections.has(ref));
      renderCards(notebookGallery, notebookCards, [...preferred, ...others].slice(0, 3));
    }
    if (evidenceView.hidden) return;
    const visible = recent.filter(([ref]) => !analyzedOnly.checked || detections.has(ref));
    renderCards(gallery, cards, visible.slice(0, limit));
    filter.hidden = frames.size === 0;
    more.hidden = visible.length <= limit;
    galleryStatus.hidden = visible.length > 0;
    galleryStatus.textContent = analyzedOnly.checked ? 'No analyzed frames yet.' : 'Saved camera frames will appear here.';
  }

  function selectTab(index, focus = false) {
    tabs.forEach((tab, position) => {
      const active = position === index;
      tab.setAttribute('aria-selected', active);
      tab.tabIndex = active ? 0 : -1;
      panels[position].hidden = !active;
    });
    if (focus) tabs[index].focus();
    renderGallery();
  }

  tabs.forEach((tab, index) => {
    tab.addEventListener('click', () => selectTab(index));
    tab.addEventListener('keydown', event => {
      const target = {
        ArrowLeft: (index + tabs.length - 1) % tabs.length,
        ArrowRight: (index + 1) % tabs.length,
        Home: 0,
        End: tabs.length - 1,
      }[event.key];
      if (target === undefined) return;
      event.preventDefault();
      selectTab(target, true);
    });
  });
  document.querySelector('#view-evidence').addEventListener('click', () => selectTab(panels.indexOf(evidenceView), true));
  analyzedOnly.addEventListener('change', () => {
    limit = 12;
    renderGallery();
  });
  more.addEventListener('click', () => {
    limit += 12;
    renderGallery();
  });

  function open(id, marketName, message) {
    sweepId = id;
    frames.clear();
    detections.clear();
    cards.clear();
    notebookCards.clear();
    gallery.replaceChildren();
    notebookGallery.replaceChildren();
    notes.replaceChildren();
    shelfMap.open = false;
    showShelfMap([]);
    noNotes.hidden = false;
    analyzedOnly.checked = false;
    limit = 12;
    savedCount.textContent = analyzedCount.textContent = '0';
    updateMarket(marketName);
    setNote(message);
    selectTab(0);
  }

  function updateMarket(name) {
    market.textContent = name || 'Choose a market';
  }

  function setNote(message) {
    note.textContent = message;
  }

  function addFrames(batch) {
    for (const frame of batch) frames.set(frame.frame_ref, frame.elapsed_ms);
    savedCount.textContent = frames.size;
    renderGallery();
  }

  function addDetections(batch) {
    for (const result of batch) {
      detections.set(result.frame_ref, result.books.length + (result.items?.length ?? 0));
    }
    analyzedCount.textContent = detections.size;
    renderGallery();
  }

  function addNote({ text, frame_ref }) {
    if (!text) return;
    const item = document.createElement('li');
    const message = document.createElement('span');
    message.textContent = text;
    item.append(message);
    if (frame_ref) {
      const link = frameLink(frame_ref);
      const elapsed = frames.get(frame_ref);
      link.textContent = frameLabel(frame_ref) + (elapsed === undefined ? '' : ' · ' + timestamp(elapsed));
      item.append(link);
    }
    notes.prepend(item);
    noNotes.hidden = true;
  }

  function showShelfMap(shelves) {
    const statuses = { needs_closeup: 'Needs close-up', needs_review: 'Title needs review' };
    shelfRows.replaceChildren();
    shelfMap.hidden = shelves.length === 0;
    for (const shelf of shelves) {
      const heading = document.createElement('h3');
      const count = shelf.positions.filter(slot => slot.title).length;
      const checked = shelf.positions.filter(slot => slot.status === 'identified').length;
      heading.textContent = `Shelf ${shelf.shelf} · ${count} titles detected · ${checked} checked up close`;
      const overview = frameLink(shelf.frame_ref);
      overview.textContent = shelf.full_row_visible ? 'Open overview' : 'Open partial view';
      const list = document.createElement('ol');
      for (const slot of shelf.positions) {
        const item = document.createElement('li');
        const link = frameLink(slot.frame_ref);
        link.textContent = slot.title && slot.status === 'needs_closeup'
          ? `${slot.title} · Needs close-up` : slot.title || statuses[slot.status];
        item.append(link);
        list.append(item);
      }
      shelfRows.append(heading, overview, list);
    }
  }

  return { open, updateMarket, setNote, addFrames, addDetections, addNote, showShelfMap };
})();
